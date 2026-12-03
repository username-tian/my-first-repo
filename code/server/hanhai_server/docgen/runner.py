# -*- coding: utf-8 -*-
"""三条出稿流水线（演示 / 文档 / 表格）共用的运行件：读分工设置并选链、进度回调、取消、并行撰写的收尾。

- prepare()：每次运行先精确读一次系统设置（出稿分工 + 流水线开关），按该账号的对话名单选两条链
  （规划 / 撰写）；开关关着、任一阶段没有可用模型 → DocgenError(stage="config")。
- Progress：阶段进度（同步或异步回调都行，回调出错不影响出稿）+ 取消位检查（置位抛 asyncio.CancelledError）。
- gather_cancel()：按部分并行撰写时用——用户点停止就连正在等模型的调用一起掐断，不留悬挂协程。"""
from __future__ import annotations

import asyncio

from . import models
from .errors import DocgenError


async def prepare(stats: dict, username: str, pinned: str, models_override: dict | None) -> dict:
    """读设置 → 选链。返回 chains_from() 的结果：{"complex": 链, "fast": 链, "models": {角色: 模型名}}；
    stats["models"] 顺带填好。失败抛 DocgenError(stage="config")。"""
    settings = await models.read_settings()
    if not settings["pipeline"]:
        raise DocgenError("演示流水线已关闭（系统设置 docgen_pipeline）", stage="config", stats=stats)
    if models_override:
        settings = {**settings, **{r: str(v) for r, v in models_override.items() if r in models.ROLES and v}}
    picked = models.chains_from(username, pinned, settings)
    stats["models"] = picked["models"]
    if not picked["complex"]:
        raise DocgenError("规划阶段没有可用的模型（该账号的对话名单里没有可达的复杂模型）", stage="config", stats=stats)
    if not picked["fast"]:
        raise DocgenError("撰写阶段没有可用的模型（该账号的对话名单里没有可达的快速模型）", stage="config", stats=stats)
    return picked


class Progress:
    """进度回调 + 取消位。check() 在每个阶段之间调；say() 只是提示，出错不往外抛。"""

    def __init__(self, progress=None, cancel: asyncio.Event | None = None) -> None:
        self.progress = progress
        self.cancel = cancel

    def check(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise asyncio.CancelledError("出稿已取消")

    async def say(self, text: str) -> None:
        if self.progress is None:
            return
        try:
            r = self.progress(text)
            if asyncio.iscoroutine(r) or isinstance(r, asyncio.Future):
                await r
        except Exception:  # noqa: BLE001 —— 进度回调只是提示，出错不影响出稿
            pass


async def gather_cancel(tasks: list[asyncio.Task], cancel: asyncio.Event | None):
    """等一组并行任务全部结束；取消位置位时把它们全部掐断再抛 CancelledError；任何一个出错也把其余的掐断。"""
    watcher = None
    if cancel is not None and tasks:
        async def _watch() -> None:
            await cancel.wait()
            for t in tasks:                      # 取消：连正在等模型的调用一起掐断，不必等它返回
                t.cancel()
        watcher = asyncio.ensure_future(_watch())
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    finally:
        if watcher is not None:
            watcher.cancel()


__all__ = ["prepare", "Progress", "gather_cancel"]
