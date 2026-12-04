# -*- coding: utf-8 -*-
"""出稿子系统的对外接口（D164，设计稿 docs/docstudio-design.md §3.6）：模板清单、产物详情、三个明确动作、系统开关。

权限口径（与 chat.py / kb.py 的业务接口一致：菜单闸门，不用角色白名单）：
- 五个业务接口（模板清单 / 产物详情 / 换模板 / 导出 / 改内容）统一 require_menu("chat")——产物是在对话里出的，
  与 chat.py 的 /chat/todoc、/chat/toppt 同一道闸门（三员与未开对话菜单的角色 403）；
- 三个动作与产物详情只认产物所有者：别人的产物一律 404，不泄露存在性
  （保密管理员的监督下载通道不变，在 sandbox.download）；
- 系统开关两个接口 require_role("sys")，写开关写审计 docstudio_settings_set。
三个动作都不带文本解析，各返回一个出稿任务（job 与对话流的产物事件同形，带 queue_pos），前端按现有产物机制
轮询 /api/jobs/{id}/artifact（生成中 409、可下载 200）。业务规则都在 docstudio/service.py，这里只做参数与转译。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import sbox
from ..audit import write
from ..auth import require_menu, require_role
from ..db import async_session
from ..docstudio import service, settings
from ..docstudio.service import DocstudioError

router = APIRouter(prefix="/api", tags=["docstudio"])


class RestyleIn(BaseModel):
    job_id: int
    template: str = ""       # 缺省值留空：缺字段由业务层回中文提示（不回 FastAPI 的英文 422）


class ExportIn(BaseModel):
    job_id: int
    format: str = ""


class ReviseIn(BaseModel):
    job_id: int
    feedback: str = ""


class DocstudioSettingsIn(BaseModel):
    enabled: bool


def _http(e: Exception) -> HTTPException:
    """业务层异常 → HTTP 异常：DocstudioError 回它自带的状态码（消息是给用户看的中文）；
    沙箱拒绝回 429 并带 Retry-After（与 chat.py 的 _spawn_or_429 同口径）。"""
    if isinstance(e, DocstudioError):
        return HTTPException(e.status, e.message)
    return HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after)})


async def _answer(coro):
    try:
        return await coro
    except (DocstudioError, sbox.SandboxBusy) as e:
        raise _http(e) from None


# ============================ 业务接口（对话菜单）============================

@router.get("/docstudio/templates")
async def docstudio_templates(format: str = "", u=Depends(require_menu("chat"))):
    """某格式的内置模板清单 {"templates": [{"id", "name", "note"}]}；format 取 docx / pdf / pptx / xlsx。"""
    try:
        return {"templates": service.templates(format)}
    except DocstudioError as e:
        raise _http(e) from None


@router.get("/docs/{job_id}")
async def doc_info(job_id: int, u=Depends(require_menu("chat"))):
    """产物详情：格式 / 标题 / 模板 + 能否换模板、改内容、导出（旧产物 source_kind = legacy，三项都是 false）。"""
    return await _answer(service.describe(u, job_id))


@router.post("/docstudio/restyle")
async def doc_restyle(b: RestyleIn, u=Depends(require_menu("chat"))):
    """换模板：同一份源换模板重渲染，不调模型。"""
    return await _answer(service.restyle(u, b.job_id, b.template))


@router.post("/docstudio/export")
async def doc_export(b: ExportIn, u=Depends(require_menu("chat"))):
    """导出格式：同一份源换格式渲染。"""
    return await _answer(service.export_doc(u, b.job_id, b.format))


@router.post("/docstudio/revise")
async def doc_revise(b: ReviseIn, u=Depends(require_menu("chat"))):
    """按意见改内容（调模型；同步等待，首个版本不做流式进度）。"""
    return await _answer(service.revise(u, b.job_id, b.feedback))


# ============================ 系统开关（仅系统管理员）============================

@router.get("/admin/docstudio-settings")
async def docstudio_settings_get(u=Depends(require_role("sys"))):
    """新出稿开关的当前值（默认关）。"""
    return {"enabled": await settings.enabled()}


@router.post("/admin/docstudio-settings")
async def docstudio_settings_set(b: DocstudioSettingsIn, u=Depends(require_role("sys"))):
    """开 / 关新出稿路径（开 = 对话里的出稿走新路径；关 = 行为与现在一致）。仅 sys，写审计。"""
    await settings.set_enabled(b.enabled, by=u.username)
    async with async_session() as s:
        await write(s, u.username, "docstudio_settings_set", f"新出稿={'开' if b.enabled else '关'}")
        await s.commit()
    return {"enabled": bool(b.enabled)}
