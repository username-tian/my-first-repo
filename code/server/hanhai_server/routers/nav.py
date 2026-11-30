"""导航视窗（D81 能力面板接真）：内网站点/共享目录的可视化导航注册表。

治理约束：全员可读（登录即可），仅系统管理员可改（写审计 nav_set）；
链接内容存 Settings 表（key=nav_sites，JSON 数组），前端按前缀分流——
http(s) 可点击直达，UNC/盘符路径提供复制（浏览器不允许直接打开本地路径）。
"""
import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..audit import write
from ..auth import current_user, require_role
from ..db import Setting, User, async_session

router = APIRouter(prefix="/api/nav", tags=["nav"])

_KEY = "nav_sites"
_MAX = 50


class NavSite(BaseModel):
    name: str
    url: str
    desc: str = ""
    cat: str = "常用"


class NavCfg(BaseModel):
    sites: list[NavSite]


def _validate(sites: list[NavSite]):
    if len(sites) > _MAX:
        raise HTTPException(400, f"导航条目最多 {_MAX} 条")
    for s in sites:
        if not (1 <= len(s.name.strip()) <= 32):
            raise HTTPException(400, "站点名称须为 1-32 字")
        if not (1 <= len(s.url.strip()) <= 200):
            raise HTTPException(400, "地址须为 1-200 字符")
        for f in ("desc", "cat"):
            v = getattr(s, f)
            if len(v) > 64:
                raise HTTPException(400, "描述/分类最长 64 字")


@router.get("/sites")
async def get_sites(u: User = Depends(current_user)):
    """导航目录（全员可见；未配置返回空列表，前端显示配置指引）。"""
    async with async_session() as s:
        row = await s.get(Setting, _KEY)
        try:
            sites = json.loads(row.value) if row and row.value else []
        except (ValueError, TypeError):
            sites = []
        return {"sites": sites}


@router.put("/sites")
async def set_sites(cfg: NavCfg, u=Depends(require_role("sys"))):
    """配置导航目录（仅 sys；写审计）。"""
    _validate(cfg.sites)
    val = json.dumps([s.model_dump() for s in cfg.sites], ensure_ascii=False)
    async with async_session() as s:
        row = await s.get(Setting, _KEY)
        if row:
            row.value, row.updated_by = val, u.username
        else:
            s.add(Setting(key=_KEY, value=val, updated_by=u.username))
        await write(s, u.username, "nav_set", f"{len(cfg.sites)} 条导航目录")
        await s.commit()
    return {"ok": True, "count": len(cfg.sites)}
