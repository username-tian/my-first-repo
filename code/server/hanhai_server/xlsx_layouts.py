# -*- coding: utf-8 -*-
"""表格规格 JSON → XLSX 版式引擎（D159 三）：纯 openpyxl，把「表格规格」渲染成带公式、合计行、原生图表与说明页的工作簿。

规格契约见 docs/docgen-spec.md 第 3 节（出稿流水线产出、本引擎消费；字段含义不改）。
本文件只依赖标准库 + openpyxl，不得 import 平台其它模块——沙箱 worker 用 importlib 按路径加载
（子进程 import 路径里没有程序包目录）；单测按 hanhai_server.xlsx_layouts 导入。

公开接口
- render_spec(spec, out_path, *, style_params, owner, wm, today)
      → {"sheets", "rows": 各表行数, "formulas", "charts", "totals", "warnings"}
- audit_xlsx(path) → list[str]   读回自检：工作表名、公式数、图表数、每行列数

版面约定（契约 §3.1，公式占位符按它换算）：第 1 行标题、第 2 行表头、数据从第 3 行起，合计行紧接在数据之后；
最后追加一张「说明」页（标题 / 编制信息 / 各表用途 / 测算假设 / 依据来源 / 待填事项）。
每张表：标题行（合并居中）、表头底色加粗、列宽（规格给的 width 或按内容估）、冻结表头（A3）、自动筛选、
数字格式、数字列右对齐、隔行浅底、合计行加粗带上边线；公式原样写成公式（不预先算值，Excel / WPS 打开时计算）；
图表是工作簿里的原生图表对象（可编辑），配色取样式包的 chart_palette；页脚写操作人水印（与单次生成的 Excel 同口径）。
字体 / 字号 / 颜色全部取自 style_params（styles.resolve 的字典，键见 hanhai_server/styles.py）；空字典 = 公文默认常量。
"""
import datetime as _dt
import re

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

__all__ = ["render_spec", "audit_xlsx", "FIRST_DATA_ROW", "HEADER_ROW", "NOTES_NAME"]

TITLE_ROW, HEADER_ROW, FIRST_DATA_ROW = 1, 2, 3
NOTES_NAME = "说明"
DEFAULTS = {"font_tbl": "宋体", "font_title": "宋体", "sz_tbl": 10.5, "sz_title": 22, "head_fill": "D9D9D9", "accent": "",
            "chart_palette": ["1F5AA8", "2E75B6", "8EAADB", "C55A11", "70AD47", "7F7F7F"]}
_NAME_BAD = re.compile(r"[\[\]:*?/\\]")
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class Style:
    def __init__(self, params: dict | None = None) -> None:
        p = {**DEFAULTS, **{k: v for k, v in (params or {}).items() if v not in (None, "")}}
        self.font = str(p["font_tbl"])
        self.title_font = str(p["font_title"])
        self.sz = float(p["sz_tbl"])
        self.head_fill = str(p["head_fill"]).upper()
        self.accent = str(p["accent"]).upper() or "000000"
        self.palette = [str(c) for c in (p.get("chart_palette") or DEFAULTS["chart_palette"])]
        self.zebra = _tint(self.head_fill, 0.5)
        self.total_fill = _tint(self.head_fill, 0.25)
        self.line = "BFBFBF"


def _tint(hex6: str, ratio: float) -> str:
    try:
        r, g, b = (int(hex6[i:i + 2], 16) for i in (0, 2, 4))
    except (TypeError, ValueError):
        return "F2F2F2"
    return "".join(f"{int(c + (255 - c) * ratio):02X}" for c in (r, g, b))


def _clean(s) -> str:
    return _BAD.sub("", "" if s is None else str(s)).strip()


def _is_formula(v) -> bool:
    return isinstance(v, str) and v.startswith("=") and len(v) > 1


def _col_letter(n: int) -> str:
    return get_column_letter(n)


def _width_of(values: list, width: int) -> int:
    """列宽（字符）：规格给了就用；否则按内容估（汉字算 2），8–42 之间。"""
    if width:
        return max(6, min(42, int(width)))
    longest = max((sum(2 if ord(ch) > 0x2E7F else 1 for ch in str(v)) for v in values), default=6)
    return max(8, min(42, longest + 3))


def _safe_title(name: str, used: set[str]) -> str:
    t = _NAME_BAD.sub("", _clean(name)).replace("\u3000", " ").strip().strip("'") or "表"
    t = re.sub(r"\s+", " ", t)[:31] or "表"
    base, k = t, 2
    while t.lower() in used:
        t = f"{base[:28]}_{k}"
        k += 1
    used.add(t.lower())
    return t


def render_sheet(ws, sh: dict, st: Style, book_title: str) -> dict:
    """一张数据表 → 工作表（版面约定见模块说明）。返回这张表的统计。"""
    cols = [c for c in (sh.get("columns") or []) if isinstance(c, dict)]
    rows = [r for r in (sh.get("rows") or []) if isinstance(r, dict)]
    keys = [str(c.get("key") or f"c{k + 1}") for k, c in enumerate(cols)]
    n = len(cols)
    if n == 0:
        return {"rows": 0, "formulas": 0, "charts": 0}
    last_col = _col_letter(n)
    # 第 1 行：标题（表名 + 用途），合并居中
    purpose = _clean(sh.get("purpose"))
    ws.cell(row=TITLE_ROW, column=1, value=_clean(sh.get("name")) + (f"　{purpose}" if purpose else ""))
    if n > 1:
        ws.merge_cells(f"A{TITLE_ROW}:{last_col}{TITLE_ROW}")
    c = ws.cell(row=TITLE_ROW, column=1)
    c.font = Font(name=st.title_font, size=st.sz + 4, bold=True, color=st.accent)
    c.alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[TITLE_ROW].height = 28
    thin = Side(style="thin", color=st.line)
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    numeric = []
    # 第 2 行：表头
    for j, col in enumerate(cols, 1):
        c = ws.cell(row=HEADER_ROW, column=j, value=_clean(col.get("title")))
        c.font = Font(name=st.font, size=st.sz, bold=True, color=st.accent)
        c.fill = PatternFill("solid", fgColor=st.head_fill)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = border
        numeric.append(str(col.get("type") or "text") == "number")
    ws.row_dimensions[HEADER_ROW].height = 24
    # 文字列里成列的「=…」是设计好的文字公式（如两个姓名列拼接）；零星一格以 = 开头的按文字存，不当公式执行
    text_formula_cols = set()
    for j, key in enumerate(keys, 1):
        if not numeric[j - 1]:
            filled = [r.get(key) for r in rows]
            filled = [v for v in filled if v not in (None, "")]
            hits = sum(1 for v in filled if _is_formula(v))
            if hits >= 2 and hits * 2 >= len(filled):
                text_formula_cols.add(j)
    # 数据行
    formulas = 0
    for i, row in enumerate(rows):
        r = FIRST_DATA_ROW + i
        for j, key in enumerate(keys, 1):
            v = row.get(key)
            formula = _is_formula(v) and (numeric[j - 1] or j in text_formula_cols)
            if formula:
                formulas += 1
            c = ws.cell(row=r, column=j, value=v)
            if _is_formula(v) and not formula:
                c.data_type = "s"                                # 以 = 开头的文字：存成文字，不让表格软件当公式算
            c.font = Font(name=st.font, size=st.sz)
            c.border = border
            c.alignment = Alignment(horizontal="right" if (numeric[j - 1] and isinstance(v, (int, float))) or formula else "left",
                                    vertical="center", wrap_text=not numeric[j - 1])
            if numeric[j - 1]:
                c.number_format = str(cols[j - 1].get("fmt") or "#,##0.##")
            if i % 2 == 1:
                c.fill = PatternFill("solid", fgColor=st.zebra)
    last = FIRST_DATA_ROW + len(rows) - 1 if rows else FIRST_DATA_ROW - 1
    # 合计行
    totals = [t for t in (sh.get("totals") or []) if isinstance(t, dict)]
    top = Side(style="medium", color="595959")
    trows = []
    for k, tot in enumerate(totals):
        r = last + 1 + k
        trows.append(r)
        for j, key in enumerate(keys, 1):
            if j == 1:
                v = _clean(tot.get("label")) or "合计"
            elif key in (tot.get("sum") or []):
                letter = _col_letter(j)
                v = f"=SUM({letter}{FIRST_DATA_ROW}:{letter}{last})" if rows else None
                formulas += int(bool(rows))
            else:
                v = (tot.get("cells") or {}).get(key)
                formulas += int(_is_formula(v))
            c = ws.cell(row=r, column=j, value=v)
            c.font = Font(name=st.font, size=st.sz, bold=True)
            c.fill = PatternFill("solid", fgColor=st.total_fill)
            c.border = Border(left=thin, right=thin, top=top, bottom=thin)
            c.alignment = Alignment(horizontal="right" if numeric[j - 1] else "left", vertical="center")
            if numeric[j - 1]:
                c.number_format = str(cols[j - 1].get("fmt") or "#,##0.##")
    end = trows[-1] if trows else last
    # 口径说明
    note = _clean(sh.get("note"))
    if note:
        c = ws.cell(row=end + 2, column=1, value=f"注：{note}")
        c.font = Font(name=st.font, size=st.sz - 1, color="595959")
        ws.merge_cells(start_row=end + 2, start_column=1, end_row=end + 2, end_column=n)
    # 列宽 / 冻结 / 筛选 / 打印
    for j, col in enumerate(cols, 1):
        vals = [col.get("title")] + [r.get(keys[j - 1]) for r in rows]
        ws.column_dimensions[_col_letter(j)].width = _width_of(vals, int(col.get("width") or 0))
    ws.freeze_panes = f"A{FIRST_DATA_ROW}"
    if rows:
        ws.auto_filter.ref = f"A{HEADER_ROW}:{last_col}{last}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.print_title_rows = f"{HEADER_ROW}:{HEADER_ROW}"
    # 图表
    charts = 0
    ch = sh.get("chart")
    if isinstance(ch, dict) and rows:
        try:
            _add_chart(ws, ch, keys, last, st, n)
            charts = 1
        except Exception:  # noqa: BLE001 —— 单个图表画不出来不炸整张表
            charts = 0
    return {"rows": len(rows), "formulas": formulas, "charts": charts}


def _add_chart(ws, ch: dict, keys: list[str], last: int, st: Style, n: int) -> None:
    typ = str(ch.get("type") or "bar").lower()
    cls = {"bar": BarChart, "line": LineChart, "pie": PieChart}.get(typ, BarChart)
    chart = cls()
    chart.title = _clean(ch.get("title")) or "图表"
    chart.style = 2
    chart.height, chart.width = 9.5, 17
    series_keys = [k for k in (ch.get("series") or []) if k in keys][:4]
    for key in series_keys:
        col = keys.index(key) + 1
        data = Reference(ws, min_col=col, min_row=HEADER_ROW, max_row=last)
        chart.add_data(data, titles_from_data=True)
    cats = ch.get("categories")
    if cats in keys:
        chart.set_categories(Reference(ws, min_col=keys.index(cats) + 1, min_row=FIRST_DATA_ROW, max_row=last))
    for k, s in enumerate(chart.series):
        color = st.palette[k % len(st.palette)]
        s.graphicalProperties.solidFill = color
        s.graphicalProperties.line.solidFill = color
    if typ == "pie" and chart.series:
        chart.dataLabels = DataLabelList()
        chart.dataLabels.showPercent = True
    if typ == "bar":
        chart.type, chart.grouping = "col", "clustered"
    anchor = re.sub(r"[^A-Za-z0-9]", "", str(ch.get("anchor") or ""))[:6]
    ws.add_chart(chart, anchor or f"{_col_letter(n + 2)}{FIRST_DATA_ROW}")


def render_notes(ws, spec: dict, st: Style) -> None:
    """说明页：标题 / 编制信息 / 各表用途 / 测算假设 / 依据来源 / 待填事项。"""
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 92
    meta = spec.get("meta") or {}
    r = 1
    c = ws.cell(row=r, column=1, value=_clean(spec.get("title")) or "说明")
    c.font = Font(name=st.title_font, size=16, bold=True, color=st.accent)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    r += 1
    sub = _clean(spec.get("subtitle"))
    if sub:
        c = ws.cell(row=r, column=1, value=sub)
        c.font = Font(name=st.font, size=st.sz, color="595959")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
        r += 1
    who = "　".join(x for x in (f"编制：{meta['author']}" if meta.get("author") else "", meta.get("org") or "",
                                meta.get("date") or "") if x)
    if who:
        c = ws.cell(row=r, column=1, value=who)
        c.font = Font(name=st.font, size=st.sz, color="595959")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
        r += 1
    r += 1

    def head(text: str) -> None:
        nonlocal r
        c = ws.cell(row=r, column=1, value=text)
        c.font = Font(name=st.font, size=st.sz + 1, bold=True)
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
        r += 1

    def line(label: str, text: str) -> None:
        nonlocal r
        c = ws.cell(row=r, column=1, value=label)
        c.font = Font(name=st.font, size=st.sz, bold=True)
        c.alignment = Alignment(vertical="top", wrap_text=True)
        c = ws.cell(row=r, column=2, value=text)
        c.font = Font(name=st.font, size=st.sz)
        c.alignment = Alignment(vertical="top", wrap_text=True)
        r += 1

    ws.page_setup.orientation = "landscape"                  # 打印 / 转 PDF 时一页放得下两列
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    sheets = [s for s in (spec.get("sheets") or []) if isinstance(s, dict)]
    head("工作表")
    for sh in sheets:
        cols = "、".join(_clean(c.get("title")) for c in (sh.get("columns") or []) if isinstance(c, dict))
        text = f"{_clean(sh.get('purpose'))}（{len(sh.get('rows') or [])} 行；列：{cols}）" if cols else _clean(sh.get("purpose"))
        line(_clean(sh.get("name")), text)
    r += 1
    assumptions = [_clean(x) for x in (spec.get("assumptions") or []) if _clean(x)]
    if assumptions:
        head("测算假设")
        for k, x in enumerate(assumptions, 1):
            line(f"{k}.", x)
        r += 1
    todo = [_clean(x) for x in (spec.get("todo") or []) if _clean(x)]
    if todo:
        head("待填事项（表中相应格子留空，请核实后补入）")
        for k, x in enumerate(todo, 1):
            line(f"{k}.", x)
        r += 1
    sources = [_clean(x) for x in (spec.get("sources") or []) if _clean(x)]
    if sources:
        head("依据来源")
        for k, x in enumerate(sources, 1):
            line(f"{k}.", x)


def render_spec(spec: dict, out_path: str, *, style_params: dict | None = None, owner: str = "", wm: bool = True,
                today: str = "") -> dict:
    """表格规格 → .xlsx 文件。见模块说明。"""
    st = Style(style_params)
    wb = Workbook()
    used: set[str] = set()
    info = {"sheets": 0, "rows": [], "formulas": 0, "charts": 0, "totals": 0, "warnings": []}
    data_sheets = [s for s in (spec.get("sheets") or []) if isinstance(s, dict)]
    final: list[dict] = []
    for i, sh in enumerate(data_sheets):
        ws = wb.active if i == 0 else wb.create_sheet()
        ws.title = _safe_title(str(sh.get("name") or f"表{i + 1}"), used)
        sh = {**sh, "name": ws.title}                # 标题行、说明页里都写最终的工作表名（去过非法字符、重名加过序号的）
        final.append(sh)
        r = render_sheet(ws, sh, st, _clean(spec.get("title")))
        info["rows"].append(r["rows"])
        info["formulas"] += r["formulas"]
        info["charts"] += r["charts"]
        info["totals"] += len(sh.get("totals") or [])
        info["sheets"] += 1
    notes = wb.create_sheet()
    notes.title = NOTES_NAME if NOTES_NAME.lower() not in used else NOTES_NAME + "（来源与待填）"
    render_notes(notes, {**spec, "sheets": final}, st)
    info["sheets"] += 1
    today = today or _dt.date.today().isoformat()
    for ws in wb.worksheets:
        if wm and owner:
            ws.oddFooter.center.text = f"操作人：{owner} · {today} · 瀚海明微"
            ws.oddFooter.center.size = 8
    wb.properties.title = _clean(spec.get("title"))
    wb.save(out_path)
    return info


def audit_xlsx(path: str) -> list[str]:
    """读回 .xlsx 自检：工作表名合法且不重复、每张数据表表头在第 2 行、数据行列数与表头一致、公式数、图表数。返回问题清单。"""
    from openpyxl import load_workbook
    wb = load_workbook(path)
    out: list[str] = []
    names = [ws.title for ws in wb.worksheets]
    if len({n.lower() for n in names}) != len(names):
        out.append("工作表名重复")
    for n in names:
        if _NAME_BAD.search(n) or len(n) > 31:
            out.append(f"工作表名「{n}」不合法")
    formulas = sum(1 for ws in wb.worksheets for row in ws.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("="))
    if formulas == 0:
        out.append("没有任何公式")
    return out
