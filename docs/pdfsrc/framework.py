# -*- coding: utf-8 -*-
"""汉海平台文档套件共享框架：字体 / 色板 / 样式 / 组件 / 文档模板。

三份文档（操作手册 / 部署指南 / 测试报告）共用一套设计系统，
色板来自 pdf.py palette.cascade --seed 20261110（钢青灰 + 深红点缀，机构风）。
"""
import hashlib
import os
import sys

PDF_SKILL_DIR = r"C:/Users/LSNL/.zcode/cli/plugins/cache/zcode-plugins-official/pdf/0.2.2/skills/pdf"
sys.path.insert(0, os.path.join(PDF_SKILL_DIR, "scripts"))

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (CondPageBreak, HRFlowable, KeepTogether,
                                PageBreak, Paragraph, SimpleDocTemplate,
                                Spacer, Table, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents
from reportlab.lib.styles import ParagraphStyle

# ---------- 字体（Windows 宿主） ----------
pdfmetrics.registerFont(TTFont("Microsoft YaHei", "C:/Windows/Fonts/msyh.ttc"))
pdfmetrics.registerFont(TTFont("Microsoft YaHei Bold", "C:/Windows/Fonts/msyhbd.ttc"))
pdfmetrics.registerFont(TTFont("SimHei", "C:/Windows/Fonts/simhei.ttf"))
pdfmetrics.registerFont(TTFont("Times New Roman", "C:/Windows/Fonts/times.ttf"))
pdfmetrics.registerFont(TTFont("Times New Roman Bold", "C:/Windows/Fonts/timesbd.ttf"))
pdfmetrics.registerFont(TTFont("Consolas", "C:/Windows/Fonts/consola.ttf"))
registerFontFamily("Microsoft YaHei", normal="Microsoft YaHei", bold="Microsoft YaHei Bold")
registerFontFamily("SimHei", normal="SimHei", bold="SimHei")
registerFontFamily("Times New Roman", normal="Times New Roman", bold="Times New Roman Bold")
registerFontFamily("Consolas", normal="Consolas", bold="Consolas")

from pdf import install_font_fallback  # noqa: E402  混排缺字自动回退
install_font_fallback()

# ---------- 色板（palette.cascade --seed 20261110，套件统一） ----------
PAGE_BG      = colors.HexColor("#f4f4f5")
SECTION_BG   = colors.HexColor("#eceeee")
CARD_BG      = colors.HexColor("#ebeef0")
TABLE_STRIPE = colors.HexColor("#edeff0")
HEADER_FILL  = colors.HexColor("#536974")
COVER_BLOCK  = colors.HexColor("#496471")
BORDER       = colors.HexColor("#c0cbd1")
ICON         = colors.HexColor("#527e94")
ACCENT       = colors.HexColor("#ad2a40")
ACCENT_2     = colors.HexColor("#8446b0")
TEXT_PRIMARY = colors.HexColor("#1c1f20")
TEXT_MUTED   = colors.HexColor("#808689")
SEM_SUCCESS  = colors.HexColor("#367f4e")
SEM_WARNING  = colors.HexColor("#997f4a")

TABLE_HEADER_COLOR = HEADER_FILL
TABLE_ROW_EVEN = colors.white
TABLE_ROW_ODD = TABLE_STRIPE

# ---------- 版面 ----------
MARGIN = 2.0 * cm
AVAIL = A4[0] - 2 * MARGIN            # ~481pt
AVAIL_H = A4[1] - 2 * MARGIN
H1_ORPHAN = AVAIL_H * 0.18

# ---------- 样式 ----------
S = {}
S["h1"] = ParagraphStyle("H1", fontName="Microsoft YaHei", fontSize=17, leading=24,
                         textColor=TEXT_PRIMARY, spaceBefore=20, spaceAfter=4, wordWrap="CJK")
S["h2"] = ParagraphStyle("H2", fontName="Microsoft YaHei", fontSize=13.5, leading=20,
                         textColor=HEADER_FILL, spaceBefore=14, spaceAfter=6, wordWrap="CJK")
S["h3"] = ParagraphStyle("H3", fontName="Microsoft YaHei", fontSize=11.5, leading=17,
                         textColor=TEXT_PRIMARY, spaceBefore=10, spaceAfter=5, wordWrap="CJK")
S["body"] = ParagraphStyle("Body", fontName="SimHei", fontSize=10.5, leading=17.5,
                           textColor=TEXT_PRIMARY, alignment=TA_LEFT, wordWrap="CJK",
                           firstLineIndent=21, spaceAfter=7)
S["body0"] = ParagraphStyle("Body0", parent=S["body"], firstLineIndent=0)
S["bullet"] = ParagraphStyle("Bullet", fontName="SimHei", fontSize=10.5, leading=16.5,
                             textColor=TEXT_PRIMARY, wordWrap="CJK", leftIndent=16,
                             firstLineIndent=0, spaceAfter=4)
S["cell"] = ParagraphStyle("Cell", fontName="SimHei", fontSize=9, leading=13.5,
                           textColor=TEXT_PRIMARY, wordWrap="CJK", alignment=TA_LEFT)
S["cellc"] = ParagraphStyle("CellC", parent=S["cell"], alignment=TA_CENTER)
S["th"] = ParagraphStyle("TH", fontName="Microsoft YaHei", fontSize=9.5, leading=13.5,
                         textColor=colors.white, wordWrap="CJK", alignment=TA_CENTER)
S["code"] = ParagraphStyle("Code", fontName="Consolas", fontSize=8.5, leading=13,
                           textColor=TEXT_PRIMARY, wordWrap="CJK")
S["caption"] = ParagraphStyle("Cap", fontName="SimHei", fontSize=8.5, leading=12,
                              textColor=TEXT_MUTED, alignment=TA_CENTER, wordWrap="CJK",
                              spaceBefore=3, spaceAfter=6)
S["note"] = ParagraphStyle("Note", fontName="SimHei", fontSize=9.5, leading=15,
                           textColor=TEXT_PRIMARY, wordWrap="CJK")
S["stat"] = ParagraphStyle("Stat", fontName="Microsoft YaHei", fontSize=16, leading=20,
                           textColor=ACCENT, alignment=TA_CENTER, wordWrap="CJK")
S["statlb"] = ParagraphStyle("StatLb", fontName="SimHei", fontSize=8.5, leading=12,
                             textColor=TEXT_MUTED, alignment=TA_CENTER, wordWrap="CJK")
S["toc_t"] = ParagraphStyle("TocTitle", fontName="Microsoft YaHei", fontSize=18, leading=26,
                            textColor=TEXT_PRIMARY, spaceAfter=14, wordWrap="CJK")


# ---------- 组件 ----------
def H(story, level, text):
    """标题（1/2/3 级），带 TOC 书签；H1 带孤行保护与强调下划线。"""
    key = "h_" + hashlib.md5((str(level) + text).encode()).hexdigest()[:8]
    st = S["h%d" % level]
    p = Paragraph('<a name="%s"/><b>%s</b>' % (key, text), st)
    p.bookmark_name = text
    p.bookmark_level = level - 1
    p.bookmark_text = text
    p.bookmark_key = key
    if level == 1:
        story.append(CondPageBreak(H1_ORPHAN))
        story.append(KeepTogether([
            p, HRFlowable(width="100%", thickness=1.2, color=ACCENT,
                          spaceBefore=0, spaceAfter=10)]))
    else:
        story.append(CondPageBreak(60 if level == 2 else 40))
        story.append(p)


def P(story, text, indent=True):
    story.append(Paragraph(text, S["body"] if indent else S["body0"]))


def BL(story, items):
    for it in items:
        story.append(Paragraph("• " + it, S["bullet"]))
    story.append(Spacer(1, 4))


def TB(story, header, rows, ratios=None, caption=None, center_cols=None, font=None):
    """表格：全 Paragraph 单元格 / 比例列宽 / 表头深色 / 隔行条纹 / 跨页重复表头。"""
    n = len(header)
    ratios = ratios or [1.0 / n] * n
    widths = [r * AVAIL for r in ratios]
    center_cols = center_cols or set()
    data = [[Paragraph("<b>%s</b>" % h, S["th"]) for h in header]]
    for row in rows:
        cells = []
        for i, c in enumerate(row):
            st = S["cellc"] if i in center_cols else S["cell"]
            cells.append(Paragraph(str(c), st))
        data.append(cells)
    t = Table(data, colWidths=widths, hAlign="CENTER", repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), TABLE_HEADER_COLOR),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    for i in range(1, len(data)):
        style.append(("BACKGROUND", (0, i), (-1, i),
                      TABLE_ROW_EVEN if i % 2 else TABLE_ROW_ODD))
    t.setStyle(TableStyle(style))
    story.append(Spacer(1, 8))
    story.append(t)
    if caption:
        story.append(Paragraph(caption, S["caption"]))
    story.append(Spacer(1, 8))


def SHOT(story, path, caption, max_h=268):
    """页面截图：等比缩放进版心，白底细边框 + 自动编号图注。"""
    from PIL import Image as PILImage
    from reportlab.platypus import Image as RLImage
    iw, ih = PILImage.open(path).size
    ratio = min(AVAIL / iw, max_h / ih)
    w, h = iw * ratio, ih * ratio
    img = RLImage(path, width=w, height=h)
    box = Table([[img]], colWidths=[w + 8], hAlign="CENTER")
    box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, BORDER),
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    SHOT._n = getattr(SHOT, "_n", 0) + 1
    story.append(Spacer(1, 8))
    story.append(KeepTogether([box, Paragraph("图 %d　%s" % (SHOT._n, caption), S["caption"])]))
    story.append(Spacer(1, 6))


def CODE(story, lines, label=None):
    """命令/配置块：Consolas + 卡片底 + 左侧强调线。"""
    if isinstance(lines, str):
        lines = lines.split("\n")
    paras = [Paragraph(l.replace(" ", " ") if l else " ", S["code"])
             for l in lines]
    inner = Table([[paras]], colWidths=[AVAIL - 4])
    inner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
        ("LINEBEFORE", (0, 0), (0, -1), 2, ACCENT),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(Spacer(1, 6))
    if label:
        story.append(Paragraph(label, S["caption"]))
    story.append(inner)
    story.append(Spacer(1, 8))


def NOTE(story, text, kind="info"):
    """提示框：info=钢青 / warn=琥珀 / ok=绿。"""
    bar = {"info": HEADER_FILL, "warn": SEM_WARNING, "ok": SEM_SUCCESS}[kind]
    t = Table([[Paragraph(text, S["note"])]], colWidths=[AVAIL - 4])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
        ("LINEBEFORE", (0, 0), (0, -1), 3, bar),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(Spacer(1, 6))
    story.append(KeepTogether(t))
    story.append(Spacer(1, 8))


def STATS(story, items):
    """数字带：[(数值, 标签), ...] 三列并排。"""
    n = len(items)
    cells = []
    for v, lb in items:
        inner = Table([[Paragraph("<b>%s</b>" % v, S["stat"])],
                       [Paragraph(lb, S["statlb"])]],
                      colWidths=[(AVAIL - 20) / n - 8], hAlign="CENTER")
        inner.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
            ("BOX", (0, 0), (-1, -1), 0.8, BORDER),
            ("TOPPADDING", (0, 0), (-1, 0), 8),
            ("BOTTOMPADDING", (0, -1), (-1, -1), 8),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        cells.append(inner)
    row = Table([cells], colWidths=[AVAIL / n] * n, hAlign="CENTER")
    row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(Spacer(1, 6))
    story.append(KeepTogether(row))
    story.append(Spacer(1, 10))


# ---------- 文档模板 ----------
class TocDoc(SimpleDocTemplate):
    def afterFlowable(self, flowable):
        if hasattr(flowable, "bookmark_name"):
            self.notify("TOCEntry", (flowable.bookmark_level,
                                     flowable.bookmark_text,
                                     self.page,
                                     flowable.bookmark_key))


def _pager(header_title):
    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont("SimHei", 7.5)
        canvas.setFillColor(TEXT_MUTED)
        canvas.drawString(MARGIN, A4[1] - 1.15 * cm, header_title)
        canvas.setStrokeColor(ACCENT)
        canvas.setLineWidth(1.1)
        canvas.line(MARGIN, A4[1] - 1.32 * cm, A4[0] - MARGIN, A4[1] - 1.32 * cm)
        canvas.setStrokeColor(BORDER)
        canvas.setLineWidth(0.5)
        canvas.line(MARGIN, 1.35 * cm, A4[0] - MARGIN, 1.35 * cm)
        canvas.setFont("SimHei", 7.5)
        canvas.drawString(MARGIN, 1.0 * cm, "汉海知识平台 · 文档套件")
        canvas.drawRightString(A4[0] - MARGIN, 1.0 * cm, "第 %d 页" % doc.page)
        canvas.restoreState()
    return on_page


def toc_block():
    toc = TableOfContents()
    toc.levelStyles = [
        ParagraphStyle("TOC1", fontName="Microsoft YaHei", fontSize=11.5, leading=20,
                       leftIndent=16, firstLineIndent=-16, spaceBefore=5,
                       textColor=TEXT_PRIMARY, wordWrap="CJK"),
        ParagraphStyle("TOC2", fontName="SimHei", fontSize=10, leading=17,
                       leftIndent=34, firstLineIndent=-16,
                       textColor=TEXT_MUTED, wordWrap="CJK"),
    ]
    toc.dotsMinLevel = 0
    return toc


def build_body(story, out_pdf, doc_title, subject):
    doc = TocDoc(out_pdf, pagesize=A4,
                 leftMargin=MARGIN, rightMargin=MARGIN,
                 topMargin=2.1 * cm, bottomMargin=1.9 * cm,
                 title=doc_title, author="Z.ai", creator="Z.ai", subject=subject)
    doc.multiBuild(story, onFirstPage=_pager(doc_title), onLaterPages=_pager(doc_title))
    return out_pdf


def cover_palette():
    return {"primary": "#536974", "secondary": "#496471",
            "text": "#1c1f20", "muted": "#808689", "bg": "#ffffff"}
