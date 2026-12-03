# -*- coding: utf-8 -*-
"""出稿流水线（docgen）的异常类型。单独放一个模块：planner / writer / pipeline / dryrun 都要用，
放在 pipeline.py 里会和他们互相 import。"""
from __future__ import annotations


class DocgenError(Exception):
    """出稿流水线某一步最终失败。reason 说清是哪一步、为什么——调用方（对话流）据此决定回退到单次生成
    并组织提示；stats 带出这一趟已经花掉的调用与耗时，便于事后查账。用户取消不走这里（抛 asyncio.CancelledError）。"""

    def __init__(self, reason: str, *, stage: str = "", stats: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.stage = stage            # plan / write / review / models …（空 = 没走到具体阶段）
        self.stats = stats or {}

    def __str__(self) -> str:
        return f"[{self.stage}] {self.reason}" if self.stage else self.reason
