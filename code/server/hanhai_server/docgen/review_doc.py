# -*- coding: utf-8 -*-
"""文档（docx / pdf）的审校（确定性，不调模型，契约 §4）。

查什么：
- 标题：一级标题数（审校线 4–12）、全文标题数（≥ 6）、层级数（≥ 2）、重复标题、下面没有任何内容的标题。
- 每个一级标题的字数与目标：正文（含它下面的二、三级）与 target_chars 相差超过 30% 的点名（不足七成的撰写阶段
  已让模型补写一次，这里是最后核对）。
- 表格：行列数对不上而被平台自动修过的处数（从 issues 里数；成稿规格里每行格数必然等于列数）。
- 数字口径：同一个数字在全篇写法不一致（3,000 万 / 3000 万）——只记录。
- 待填：去重 / 封顶后还剩几条、合并了几条、截了几条；正文里「（待填）」共几处、有没有残留的空占位。
- score_hints / passed：一级标题 4–12 个、标题 ≥ 6 个且不少于 2 个层级、无重复、无空标题、各部分字数在目标的
  ±30% 内、至少 1 张表。"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from pydantic import BaseModel

from .prompts_doc import numbered
from .review import _canon, _norm_title, _NUM
from .schema_doc import doc_stats, placeholder_count, section_chars

MIN_HEADINGS = 6
MIN_TABLES = 1
OFF_TARGET = 0.30

_OK, _WARN, _BAD = "[达标]", "[提示]", "[未达标]"


@dataclass
class DocReview:
    sections: int = 0                     # 一级标题数
    headings: int = 0                     # 全文标题数
    levels: dict = field(default_factory=dict)
    words: int = 0                        # 正文字数（不含标题）
    tables: int = 0
    callouts: int = 0
    kpis: int = 0
    part_chars: list = field(default_factory=list)          # ["一、现状盘点 850 字（目标 900）"]
    off_target: list = field(default_factory=list)          # 与目标差超过 30% 的部分
    duplicate_titles: list = field(default_factory=list)    # [[标题, [位置…]], …]
    empty_sections: list = field(default_factory=list)      # 下面没有任何内容的标题
    table_rows_fixed: int = 0             # 行列数对不上、被平台自动修过的处数
    number_inconsistencies: list = field(default_factory=list)
    todo_count: int = 0
    todo_duplicates: list = field(default_factory=list)     # 已合并的重复待填
    todo_capped: int = 0                  # 封顶截掉的条数
    placeholders: int = 0                 # 正文里「（待填）」的处数
    blank_placeholders: int = 0           # 残留的空占位（____）
    score_hints: list = field(default_factory=list)
    passed: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def _block_texts(b: dict) -> list[str]:
    t = b.get("type")
    if t == "table":
        return [str(c) for r in (b.get("rows") or []) for c in (r or [])] + [str(b.get("caption") or ""), str(b.get("note") or "")]
    if t in ("bullets", "numbered"):
        return [str(x) for x in (b.get("items") or [])]
    if t == "kpi":
        return [str(it.get(k) or "") for it in (b.get("items") or []) if isinstance(it, dict) for k in ("value", "label", "text")]
    return [str(b.get("text") or "")]


def review_doc(spec, issues=None) -> DocReview:
    """文档规格（dict 或 DocSpec）→ DocReview。只读不改（待填的去重 / 封顶在组装时已经做过，这里只核对）。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else (spec if isinstance(spec, dict) else {})
    st = doc_stats(d)
    sections = [s for s in (d.get("sections") or []) if isinstance(s, dict)]
    rep = DocReview(sections=st["sections"], headings=st["headings"], levels=dict(st["levels"]), words=st["words"],
                    tables=st["tables"], callouts=st["callouts"], kpis=st["kpis"], todo_count=len(d.get("todo") or []))
    # 带序号的位置名（一、 / （一） / 1.）与分组
    n1 = n2 = n3 = 0
    labels: list[str] = []
    groups: list[dict] = []
    for si, s in enumerate(sections):
        lv = s.get("level") or 1
        if lv == 1:
            n1, n2, n3 = n1 + 1, 0, 0
            groups.append({"label": None, "chars": 0, "target": int(s.get("target_chars") or 0), "pos": []})
        elif lv == 2:
            n2, n3 = n2 + 1, 0
        else:
            n3 += 1
        label = numbered(lv, str(s.get("heading") or ""), n1, n2, n3)
        labels.append(label)
        if groups:
            groups[-1]["label"] = groups[-1]["label"] or numbered(1, str(s.get("heading") or ""), n1, n2, n3)
            groups[-1]["chars"] += section_chars(s)
            groups[-1]["pos"].append(label)
        if not (s.get("blocks") or []):
            nxt = sections[si + 1].get("level") or 0 if si + 1 < len(sections) else 0
            if nxt <= lv:
                rep.empty_sections.append(label)
    for g in groups:
        rep.part_chars.append(f"{g['label']} {g['chars']} 字" + (f"（目标 {g['target']}）" if g["target"] else ""))
        if g["target"]:
            ratio = g["chars"] / g["target"]
            if abs(1 - ratio) > OFF_TARGET:
                rep.off_target.append(f"{g['label']}：{g['chars']} 字，目标 {g['target']}（差 {abs(1 - ratio):.0%}）")
    seen: dict[str, list[str]] = {}
    for label, s in zip(labels, sections):
        k = _norm_title(s.get("heading"))
        if k:
            seen.setdefault(k, []).append(label)
    rep.duplicate_titles = [[k, v] for k, v in seen.items() if len(v) > 1]
    # 数字写法 + 待填
    forms: dict = {}
    for label, s in zip(labels, sections):
        for b in (s.get("blocks") or []):
            if not isinstance(b, dict):
                continue
            for t in _block_texts(b):
                marks = len(re.findall("（待填）", t))
                rep.placeholders += marks
                rep.blank_placeholders += placeholder_count(t) - marks
                for m in _NUM.finditer(t):
                    value, surface = _canon(m)
                    forms.setdefault(value, {}).setdefault(surface, set()).add(label)
    for value, by_form in forms.items():
        if len(by_form) >= 2:
            ordered = list(by_form.items())
            rep.number_inconsistencies.append(
                f"数字 {value}：" + "；".join(f"{'、'.join(sorted(locs))}「{surf}」" for surf, locs in ordered))
    for x in (issues or []):
        if "格" in str(x) and ("列数" in str(x)):
            rep.table_rows_fixed += 1
    rep.score_hints = _hints(rep)
    rep.passed = (not rep.off_target and not rep.duplicate_titles and not rep.empty_sections and rep.tables >= MIN_TABLES
                  and 4 <= rep.sections <= 12 and rep.headings >= MIN_HEADINGS and sum(1 for v in rep.levels.values() if v) >= 2)
    return rep


def _hints(rep: DocReview) -> list[str]:
    lv = rep.levels
    struct_bad = not (4 <= rep.sections <= 12 and rep.headings >= MIN_HEADINGS and sum(1 for v in lv.values() if v) >= 2)
    out = [
        f"{_BAD if struct_bad else _OK} 标题 {rep.headings} 个（一级 {rep.sections} / 二级 {lv.get(2, 0)} / 三级 {lv.get(3, 0)}；"
        f"审校线：一级 4–12 个、全文 ≥{MIN_HEADINGS} 个、≥2 个层级）",
        f"{_OK if not rep.off_target else _WARN} 正文 {rep.words} 字：" + "｜".join(rep.part_chars),
    ]
    if rep.off_target:
        out.append(f"{_WARN} 与字数目标相差超过 {OFF_TARGET:.0%} 的部分：{'；'.join(rep.off_target)}")
    out.append(f"{_BAD if rep.tables < MIN_TABLES else _OK} 表格 {rep.tables} 张、提示框 {rep.callouts} 个、指标卡 {rep.kpis} 组"
               + (f"（行列数对不上、已自动修 {rep.table_rows_fixed} 处）" if rep.table_rows_fixed else ""))
    out.append(f"{_OK if not rep.duplicate_titles and not rep.empty_sections else _WARN} 重复标题 {len(rep.duplicate_titles)} 组、"
               f"没有内容的标题 {len(rep.empty_sections)} 个")
    out.append(f"{_OK if not rep.number_inconsistencies else _WARN} 数字写法不一致 {len(rep.number_inconsistencies)} 处（只记录）")
    todo = f"待填 {rep.todo_count} 条" + (f"（合并重复 {len(rep.todo_duplicates)} 条" + (f"、封顶截掉 {rep.todo_capped} 条" if rep.todo_capped else "") + "）"
                                          if rep.todo_duplicates or rep.todo_capped else "")
    out.append(f"{_OK if not rep.blank_placeholders else _WARN} {todo}；正文里标「待填」{rep.placeholders} 处"
               + (f"；残留空占位 {rep.blank_placeholders} 处" if rep.blank_placeholders else ""))
    return out
