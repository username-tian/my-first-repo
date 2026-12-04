# -*- coding: utf-8 -*-
"""生成 Word 引擎（hanhai_server/docstudio/render/word.py）的四套参考文档与模板清单（D164）。

做法同 _tmp/zcode_mdconv_20261204/make_ref.py：拿 pandoc 自带的 reference.docx，用 python-docx 只改样式、不动内容——
pandoc + reference.docx 的模板机制就是「模板 = 一个 Word 文件」。本脚本只依赖 python-docx 与 pandoc（取默认参考文档），
不 import 平台任何模块。

产物（都入库，可重复生成；覆盖前会先比对，内容没变就不写，避免无意义的二进制抖动）
- code/server/hanhai_server/docstudio/templates/word/<模板 id>.docx   四套参考文档：gongwen 公文 / zhidu 制度 / baogao 报告 / shouce 手册
- code/server/hanhai_server/docstudio/templates/word/templates.json    [{"id", "name", "note"}]，给 GET /api/docstudio/templates
- code/server/hanhai_server/docstudio/templates/docx/templates.json    同一份清单的副本：render/base.py 的 templates(format) 读的是
  templates/<格式>/，格式叫 docx 而引擎目录叫 word，少了这份副本接口就返回空清单（base.py 加上 docx → word 的映射后可以删）
- code/server/hanhai_server/docstudio/templates/word/look.json         {模板 id: 封面装饰线颜色、表格字号 / 字体 / 表头底色 …}
  （样式都在 .docx 里；这几项是引擎用 python-docx 直接写到表格和封面上的，放在这里免得改一次要动代码）

几处必须这么写的原因
- 中文字体必须设到 w:rFonts 的 eastAsia；pandoc 默认参考文档的样式用的是主题字体（asciiTheme / eastAsiaTheme），
  主题属性优先于显式字体，所以要先删掉主题属性，否则在 Word 里设了仿宋也不生效（LibreOffice 不认这一点，容易被骗过）。
- 标题颜色同理：去掉 themeColor / themeShade，再写显式颜色。
- 字号用磅、行距用固定磅值或倍数，都写在样式上；pandoc 输出的正文段用 Body Text / First Paragraph / Compact 三个样式，
  列表项与表格单元格用 Compact，所以首行缩进只加在前两个上。
- 正文里章是二级标题（一级标题是文档标题，由引擎拿去排封面），所以 Heading 2 是「章」的样式、Heading 3 是「节」。

用法：python -X utf8 code/tools/docstudio_templates/make_word_templates.py [pandoc 可执行文件]
      pandoc 也可以用环境变量 HANHAI_PANDOC 指定；都不给就在 PATH 里找。加 --check 只比对不写（退出码 1 = 模板过期）。"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE.parents[1] / "server" / "hanhai_server" / "docstudio" / "templates" / "word"
ALIAS_DIR = OUT_DIR.parent / "docx"       # 清单副本的位置（见模块头）：templates("docx") 按 <格式> 找目录
# <w:pPr> 子元素的次序（OOXML 规定，写错次序 Word 会报文件损坏）
PPR_SEQ = ("w:pStyle", "w:keepNext", "w:keepLines", "w:pageBreakBefore", "w:framePr", "w:widowControl", "w:numPr",
           "w:suppressLineNumbers", "w:pBdr", "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap",
           "w:overflowPunct", "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi", "w:adjustRightInd",
           "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc",
           "w:textDirection", "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr",
           "w:sectPr", "w:pPrChange")
GRAY = "595959"


def _put(ppr, tag: str):
    """取 <w:pPr> 的子元素；没有就按 OOXML 次序插入。"""
    el = ppr.find(qn(tag))
    if el is None:
        el = OxmlElement(tag)
        ppr.insert_element_before(el, *PPR_SEQ[PPR_SEQ.index(tag) + 1:])
    return el


def _font(st, east: str, size: float | None, *, latin: str, bold: bool | None = None, color: str | None = None) -> None:
    """样式字体：拉丁字体走 ascii / hAnsi，中文走 eastAsia；去掉主题字体与主题颜色。"""
    f = st.font
    f.name = latin
    if size is not None:
        f.size = Pt(size)
    if bold is not None:
        f.bold = bold
    rpr = st.element.get_or_add_rPr()
    rf = rpr.get_or_add_rFonts()
    for a in ("w:asciiTheme", "w:eastAsiaTheme", "w:hAnsiTheme", "w:cstheme"):
        rf.attrib.pop(qn(a), None)
    for a in ("w:ascii", "w:hAnsi"):
        rf.set(qn(a), latin)
    rf.set(qn("w:eastAsia"), east)
    if color:
        f.color.rgb = RGBColor.from_string(color)
    clr = rpr.find(qn("w:color"))
    if clr is not None:
        for a in ("w:themeColor", "w:themeShade", "w:themeTint"):
            clr.attrib.pop(qn(a), None)


def _default_font(rpr, east: str, size: float, *, latin: str) -> None:
    """文档默认字体（docDefaults 里的 <w:rPr>，只能直接改 XML）。"""
    rf = rpr.find(qn("w:rFonts"))
    for a in ("w:asciiTheme", "w:eastAsiaTheme", "w:hAnsiTheme", "w:cstheme"):
        rf.attrib.pop(qn(a), None)
    for a in ("w:ascii", "w:hAnsi", "w:cs"):
        rf.set(qn(a), latin)
    rf.set(qn("w:eastAsia"), east)
    for tag in ("w:sz", "w:szCs"):
        e = rpr.find(qn(tag))
        if e is None:
            e = OxmlElement(tag)
            rpr.append(e)
        e.set(qn("w:val"), str(int(size * 2)))


def _para(st, *, first_chars: int | None = None, left_chars: float = 0, right_chars: float = 0, line=None, before: float = 0,
          after: float = 0, align=None, keep_next: bool | None = None) -> None:
    """样式段落格式。line = ("exact", 磅) | ("mult", 倍) | None（不动）。first_chars = 首行缩进字数（按字符数，随字号自适应）。"""
    pf = st.paragraph_format
    if line:
        if line[0] == "exact":
            pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
            pf.line_spacing = Pt(line[1])
        else:
            pf.line_spacing = line[1]
    pf.space_before, pf.space_after = Pt(before), Pt(after)
    if align is not None:
        pf.alignment = align
    if keep_next is not None:
        pf.keep_with_next = keep_next
    if first_chars is not None:
        _put(st.element.get_or_add_pPr(), "w:ind").set(qn("w:firstLineChars"), str(int(first_chars * 100)))
    if left_chars or right_chars:
        ind = _put(st.element.get_or_add_pPr(), "w:ind")
        if left_chars:
            ind.set(qn("w:leftChars"), str(int(left_chars * 100)))
        if right_chars:
            ind.set(qn("w:rightChars"), str(int(right_chars * 100)))


def _decorate(st, *, bottom: str = "", shade: str = "", left: str = "") -> None:
    """段落装饰：底边线（章标题）、底色、左侧竖线（引用）。"""
    ppr = st.element.get_or_add_pPr()
    if bottom or left:
        bdr = _put(ppr, "w:pBdr")
        for side, color, sz in (("bottom", bottom, 8), ("left", left, 18)):
            if color:
                e = OxmlElement(f"w:{side}")
                for k, v in (("w:val", "single"), ("w:sz", str(sz)), ("w:space", "4"), ("w:color", color)):
                    e.set(qn(k), v)
                bdr.append(e)
    if shade:
        _put(ppr, "w:shd").set(qn("w:fill"), shade)


def _style(doc, name: str, typ=WD_STYLE_TYPE.PARAGRAPH):
    """取样式；没有就新建（pandoc 的参考文档里没有目录条目、页眉页脚样式）。
    按名字遍历而不走 doc.styles[name]：pandoc 的 Caption 样式名大小写与 python-docx 的内置名映射对不上，下标查找会退化成按 id 找并告警。"""
    for st in doc.styles:
        if st.name == name:
            return st
    return doc.styles.add_style(name, typ)


def _stable_zip(data: bytes) -> bytes:
    """重打一遍 zip：时间戳固定成 1980-01-01，同样的输入得到逐字节相同的文件（入库的二进制不抖动，--check 才有意义）。"""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            zi = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = info.external_attr
            dst.writestr(zi, src.read(info.filename))
    return out.getvalue()


# ============================ 模板规格 ============================

LATIN = "Times New Roman"
YAHEI = "Microsoft YaHei"            # 微软雅黑做拉丁字体时的族名
DEFAULT_LOOK = {"rule": "1F3864", "tbl_pt": 10.5, "tbl_font": "宋体", "tbl_fill": "F2F2F2", "tbl_border": "A6A6A6"}
# heads: {级别: (中文字体, 磅, 加粗, 颜色, 首行缩进字数)}；head_gap: 标题 (段前, 段后) 磅；head_align: 居中的级别
# look: 引擎直接写到表格与封面上的几项（见 look.json）
SPECS = [
    dict(id="gongwen", name="公文",
         note="红头文件样式：仿宋三号正文、28 磅固定行距、公文版心，黑体 / 楷体 / 仿宋加粗分级标题，首行缩进两字",
         page=(3.7, 3.5, 2.8, 2.6), latin=LATIN, body=("仿宋", 16, ("exact", 28), 2, 0),
         title=("宋体", 22, True, "000000"), subtitle=("楷体", 16, False, "404040"), meta=("仿宋", 16, "000000"),
         heads={1: ("黑体", 16, False, "000000", 0), 2: ("黑体", 16, False, "000000", 2), 3: ("楷体", 16, True, "000000", 2),
                4: ("仿宋", 16, True, "000000", 2)},
         head_gap=(0, 0), head_align=(),
         quote=("楷体", 16, "000000"), toc_title=("黑体", 18, False, "000000"), toc_entry=("仿宋", 14),
         caption=("楷体", 10.5, GRAY), code=("宋体", 9.5), link="000000",
         look=dict(rule="C00000", org="C00000", tbl_pt=10.5, tbl_font="宋体", tbl_fill="F2F2F2", tbl_border="000000")),
    dict(id="zhidu", name="制度",
         note="规章制度样式：宋体小四正文、1.5 倍行距、首行缩进两字，章标题黑体三号居中，适合管理办法、实施细则",
         page=(2.54, 2.54, 3.0, 2.6), latin=LATIN, body=("宋体", 12, ("mult", 1.5), 2, 0),
         title=("黑体", 22, False, "000000"), subtitle=("楷体", 14, False, GRAY), meta=("宋体", 14, "000000"),
         heads={1: ("黑体", 16, False, "000000", 0), 2: ("黑体", 16, False, "000000", 0), 3: ("黑体", 14, False, "000000", 0),
                4: ("宋体", 12, True, "000000", 0)},
         head_gap=(12, 6), head_align=(1, 2),
         quote=("楷体", 12, "000000"), quote_decor=dict(left="808080"), toc_title=("黑体", 16, False, "000000"), toc_entry=("宋体", 12),
         caption=("宋体", 10.5, GRAY), code=("宋体", 9.5), link="0563C1",
         look=dict(rule="1F3864", tbl_pt=10.5, tbl_font="宋体", tbl_fill="D9D9D9", tbl_border="808080")),
    dict(id="baogao", name="报告",
         note="工作报告样式：带封面，微软雅黑深蓝标题配底边线，宋体小四正文、1.5 倍行距，适合总结报告、调研报告、汇报材料",
         page=(2.54, 2.54, 2.8, 2.6), latin=LATIN, body=("宋体", 12, ("mult", 1.5), 2, 4),
         title=("微软雅黑", 26, True, "1F3864"), subtitle=("微软雅黑", 14, False, GRAY), meta=("宋体", 14, "000000"),
         heads={1: ("微软雅黑", 18, True, "1F3864", 0), 2: ("微软雅黑", 16, True, "1F3864", 0), 3: ("微软雅黑", 13, True, "262626", 0),
                4: ("微软雅黑", 12, True, "404040", 0)},
         head_gap=(16, 8), head_align=(), head_decor={1: dict(bottom="1F3864"), 2: dict(bottom="1F3864")},
         quote=("楷体", 12, "262626"), quote_decor=dict(left="1F3864", shade="F3F6FB"),
         toc_title=("微软雅黑", 16, True, "1F3864"), toc_entry=("宋体", 12),
         caption=("微软雅黑", 9, GRAY), code=("宋体", 9), link="0563C1",
         look=dict(rule="1F3864", tbl_pt=10.5, tbl_font="宋体", tbl_fill="D9E2F3", tbl_border="8EA9DB")),
    dict(id="shouce", name="手册",
         note="操作手册样式：带封面，微软雅黑正文五号不缩进，章标题压浅青底色，表格与提示框紧凑，适合用户手册、操作指南",
         page=(2.2, 2.2, 2.4, 2.2), latin=YAHEI, body=("微软雅黑", 10.5, ("mult", 1.4), 0, 4),
         title=("微软雅黑", 28, True, "1F6F5C"), subtitle=("微软雅黑", 14, False, GRAY), meta=("微软雅黑", 12, "000000"),
         heads={1: ("微软雅黑", 20, True, "1F6F5C", 0), 2: ("微软雅黑", 18, True, "1F6F5C", 0), 3: ("微软雅黑", 13, True, "1F6F5C", 0),
                4: ("微软雅黑", 11, True, "404040", 0)},
         head_gap=(14, 6), head_align=(), head_decor={1: dict(shade="DDEFEA"), 2: dict(shade="DDEFEA", left="1F6F5C")},
         quote=("微软雅黑", 10, "333333"), quote_decor=dict(left="1F6F5C", shade="EEF6F4"),
         toc_title=("微软雅黑", 16, True, "1F6F5C"), toc_entry=("微软雅黑", 10.5),
         caption=("微软雅黑", 9, GRAY), code=("宋体", 9), link="0563C1",
         look=dict(rule="1F6F5C", tbl_pt=9.5, tbl_font="微软雅黑", tbl_fill="DCEFEA", tbl_border="9CC7BC")),
]


# ============================ 生成 ============================

def _find_pandoc(args: list[str]) -> str:
    for cand in (args[0] if args else "", os.environ.get("HANHAI_PANDOC", ""), shutil.which("pandoc") or ""):
        if cand and (os.path.isfile(cand) or shutil.which(cand)):
            return cand
    sys.exit("找不到 pandoc：把可执行文件路径作为参数传入，或设环境变量 HANHAI_PANDOC（取 pandoc 自带的参考文档要用它）")


def _default_reference(pandoc: str) -> bytes:
    """pandoc 自带的 reference.docx（二进制走管道，不经文本层，免得换行被改）。"""
    r = subprocess.run([pandoc, "--print-default-data-file", "reference.docx"], capture_output=True, timeout=60)
    if r.returncode != 0 or not r.stdout.startswith(b"PK"):
        sys.exit("pandoc 取默认参考文档失败：" + r.stderr.decode("utf-8", "replace")[-200:])
    return r.stdout


def _latin(spec: dict, east: str) -> str:
    if east == "微软雅黑":
        return YAHEI
    return spec["latin"]


def build(spec: dict, base: bytes) -> bytes:
    """默认参考文档 + 一套样式 → 模板 .docx 的内容。"""
    doc = Document(io.BytesIO(base))
    S = lambda name: _style(doc, name)  # noqa: E731
    body_font, body_pt, line, indent, body_after = spec["body"]
    # 文档默认：字体写死（去主题字体）、段后 0
    defaults = doc.styles.element.find(qn("w:docDefaults"))
    _default_font(defaults.find(qn("w:rPrDefault")).find(qn("w:rPr")), body_font, body_pt, latin=spec["latin"])
    pprd = defaults.find(qn("w:pPrDefault")).find(qn("w:pPr"))
    sp = _put(pprd, "w:spacing")
    for k in ("w:beforeLines", "w:afterLines", "w:beforeAutospacing", "w:afterAutospacing"):
        sp.attrib.pop(qn(k), None)
    sp.set(qn("w:before"), "0")
    sp.set(qn("w:after"), "0")
    # 页面：A4 + 模板版心
    top, bottom, left, right = spec["page"]
    text_w = Pt((21.0 - left - right) / 2.54 * 72)
    for sec in doc.sections:
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.top_margin, sec.bottom_margin, sec.left_margin, sec.right_margin = Cm(top), Cm(bottom), Cm(left), Cm(right)
        sec.header_distance, sec.footer_distance = Cm(1.5), Cm(1.75)
    # 正文三件：段落（Body Text / First Paragraph）缩进两字；Compact 给列表项与表格单元格，不缩进
    _font(S("Normal"), body_font, body_pt, latin=spec["latin"])
    _para(S("Normal"), line=line, first_chars=0)
    for name in ("Body Text", "First Paragraph"):
        _font(S(name), body_font, body_pt, latin=spec["latin"])
        _para(S(name), first_chars=indent, line=line, before=0, after=body_after)
    _font(S("Compact"), body_font, body_pt, latin=spec["latin"])
    _para(S("Compact"), first_chars=0, line=("mult", 1.25), before=0, after=0)
    # 封面与标题
    tf, tpt, tbold, tcolor = spec["title"]
    _font(S("Title"), tf, tpt, latin=_latin(spec, tf), bold=tbold, color=tcolor)
    _para(S("Title"), first_chars=0, line=("mult", 1.2), before=6, after=18, align=WD_ALIGN_PARAGRAPH.CENTER)
    _font(S("Subtitle"), *spec["subtitle"][:2], latin=_latin(spec, spec["subtitle"][0]), bold=spec["subtitle"][2], color=spec["subtitle"][3])
    _para(S("Subtitle"), first_chars=0, before=0, after=12, align=WD_ALIGN_PARAGRAPH.CENTER)
    for name in ("Author", "Date"):
        _font(S(name), *spec["meta"][:2], latin=_latin(spec, spec["meta"][0]), color=spec["meta"][2])
        _para(S(name), first_chars=0, line=("mult", 1.3), before=3, after=3, align=WD_ALIGN_PARAGRAPH.CENTER)
    # 各级标题：2 = 章、3 = 节（1 是文档标题，正常正文里不出现）
    gap = spec["head_gap"]
    for lvl in range(1, 10):
        st = S(f"Heading {lvl}")
        east, pt, bold, color, indent_chars = spec["heads"].get(lvl, (spec["heads"][4][0], body_pt, True, "000000", 0))
        _font(st, east, pt, latin=_latin(spec, east), bold=bold, color=color)
        _para(st, first_chars=indent_chars, line=("mult", 1.3), before=gap[0], after=gap[1],
              align=WD_ALIGN_PARAGRAPH.CENTER if lvl in spec["head_align"] else WD_ALIGN_PARAGRAPH.LEFT, keep_next=True)
        if lvl in spec.get("head_decor", {}):
            _decorate(st, **spec["head_decor"][lvl])
    # 目录：标题 + 两级条目（右对齐制表位带点线，页码靠右）
    _font(S("TOC Heading"), *spec["toc_title"][:2], latin=_latin(spec, spec["toc_title"][0]), bold=spec["toc_title"][2], color=spec["toc_title"][3])
    _para(S("TOC Heading"), first_chars=0, before=0, after=18, align=WD_ALIGN_PARAGRAPH.CENTER, keep_next=True)
    for lvl in (1, 2):
        st = _style(doc, f"toc {lvl}")
        st.base_style = S("Normal")
        _font(st, *spec["toc_entry"], latin=_latin(spec, spec["toc_entry"][0]))
        _para(st, first_chars=0, line=("mult", 1.3), before=3, after=3, left_chars=2 if lvl == 2 else 0)
        st.paragraph_format.tab_stops.add_tab_stop(text_w, WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
    # 引用 / 图表题注 / 代码 / 链接 / 脚注
    _font(S("Block Text"), *spec["quote"][:2], latin=_latin(spec, spec["quote"][0]), color=spec["quote"][2])
    _para(S("Block Text"), first_chars=0, line=line, before=6, after=6, left_chars=2, right_chars=2)
    if spec.get("quote_decor"):
        _decorate(S("Block Text"), **spec["quote_decor"])
    for name in ("Caption", "Image Caption", "Table Caption"):
        _font(S(name), *spec["caption"][:2], latin=_latin(spec, spec["caption"][0]), color=spec["caption"][2])
        _para(S(name), first_chars=0, before=3, after=6, align=WD_ALIGN_PARAGRAPH.CENTER)
    _font(S("Source Code"), *spec["code"], latin="Consolas")
    _para(S("Source Code"), first_chars=0, line=("mult", 1.15), before=4, after=8, left_chars=2, align=WD_ALIGN_PARAGRAPH.LEFT)
    _font(S("Verbatim Char"), spec["code"][0], None, latin="Consolas")
    _font(S("Hyperlink"), body_font, None, latin=spec["latin"], color=spec["link"])
    _font(S("Footnote Text"), body_font, 9, latin=spec["latin"])
    for name in ("Definition Term", "Definition", "Bibliography", "Abstract"):
        _font(S(name), body_font, body_pt - 1, latin=spec["latin"], bold=True if name == "Definition Term" else None)
    # 页眉页脚（python-docx 新建的页眉段落引用 Header / Footer 样式，pandoc 的参考文档里没有，补上）
    for name, sid in (("header", "Header"), ("footer", "Footer")):
        st = _style(doc, name)
        st.element.set(qn("w:styleId"), sid)
        st.base_style = S("Normal")
        _font(st, body_font, 9, latin=spec["latin"], color=GRAY)
        _para(st, first_chars=0, line=("mult", 1.0), before=0, after=0)
        st.paragraph_format.tab_stops.add_tab_stop(text_w, WD_TAB_ALIGNMENT.RIGHT)
    buf = io.BytesIO()
    doc.save(buf)
    return _stable_zip(buf.getvalue())


def _write(path: Path, data: bytes | str) -> bool:
    """内容没变就不写（入库的二进制不抖动）。"""
    new = data.encode("utf-8") if isinstance(data, str) else data
    if path.is_file() and path.read_bytes() == new:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(new)
    return True


def main(argv: list[str]) -> int:
    check_only = "--check" in argv
    pandoc = _find_pandoc([a for a in argv[1:] if not a.startswith("--")])
    base = _default_reference(pandoc)
    changed = []
    for spec in SPECS:
        if _write(OUT_DIR / f"{spec['id']}.docx", build(spec, base)):
            changed.append(f"{spec['id']}.docx")
    listing = json.dumps([{k: s[k] for k in ("id", "name", "note")} for s in SPECS], ensure_ascii=False, indent=2) + "\n"
    look = json.dumps({**{s["id"]: s["look"] for s in SPECS}, "_default": DEFAULT_LOOK}, ensure_ascii=False, indent=2) + "\n"
    changed += [n for n, d in (("templates.json", listing), ("look.json", look)) if _write(OUT_DIR / n, d)]
    if _write(ALIAS_DIR / "templates.json", listing):
        changed.append("docx/templates.json")
    if changed:
        print(f"已写入 {OUT_DIR}：{', '.join(changed)}")
    else:
        print(f"模板与规格一致，未改动：{OUT_DIR}")
    return 1 if check_only and changed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
