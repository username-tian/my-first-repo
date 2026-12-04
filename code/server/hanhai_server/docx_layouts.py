# -*- coding: utf-8 -*-
"""文档规格 JSON → DOCX / PDF 版式引擎（D159 三）：纯 python-docx 排版，PDF 经 LibreOffice 无头转换。

规格契约见 docs/docgen-spec.md 第 2 节（出稿流水线产出、本引擎消费；字段含义不改）。
本文件只依赖标准库 + python-docx（转 PDF 时另用 pypdf 读页码），不得 import 平台其它模块——沙箱 worker 用 importlib
按路径加载（子进程 import 路径里没有程序包目录）；单测按 hanhai_server.docx_layouts 导入。

公开接口
- render_spec(spec, out_path, *, style_params, owner, wm, today, page_map, total_pages, toc_field)
      → {"pages", "sections", "headings", "tables", "words", "engine", "toc_pages", "warnings"}   out_path 以 .docx 结尾
- render_pdf(spec, out_path, *, style_params, owner, wm, soffice, converter, timeout)
      → 同上另带 engine="libreoffice" / "fpdf2"、passes；两遍法：先带占位页码排一次转 PDF，读出各标题页码，
        写进静态目录再转一次；第二遍的页数 / 页码与第一遍不一致时按第二遍的实际结果再排一遍（最多三遍）
- to_pdf(docx_path, out_dir, *, soffice, timeout) → PDF 路径（LibreOffice 无头转换；失败返回空串并给出原因）
- heading_pages(pdf_path, headings, front_pages) → {"pages": {标题序号: 页码}, "total": 页数}
- estimate_pages(spec, style_params) → (各标题页码, 总页数)   没有 LibreOffice 时给 Word 版的目录缓存页码（估算）
- audit_docx(path) → list[str]   渲染后读回自检（标题 / 表格 / 字体设置是否齐全）

版式顺序：封面（不排页眉页脚）→ 目录 → 内容摘要（有 summary 才出）→ 正文（标题按 level 排号「一、」「（一）」「1.」并映射
到 Heading 1/2/3）→「附：待填事项 / 依据来源」。页眉「瀚海明微 · 自动生成」+ 文档标题；页脚左 = 操作人水印
（沿用单次生成的写法：「水印：<账号> / <日期>（操作人水印，导出自动附加）」）、右 =「第 X 页 共 Y 页」
（Word：PAGE / NUMPAGES 域；PDF：Y 写死为实际页数）。
字体 / 字号 / 行距 / 颜色全部取自 style_params（styles.resolve 的字典，键见 hanhai_server/styles.py）；
空字典 = 公文默认常量，与 sandbox_worker 单次生成的 Word 同口径（仿宋三号正文、28 磅固定行距、黑体 / 楷体分级标题）。

排版约定（单位 pt；A4，版心 3.7 / 3.5 / 2.8 / 2.6 cm，正文宽 442pt）
- 正文首行缩进两字符（firstLineChars=200，随字号自适应），固定行距 line_pt，段后 0。
- 标题 keep_with_next（不落在页尾），正文不 keep；表格 / 提示框 / 指标卡前后各留半行。
- 表格：居中、固定列宽（按各列最长内容分配）、表头底色加粗并在跨页时重复、隔行浅底、表格编号「表 N」。
"""
import datetime as _dt
import math
import os
import re
import shutil
import subprocess
import tempfile
import time

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING, WD_TAB_ALIGNMENT, WD_TAB_LEADER  # type: ignore[attr-defined]
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

__all__ = ["render_spec", "render_pdf", "measure_pages", "to_pdf", "heading_pages", "estimate_pages", "audit_docx",
           "resolve_style", "Style", "build_docx", "headings_of", "to_markdown"]

A4_W, A4_H = 11906, 16838                       # twips
MARGIN_TOP, MARGIN_BOTTOM, MARGIN_LEFT, MARGIN_RIGHT = 3.7, 3.5, 2.8, 2.6      # cm（公文版心）
TEXT_W_PT = (21.0 - MARGIN_LEFT - MARGIN_RIGHT) / 2.54 * 72   # ≈ 442pt
TEXT_H_PT = (29.7 - MARGIN_TOP - MARGIN_BOTTOM) / 2.54 * 72   # ≈ 638pt
ASCII_FONT = "Times New Roman"
BRAND = "瀚海明微 · 自动生成"
TOC_TITLE = "目　录"
SUMMARY_TITLE = "内容摘要"
APPENDIX_TITLE = "附：待填事项与依据来源"
SOFFICE_TIMEOUT = 45                            # 单次转换的秒数上限（执行器给整类任务的墙钟是 120 秒）

DEFAULTS = {
    "font_title": "宋体", "font_h1": "黑体", "font_h2": "楷体", "font_h3": "仿宋", "font_body": "仿宋", "font_tbl": "宋体",
    "sz_title": 22.0, "sz_body": 16.0, "sz_tbl": 10.5, "sz_page": 14.0, "line_pt": 28.0, "sz_h1": 16.0, "sz_h2": 16.0,
    "accent": "", "head_fill": "D9D9D9", "title_rule": "", "h1_fill": "",
}


class Style:
    """样式包参数 → 版式用得上的值（空字典 = 公文默认）。派生色（隔行底色、提示框底色、指标卡底色）由 head_fill / accent 算出来。"""

    def __init__(self, params: dict | None = None) -> None:
        p = {**DEFAULTS, **{k: v for k, v in (params or {}).items() if v not in (None, "")}}
        for k in ("sz_title", "sz_body", "sz_tbl", "sz_page", "line_pt", "sz_h1", "sz_h2"):
            setattr(self, k, float(p[k]))
        for k in ("font_title", "font_h1", "font_h2", "font_h3", "font_body", "font_tbl"):
            setattr(self, k, str(p[k]))
        self.head_fill = str(p["head_fill"]).upper()
        self.h1_fill = str(p["h1_fill"]).upper()
        self.accent = str(p["accent"]).upper() or "404040"
        self.rule = str(p["title_rule"]).upper() or self.accent
        self.zebra = _tint(self.head_fill, 0.45)
        self.box = _tint(self.accent, 0.9)             # 提示框底色 = 强调色冲淡到一成
        self.card = _tint(self.head_fill, 0.55)
        self.muted = "595959"
        self.cpl = max(8, int(TEXT_W_PT // self.sz_body))            # 每行汉字数（估算页码用）
        self.lpp = max(6, int(TEXT_H_PT // self.line_pt))            # 每页行数

    @property
    def indent_twips(self) -> int:
        return int(self.sz_body * 2 * 20)


def resolve_style(params: dict | None = None) -> Style:
    return Style(params)


def _tint(hex6: str, ratio: float) -> str:
    """颜色向白色靠拢（ratio = 0 原色，1 纯白）。"""
    try:
        r, g, b = (int(hex6[i:i + 2], 16) for i in (0, 2, 4))
    except (TypeError, ValueError):
        return "F2F2F2"
    return "".join(f"{int(c + (255 - c) * ratio):02X}" for c in (r, g, b))


_CN = "一二三四五六七八九十"


def cn_no(n: int) -> str:
    if n <= 10:
        return _CN[n - 1]
    if n < 20:
        return "十" + _CN[n - 11]
    t, o = divmod(n, 10)
    return _CN[t - 1] + "十" + (_CN[o - 1] if o else "")


def numbered(level: int, heading: str, n1: int, n2: int, n3: int) -> str:
    """标题排号：一级「一、」、二级「（一）」、三级「1.」。"""
    if level == 1:
        return f"{cn_no(n1)}、{heading}"
    if level == 2:
        return f"（{cn_no(n2)}）{heading}"
    return f"{n3}. {heading}"


def headings_of(spec: dict) -> list[dict]:
    """成稿规格的标题 → [{index, level, heading, label}]（label 带序号，就是文档里印出来的那行字）。"""
    n1 = n2 = n3 = 0
    out = []
    for i, s in enumerate(spec.get("sections") or []):
        if not isinstance(s, dict):
            continue
        lv = int(s.get("level") or 1)
        if lv == 1:
            n1, n2, n3 = n1 + 1, 0, 0
        elif lv == 2:
            n2, n3 = n2 + 1, 0
        else:
            n3 += 1
        out.append({"index": i, "level": lv, "heading": str(s.get("heading") or "").strip(), "label": ""})
        out[-1]["label"] = numbered(lv, out[-1]["heading"], n1, n2, n3)
    return out


def toc_entries(spec: dict, st: Style) -> list[dict]:
    """进目录的标题：总数不超过 48 条时收三级，其次两级，再多只收一级；标题过长截到一行放得下。"""
    hs = [h for h in headings_of(spec) if h["heading"]]
    for depth in (3, 2, 1):
        ents = [h for h in hs if h["level"] <= depth]
        if len(ents) <= 48:
            break
    room = int(TEXT_W_PT // st.sz_body) - 8
    for h in ents:
        h["text"] = h["label"] if len(h["label"]) <= room else h["label"][:room - 1].rstrip() + "…"
    return ents


# ============================ 底层 XML 小件 ============================

def _fonts(run, ea: str, size: float | None = None, *, bold: bool | None = None, color: str | None = None,
           italic: bool | None = None) -> None:
    run.font.name = ASCII_FONT
    rpr = run._element.get_or_add_rPr()
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.insert(0, rf)
    rf.set(qn("w:ascii"), ASCII_FONT)
    rf.set(qn("w:hAnsi"), ASCII_FONT)
    rf.set(qn("w:eastAsia"), ea)
    rf.set(qn("w:hint"), "eastAsia")
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if italic is not None:
        run.font.italic = italic
    if color:
        run.font.color.rgb = RGBColor.from_string(color)


def _fmt(p, *, align=None, line: float | None = None, before: float = 0, after: float = 0, first_chars: float = 0,
         left_chars: float = 0, hanging_chars: float = 0, keep_next: bool = False, base: float = 16.0) -> None:
    pf = p.paragraph_format
    if align is not None:
        p.alignment = align
    if line:
        pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        pf.line_spacing = Pt(line)
    pf.space_before, pf.space_after = Pt(before), Pt(after)
    pf.keep_with_next = keep_next
    pf.widow_control = True
    if first_chars or left_chars or hanging_chars:
        ind = p._p.get_or_add_pPr().get_or_add_ind()
        if left_chars:
            ind.set(qn("w:left"), str(int(left_chars * base * 20)))
        if hanging_chars:
            ind.set(qn("w:left"), str(int(hanging_chars * base * 20)))
            ind.set(qn("w:hanging"), str(int(hanging_chars * base * 20)))
        if first_chars:
            ind.set(qn("w:firstLineChars"), str(int(first_chars * 100)))
            ind.set(qn("w:firstLine"), str(int(first_chars * base * 20)))


def _shade(el, fill: str) -> None:
    """单元格（tc）或段落（p）底色。"""
    pr = el.get_or_add_tcPr() if hasattr(el, "get_or_add_tcPr") else el.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    pr.append(shd)


_PBDR_SUCCESSORS = ("w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap", "w:overflowPunct", "w:topLinePunct",
                    "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi", "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind",
                    "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment",
                    "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange")


def _para_border(p, side: str, color: str, sz: int = 8, space: int = 4) -> None:
    """段落边框（封面标题下的分隔线 / 页眉下的细线）。"""
    ppr = p._p.get_or_add_pPr()
    pbdr = ppr.find(qn("w:pBdr"))
    if pbdr is None:
        pbdr = OxmlElement("w:pBdr")
        ppr.insert_element_before(pbdr, *_PBDR_SUCCESSORS)
    b = OxmlElement(f"w:{side}")
    b.set(qn("w:val"), "single")
    b.set(qn("w:sz"), str(sz))
    b.set(qn("w:space"), str(space))
    b.set(qn("w:color"), color)
    pbdr.append(b)


def _table_borders(table, color: str = "7F7F7F", outer: int = 8, inner: int = 4, *, none: tuple[str, ...] = ()) -> None:
    tblpr = table._tbl.tblPr
    old = tblpr.find(qn("w:tblBorders"))
    if old is not None:
        tblpr.remove(old)
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{side}")
        if side in none:
            e.set(qn("w:val"), "nil")
        else:
            e.set(qn("w:val"), "single")
            e.set(qn("w:sz"), str(outer if side in ("top", "left", "bottom", "right") else inner))
            e.set(qn("w:space"), "0")
            e.set(qn("w:color"), color)
        borders.append(e)
    tblpr.append(borders)


def _cell_margins(table, top: int = 60, bottom: int = 60, left: int = 100, right: int = 100) -> None:
    mar = OxmlElement("w:tblCellMar")
    for side, v in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        e = OxmlElement(f"w:{side}")
        e.set(qn("w:w"), str(v))
        e.set(qn("w:type"), "dxa")
        mar.append(e)
    table._tbl.tblPr.append(mar)


def _fixed_layout(table) -> None:
    tblpr = table._tbl.tblPr
    lay = OxmlElement("w:tblLayout")
    lay.set(qn("w:type"), "fixed")
    tblpr.append(lay)


def _repeat_header(row) -> None:
    trpr = row._tr.get_or_add_trPr()
    e = OxmlElement("w:tblHeader")
    e.set(qn("w:val"), "true")
    trpr.append(e)
    cant = OxmlElement("w:cantSplit")
    cant.set(qn("w:val"), "true")
    trpr.append(cant)


def _field(p, instr: str, cached: str = "") -> None:
    """简单域：begin / instrText / separate / 缓存结果 / end（Word / WPS / LibreOffice 都认）。"""
    r = p.add_run()
    e = OxmlElement("w:fldChar")
    e.set(qn("w:fldCharType"), "begin")
    r._r.append(e)
    r = p.add_run()
    it = OxmlElement("w:instrText")
    it.set(qn("xml:space"), "preserve")
    it.text = f" {instr} "
    r._r.append(it)
    r = p.add_run()
    e = OxmlElement("w:fldChar")
    e.set(qn("w:fldCharType"), "separate")
    r._r.append(e)
    if cached:
        p.add_run(cached)
    r = p.add_run()
    e = OxmlElement("w:fldChar")
    e.set(qn("w:fldCharType"), "end")
    r._r.append(e)


def _update_fields(doc) -> None:
    """打开文档时更新域（Word / WPS 据此刷新目录与页码）。"""
    e = OxmlElement("w:updateFields")
    e.set(qn("w:val"), "true")
    doc.settings.element.append(e)


def _clean(s) -> str:
    s = "" if s is None else str(s)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\u202a-\u202e\ufe00-\ufe0f]", "", s).strip()


def _numeric(s: str) -> bool:
    return bool(re.match(r"^\s*[-+¥￥]?\d[\d,，.．]*\s*(%|％|万|亿|元|人|台|个|家|条)?\s*$", str(s or "")))


# ============================ 文档骨架 ============================

class _Doc:
    def __init__(self, st: Style) -> None:
        self.st = st
        self.doc = Document()
        self.warnings: list[str] = []
        self._pending_break = False
        sec = self.doc.sections[0]
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.top_margin, sec.bottom_margin = Cm(MARGIN_TOP), Cm(MARGIN_BOTTOM)
        sec.left_margin, sec.right_margin = Cm(MARGIN_LEFT), Cm(MARGIN_RIGHT)
        sec.header_distance, sec.footer_distance = Cm(2.0), Cm(2.0)
        sec.different_first_page_header_footer = True          # 封面不排页眉页脚
        normal = self.doc.styles["Normal"]
        _style_fonts(normal, st.font_body, st.sz_body)
        normal.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        normal.paragraph_format.line_spacing = Pt(st.line_pt)
        normal.paragraph_format.space_after = Pt(0)
        for name, ea, bold, sz in (("Heading 1", st.font_h1, False, st.sz_h1), ("Heading 2", st.font_h2, True, st.sz_h2),
                                   ("Heading 3", st.font_h3, True, st.sz_body)):
            h = self.doc.styles[name]
            _style_fonts(h, ea, sz, bold=bold, color="000000")
            h.paragraph_format.keep_with_next = True
            h.paragraph_format.keep_together = False
        self._page_furniture()

    # ---- 页眉页脚 ----
    def _page_furniture(self, title: str = "", total_pages: int | None = None, owner: str = "", wm: bool = True,
                        today: str = "") -> None:
        sec = self.doc.sections[0]
        hp = sec.header.paragraphs[0]
        hp.text = ""
        hp.paragraph_format.tab_stops.clear_all()                # 默认模板的页眉页脚带着居中 / 右对齐制表位（按信纸宽度），先清掉
        hp.paragraph_format.tab_stops.add_tab_stop(Pt(TEXT_W_PT), WD_TAB_ALIGNMENT.RIGHT)
        _fmt(hp, line=14)
        r = hp.add_run(BRAND)
        _fonts(r, self.st.font_tbl, 9, color=self.st.muted)
        if title:
            r = hp.add_run("\t" + title[:30])
            _fonts(r, self.st.font_tbl, 9, color=self.st.muted)
        _para_border(hp, "bottom", "BFBFBF", 4, 2)
        fp = sec.footer.paragraphs[0]
        fp.text = ""
        fp.paragraph_format.tab_stops.clear_all()
        fp.paragraph_format.tab_stops.add_tab_stop(Pt(TEXT_W_PT), WD_TAB_ALIGNMENT.RIGHT)
        _fmt(fp, line=14)
        # 页脚一行要放得下：水印 7 磅 + 页码；页码字号取样式包的 sz_page，水印较长时页码收到 11 磅，免得折行
        mark = f"水印：{owner} / {today}（操作人水印，导出自动附加）" if (wm and owner) else ""
        psz = self.st.sz_page if len(mark) <= 34 else min(self.st.sz_page, 11.0)
        if mark:
            r = fp.add_run(mark)
            _fonts(r, self.st.font_tbl, 7, italic=True, color=self.st.muted)
        fp.add_run("\t")
        r = fp.add_run("第 ")
        _fonts(r, self.st.font_tbl, psz)
        _field(fp, "PAGE", "1")
        r = fp.add_run(" 页 共 ")
        _fonts(r, self.st.font_tbl, psz)
        if total_pages:
            r = fp.add_run(str(total_pages))
            _fonts(r, self.st.font_tbl, psz)
        else:
            _field(fp, "NUMPAGES", "1")
        r = fp.add_run(" 页")
        _fonts(r, self.st.font_tbl, psz)
        for r in fp.runs:                                       # 域的几个空 run 也带上字体，免得回退成默认字体
            _fonts(r, self.st.font_tbl, psz)

    # ---- 封面 / 目录 / 摘要 ----
    def cover(self, spec: dict) -> None:
        st, doc = self.st, self.doc
        meta = spec.get("meta") or {}
        for _ in range(5):
            p = doc.add_paragraph()
            _fmt(p, line=st.line_pt)
        if meta.get("org"):
            p = doc.add_paragraph()
            _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt, after=6)
            _fonts(p.add_run(_clean(meta["org"])), st.font_h2, st.sz_body + 4, bold=True)
        title = _clean(spec.get("title")) or "未命名文档"
        p = doc.add_paragraph()
        _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.sz_title * 1.6 * 1.35, before=12, after=6)
        _fonts(p.add_run(title), st.font_title, st.sz_title * 1.6, bold=True)
        p = doc.add_paragraph()
        _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=6, after=18)
        _para_border(p, "bottom", st.rule, 12, 1)
        sub = _clean(spec.get("subtitle"))
        if sub:
            p = doc.add_paragraph()
            _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt, after=6)
            _fonts(p.add_run(sub), st.font_h2, st.sz_body + 2, color=st.muted)
        for _ in range(7):
            p = doc.add_paragraph()
            _fmt(p, line=st.line_pt)
        who = "　".join(x for x in (f"编制：{meta['author']}" if meta.get("author") else "", meta.get("date") or "") if x)
        if who:
            p = doc.add_paragraph()
            _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt + 6)
            _fonts(p.add_run(who), st.font_h2, st.sz_body)
        self._break()

    def _break(self) -> None:
        """下一部分另起一页。不插入只含分页符的空段落：目录正好排满一页时，那个空段落会被挤到下一页、留下一张白页
        （实测 21 条目录的 PDF 第 3 页空白）；改成给下一部分的第一个段落设「段前分页」，怎么排都不会多出白页。"""
        self._pending_break = True

    def _after_break(self, p) -> None:
        if self._pending_break:
            p.paragraph_format.page_break_before = True
            self._pending_break = False

    def toc(self, entries: list[dict], page_map: dict | None, *, field: bool, depth: int) -> None:
        st, doc = self.st, self.doc
        if not entries:
            return
        p = doc.add_paragraph()
        self._after_break(p)
        _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt, before=6, after=12)
        _fonts(p.add_run(TOC_TITLE), st.font_h1, st.sz_body + 4, bold=True)
        if field:                                             # TOC 域：开头单独一段，缓存结果 = 下面的静态条目，收尾挂在最后一条上
            p0 = doc.add_paragraph()
            _fmt(p0, line=1)
            r = p0.add_run()
            e = OxmlElement("w:fldChar")
            e.set(qn("w:fldCharType"), "begin")
            r._r.append(e)
            r = p0.add_run()
            it = OxmlElement("w:instrText")
            it.set(qn("xml:space"), "preserve")
            it.text = f' TOC \\o "1-{depth}" \\h \\z \\u '
            r._r.append(it)
            r = p0.add_run()
            e = OxmlElement("w:fldChar")
            e.set(qn("w:fldCharType"), "separate")
            r._r.append(e)
        for k, h in enumerate(entries):
            p = doc.add_paragraph()
            size = st.sz_body if h["level"] == 1 else st.sz_body - 2
            _fmt(p, line=st.line_pt, left_chars=2 if h["level"] > 1 else 0, base=st.sz_body)
            p.paragraph_format.tab_stops.add_tab_stop(Pt(TEXT_W_PT), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
            r = p.add_run(h["text"] + "\t")
            _fonts(r, st.font_h2 if h["level"] == 1 else st.font_body, size, bold=(h["level"] == 1))
            page = (page_map or {}).get(h["index"])
            r = p.add_run(str(page) if page else "0")
            _fonts(r, st.font_tbl, size)
            if field and k == len(entries) - 1:
                r = p.add_run()
                e = OxmlElement("w:fldChar")
                e.set(qn("w:fldCharType"), "end")
                r._r.append(e)
        self._break()

    def summary(self, summary: dict) -> None:
        st, doc = self.st, self.doc
        p = doc.add_paragraph()
        self._after_break(p)
        _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt, before=6, after=12)
        _fonts(p.add_run(SUMMARY_TITLE), st.font_h1, st.sz_body + 4, bold=True)
        head = _clean((summary or {}).get("headline"))
        if head:
            p = doc.add_paragraph()
            _fmt(p, line=st.line_pt, after=6, first_chars=2, base=st.sz_body)
            _fonts(p.add_run(head), st.font_h2, st.sz_body, bold=True)
        for pt in (summary or {}).get("points") or []:
            self._marked("•", _clean(pt))

    # ---- 正文块 ----
    def heading(self, level: int, label: str) -> None:
        st = self.st
        p = self.doc.add_heading("", level=level)
        self._after_break(p)
        _fmt(p, line=st.line_pt, before=12 if level == 1 else 8, after=6 if level == 1 else 4, keep_next=True)
        ea = {1: st.font_h1, 2: st.font_h2, 3: st.font_h3}[level]
        sz = {1: st.sz_h1, 2: st.sz_h2, 3: st.sz_body}[level]
        _fonts(p.add_run(label), ea, sz, bold=(level > 1), color="000000")
        if level == 1 and st.h1_fill:
            _shade(p._p, st.h1_fill)

    def para(self, text: str) -> None:
        st = self.st
        p = self.doc.add_paragraph()
        _fmt(p, line=st.line_pt, after=3, first_chars=2, base=st.sz_body)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        _fonts(p.add_run(_clean(text)), st.font_body, st.sz_body)

    def _marked(self, mark: str, text: str) -> None:
        st = self.st
        p = self.doc.add_paragraph()
        _fmt(p, line=st.line_pt, after=2, left_chars=2, hanging_chars=1 if mark == "•" else 1.5, base=st.sz_body)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        _fonts(p.add_run(f"{mark} "), st.font_h2 if mark == "•" else st.font_body, st.sz_body, bold=(mark != "•"))
        _fonts(p.add_run(_clean(text)), st.font_body, st.sz_body)

    def items(self, kind: str, items: list) -> None:
        for k, it in enumerate(items, 1):
            self._marked("•" if kind == "bullets" else f"{k}.", str(it))

    def spacer(self, pt: float = 8) -> None:
        p = self.doc.add_paragraph()
        _fmt(p, line=pt)

    def table(self, b: dict, no: int) -> None:
        st, doc = self.st, self.doc
        cols = [str(c) for c in (b.get("columns") or [])]
        rows = [[str(c) for c in (r or [])] for r in (b.get("rows") or [])]
        if not cols or not rows:
            return
        n = len(cols)
        rows = [(r + [""] * n)[:n] for r in rows]
        caption = _clean(b.get("caption"))
        p = doc.add_paragraph()
        _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt, before=8, after=2, keep_next=True)
        _fonts(p.add_run(f"表 {no}" + (f"　{caption}" if caption else "")), st.font_h2, st.sz_tbl + 1.5, bold=True)
        t = doc.add_table(rows=len(rows) + 1, cols=n)
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        _fixed_layout(t)
        _table_borders(t, "808080", 8, 4)
        _cell_margins(t, 50, 50, 90, 90)
        width_pt = TEXT_W_PT - 6
        weights = []
        for j in range(n):
            longest = max(len(cols[j]), *(len(r[j]) for r in rows))
            weights.append(min(max(longest, 5), 28))
        tot = sum(weights)
        widths = [max(36.0, width_pt * w / tot) for w in weights]
        scale = width_pt / sum(widths)
        widths = [w * scale for w in widths]
        numeric_col = [all(_numeric(r[j]) or not r[j] for r in rows) and any(r[j] for r in rows) for j in range(n)]
        data = [cols] + rows
        for i, row in enumerate(data):
            for j, val in enumerate(row):
                cell = t.cell(i, j)
                cell.width = Pt(widths[j])
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                p = cell.paragraphs[0]
                line = st.sz_tbl * 1.45
                _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER if (i == 0 or numeric_col[j]) else WD_ALIGN_PARAGRAPH.LEFT, line=line)
                _fonts(p.add_run(_clean(val)[:200]), st.font_tbl, st.sz_tbl, bold=(i == 0))
                if i == 0:
                    _shade(cell._tc, st.head_fill)
                elif i % 2 == 0:
                    _shade(cell._tc, st.zebra)
        for j, w in enumerate(widths):
            t.columns[j].width = Pt(w)
        _repeat_header(t.rows[0])
        for r in t.rows[1:]:
            trpr = r._tr.get_or_add_trPr()
            e = OxmlElement("w:cantSplit")
            e.set(qn("w:val"), "true")
            trpr.append(e)
        note = _clean(b.get("note"))
        if note:
            p = doc.add_paragraph()
            _fmt(p, line=st.sz_tbl * 1.6, before=2, after=4)
            _fonts(p.add_run(f"注：{note}"), st.font_tbl, st.sz_tbl - 0.5, color=st.muted)
        self.spacer(8)

    def callout(self, b: dict) -> None:
        st, doc = self.st, self.doc
        t = doc.add_table(rows=1, cols=1)
        _fixed_layout(t)
        _table_borders(t, st.accent, 24, 24, none=("top", "bottom", "right"))
        _cell_margins(t, 90, 90, 140, 120)
        cell = t.cell(0, 0)
        cell.width = Pt(TEXT_W_PT - 6)
        t.columns[0].width = Pt(TEXT_W_PT - 6)
        _shade(cell._tc, st.box)
        title = _clean(b.get("title"))
        p = cell.paragraphs[0]
        if title:
            _fmt(p, line=st.line_pt * 0.75)
            _fonts(p.add_run(title), st.font_h2, st.sz_body - 2, bold=True, color=st.accent)
            p = cell.add_paragraph()
        _fmt(p, line=st.line_pt * 0.8)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        _fonts(p.add_run(_clean(b.get("text"))), st.font_body, st.sz_body - 2)
        self.spacer(8)

    def kpi(self, b: dict) -> None:
        st, doc = self.st, self.doc
        items = [it for it in (b.get("items") or []) if isinstance(it, dict)][:4]
        if not items:
            return
        t = doc.add_table(rows=1, cols=len(items))
        _fixed_layout(t)
        _table_borders(t, "FFFFFF", 24, 24)
        _cell_margins(t, 110, 110, 60, 60)
        w = (TEXT_W_PT - 6) / len(items)
        for j, it in enumerate(items):
            cell = t.cell(0, j)
            cell.width = Pt(w)
            t.columns[j].width = Pt(w)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            _shade(cell._tc, st.card)
            p = cell.paragraphs[0]
            _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.sz_h1 * 2.2)
            _fonts(p.add_run(_clean(it.get("value"))), st.font_title, st.sz_h1 + 8, bold=True, color=st.accent)
            p = cell.add_paragraph()
            _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt * 0.75)
            _fonts(p.add_run(_clean(it.get("label"))), st.font_h2, st.sz_tbl + 1, bold=True)
            if it.get("text"):
                p = cell.add_paragraph()
                _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt * 0.65)
                _fonts(p.add_run(_clean(it.get("text"))), st.font_tbl, st.sz_tbl - 0.5, color=st.muted)
        self.spacer(8)

    def appendix(self, todo: list, sources: list) -> None:
        st, doc = self.st, self.doc
        todo = [_clean(t) for t in (todo or []) if _clean(t)]
        sources = [_clean(s) for s in (sources or []) if _clean(s)]
        if not todo and not sources:
            return
        self._break()
        p = doc.add_paragraph()
        self._after_break(p)
        _fmt(p, align=WD_ALIGN_PARAGRAPH.CENTER, line=st.line_pt, before=6, after=12)
        _fonts(p.add_run(APPENDIX_TITLE), st.font_h1, st.sz_body + 4, bold=True)
        if todo:
            p = doc.add_paragraph()
            _fmt(p, line=st.line_pt, before=4, after=4, keep_next=True)
            _fonts(p.add_run("以下数据平台没有依据，正文里以「（待填）」标出，请核实后补入："), st.font_h2, st.sz_body, bold=True)
            for k, t in enumerate(todo, 1):
                self._marked(f"{k}.", t)
        if sources:
            p = doc.add_paragraph()
            _fmt(p, line=st.line_pt, before=10, after=4, keep_next=True)
            _fonts(p.add_run("依据来源"), st.font_h2, st.sz_body, bold=True)
            for s in sources:
                self._marked("•", s)


def _style_fonts(style, ea: str, size: float, *, bold: bool | None = None, color: str | None = None) -> None:
    style.font.name = ASCII_FONT
    style.font.size = Pt(size)
    if bold is not None:
        style.font.bold = bold
    if color:
        style.font.color.rgb = RGBColor.from_string(color)
    rpr = style.element.get_or_add_rPr()
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.insert(0, rf)
    for k in ("w:ascii", "w:hAnsi", "w:cs"):
        rf.set(qn(k), ASCII_FONT)
    rf.set(qn("w:eastAsia"), ea)


def _words(spec: dict) -> int:
    n = 0
    for s in spec.get("sections") or []:
        for b in (s.get("blocks") or []) if isinstance(s, dict) else []:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "table":
                n += sum(len(str(c)) for r in (b.get("rows") or []) for c in (r or []))
            elif t in ("bullets", "numbered"):
                n += sum(len(str(x)) for x in (b.get("items") or []))
            elif t == "kpi":
                n += sum(len(str(it.get(k) or "")) for it in (b.get("items") or []) if isinstance(it, dict) for k in ("value", "label", "text"))
            else:
                n += len(str(b.get("text") or ""))
    return n


def build_docx(spec: dict, *, style_params: dict | None = None, owner: str = "", wm: bool = True, today: str = "",
               page_map: dict | None = None, total_pages: int | None = None, toc_field: bool = True):
    """规格 → python-docx Document（不落盘）。page_map = {标题序号: 页码}（目录里印的数字，没有就印 0 / 估算）。"""
    st = Style(style_params)
    d = _Doc(st)
    d._page_furniture(_clean(spec.get("title")), total_pages, owner, wm, today)
    d.cover(spec)
    entries = toc_entries(spec, st) if spec.get("toc", True) is not False else []
    if entries:
        depth = max(h["level"] for h in entries)
        d.toc(entries, page_map, field=toc_field, depth=depth)
    if spec.get("summary"):
        d.summary(spec["summary"])
        d._break()
    no_table = 0
    hs = headings_of(spec)
    for s, h in zip([x for x in spec.get("sections") or [] if isinstance(x, dict)], hs):
        d.heading(int(s.get("level") or 1), h["label"])
        for b in s.get("blocks") or []:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "para":
                d.para(str(b.get("text") or ""))
            elif t in ("bullets", "numbered"):
                d.items(t, b.get("items") or [])
            elif t == "table":
                if b.get("rows") and b.get("columns"):         # 没有行 / 列的表画不出来：跳过，也不计入表数
                    no_table += 1
                    d.table(b, no_table)
            elif t == "callout":
                d.callout(b)
            elif t == "kpi":
                d.kpi(b)
    d.appendix(spec.get("todo") or [], spec.get("sources") or [])
    hs = headings_of(spec)
    if toc_field:
        _update_fields(d.doc)
    return d.doc, {"pages": total_pages, "sections": sum(1 for h in hs if h["level"] == 1), "headings": len(hs),
                   "tables": no_table, "words": _words(spec), "engine": "libreoffice" if total_pages else "estimate",
                   "toc_pages": math.ceil(len(entries) / max(4, st.lpp - 3)) if entries else 0, "warnings": d.warnings}


def render_spec(spec: dict, out_path: str, *, style_params: dict | None = None, owner: str = "", wm: bool = True,
                today: str = "", page_map: dict | None = None, total_pages: int | None = None, toc_field: bool = True,
                soffice: str = "", converter=None, timeout: float = SOFFICE_TIMEOUT) -> dict:
    """规格 → .docx 文件（Word 版：TOC 域 + updateFields）。目录里缓存的页码：给了 page_map 就用它；装了 LibreOffice
    （soffice / converter）就先实排一遍 PDF 读出各标题的页码（Word 的域缓存与平台预览里看到的就是对的页码，
    Word / WPS 打开时还会按自己的分页再更新一次）；都没有就按版面估算。返回值 engine 说明页码是怎么来的。"""
    today = today or _dt.date.today().isoformat()
    source = "given" if page_map else "estimate"
    if not page_map:
        found = measure_pages(spec, style_params, soffice=soffice, converter=converter, timeout=timeout)
        if found:
            page_map = found["pages"]
            source = "libreoffice"
        else:
            page_map = estimate_pages(spec, style_params)[0]
    doc, info = build_docx(spec, style_params=style_params, owner=owner, wm=wm, today=today, page_map=page_map,
                           total_pages=total_pages, toc_field=toc_field)
    doc.save(out_path)
    info.update(pages=None, engine=source)                   # Word 版页数由打开它的软件定，这里不报
    return info


def measure_pages(spec: dict, style_params: dict | None = None, *, soffice: str = "", converter=None,
                  timeout: float = SOFFICE_TIMEOUT) -> dict | None:
    """带占位页码排一次、转成 PDF，读出各标题所在页码与总页数（LibreOffice 不可用返回 None）。"""
    st = Style(style_params)
    conv = converter or to_pdf
    work = tempfile.mkdtemp(prefix="docpages_")
    try:
        src = os.path.join(work, "probe.docx")
        doc, _ = build_docx(spec, style_params=style_params, page_map=None, total_pages=None, toc_field=False)
        doc.save(src)
        pdf, _why = conv(src, work, soffice=soffice, timeout=timeout) if conv is to_pdf else conv(src, work)
        if not pdf:
            return None
        return heading_pages(pdf, [h for h in headings_of(spec) if h["heading"]], front_pages(spec, st))
    finally:
        _rmtree(work)


# ============================ 页码：估算与实排 ============================

def estimate_pages(spec: dict, style_params: dict | None = None) -> tuple[dict, int]:
    """没有 LibreOffice 时给 Word 版目录缓存页码用的估算：按每行字数 / 每页行数把各块折成行数累加（误差在所难免，
    Word / WPS 打开时会按实际分页更新域）。返回 ({标题序号: 页码}, 总页数)。"""
    st = Style(style_params)
    cpl, lpp = st.cpl, st.lpp
    hs = headings_of(spec)
    entries = toc_entries(spec, st) if spec.get("toc", True) is not False else []
    used = float(len(entries) + 2)                           # 封面 1 页 + 目录
    page = 2 + (math.ceil(used / lpp) if entries else 0)      # 没有目录时不给目录留页（封面 1 页，摘要 / 正文紧接其后）
    if spec.get("summary"):
        page += 1
    page_map: dict[int, int] = {}

    def lines(text: str, chars: float = 1.0) -> float:
        return max(1.0, math.ceil(len(str(text or "")) * chars / cpl))

    for s, h in zip([x for x in spec.get("sections") or [] if isinstance(x, dict)], hs):
        page_map[h["index"]] = page
        used += 1 + (0.6 if h["level"] == 1 else 0.35)
        for b in s.get("blocks") or []:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "para":
                used += lines(b.get("text")) + 0.15
            elif t in ("bullets", "numbered"):
                used += sum(lines(x) for x in (b.get("items") or []))
            elif t == "table":
                n = len(b.get("columns") or [1])
                used += 1 + (len(b.get("rows") or []) + 1) * max(0.5, st.sz_tbl * 1.45 / st.line_pt) + 0.4
                if len(b.get("rows") or []) > 6:
                    used += 0.3 * n / 8
            elif t == "callout":
                used += lines(b.get("text"), 0.9) + 0.8
            elif t == "kpi":
                used += 2.6
            if used >= page * lpp:
                page = int(used // lpp) + 1
    todo = spec.get("todo") or []
    sources = spec.get("sources") or []
    if todo or sources:
        page += 1
        used += 3 + len(todo) + len(sources)
    return page_map, int(used // lpp) + 1


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def heading_pages(pdf_path: str, headings: list[dict], front_pages: int) -> dict:
    """用 pypdf 读 PDF：每个标题第一次出现在第几页（1 起），以及总页数。front_pages = 封面 / 目录 / 摘要占的页数，
    从它之后开始找（目录页上也有标题文字）。先按顺序推进，找不到的再看后面几条；仍找不到的沿用前一个标题的页码。"""
    from pypdf import PdfReader
    reader = PdfReader(pdf_path)
    total = len(reader.pages)
    texts = []
    for i in range(total):
        try:
            texts.append(_norm((reader.pages[i].extract_text() or "")))
        except Exception:  # noqa: BLE001 —— 个别页读不出文字：当空页
            texts.append("")
    start = max(1, min(front_pages, total - 1))
    first = next((h for h in headings if h["heading"]), None)
    if first is not None:                                    # 正文起始页核对：该页有一行就是第一个标题
        for i in range(1, total):
            if _norm(first["label"]) in texts[i] and not re.search(r"\.{3,}|…{2,}", texts[i]):
                start = i
                break
    pages: dict[int, int] = {}
    i = 0
    for p in range(start, total):
        scan = texts[p]
        moved = True
        while moved and i < len(headings):
            moved = False
            for k in range(i, min(i + 8, len(headings))):
                if headings[k]["heading"] and _norm(headings[k]["label"]) in scan:
                    for j in range(i, k + 1):               # 中间被跳过的（在上一页末尾）沿用同一页
                        pages.setdefault(headings[j]["index"], p + 1)
                    i = k + 1
                    moved = True
                    break
    last = start + 1
    for h in headings:                                       # 一个都没找到的：沿用前一个标题的页码
        if h["index"] not in pages:
            pages[h["index"]] = last
        last = pages[h["index"]]
    return {"pages": pages, "total": total}


def _soffice_exe(soffice: str) -> str:
    """soffice 可执行文件：Windows 优先 soffice.com（控制台版，会等转换结束、能接住输出），其余按给定的路径。"""
    if not soffice:
        return ""
    if os.name == "nt" and soffice.lower().endswith(".exe"):
        com = soffice[:-4] + ".com"
        if os.path.isfile(com):
            return com
    return soffice


def to_pdf(docx_path: str, out_dir: str, *, soffice: str, timeout: float = SOFFICE_TIMEOUT) -> tuple[str, str]:
    """LibreOffice 无头转换：独立的 UserInstallation（同一配置目录不能并发），到点杀进程；返回 (PDF 路径, 失败原因)。"""
    exe = _soffice_exe(soffice)
    if not exe or not os.path.isfile(exe):
        return "", "未安装转换组件（LibreOffice）"
    os.makedirs(out_dir, exist_ok=True)
    prof = tempfile.mkdtemp(prefix="lo_prof_", dir=out_dir)
    src = os.path.abspath(docx_path)
    cmd = [exe, "-env:UserInstallation=" + _file_uri(prof), "--headless", "--norestore", "--convert-to", "pdf",
           "--outdir", os.path.abspath(out_dir), src]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=out_dir)
    except subprocess.TimeoutExpired:
        return "", f"转换超时（>{int(timeout)} 秒）"
    except OSError as e:
        return "", f"转换组件起不来：{e}"
    finally:
        _rmtree(prof)
    out = os.path.join(out_dir, os.path.splitext(os.path.basename(src))[0] + ".pdf")
    if r.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) == 0:
        return "", "转换失败：" + ((r.stderr or b"").decode("utf-8", "replace").strip()[-200:] or f"退出码 {r.returncode}")
    return out, ""


def _rmtree(path: str) -> None:
    """删临时目录：Windows 上 LibreOffice 退出后还可能攥着文件句柄，隔几拍再试几次；实在删不掉就留给执行器清工作目录。"""
    for k in range(4):
        if not os.path.isdir(path):
            return
        shutil.rmtree(path, ignore_errors=True)
        if os.path.isdir(path):
            time.sleep(0.4 * (k + 1))


def _file_uri(path: str) -> str:
    from pathlib import Path
    return Path(path).resolve().as_uri()


def front_pages(spec: dict, st: Style) -> int:
    """封面 / 目录 / 摘要占的页数（目录每页的行数由本引擎的版式决定，条目不换行，页数是确定的）。"""
    entries = toc_entries(spec, st) if spec.get("toc", True) is not False else []
    n = 1 + (math.ceil(len(entries) / max(4, st.lpp - 3)) if entries else 0) + (1 if spec.get("summary") else 0)
    return n


def render_pdf(spec: dict, out_path: str, *, style_params: dict | None = None, owner: str = "", wm: bool = True,
               soffice: str = "", converter=None, timeout: float = SOFFICE_TIMEOUT, today: str = "") -> dict:
    """规格 → PDF（两遍法，见模块说明）。converter(docx_path, out_dir, soffice, timeout) → (pdf 路径, 失败原因)，
    不给就用 to_pdf（真调 LibreOffice）。LibreOffice 不可用或转换失败 → engine="unavailable"，调用方退回 fpdf2 路径。"""
    st = Style(style_params)
    work = tempfile.mkdtemp(prefix="docpdf_", dir=os.path.dirname(os.path.abspath(out_path)) or ".")
    conv = converter or to_pdf
    today = today or _dt.date.today().isoformat()
    hs = [h for h in headings_of(spec) if h["heading"]]
    try:
        base = os.path.join(work, "pass1.docx")
        doc, info = build_docx(spec, style_params=style_params, owner=owner, wm=wm, today=today, page_map=None,
                               total_pages=None, toc_field=False)
        doc.save(base)
        pdf, why = conv(base, work, soffice=soffice, timeout=timeout) if conv is to_pdf else conv(base, work)
        if not pdf:
            return {**info, "engine": "unavailable", "reason": why, "passes": 1}
        found = heading_pages(pdf, hs, front_pages(spec, st))
        pages, total, passes = found["pages"], found["total"], 1
        final = ""
        for n in range(2, 5):                                # 第二遍写入实排页码；与实排不一致时再排一遍（最多四遍）
            src = os.path.join(work, f"pass{n}.docx")
            doc, info = build_docx(spec, style_params=style_params, owner=owner, wm=wm, today=today, page_map=pages,
                                   total_pages=total, toc_field=False)
            doc.save(src)
            final, why = conv(src, work, soffice=soffice, timeout=timeout) if conv is to_pdf else conv(src, work)
            if not final:
                return {**info, "engine": "unavailable", "reason": why, "passes": passes}
            again = heading_pages(final, hs, front_pages(spec, st))
            passes = n - 1
            if again["pages"] == pages and again["total"] == total:
                break
            pages, total = again["pages"], again["total"]
        shutil.copyfile(final, out_path)
        return {**info, "pages": total, "engine": "libreoffice", "passes": passes, "toc_pages": front_pages(spec, st) - 1}
    finally:
        _rmtree(work)


def to_markdown(spec: dict) -> str:
    """规格 → 单次生成路径认得的（类）Markdown 文本（不含书名行）：LibreOffice 不可用时 PDF 退回 fpdf2 直出用它。
    标题带序号单独成行，要点「- 」，有序「1. 」，表格是竖线表，提示框用引用符。"""
    out: list[str] = []
    sm = spec.get("summary") or {}
    if sm:
        out += ["【内容摘要】", _clean(sm.get("headline"))]
        out += [f"- {_clean(x)}" for x in (sm.get("points") or []) if _clean(x)]
        out.append("")
    for s, h in zip([x for x in spec.get("sections") or [] if isinstance(x, dict)], headings_of(spec)):
        out.append(h["label"])
        for b in s.get("blocks") or []:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "para":
                out.append(_clean(b.get("text")))
            elif t == "bullets":
                out += [f"- {_clean(x)}" for x in (b.get("items") or [])]
            elif t == "numbered":
                out += [f"{k}. {_clean(x)}" for k, x in enumerate(b.get("items") or [], 1)]
            elif t == "table":
                cols = [_clean(c) for c in (b.get("columns") or [])]
                if b.get("caption"):
                    out.append(_clean(b["caption"]))
                if cols:
                    out.append("| " + " | ".join(cols) + " |")
                    out.append("|" + "---|" * len(cols))
                    out += ["| " + " | ".join(_clean(c) for c in (r or [])) + " |" for r in (b.get("rows") or [])]
                if b.get("note"):
                    out.append(f"注：{_clean(b['note'])}")
            elif t == "callout":
                out.append("> " + (f"{_clean(b.get('title'))}：" if b.get("title") else "") + _clean(b.get("text")))
            elif t == "kpi":
                out += [f"- {_clean(it.get('value'))} {_clean(it.get('label'))}" + (f"：{_clean(it.get('text'))}" if it.get("text") else "")
                        for it in (b.get("items") or []) if isinstance(it, dict)]
        out.append("")
    todo = [_clean(t) for t in (spec.get("todo") or []) if _clean(t)]
    if todo:
        out += ["附：待填事项", "以下数据平台没有依据，正文里以「（待填）」标出，请核实后补入："]
        out += [f"{k}. {t}" for k, t in enumerate(todo, 1)]
    sources = [_clean(x) for x in (spec.get("sources") or []) if _clean(x)]
    if sources:
        out += ["依据来源"] + [f"- {x}" for x in sources]
    return chr(10).join(out)


# ============================ 自检 ============================

def audit_docx(path: str) -> list[str]:
    """读回 .docx 自检：标题层级与数量、表格行列、每个 run 是否都设了中文字体、页脚是否有页码域。返回问题清单（空 = 没问题）。"""
    doc = Document(path)
    out: list[str] = []
    heads = [p for p in doc.paragraphs if p.style.name.startswith("Heading")]
    if not heads:
        out.append("没有任何标题（Heading 样式的段落）")
    for p in heads:
        if not p.text.strip():
            out.append(f"空标题（{p.style.name}）")
    for t in doc.tables:
        n = len(t.columns)
        for r in t.rows:
            if len(r.cells) != n:
                out.append(f"表格一行有 {len(r.cells)} 格，列数是 {n}")
                break
    missing = sum(1 for p in doc.paragraphs for r in p.runs if r.text.strip() and r._element.rPr is not None
                  and r._element.rPr.find(qn("w:rFonts")) is None)
    if missing:
        out.append(f"{missing} 处文字没有设置中文字体")
    xml = doc.sections[0].footer._element.xml
    if "PAGE" not in xml:
        out.append("页脚没有页码域")
    return out
