"""沙箱执行器 v3：真子进程隔离（可强杀）+ 任务异常兜底 + 僵尸恢复 + 对话转文档（chatdoc）。

- 每个任务在独立 python 子进程内执行（与 Web 进程隔离，超时 kill 不留残余）
- 子进程在独立临时工作目录运行，产物经 .docx/.pdf 白名单校验后移入 uploads/
- chatdoc：把对话回答渲染成 docx / pdf 新档（公文版式 + 操作人水印；修订批注模式随 D79 标注模块下线）
  —— pdf 用 fpdf2 + 自托管思源黑体（SIL OFL），版式与 docx 同口径（页眉/标题/列表/表格 + 操作人水印）
  —— 模型从不接触命令行与真实文件系统，只在临时目录内读写
- 任务持引用防 GC，任何异常都落库为 failed，不留永挂 running
Docker 容器化版本为规划项，见 code/deploy/docker-compose.yml（规划稿）。
"""
import asyncio
import datetime as dt
import os
import shutil
import sys
import tempfile

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select

from .auth import current_user
from .audit import write
from .db import DocJob, FileUpload, async_session
from .styles import resolve as _style_params

router = APIRouter(prefix="/api", tags=["sandbox"])

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOADS = os.path.join(BASE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)


def _pdf_font() -> str:
    """PDF 渲染字体：自托管思源黑体 NotoSansSC（SIL OFL，D19 商用素材清零口径）。
    交付包内在 static/fonts（前端构建产物随包）；开发树回退 portal/public 原件。"""
    for p in (os.path.join(BASE, "static", "fonts", "NotoSansSC-VF.ttf"),
              os.path.join(BASE, "..", "portal", "public", "fonts", "NotoSansSC-VF.ttf")):
        if os.path.isfile(p):
            return os.path.abspath(p)
    return ""

JOB_TYPES = {"fill": "模板填充", "watermark": "水印标",
             "convert": "格式转换", "bidcheck": "标书检查",
             "chatdoc": "对话生成文档", "chatppt": "对话生成 PPT",
             "chatxls": "对话生成表格"}
TTL_SEC = 120  # 任务超时：到点 kill 子进程


# 持引用：防止 asyncio.create_task 的任务被 GC，且便于进程退出前 await
_bg_tasks: set[asyncio.Task] = set()


def worker_command() -> list[str]:
    """沙箱 worker 的启动命令行。worker 源码在 sandbox_worker.py（2026-11-25 从本文件的内嵌字符串外提，
    从此能被静态检查与编辑器当代码看）；仍以 -c 传源码而不是按文件路径执行——子进程的工作目录是
    独立的临时目录，-c 下 sys.path[0] 是这个空目录，程序包目录不会进 worker 的 import 路径。"""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox_worker.py"),
              encoding="utf-8") as f:
        return [sys.executable, "-c", f.read()]


def worker_env(workdir: str) -> dict[str, str]:
    """文档渲染子进程的环境：与代码工坊同一套净化（codesandbox.sandbox_env，从零构造的白名单）。
    2026-11-26：此前启动子进程不传 env，它继承服务进程的整份环境——HANHAI_JWT_SECRET、
    PG 连接串、模型密钥都进过渲染进程。worker 源码可信、不读这些变量，但两处沙箱应当是
    同一把尺子；HOME / TEMP 指向临时工作目录内的隐藏子目录，文档库的缓存与临时文件
    不落到服务账号的真实用户目录。"""
    from .codesandbox import sandbox_env
    return sandbox_env(workdir, sys.executable)


async def _run_job(job_id: int, job_type: str, input_name: str,
                   owner: str, extra: dict | None = None):
    """子进程隔离执行：临时工作目录 → 独立 python 进程 → 超时 kill → 产物白名单校验入库。"""
    status, artifact_path, err = "done", "", ""
    workdir = tempfile.mkdtemp(prefix=f"hhjob{job_id}_")
    out_name = ""
    extra = dict(extra or {})
    try:
        proc = await asyncio.create_subprocess_exec(
            *worker_command(),
            cwd=workdir,                       # 独立临时工作目录
            env=worker_env(workdir),           # 环境净化：不继承服务进程的密钥与连接串
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        params = __import__("json").dumps({
            "job_id": job_id, "job_type": job_type, "input_name": input_name,
            "owner": owner,
            "job_names": JOB_TYPES, "extra": extra, "font": _pdf_font()})
        try:
            out, errb = await asyncio.wait_for(
                proc.communicate(params.encode()), timeout=TTL_SEC)
            if proc.returncode != 0:
                status, err = "failed", errb.decode(errors="replace")[:200]
            else:
                out_name = out.decode(errors="replace").strip().splitlines()[-1]
        except asyncio.TimeoutError:
            proc.kill()                        # 真强杀：子进程被 SIGKILL，不留残余
            await proc.wait()
            status, err = "failed", f"超时 {TTL_SEC}s 强杀"
    except Exception as e:                     # 全异常兜底：任何失败都落库，不永挂 running
        status, err = "failed", str(e)[:200]

    if status == "done" and out_name:
        # 产物安全校验：必须是无路径的 .docx/.pdf 文件名（防穿越/防非白名单扩展名）
        if (os.path.basename(out_name) == out_name
                and out_name.endswith((".docx", ".pdf", ".pptx", ".xlsx")) and ".." not in out_name):
            src = os.path.join(workdir, out_name)
            if os.path.isfile(src):
                dst = os.path.join(UPLOADS, out_name)
                shutil.move(src, dst)
                artifact_path = dst
            else:
                status, err = "failed", "产物文件缺失"
        else:
            status, err = "failed", f"产物文件名非法：{out_name[:60]}"
    shutil.rmtree(workdir, ignore_errors=True)  # 清理临时目录

    async with async_session() as s:
        j = await s.get(DocJob, job_id)
        if j:
            j.status = status
            j.artifact = artifact_path
            await s.commit()
        from .db import Notification
        s.add(Notification(username=owner,
                           title="任务完成" if status == "done" else "任务失败",
                           body=f"{input_name} {JOB_TYPES[job_type]}"
                                f"{'，可下载产物' if status == 'done' else f'（{err}）'}",
                           ts="刚刚"))
        await s.commit()


async def spawn_chatdoc(owner: str, title: str, content: str,
                        fmt: str = "docx", toc: bool = False,
                        style: str = "") -> dict:
    """对话回答 → 沙箱 chatdoc 任务（chat.py 调用）。失败向上抛，由调用方决定是否提示。
    toc=True（D71 标书制作）：文头后插目录域再进正文。
    style（D97 F-A 样式包）：注册表 id，空=默认公文版式。"""
    _sty = _style_params(style)
    async with async_session() as s:
        j = DocJob(job_type="chatdoc", input_name=title, owner=owner,
                   status="running", created_at=dt.datetime.now().strftime("%H:%M"))
        s.add(j)
        await write(s, owner, "chat_doc",
                    f"{title}（生成新文档·{fmt.upper()}"
                    + (f"·{style}" if style else "") + "）")
        await s.commit()
        t = asyncio.create_task(_run_job(j.id, "chatdoc", title, owner,
                                         extra={"content": content, "fmt": fmt,
                                                "toc": toc, "style": _sty}))
        _bg_tasks.add(t)               # 持引用防 GC
        t.add_done_callback(_bg_tasks.discard)
        return {"id": j.id, "name": title, "ext": fmt}


async def spawn_chatppt(owner: str, title: str, content: str,
                        style: str = "", charts: list | None = None) -> dict:
    """对话回答 → 沙箱 chatppt 任务（D81 PPT 制作，chat.py 调用）。
    与 spawn_chatdoc 同范式；失败向上抛，由调用方决定是否提示。
    style（D97 F-A 样式包）：注册表 id，空=默认版式。
    charts（F-A⑤）：原生图表规格列表 [{type,title,categories,series}]。"""
    _sty = _style_params(style)
    async with async_session() as s:
        j = DocJob(job_type="chatppt", input_name=title, owner=owner,
                   status="running", created_at=dt.datetime.now().strftime("%H:%M"))
        s.add(j)
        await write(s, owner, "chat_ppt",
                    f"{title}（生成新 PPT" + (f"·{style}" if style else "") + "）")
        await s.commit()
        t = asyncio.create_task(_run_job(j.id, "chatppt", title, owner,
                                         extra={"content": content[:200_000],
                                                "style": _sty,
                                                "charts": charts or []}))
        _bg_tasks.add(t)               # 持引用防 GC（D75）
        t.add_done_callback(_bg_tasks.discard)
        return {"id": j.id, "name": title, "ext": "pptx"}


async def spawn_chatxls(owner: str, title: str, content: str,
                        style: str = "") -> dict:
    """对话回答 → 沙箱 chatxls 任务（D86 Excel 直出，chat.py 调用）。
    与 spawn_chatppt 同范式；失败向上抛，由调用方决定是否提示。
    style（D97 F-A 样式包）：注册表 id，空=默认版式。"""
    _sty = _style_params(style)
    async with async_session() as s:
        j = DocJob(job_type="chatxls", input_name=title, owner=owner,
                   status="running", created_at=dt.datetime.now().strftime("%H:%M"))
        s.add(j)
        await write(s, owner, "chat_xls",
                    f"{title}（生成新表格" + (f"·{style}" if style else "") + "）")
        await s.commit()
        t = asyncio.create_task(_run_job(j.id, "chatxls", title, owner,
                                         extra={"content": content[:200_000],
                                                "style": _sty}))
        _bg_tasks.add(t)               # 持引用防 GC（D75）
        t.add_done_callback(_bg_tasks.discard)
        return {"id": j.id, "name": title, "ext": "xlsx"}


async def recover_zombie_jobs() -> int:
    """启动时把 running 状态的僵尸任务（进程重启遗留）重置为 failed。"""
    async with async_session() as s:
        rows = (await s.execute(
            select(DocJob).where(DocJob.status == "running"))).scalars().all()
        for j in rows:
            j.status = "failed"
            j.artifact = ""
        await s.commit()
        return len(rows)


# 手动文档任务入口（POST/GET /jobs）已随「文档任务」页下线；
# 对话转文档产物下载仍走下方 /jobs/{id}/artifact。


@router.get("/jobs/{job_id}/artifact")
async def download(job_id: int, u=Depends(current_user)):
    async with async_session() as s:
        j = await s.get(DocJob, job_id)
        # 沙箱任务是异步渲染的：刚创建的产物还没落盘，409 让前端稍候重试（而非误报“不存在”）
        if j and j.status == "running":
            raise HTTPException(409, "产物仍在生成中，请稍候再试")
        if not j or not j.artifact:
            raise HTTPException(404, "产物不存在或生成失败")
        if j.owner != u.username:
            # sec 监督下载（登记制下的保密员回查通道）
            if u.role != "sec":
                raise HTTPException(403, "仅任务所有者可下载")
            await write(s, u.username, "sec_artifact_inspect",
                        f"job{job_id} {j.input_name}（监督下载，owner={j.owner}）")
        else:
            await write(s, u.username, "export", f"job{job_id} {j.input_name}")
        await s.commit()
        # D129：按扩展名给 MIME（此前 xlsx 产物被标成 docx 的类型，浏览器下载后扩展名对不上）
        _mt = {"pdf": "application/pdf",
               "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
               "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}.get(
                   j.artifact.lower().rsplit(".", 1)[-1],
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        return FileResponse(j.artifact, filename=os.path.basename(j.artifact), media_type=_mt)


# ---------- 对话附件（沙箱改文件的输入原件）----------
@router.post("/files")
async def upload_file(file: UploadFile, u=Depends(current_user), warm: int = 0):
    """对话附件上传。warm=1（对话页调用）：图片上传完即后台预跑视觉理解（D134）——
    用户组织问题的时间里先把慢的那一路做掉，首轮不必干等 2 分钟；其他页面（标书 / 科研）
    不带 warm，不占视觉引擎。"""
    import re as _re
    from . import imgtext
    from .textproc import ATTACH_EXTS, extract_text_detail as _extract_text, unsupported_reason
    name = os.path.basename(file.filename or "")
    # 白名单单一来源在 textproc（含 D81 图转文放行的图片：对话侧 caps.i2t 开启时优先走
    # 视觉理解，回落 rapidocr）。读不了内容的类型在入库前就说明白怎么办
    if not name or not name.lower().endswith(ATTACH_EXTS):
        raise HTTPException(400, unsupported_reason(name))
    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, "附件超过 10MB 上限")
    safe = _re.sub(r"[^\w.\-]", "_", name)[:120]
    d = os.path.join(UPLOADS, "chat", u.username)
    os.makedirs(d, exist_ok=True)
    async with async_session() as s:
        row = FileUpload(owner=u.username, filename=safe, path="", size=len(data),
                         ts=dt.datetime.now().strftime("%m-%d %H:%M"))
        s.add(row)
        await s.flush()
        path = os.path.join(d, f"{row.id}_{safe}")
        with open(path, "wb") as f:
            f.write(data)
        row.path = path
        await write(s, u.username, "file_upload", f"{safe} {len(data)}B")
        await s.commit()
        # 上传即检文字层：扫描件/图片型 PDF 提取为 0 字，前端据此提示（防"模型读不到却静默"）
        # D81：图片也走此处（rapidocr 同步阻塞 3-5s，必须 to_thread——async 纪律）。
        # 读不出内容时带回原因（先解析后定论：加密/扫描件/损坏各说各的）
        text, why = await asyncio.to_thread(_extract_text, path, safe)
        if warm and safe.lower().endswith(imgtext.IMG_EXTS):
            imgtext.warm_vl(path, u.username)      # 该账号没有可用视觉端点时内部直接返回
        return {"id": row.id, "filename": safe, "text_chars": len(text.strip()),
                **({"reason": why} if why and not text.strip() else {})}
