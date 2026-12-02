"""沙箱统一执行器的对外接口（D150）。

- GET /api/sandbox/usage：任何登录用户——现在几人在用、在跑 / 排队多少、各类上限、我排第几（不含用户名）；
- GET /api/sys/sandbox：系统管理员——在 usage 之上多出谁在用、磁盘占用、上次清扫、隔离等级、限额全貌；
- POST /api/sys/sandbox-limits：系统管理员改限额（与默认值合并、夹到合法范围），写审计 sbox_limits_set；
- POST /api/sys/sandbox/sweep：系统管理员立即清扫一次，写审计 sbox_sweep。
入参只有有限集合里的键与整数，没有路径、没有 SQL；对话页与系统设置页轮询这里的只读接口。
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from .. import codesandbox, sbox
from ..audit import write
from ..auth import current_user, require_role
from ..db import async_session

router = APIRouter(prefix="/api", tags=["sandbox"])


@router.get("/sandbox/usage")
async def sandbox_usage(u=Depends(current_user)):
    """沙箱当前占用（任何登录用户）：只有人数与数量，没有用户名。"""
    await sbox.limits()
    return sbox.usage(u.username)


async def _admin_view() -> dict:
    await sbox.limits()
    st = await codesandbox.status()
    from .. import preview
    view = sbox.admin_view()
    view["isolation"] = {"level": st["level"], "label": st["label"], "detail": st["detail"],
                         "required": st["required"]}
    view["converters"] = {"libreoffice": bool(preview.soffice_path())}
    view["kinds"] = {k: sbox.KIND_LABEL[k] for k in sbox.KINDS}
    return view


@router.get("/sys/sandbox")
async def sys_sandbox(u=Depends(require_role("sys"))):
    """系统管理员：谁在用沙箱、磁盘占用、清扫记录、隔离等级、限额全貌。"""
    return await _admin_view()


class LimitsIn(BaseModel):
    patch: dict = {}


@router.post("/sys/sandbox-limits")
async def sys_sandbox_limits(b: LimitsIn, u=Depends(require_role("sys"))):
    """改限额：提交的是完整的一份（与默认值合并、夹到合法范围），下一轮准入即生效。写审计。"""
    merged = await sbox.set_limits(b.patch or {})
    async with async_session() as s:
        await write(s, u.username, "sbox_limits_set",
                    f"同时跑 {merged['total']}，队列 {merged['queue_max']}，等待 {merged['wait_s']} 秒",
                    {k: merged[k] for k in ("caps", "total", "per_user_running", "per_user_queued")})
        await s.commit()
    return {"ok": True, "limits": merged}


@router.post("/sys/sandbox/sweep")
async def sys_sandbox_sweep(u=Depends(require_role("sys"))):
    """立即清扫一次（孤儿工作目录 / 代码工坊过期临时目录 / 超容量预览缓存 / 30 天前的登记行）。产物与附件不动。"""
    rep = await sbox.sweep()
    async with async_session() as s:
        await write(s, u.username, "sbox_sweep",
                    f"工作目录 {rep['workdirs']}，临时文件 {rep['codelab_tmp']}，预览缓存 {rep['preview_files']}，"
                    f"登记行 {rep['rows']}")
        await s.commit()
    return {"ok": True, "report": rep, "view": await _admin_view()}
