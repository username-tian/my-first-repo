# -*- coding: utf-8 -*-
"""出稿流水线（D159 二 / 三）：规划 → 按部分撰写 → 校验修复 → 审校，产出 docs/docgen-spec.md 的规格 JSON。
D159 三起覆盖四种产物：pptx（演示，原有）、docx / pdf（文档，docpipe.py）、xlsx（表格，xlsxpipe.py）——入口统一为 build()。

分工：复杂模型（glm-5.4）做规划与（重出时的）改稿，简单模型（glm-5.3-flash）按章撰写，平台做 schema 校修
（schema.coerce）与确定性审校（review）。版式引擎（ppt_layouts.py）与对话接入（routers/chat.py）不在本包。

模块地图：
- schema.py    规格的 pydantic 模型（契约的机器可读版）、coerce() 校修、spec_stats() 统计
- prompts.py   规划 / 撰写 / 修复提示词（附契约字段表原文）与页数预算
- models.py    出稿分工与开关（设置键 docgen_models / docgen_pipeline）、stage_chain() 选链
- jsoncall.py  模型调用公共件：一次调用 → JSON（解析失败重试、限流退避、计量）
- planner.py   plan()：需求 → 规划（含按意见重出时的 keep 解析）
- writer.py    write_chapter()：一章的规划 → 成稿页（修一次 → 降级要点页）
- review.py    review()：全篇审校 + score_hints
- pipeline.py  build()：按 kind 分派（pptx / docx / pdf / xlsx）；build_deck() 是演示的旧入口；返回 DeckResult
- runner.py    三条线共用：读分工设置并选链（prepare）、进度与取消（Progress）、并行撰写的收尾（gather_cancel）
- docpipe.py   文档线：规划 → 按一级标题分部分撰写 → 审校（review_doc.py）；规格模型与校修在 schema_doc.py，提示词在 prompts_doc.py
- xlsxpipe.py  表格线：规划工作簿设计 → 按表填数据 → 平台套公式 → 检算（review_xlsx.py）；规格在 schema_xlsx.py，
               公式占位符换算与小算式器在 formulas.py
- dryrun.py    命令行在进程内跑整条流水线并落盘（验收 / 排障；--kind pptx / docx / pdf / xlsx）
- errors.py    DocgenError

入口：`from ..docgen import build, DeckResult, DocgenError`（build(brief, kind=…, username=…)）。
只想要模型 / 校修（版式引擎那边）：`from ..docgen import schema`——schema 与 prompts / review 不碰数据库；
本文件用惰性导出，import hanhai_server.docgen 也不会连带导入 db。"""
from __future__ import annotations

__all__ = [
    "build", "build_deck", "normalize_kind", "KINDS", "DeckResult", "DocgenError",
    "coerce", "coerce_plan", "coerce_pages", "DeckSpec", "DeckPlan", "spec_stats", "spec_dict", "review",
    "coerce_doc", "coerce_doc_plan", "coerce_xlsx", "coerce_xlsx_plan", "doc_stats", "xlsx_stats", "review_doc", "review_xlsx",
    "stage_chain", "get_stage_models", "set_stage_models", "pipeline_enabled",
]
_MAP = {
    "build": "pipeline", "build_deck": "pipeline", "normalize_kind": "pipeline", "KINDS": "pipeline",
    "DeckResult": "pipeline",
    "DocgenError": "errors",
    "coerce": "schema", "coerce_plan": "schema", "coerce_pages": "schema", "DeckSpec": "schema",
    "DeckPlan": "schema", "spec_stats": "schema", "spec_dict": "schema",
    "review": "review",
    "stage_chain": "models", "get_stage_models": "models", "set_stage_models": "models",
    "pipeline_enabled": "models",
    "coerce_doc": "schema_doc", "coerce_doc_plan": "schema_doc", "doc_stats": "schema_doc",
    "coerce_xlsx": "schema_xlsx", "coerce_xlsx_plan": "schema_xlsx", "xlsx_stats": "schema_xlsx",
    "review_doc": "review_doc", "review_xlsx": "review_xlsx",
}


def __getattr__(name: str):
    mod = _MAP.get(name)
    if mod is None:
        raise AttributeError(f"module 'hanhai_server.docgen' has no attribute {name!r}")
    import importlib
    val = getattr(importlib.import_module(f".{mod}", __name__), name)
    globals()[name] = val
    return val
