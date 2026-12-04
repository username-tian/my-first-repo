# -*- coding: utf-8 -*-
"""表格（xlsx）的审校（确定性，不调模型，契约 §4）。

查什么：
- 工作表名合法且不重复、每行列数一致：成稿规格里必然成立（校修已做），这里只报「自动修过几处」。
- 公式引用合法：每个公式里的引用都落在被引用表的范围内、引用的表存在；再用 formulas.evaluate 检算——除零、
  引用空单元格或文字、循环引用都点名；用了小算式器不支持的写法（别的函数）只计数、不算错。
- 合计行在：有数字列、有数据的表必须有合计行。
- 数字列不混文本：数字列里解析不了的文字原样保留着，逐格点名。
- score_hints / passed：没有公式问题、数字列没有文字、该有合计行的表都有。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from pydantic import BaseModel

from . import formulas as fm
from .schema import FIXED_PREFIX
from .schema_xlsx import xlsx_stats

_OK, _WARN, _BAD = "[达标]", "[提示]", "[未达标]"


@dataclass
class XlsxReview:
    sheets: int = 0
    rows: int = 0
    columns: int = 0
    formulas: int = 0
    charts: int = 0
    totals_rows: int = 0
    sheet_lines: list = field(default_factory=list)          # ["目标分解：6 行 × 5 列，公式 7 个，合计 1 行，图表 1 张"]
    no_totals: list = field(default_factory=list)            # 有数字列却没有合计行的表
    formula_problems: list = field(default_factory=list)     # ["目标分解!E5：除数为 0"]
    unverifiable: int = 0                                    # 检算不了的公式数（不算错）
    text_in_number: list = field(default_factory=list)       # ["目标分解 第 3 行「Q1 目标（万元）」：视情况"]
    name_fixes: int = 0                                      # 工作表名被自动修过的处数
    row_fixes: int = 0                                       # 行数据的键 / 列数被自动修过的处数
    todo_count: int = 0
    score_hints: list = field(default_factory=list)
    passed: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def review_xlsx(spec, issues=None) -> XlsxReview:
    """表格规格（dict 或 XlsxSpec）→ XlsxReview。只读不改。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else (spec if isinstance(spec, dict) else {})
    st = xlsx_stats(d)
    rep = XlsxReview(sheets=st["sheets"], rows=st["rows"], columns=st["columns"], formulas=st["formulas"],
                     charts=st["charts"], totals_rows=st["totals_rows"], todo_count=len(d.get("todo") or []))
    book = fm.build_book(d)
    for sh in d.get("sheets") or []:
        name = str(sh.get("name") or "")
        cols = sh.get("columns") or []
        rows = sh.get("rows") or []
        numeric = [c for c in cols if c.get("type") == "number"]
        n_f = sum(1 for r in rows if isinstance(r, dict) for v in r.values() if fm.is_formula(v))
        n_f += sum(len(t.get("sum") or []) + len(t.get("cells") or {}) for t in (sh.get("totals") or []))
        rep.sheet_lines.append(f"{name}：{len(rows)} 行 × {len(cols)} 列，公式 {n_f} 个"
                               + (f"，合计 {len(sh.get('totals') or [])} 行" if sh.get("totals") else "")
                               + ("，图表 1 张" if sh.get("chart") else ""))
        if numeric and len(rows) >= 2 and not sh.get("totals"):      # 只有一两行的汇总表不必合计
            rep.no_totals.append(name)
        info = book["sheets"].get(name) or {}
        for (c, r), v in sorted(info.get("cells", {}).items(), key=lambda kv: (kv[0][1], kv[0][0])):
            if fm.is_formula(v):
                problems, unverifiable = fm.check_formula(v, name, book)
                rep.unverifiable += int(unverifiable)
                # 检算不了的写法（别的函数…）只计数：不算问题，也不该让规划模型去「修」一个可能没毛病的公式
                rep.formula_problems += [f"{name}!{fm.col_letter(c)}{r}（{v[:24]}）：{p}" for p in problems
                                         if not p.startswith("检算不了")]
        colmap = {str(c.get("key")): c for c in cols}
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            for key, v in row.items():
                c = colmap.get(key)
                if c and c.get("type") == "number" and isinstance(v, str) and not fm.is_formula(v):
                    rep.text_in_number.append(f"{name} 第 {fm.FIRST_DATA_ROW + i} 行「{c.get('title')}」：{v[:16]}")
    for x in (issues or []):
        t = str(x)
        if t.startswith(FIXED_PREFIX) and "工作表名" in t:
            rep.name_fixes += 1
        elif t.startswith(FIXED_PREFIX) and ("不是本表的列" in t or "不是对象" in t):
            rep.row_fixes += 1
    rep.score_hints = _hints(rep)
    rep.passed = not (rep.formula_problems or rep.text_in_number or rep.no_totals)
    return rep


def _hints(rep: XlsxReview) -> list[str]:
    out = [f"{_OK} 工作表 {rep.sheets} 张、数据 {rep.rows} 行 × {rep.columns} 列：" + "；".join(rep.sheet_lines)]
    out.append(f"{_BAD if rep.no_totals else _OK} 合计行 {rep.totals_rows} 行" + (f"；缺合计行的表：{'、'.join(rep.no_totals)}" if rep.no_totals else ""))
    out.append(f"{_BAD if rep.formula_problems else _OK} 公式 {rep.formulas} 个，有问题 {len(rep.formula_problems)} 处"
               + (f"（另有 {rep.unverifiable} 个用了检算器不支持的写法，未核对）" if rep.unverifiable else ""))
    if rep.formula_problems:
        out.append(f"{_BAD} 公式问题：" + "；".join(rep.formula_problems[:6]) + ("…" if len(rep.formula_problems) > 6 else ""))
    out.append(f"{_BAD if rep.text_in_number else _OK} 数字列里的文字 {len(rep.text_in_number)} 处"
               + ("：" + "；".join(rep.text_in_number[:4]) if rep.text_in_number else ""))
    fixed = []
    if rep.name_fixes:
        fixed.append(f"工作表名 {rep.name_fixes} 处")
    if rep.row_fixes:
        fixed.append(f"行数据 {rep.row_fixes} 处")
    out.append(f"{_OK} 自动修过：{'、'.join(fixed) if fixed else '无'}；待填 {rep.todo_count} 条")
    return out
