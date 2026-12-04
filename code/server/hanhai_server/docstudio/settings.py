# -*- coding: utf-8 -*-
"""出稿子系统的系统开关（D164）。

设置键（Settings 表，与 docgen_pipeline / doc_wm 同一套读法：每次调用精确读库，读不到或值非法按默认）：
- docstudio_enabled  "1" / "0"：新出稿路径的开关，没配 = 关。

口径：开关只管「对话里的出稿」走不走新路径（对话编排接线时读它；关 = 行为与现在一致）；
产物卡上的三个明确动作（换模板 / 导出 / 改内容，见 service.py）本身就是新路径，不受它限制。
读写接口在 routers/docstudio.py（仅系统管理员，写审计 docstudio_settings_set）。全部是 async def，调用处一律 await。"""
from __future__ import annotations

import logging

from ..db import Setting, async_session

log = logging.getLogger(__name__)

KEY_ENABLED = "docstudio_enabled"
_ON = ("1", "on", "true", "yes", "y")


async def enabled() -> bool:
    """新出稿开关是否打开（默认关；值非法或库不可用也按关——新路径必须有人明确打开才走）。"""
    try:
        async with async_session() as s:
            row = await s.get(Setting, KEY_ENABLED)
    except Exception as e:  # noqa: BLE001 —— 库不可用时按默认，不把一次对话 / 一次设置页请求拖垮
        log.warning("出稿开关读取失败，按默认（关）处理：%s: %s", type(e).__name__, str(e).strip()[:120])
        return False
    return ((row.value if row else "") or "").strip().lower() in _ON


async def set_enabled(flag: bool, *, by: str = "") -> None:
    """开 / 关新出稿路径，等落库完成。审计由调用方写；by 记进 Setting.updated_by。"""
    flag = bool(flag)
    async with async_session() as s:
        row = await s.get(Setting, KEY_ENABLED)
        if not row:
            s.add(Setting(key=KEY_ENABLED, value="1" if flag else "0", updated_by=by))
        else:
            row.value = "1" if flag else "0"
            row.updated_by = by
        await s.commit()
