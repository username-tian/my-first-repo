# -*- coding: utf-8 -*-
"""内容生产的提示词与文本资源（D164）。模型只写规范 Markdown——这里放的是「怎么写」的说明、范例与各场景的提示词。

- writing_doc.md                      Word / PDF 的写法说明（给模型看的 Markdown 规范，短、可执行；writing_spec(format) 取）
- writing_pptx.md                     PPT 写法说明的备用副本：正常情况下 writing_spec("pptx") 原样引用 render/pptx.py 的
                                      WRITING_GUIDE（版式与行数口径以渲染引擎为准），引擎导不进来才读这个文件
- examples/*.md                      规范 Markdown 范文（内容通用，不含任何真实单位、人名、业务数据；example(format, kind) 取）
- skeletons.py                       内容骨架库：按文种的必备章节清单与识别关键词（小模型对策 1）
- scenes.py                          规划 / 撰写 / 补写 / 选优 / 修改 / 意图分类各场景的提示词模板（只拼文本，不调模型）

.md 资源随包一起分发（Dockerfile.app 整目录 COPY hanhai_server），首次用到才读盘并缓存；读不到抛 ResourceError，
由内容生产层转成「内容生产模块的资源配置缺失」——不悄悄降级成没有规范约束的提示词。"""
from __future__ import annotations

import importlib
import re
from functools import lru_cache
from pathlib import Path

from . import scenes
from .scenes import (INTENT_SYSTEM, NUMBERS_RULE, NUMBERS_RULE_PPT, add_messages, choose_messages, fix_messages, intent_messages,
                     part_messages, plan_messages, rewrite_messages, select_messages, short_messages)
from .skeletons import BY_ID, DECK, LIBRARY, Section, Skeleton, checklist, coverage, get, hint_for, match, norm_heading, specific

HERE = Path(__file__).resolve().parent
EXAMPLE_MAX_CHARS = 1800        # 进提示词的范例上限（字符）：范例要够模型看清写法，又不能挤占小模型的上下文

_DOC_EXAMPLES = {
    "zhidu": "examples/docx_zhidu.md", "guanlibanfa": "examples/docx_zhidu.md",
    "gongzuobaogao": "examples/docx_baogao.md", "gongzuozongjie": "examples/docx_baogao.md",
    "huibaicailiao": "examples/docx_baogao.md", "diaoyanbaogao": "examples/docx_baogao.md",
    "qingshi": "examples/docx_baogao.md", "huiyijiyao": "examples/docx_baogao.md", "han": "examples/docx_baogao.md",
    "jianghuagao": "examples/docx_baogao.md",
    "gongzuofangan": "examples/docx_fangan.md", "gongzuojihua": "examples/docx_fangan.md", "tongzhi": "examples/docx_fangan.md",
    "peixuncailiao": "examples/docx_peixun.md",
}
EXAMPLES = {"docx": _DOC_EXAMPLES, "pdf": _DOC_EXAMPLES, "pptx": {}}
DEFAULT_EXAMPLE = {"docx": "examples/docx_baogao.md", "pdf": "examples/docx_baogao.md", "pptx": "examples/pptx_general.md"}
_COMMENT = re.compile(r"<!--.*?-->", re.S)


class ResourceError(RuntimeError):
    """提示词资源缺失或读不出来。message 只带资源文件名。"""


@lru_cache(maxsize=16)
def _read(name: str) -> str:
    try:
        return (HERE / name).read_text(encoding="utf-8")
    except OSError:
        raise ResourceError(f"提示词资源读不到：{name}") from None


def _clean(text: str) -> str:
    """去掉给人看的注释与首尾空白。"""
    return _COMMENT.sub("", text).strip()


@lru_cache(maxsize=4)
def writing_spec(format: str) -> str:
    """给模型看的写法说明。Word / PDF 读 writing_doc.md（不带首行的人类可读标题——那是给人翻文件看的）。
    PPT 优先原样引用 render/pptx.py 导出的 WRITING_GUIDE（版式与行数口径以渲染引擎为准、只有那一份真值）；
    引擎导不进来（可选依赖缺失）时退到 writing_pptx.md（与它保持一致的备用副本）。"""
    fmt = (format or "").strip().lower()
    if fmt == "pptx":
        guide = _render_guide()
        if guide:
            return guide
    text = _clean(_read("writing_pptx.md" if fmt == "pptx" else "writing_doc.md"))
    lines = text.split("\n")
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    return "\n".join(lines).strip()


@lru_cache(maxsize=1)
def _render_guide() -> str:
    try:
        guide = importlib.import_module("..render.pptx", __package__).WRITING_GUIDE
    except Exception:  # noqa: BLE001 —— 引擎或它的可选依赖缺失：用备用副本
        return ""
    return str(guide).strip() if isinstance(guide, str) and guide.strip() else ""


def example(format: str, kind: str | None = None) -> str:
    """同格式、同文种的规范 Markdown 范文；超过 EXAMPLE_MAX_CHARS 在空行处截断。没有对应文种给该格式的通用范例。"""
    fmt = (format or "").strip().lower()
    table = EXAMPLES.get(fmt)
    if table is None:
        return ""
    text = _clean(_read(table.get((kind or "").strip().lower()) or DEFAULT_EXAMPLE[fmt]))
    if len(text) <= EXAMPLE_MAX_CHARS:
        return text
    cut = text.rfind("\n\n", 0, EXAMPLE_MAX_CHARS)
    return text[:cut].rstrip() + "\n\n…（范例节选到此）" if cut > EXAMPLE_MAX_CHARS // 2 else text[:EXAMPLE_MAX_CHARS]


__all__ = ["BY_ID", "DECK", "EXAMPLE_MAX_CHARS", "EXAMPLES", "INTENT_SYSTEM", "LIBRARY", "NUMBERS_RULE", "NUMBERS_RULE_PPT",
           "ResourceError", "Section", "Skeleton", "add_messages", "checklist", "choose_messages", "coverage", "example",
           "fix_messages", "get", "hint_for", "intent_messages", "match", "norm_heading", "part_messages", "plan_messages",
           "rewrite_messages", "scenes", "select_messages", "short_messages", "specific", "writing_spec"]
