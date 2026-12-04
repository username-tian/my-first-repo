# -*- coding: utf-8 -*-
"""源模型（D164）：平台保存的「源」——规范 Markdown + 格式 + 模板 + 选项。文件由它渲染，产物不回写源。

Markdown 的层级约定（各格式通用，校验器在 mdcheck.py）：
- 第一个一级标题是标题（也可由 title 字段覆盖 / 补充）；
- Word / PDF：二级标题 = 章，三级标题 = 节；正文是段落、列表、管道表格、引用、$ 公式；
- PPT：一级标题 = 演示标题，二级标题 = 章（平台自动加章节页），三级标题 = 一页的标题（写成结论句），
  页首可带一行版式标记（如 `::: timeline`），正文按版式取字段；
- Excel：沿用表格线的规格（不经过 Markdown），markdown 字段留空。"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

FORMATS = ("docx", "pdf", "pptx", "xlsx")


@dataclass
class DocSource:
    format: str
    title: str = ""
    template: str = ""
    markdown: str = ""
    options: dict = field(default_factory=dict)     # wm / owner / toc / cover / pages_hint / meta…（见 render/base.py）
    meta: dict = field(default_factory=dict)        # 溯源与版本：conv_id / job_id / model / created_at…

    def __post_init__(self) -> None:
        self.format = (self.format or "").strip().lower()
        if self.format and self.format not in FORMATS:
            raise ValueError(f"不支持的格式：{self.format}")

    @property
    def body(self) -> str:
        """去掉第一个一级标题后的正文（标题单独存放，渲染时各引擎自己决定放哪里）。"""
        lines = (self.markdown or "").splitlines()
        for i, ln in enumerate(lines):
            if ln.startswith("# "):
                return "\n".join(lines[:i] + lines[i + 1:]).lstrip("\n")
        return self.markdown or ""

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict | None) -> "DocSource":
        d = dict(data or {})
        if not d.get("format"):
            raise ValueError("源缺少格式（format）")
        return cls(format=str(d.get("format") or ""), title=str(d.get("title") or ""),
                   template=str(d.get("template") or ""), markdown=str(d.get("markdown") or ""),
                   options=dict(d.get("options") or {}), meta=dict(d.get("meta") or {}))
