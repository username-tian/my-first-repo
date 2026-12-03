# -*- coding: utf-8 -*-
"""出稿流水线的模型选型与开关（D159 二）。

设置键（Settings 表，与 kb_scope_mode / doc_wm 同一套读法，每次调用精确读库）：
- docgen_models   JSON {"complex": "<模型名>", "fast": "<模型名>"}：规划 / 审校用复杂模型，按章撰写用简单模型；
                  空串 = 用默认（complex → 账号默认模型；fast → 注册表里该账号可用的第一个）。
- docgen_pipeline "1" / "0"：演示流水线开关，没配或读不到 = 开。

调用方：admin.py 的 /admin/docgen-settings（读写）、chat.py（每轮读开关与快速模型）、pipeline.build_deck
（每次运行前精确读一次并尊重开关）。全部是 async def，调用处一律 await。"""
from __future__ import annotations

import json
import logging

from .. import config as cfg
from .. import llm_client
from ..db import Setting, async_session

log = logging.getLogger(__name__)

KEY_MODELS = "docgen_models"
KEY_PIPELINE = "docgen_pipeline"
ROLES = ("complex", "fast")
ROLE_LABEL = {"complex": "规划 / 审校模型", "fast": "按章撰写模型"}
_OFF = ("0", "off", "false", "no")


def _defaults() -> dict:
    return {"complex": "", "fast": "", "pipeline": True}


# ============================ 读 ============================

async def read_settings() -> dict:
    """精确读库 → {"complex", "fast", "pipeline"}。读不到或值非法一律按默认（与 kb_scope_mode 同口径）。"""
    try:
        async with async_session() as s:
            mrow = await s.get(Setting, KEY_MODELS)
            prow = await s.get(Setting, KEY_PIPELINE)
    except Exception as e:  # noqa: BLE001 —— 库不可用时按默认，不把一次出稿 / 一次设置页请求拖垮
        log.warning("出稿设置读取失败，按默认处理：%s: %s", type(e).__name__, str(e).strip()[:120])
        return _defaults()
    try:
        raw = json.loads((mrow.value if mrow else "") or "{}")
    except ValueError:
        raw = {}
    out = _defaults()
    if isinstance(raw, dict):
        out.update({r: str(raw.get(r) or "").strip() for r in ROLES})
    flag = ((prow.value if prow else "") or "").strip().lower()
    out["pipeline"] = flag not in _OFF
    return out


async def get_stage_models() -> dict:
    """当前保存的分工配置 {"complex": "<模型名或空>", "fast": "<模型名或空>"}；空串 = 用默认。"""
    data = await read_settings()
    return {"complex": data["complex"], "fast": data["fast"]}


async def pipeline_enabled() -> bool:
    """演示流水线开关（设置键 docgen_pipeline，默认开；值非法或读不到也按开）。"""
    return bool((await read_settings())["pipeline"])


# ============================ 写 ============================

async def set_stage_models(patch: dict, allowed_names: set[str] | None = None, *, by: str = "") -> dict:
    """管理接口用：保存出稿分工，等落库完成后返回 {"complex", "fast", "enabled"}。

    口径：提交的是整张表单——patch 里出现的角色按给出的值保存，没出现或为空的角色恢复默认（空串）。
    模型名必须在 allowed_names（调用方给的可选名单，如该账号的对话模型）内，否则 ValueError（调用方转 400）。
    审计由调用方写；by 记进 Setting.updated_by。"""
    if not isinstance(patch, dict):
        raise ValueError("出稿分工配置应是对象")
    allowed = {str(n) for n in (allowed_names or ())}
    new = {}
    for role in ROLES:
        v = patch.get(role)
        v = "" if v is None else str(v).strip()
        if v and v not in allowed:
            raise ValueError(f"{ROLE_LABEL[role]}：{v} 不在可选名单内")
        new[role] = v
    async with async_session() as s:
        row = await s.get(Setting, KEY_MODELS)
        val = json.dumps(new, ensure_ascii=False)
        if not row:
            s.add(Setting(key=KEY_MODELS, value=val, updated_by=by))
        else:
            row.value = val
            row.updated_by = by
        await s.commit()
    return {**new, "enabled": await pipeline_enabled()}


async def set_pipeline_enabled(flag: bool, *, by: str = "") -> None:
    """开 / 关演示流水线，等落库完成。审计由调用方写。"""
    flag = bool(flag)
    async with async_session() as s:
        row = await s.get(Setting, KEY_PIPELINE)
        if not row:
            s.add(Setting(key=KEY_PIPELINE, value="1" if flag else "0", updated_by=by))
        else:
            row.value = "1" if flag else "0"
            row.updated_by = by
        await s.commit()


# ============================ 选链 ============================

def chain_for(username: str, role: str, fallback: str = "", models: dict | None = None) -> list[tuple]:
    """stage_chain 的同步内核：models 是 read_settings() 的结果（不给 = 都按没配算）。
    返回的链形态同 llm_client.build_chain：[(name, base, key, entry), …]，第一个元素就是选中的模型。

    选法（只在「该账号对话名单」里挑，且端点可达；设置值为空串 = 没配）：
    - complex：设置值 → 账号默认模型 → fallback
    - fast：   设置值 → 注册表里该账号可用的第一个 → fallback
    都取不到返回空链（调用方按 DocgenError 处理，或回退单次生成）。"""
    if role not in ROLES:
        raise ValueError(f"role 只能是 {' / '.join(ROLES)}")
    allowed = cfg.user_model_names(username, "chat")
    cands = [str((models or {}).get(role) or "").strip()]
    if role == "fast":
        cands.append(allowed[0] if allowed else "")
    cands += [cfg.user_default_model(username), (fallback or "").strip()]
    for cand in cands:
        if cand and cand in allowed:
            chain = llm_client.build_chain(cand, username)
            if chain:
                return chain
    return []


async def stage_chain(username: str, role: str, fallback: str = "") -> list[tuple]:
    """某个阶段该用的模型调用链（精确读一次设置）：[(name, base, key, entry), …]，第一个元素就是选中的模型。
    role ∈ {"complex", "fast"}；fallback 是用户在对话里手选的模型——这个阶段解析不到时回退到它的链；
    取不到返回空链。"""
    return chain_for(username, role, fallback, await read_settings())


def chains_from(username: str, fallback: str = "", settings: dict | None = None) -> dict:
    """两个阶段的链从同一份设置快照里取齐（pipeline 用，省一次读库）：
    {"complex": 链, "fast": 链, "models": {"complex": 名, "fast": 名}}。"""
    chains = {r: chain_for(username, r, fallback, settings) for r in ROLES}
    return {**chains, "models": {r: (chains[r][0][0] if chains[r] else "") for r in ROLES}}
