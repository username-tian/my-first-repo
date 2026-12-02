"""沙箱 worker（子进程执行体，D70 公文版式）：stdin 传入任务参数 JSON，产物写到 cwd（临时目录），stdout 回传产物文件名。

由 sandbox._run_job 以「python -c <本文件源码>」拉起——与此前内嵌字符串同一机制（子进程 sys.path[0] 是空的临时工作目录，程序包目录不进它的 import 路径）。
本文件只依赖标准库与文档库（python-docx / fpdf2 / Pillow），不得 import 平台其它模块：
它在独立进程里跑，导入 config / db 会把服务端的配置与数据库连接带进文档渲染进程。

版式：docx / PDF 按 GB/T 9704 口径——仿宋三号正文 / 黑体·楷体分级标题 / 固定 28 磅行距 /
首行缩进 2 字符 / 公文页边距 / 页码；加粗真渲染；中文序号（一、/（一）/1.）升级对应标题级；
表格全框线 + 表头灰底加粗五号宋体。
"""
import json, os, re, sys
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

params = json.loads(sys.stdin.read())
job_id, job_type, input_name, owner = (
    params["job_id"], params["job_type"], params["input_name"],
    params["owner"])
job_names = params["job_names"]
extra = params.get("extra") or {}
WM = bool(extra.get("wm", True))   # D139 操作人水印开关（默认带；策略由 sandbox.resolve_wm 解析）
_today = __import__("datetime").date.today()
safe_name = os.path.splitext(os.path.basename(input_name))[0] or "产物"

# ---------- 公文版式常量（GB/T 9704 口径，D70） ----------
F_TITLE, F_H1, F_H2, F_H3, F_BODY, F_TBL = "宋体", "黑体", "楷体", "仿宋", "仿宋", "宋体"
ASCII_FONT = "Times New Roman"          # 公文数字/西文
SZ_TITLE, SZ_BODY, SZ_TBL, SZ_PAGE = 22, 16, 10.5, 14      # 二号 / 三号 / 五号 / 四号
LINE_PT = 28                            # 正文固定行距（三号字 28 磅）
INDENT2 = str(int(SZ_BODY * 2 * 20))    # 首行缩进 2 字符兜底值（twips）
ACCENT = ""                             # F-A 样式包（D97）：标题/表头强调色（空=默认黑）
HEAD_FILL = "D9D9D9"                    # F-A 样式包：表头底色
SZ_H1 = SZ_H2 = SZ_BODY                 # F-A v2（D141）：一/二级标题字号（默认与正文同号 = 公文口径）
TITLE_RULE = ""                         # F-A v2：文头下分隔线色（空=不画）
H1_FILL = ""                            # F-A v2：一级标题底色（空=不铺）
FACE_HEAD = FACE_BODY = "sans"          # F-A v2：PDF 字体面 sans=NotoSansSC / serif=NotoSerifSC

_CN_H1 = re.compile(r"^[一二三四五六七八九十]{1,3}、")
_CN_H2 = re.compile(r"^（[一二三四五六七八九十]{1,3}）")
_CN_H3 = re.compile(r"^（\d{1,2}）")
_NUM = re.compile(r"^\d+[.、]\s*")


def _md(s):
    """去 Markdown 记号（加粗/斜体/行内代码），用于取纯文本的场景。"""
    s = s.replace("**", "")
    s = re.sub(r"`([^`]+)`", r"\1", s)
    return re.sub(r"\*([^*]+)\*", r"\1", s)


def _add_runs(p, text, bold=False):
    """把 **加粗** 渲染成真正的粗体 run（D70：此前标记被直接剥掉，强调全丢）。"""
    runs = []
    for part in re.split(r"(\*\*.+?\*\*)", text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) >= 4:
            r = p.add_run(_md(part[2:-2]))
            r.bold = True
        else:
            r = p.add_run(_md(part))
            if bold:
                r.bold = True
        runs.append(r)
    return runs


def _run_ea(r, ea):
    """run 级中西文分设：中文 eastAsia=ea，西文 Times New Roman。"""
    r.font.name = ASCII_FONT
    r._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), ea)


def _style_ea(st, ea):
    st.font.name = ASCII_FONT
    st.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), ea)


def _gw_para(p, indent=True, line=None, before=None):
    """公文段落格式：固定行距 + 首行缩进 2 字符（firstLineChars，随字号自适应）。
    line 默认改 None 运行时取 LINE_PT——F-A 样式包在 dispatch 前重绑常量，
    def 默认参数在定义期求值会吃掉覆盖（D97）。"""
    pf = p.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    pf.line_spacing = Pt(LINE_PT if line is None else line)
    if before is not None:
        pf.space_before = Pt(before)
    if indent:
        ind = p._p.get_or_add_pPr().get_or_add_ind()
        ind.set(qn("w:firstLineChars"), "200")
        ind.set(qn("w:firstLine"), INDENT2)
    return p


def _shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), fill)
    tcPr.append(shd)


# 段落级 pPr 子元素 schema 顺序：pBdr 在 shd/tabs/spacing/ind/jc 之前，shd 在 tabs/spacing… 之前
_PBDR_SUCCESSORS = ("w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap",
                    "w:overflowPunct", "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi",
                    "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing",
                    "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection",
                    "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle",
                    "w:rPr", "w:sectPr", "w:pPrChange")


def _para_fill(pPr, fill):
    """段落底色（F-A v2 一级标题铺底）：w:shd 按 schema 顺序插在 spacing/ind/jc 之前。"""
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    pPr.insert_element_before(shd, *_PBDR_SUCCESSORS[1:])


def _para_bottom_rule(pPr, color):
    """段落下边框（F-A v2 文头分隔线）：w:pBdr/w:bottom 单线 1.5 磅，距文字 6 磅。"""
    pBdr = OxmlElement("w:pBdr")
    b = OxmlElement("w:bottom")
    b.set(qn("w:val"), "single")
    b.set(qn("w:sz"), "12")
    b.set(qn("w:space"), "6")
    b.set(qn("w:color"), color)
    pBdr.append(b)
    pPr.insert_element_before(pBdr, *_PBDR_SUCCESSORS)


def _page_footer(doc):
    """页脚一行排：左=操作人水印（审计要求；D139 起 wm=False 时不附加），右=页码「— N —」
    （PAGE 域自动更新）。D70 视觉评审：水印原在正文文头上方，破坏公文文头，移入页脚与页码同排。"""
    from docx.enum.text import WD_TAB_ALIGNMENT
    fp = doc.sections[0].footer.paragraphs[0]
    usable = doc.sections[0].page_width - doc.sections[0].left_margin - doc.sections[0].right_margin
    fp.paragraph_format.tab_stops.add_tab_stop(usable, WD_TAB_ALIGNMENT.RIGHT)
    fp.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
    if WM:
        r = fp.add_run(f"水印：{owner} / {_today}（操作人水印，导出自动附加）")
        r.font.size = Pt(8)
        r.italic = True
        _run_ea(r, F_TBL)
    fp.add_run("\t")
    r = fp.add_run("— ")
    _run_ea(r, F_TBL)
    r.font.size = Pt(SZ_PAGE)
    for kind in ("begin", "instr", "end"):
        r = fp.add_run()
        _run_ea(r, F_TBL)
        r.font.size = Pt(SZ_PAGE)
        if kind == "instr":
            it = OxmlElement("w:instrText")
            it.set(qn("xml:space"), "preserve")
            it.text = " PAGE "
            r._r.append(it)
        else:
            fld = OxmlElement("w:fldChar")
            fld.set(qn("w:fldCharType"), "begin" if kind == "begin" else "end")
            r._r.append(fld)
    r = fp.add_run(" —")
    _run_ea(r, F_TBL)
    r.font.size = Pt(SZ_PAGE)


def _toc(doc):
    """目录页（D71 标书制作）：「目 录」+ TOC 域（Word 打开后 F9 更新页码）+ 换页。
    域结构 begin → instrText TOC → separate → 占位提示 → end，Word/WPS 均识别。"""
    from docx.enum.text import WD_BREAK
    h = doc.add_paragraph()
    hr = h.add_run("目　录")
    hr.bold = True
    _run_ea(hr, F_H1)
    hr.font.size = Pt(SZ_BODY + 2)
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p = doc.add_paragraph()
    for kind in ("begin", "instr", "sep", "tip", "end"):
        r = p.add_run()
        if kind == "instr":
            it = OxmlElement("w:instrText")
            it.set(qn("xml:space"), "preserve")
            it.text = ' TOC \\o "1-3" \\h \\z \\u '
            r._r.append(it)
        elif kind == "tip":
            r = p.add_run("（目录域：打开文档后全选按 F9 更新页码）")
            _run_ea(r, F_TBL)
            r.font.size = Pt(9)
        else:
            fld = OxmlElement("w:fldChar")
            fld.set(qn("w:fldCharType"),
                    {"begin": "begin", "sep": "separate", "end": "end"}[kind])
            r._r.append(fld)
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def _doc_title(content, fallback):
    """文头标题：优先内容首个 markdown 标题；否则首行短句（≤30 字、非序号条目、
    不以句读结尾）。都不像标题则回退产物名（历史行为）。返回 (title, skip_first_line)。"""
    for ln in content.splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^#{1,2}\s+(.+)$", s)
        if m and not _CN_H1.match(m.group(1).strip()):
            return _md(m.group(1).strip())[:60], True
        if (len(s) <= 30 and not s.endswith(("。", "；", "，", "？", "！", "：", "."))
                and not (_CN_H1.match(s) or _CN_H2.match(s) or _CN_H3.match(s)
                         or _NUM.match(s) or s.startswith(("- ", "* ", "|", ">")))):
            return _md(s)[:60], True
        break
    return fallback, False


def render(doc, text):
    """（类）Markdown → docx：标题/列表/表格/段落，套公文版式。"""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        if s.startswith("|") and s.endswith("|"):          # 表格块
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = [[c.strip() for c in r.strip("|").split("|")] for r in block
                    if not set(r.replace("|", "")) <= set("-: ")]
            rows = [r for r in rows if any(c for c in r)]
            if rows:
                from docx.enum.table import WD_TABLE_ALIGNMENT
                t = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
                t.style = "Table Grid"
                t.alignment = WD_TABLE_ALIGNMENT.CENTER   # 公文表格居中
                for ri, r in enumerate(rows):
                    for ci, c in enumerate(r):
                        cell = t.rows[ri].cells[ci]
                        p = cell.paragraphs[0]
                        p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
                        for rr in _add_runs(p, c[:200], bold=(ri == 0)):
                            _run_ea(rr, F_TBL)
                            rr.font.size = Pt(SZ_TBL)
                        if ri == 0:                        # 表头：底色（F-A 样式包可覆盖）+ 加粗
                            _shade(cell, HEAD_FILL)
                sp = doc.add_paragraph()                   # 表后小间隔（半行）
                sp.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
                sp.paragraph_format.line_spacing = Pt(10)
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        s2 = re.sub(r"^>\s*", "", s)
        if m:
            p = doc.add_heading("", level=min(len(m.group(1)), 3))
            _add_runs(p, m.group(2)[:200])
            _gw_para(p, before=6)
        elif _CN_H1.match(s):                              # 一、→ 黑体一级
            p = doc.add_heading("", level=1)
            _add_runs(p, s[:200])
            _gw_para(p, before=6)
        elif _CN_H2.match(s):                              # （一）→ 楷体二级
            p = doc.add_heading("", level=2)
            _add_runs(p, s[:200])
            _gw_para(p, before=4)
        elif (_NUM.match(s) or _CN_H3.match(s)) and len(s) <= 30:
            p = doc.add_heading("", level=3)               # 1. /（1）短行 → 仿宋加粗三级
            _add_runs(p, s[:200])
            _gw_para(p)
        elif s[:2] in ("- ", "* "):
            p = doc.add_paragraph()
            _add_runs(p, "• " + s[2:][:500])
            _gw_para(p)
        else:
            p = doc.add_paragraph()
            _add_runs(p, s2[:2000])
            _gw_para(p)
        i += 1


def std_doc(title):
    """公文版式空文档：版心 3.7/3.5/2.8/2.6，Normal=仿宋三号，标题分级字体，
    页眉溯源 + 二号宋体文头；水印在页脚（与页码同排，不混入正文版心）。"""
    doc = Document()
    sec = doc.sections[0]
    sec.top_margin, sec.bottom_margin = Cm(3.7), Cm(3.5)
    sec.left_margin, sec.right_margin = Cm(2.8), Cm(2.6)
    _style_ea(doc.styles["Normal"], F_BODY)
    doc.styles["Normal"].font.size = Pt(SZ_BODY)
    for name, ea, bold, sz in (("Heading 1", F_H1, False, SZ_H1),      # 黑体（自带笔重，不再加粗）
                               ("Heading 2", F_H2, True, SZ_H2),        # 楷体加粗
                               ("Heading 3", F_H3, True, SZ_BODY)):     # 仿宋加粗
        h = doc.styles[name]
        _style_ea(h, ea)
        h.font.size = Pt(sz)
        h.font.bold = bold
        h.font.color.rgb = (RGBColor.from_string(ACCENT) if ACCENT
                            else RGBColor(0, 0, 0))       # 去模板蓝；F-A 样式包强调色
        # 公文连续排版：去默认模板的 keepNext/keepLines——否则标题链式绑定分页，
        # 一段放不下整链就整链推下页，页尾留大片空白（D70 视觉评审实锤）
        h.paragraph_format.keep_with_next = False
        h.paragraph_format.keep_together = False
        if name == "Heading 1" and H1_FILL:                      # F-A v2：一级标题铺底色（科技蓝）
            _para_fill(h.element.get_or_add_pPr(), H1_FILL)
    h = doc.sections[0].header.paragraphs[0]
    h.text = "瀚海明微 · 自动生成"
    h.runs[0].font.size = Pt(9)
    _run_ea(h.runs[0], F_TBL)
    t = doc.add_paragraph()
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tr = t.add_run(_md(title)[:60])
    tr.bold = True
    _run_ea(tr, F_TITLE)
    tr.font.size = Pt(SZ_TITLE)
    if ACCENT:                                            # F-A 样式包：文头标题强调色
        tr.font.color.rgb = RGBColor.from_string(ACCENT)
    pf = t.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    pf.line_spacing = Pt(33)
    pf.space_after = Pt(16)
    if TITLE_RULE:                                           # F-A v2：文头下分隔线（科技蓝/深蓝/黑白）
        _para_bottom_rule(t._p.get_or_add_pPr(), TITLE_RULE)
        pf.space_after = Pt(10)
    _page_footer(doc)
    return doc


def _chart_slide(prs, ch, set_font, wm):
    """F-A⑤（D97）：原生图表页——chart XML 真对象（查看端可编辑数据），非贴图。
    set_font / wm 由 render_ppt 传入（那里的字体与水印助手）。2026-11-25：这两个名字此前在本函数里
    直接按内层函数名调用——模块级函数看不到别的函数的局部定义，每次都 NameError，被调用处的
    「单图失败跳过」吞掉，图表页从功能上线起就没生成过；本文件外提成真正的模块后才被静态检查查出。"""
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Emu as _E
    kind = {"bar": XL_CHART_TYPE.COLUMN_CLUSTERED,
            "line": XL_CHART_TYPE.LINE_MARKERS,
            "pie": XL_CHART_TYPE.PIE}.get(str(ch.get("type", "bar")).lower(),
                                          XL_CHART_TYPE.COLUMN_CLUSTERED)
    cats = [str(c)[:40] for c in (ch.get("categories") or [])][:60]
    cd = CategoryChartData()
    cd.categories = cats
    for s in (ch.get("series") or [])[:6]:
        vals = []
        for v in (s.get("values") or [])[:60]:
            try:
                vals.append(round(float(v), 4))
            except (TypeError, ValueError):
                vals.append(0)
        cd.add_series(str(s.get("name") or "系列")[:30], vals)
    sl = prs.slides.add_slide(prs.slide_layouts[5])   # 空白版式
    box = sl.shapes.add_textbox(_E(600000), _E(350000), _E(11000000), _E(700000))
    r = box.text_frame.paragraphs[0].add_run()
    r.text = str(ch.get("title") or "图表")[:40]
    set_font(r, 24, bold=True, color=ACCENT or None)
    sl.shapes.add_chart(kind, _E(600000), _E(1150000), _E(11000000), _E(4900000), cd)
    if ch.get("note"):
        nb = sl.shapes.add_textbox(_E(600000), _E(6150000), _E(11000000), _E(400000))
        nr = nb.text_frame.paragraphs[0].add_run()
        nr.text = str(ch.get("note"))[:120]
        set_font(nr, 10, gray=True)
    wm(sl)


def render_ppt(title, content, owner, charts=None):
    """对话回答 → PPT（D81 能力面板 PPT 制作）：16:9、标题页+内容页（按 #/中文序号
    切分）、每页右下角操作人水印；charts（F-A⑤）追加原生图表页。python-pptx 惰性导入。"""
    from pptx import Presentation
    from pptx.util import Emu, Pt as PPt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)   # 16:9

    def _set_font(run, size, bold=False, gray=False, color=None):
        from pptx.dml.color import RGBColor
        from pptx.oxml.ns import qn
        run.font.size = PPt(size)
        run.font.bold = bold
        run.font.color.rgb = (RGBColor(0x90, 0x90, 0x90) if gray
                              else RGBColor.from_string(color or "262626"))
        run.font.name = "Noto Sans SC"          # 自托管思源黑体（查看端缺失时回退系统字体）
        rPr = run._r.get_or_add_rPr()
        ea = rPr.find(qn("a:ea"))
        if ea is None:
            ea = rPr.makeelement(qn("a:ea"), {})
            rPr.append(ea)
        ea.set("typeface", "Noto Sans SC")

    import datetime as _dt
    _mark = f"内部 · {owner} · {_dt.date.today().isoformat()} · 瀚海明微"

    def _wm(slide):
        if not WM:                     # D139：无水印产物不加角标
            return
        from pptx.util import Emu as _E
        box = slide.shapes.add_textbox(_E(7600000), _E(6500000), _E(4400000), _E(300000))
        p = box.text_frame.paragraphs[0]
        p.alignment = 2                            # 右对齐
        _set_font(p.add_run(), 10, gray=True)
        p.runs[0].text = _mark

    # 标题页
    s0 = prs.slides.add_slide(prs.slide_layouts[0])
    _set_font(s0.placeholders[0].text_frame.paragraphs[0].add_run(), 36, bold=True,
              color=ACCENT or None)
    s0.placeholders[0].text_frame.paragraphs[0].runs[0].text = title[:40] or "瀚海明微"
    if len(s0.placeholders) > 1:
        _set_font(s0.placeholders[1].text_frame.paragraphs[0].add_run(), 16, gray=True)
        s0.placeholders[1].text_frame.paragraphs[0].runs[0].text = _mark if WM else "瀚海明微"
    _wm(s0)

    # 正文切分：#/##/### 或既有中文序号正则（_CN_H1/H2/H3、_NUM）起 section
    # 2026-11-30（D139 单测实锤）：此前当前 section 只在遇到下一个标题时才入列，而且入列的是
    # 新建的空 section——首章节永远丢失；全篇只有一个「一、…」章节时正文全丢、渲染成
    # 「概述（无正文内容）」。改为每个 section 建出来就入列，正文往同一个对象里追加。
    secs, cur = [], ["概述", []]
    secs.append(cur)
    for ln in (content or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        m = s.lstrip("#").strip()
        if s.startswith("#") and m:
            cur = [m[:40], []]
            secs.append(cur)
        elif _CN_H1.match(s) or _CN_H2.match(s) or ((_NUM.match(s) or _CN_H3.match(s))
                                                     and len(s) <= 30):
            cur = [s[:40], []]
            secs.append(cur)
        else:
            cur[1].append(s.lstrip("-* ").lstrip("0123456789.、")[:80])
    if not any(b for _, b in secs):
        secs = [["概述", ["（无正文内容）"]]]

    for sec_title, bullets in [s for s in secs if s[1]]:
        chunks = [bullets[i:i + 7] for i in range(0, len(bullets), 7)]
        for ci, chunk in enumerate(chunks):
            sl = prs.slides.add_slide(prs.slide_layouts[1])
            _set_font(sl.placeholders[0].text_frame.paragraphs[0].add_run(), 30, bold=True,
                      color=ACCENT or None)
            sl.placeholders[0].text_frame.paragraphs[0].runs[0].text = (
                sec_title + ("（续）" if ci else ""))
            tf = sl.placeholders[1].text_frame
            for bi, b in enumerate(chunk):
                p = tf.paragraphs[0] if bi == 0 else tf.add_paragraph()
                _set_font(p.add_run(), 18)
                p.runs[0].text = b
            _wm(sl)
    for ch in (charts or []):                 # F-A⑤：原生图表页（可编辑 chart 对象）
        try:
            _chart_slide(prs, ch, _set_font, _wm)     # 单图失败不炸整个产物（错误页跳过）
        except Exception:
            continue
    out = f"job{job_id}_{safe_name}.pptx"
    prs.save(out)
    return out


def render_pdf(title, content):
    """把（类）Markdown 文本渲染成 PDF——fpdf2 + 自托管思源黑体（SIL OFL），
    与 docx 同口径（D70 公文版式）：公文页边距/二号居中文头/三号正文/首行缩进/
    表头灰底/页码；黑体面为思源黑体单一字重，样式包可指定衬线面（NotoSerifSC）与
    标题字号 / 文头分隔线 / 一级标题底色（F-A v2，D141）。"""
    from fpdf import FPDF, FontFace

    class P(FPDF):
        def header(self):
            self.set_font("noto", "", 9)
            self.set_text_color(150)
            self.cell(0, 6, "瀚海明微 · 自动生成", align="C")
            self.ln(6)
            if WM:                       # D139：对角水印只在带水印时画
                # 对角水印先画、正文后画：正文压在水印上，留白处可见
                with self.rotation(45, x=self.w / 2, y=self.h / 2):
                    self.set_font_size(24)
                    self.set_text_color(226, 226, 226)
                    self.text(self.w / 2 - 70, self.h / 2 - 50, f"{owner} / {_today}")
                    self.text(self.w / 2 - 70, self.h / 2 + 30, f"{owner} / {_today}")
                self.set_text_color(0)

        def footer(self):
            self.set_y(-13)
            self.set_font("noto", "", 8)
            self.set_text_color(150)
            if WM:
                epw = self.epw
                self.cell(epw - 22, 5, f"水印：{owner} / {_today}（操作人水印，导出自动附加）",
                          align="C")
            self.set_font_size(10)
            self.cell(0, 5, f"— {self.page_no()} —", align="R")

    if not params.get("font"):
        raise RuntimeError("PDF 字体缺失：未找到 NotoSansSC-VF.ttf（static/fonts）")
    pdf = P(format="A4")
    pdf.set_margins(28, 37, 26)                            # 公文版心：左 2.8 / 上 3.7 / 右 2.6 cm
    pdf.set_auto_page_break(True, margin=35)               # 下 3.5 cm
    pdf.add_font("noto", "", params["font"])
    pdf.add_font("noto", "B", params["font"])   # 表头强调用同字体（无独立粗体，视觉同重）
    # F-A v2（D141）：衬线字体面（宋体/仿宋/楷体类正文）——同目录 NotoSerifSC-VF.ttf，缺文件退黑体面。
    # D150：只在样式真的用到衬线面时才加载——这个 25MB 的可变字体解析一遍要上百 MB 提交内存，
    # 而沙箱按「提交内存」限额；默认公文版式（黑体文头 + 黑体正文）用不上它
    _serif = os.path.join(os.path.dirname(params["font"]), "NotoSerifSC-VF.ttf")
    _want_serif = FACE_HEAD == "serif" or FACE_BODY == "serif"
    _has_serif = _want_serif and os.path.isfile(_serif)
    if _has_serif:
        pdf.add_font("serif", "", _serif)
        pdf.add_font("serif", "B", _serif)
    face_h = "serif" if (FACE_HEAD == "serif" and _has_serif) else "noto"
    face_b = "serif" if (FACE_BODY == "serif" and _has_serif) else "noto"
    pdf.add_page()
    pdf.set_font(face_h, "", SZ_TITLE)                      # 二号文头，居中
    if ACCENT:                                            # F-A 样式包：文头强调色
        pdf.set_text_color(*_rgb(ACCENT))
    pdf.multi_cell(pdf.epw, 11, _md(title)[:60], align="C")
    if ACCENT:
        pdf.set_text_color(0)
    if TITLE_RULE:                                          # F-A v2：文头下分隔线
        pdf.ln(2)
        pdf.set_draw_color(*_rgb(TITLE_RULE))
        pdf.set_line_width(0.8)
        pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + pdf.epw, pdf.get_y())
        pdf.ln(6)
    pdf.ln(4)
    pdf.set_font(face_b, "", SZ_BODY)                       # 三号正文
    indent2 = pdf.get_string_width("重重")                 # 首行缩进 2 字符（块缩进近似）
    body_h = LINE_PT * 0.3528                              # 28 磅固定行距 → mm
    lines = content.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            pdf.ln(4)
            i += 1
            continue
        if s.startswith("|") and s.endswith("|"):          # 表格块（与 render 同解析）
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = [[_md(c)[:200] for c in r.strip("|").split("|")] for r in block
                    if not set(r.replace("|", "")) <= set("-: ")]
            rows = [r for r in rows if any(c for c in r)]
            if rows:
                ncol = max(len(r) for r in rows)
                # F-A⑥（D99）：列宽自适应——按各列平均内容长比例分版心（防窄列挤爆换行）
                _raw = [max(6.0, sum(min(len(r[ci]) if ci < len(r) else 0, 60)
                                     for r in rows) / max(len(rows), 1))
                        for ci in range(ncol)]
                _tot = sum(_raw) or 1.0
                _widths = [pdf.epw * 0.98 * w / _tot for w in _raw]
                pdf.set_font(face_b, "", SZ_TBL)
                with pdf.table(line_height=6, padding=1, col_widths=_widths,
                               headings_style=FontFace(emphasis="BOLD",
                                                       fill_color=_rgb(HEAD_FILL))) as tb:
                    for r in rows:
                        row = tb.row()
                        for ci in range(ncol):
                            row.cell(r[ci] if ci < len(r) else "")
                pdf.set_font(face_b, "", SZ_BODY)
            pdf.ln(3)
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        s2 = _md(re.sub(r"^>\s*", "", s))
        # F-A v2（D141）：标题分级——与 docx render 同一套识别（# / 一、/（一）/1.）。
        # 此前 PDF 直出标题与正文同字号同字重，只多留 1mm，整页平铺看不出层级
        lvl = 0
        if m:
            lvl = min(len(m.group(1)), 3)
        elif _CN_H1.match(s):
            lvl = 1
        elif _CN_H2.match(s):
            lvl = 2
        elif (_NUM.match(s) or _CN_H3.match(s)) and len(s) <= 30:
            lvl = 3
        if lvl:
            pdf.ln(1.5)
            pdf.set_font(face_h if lvl == 1 else face_b, "",
                         SZ_H1 if lvl == 1 else SZ_H2 if lvl == 2 else SZ_BODY)
            if ACCENT and lvl <= 2:
                pdf.set_text_color(*_rgb(ACCENT))
            if H1_FILL and lvl == 1:
                pdf.set_fill_color(*_rgb(H1_FILL))
            pdf.set_x(pdf.l_margin + indent2)
            # 按字符换行（D141）：fpdf2 默认按「词」换行，无空格的长中文段被当成一个词、
            # 两端对齐时把稀有的几个空格拉成大空隙；CHAR 模式在行尾最后一个能放下的字符处断行
            pdf.multi_cell(0, body_h, (_md(m.group(2)) if m else _md(s))[:200],
                           fill=bool(H1_FILL) and lvl == 1, wrapmode="CHAR")
            if ACCENT and lvl <= 2:
                pdf.set_text_color(0)
            pdf.ln(1.5)
            pdf.set_font(face_b, "", SZ_BODY)
            i += 1
            continue
        pdf.set_x(pdf.l_margin + indent2)                  # 首行缩进（段落块整体缩进）
        pdf.multi_cell(0, body_h, s2[:2000], wrapmode="CHAR")   # D141：正文同上，按字符换行
        pdf.ln(1.5)
        i += 1
    out = f"job{job_id}_{safe_name}.pdf"
    pdf.output(out)
    return out


def render_xls(title, content, owner):
    """对话回答 → Excel（D86）：Markdown 表格块逐表成工作表（就近 # 标题命名），
    无表格时把要点行落成「序号/内容」两列清单；表头灰底加粗 + 冻结首行 +
    页脚操作人水印（与 docx/pdf/pptx 同口径的留痕）。openpyxl 惰性导入。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    _bold = Font(bold=True, color=ACCENT or "000000")
    _fill = PatternFill("solid", fgColor=HEAD_FILL)
    _used_titles: set = set()

    def _sheet_name(raw, seq):
        t = re.sub(r"[\[\]:*?/\\]", " ", (raw or "").strip())[:28] or f"表{seq}"
        k, n = t, 1
        while k in _used_titles:
            n += 1
            k = f"{t[:26]}_{n}"
        _used_titles.add(k)
        return k

    def _wm(ws):
        if not WM:                     # D139：无水印产物不写操作人页脚
            return
        ws.oddFooter.center.text = f"操作人：{owner} · {_today} · 瀚海明微"
        ws.oddFooter.center.size = 8

    def _head(ws):
        for c in ws[1]:
            c.font = _bold
            c.fill = _fill
            c.alignment = Alignment(vertical="center")
        ws.freeze_panes = "A2"

    lines = (content or "").splitlines()
    sheets, outline, cur_title = [], [], (title or "内容").strip()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        m = re.match(r"^#{1,6}\s+(.*)$", s)
        if m:
            cur_title = _md(m.group(1)).strip() or cur_title
            i += 1
            continue
        if s.startswith("|") and s.endswith("|"):
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = [[_md(c).strip()[:200] for c in r.strip("|").split("|")] for r in block
                    if not set(r.replace("|", "")) <= set("-: ")]   # 与 docx/pdf 同解析：跳过分隔行
            rows = [r for r in rows if any(c for c in r)]
            if rows:
                sheets.append((cur_title, rows))
            continue
        if s and not s.startswith("---"):
            outline.append(_md(s.lstrip("-* ").lstrip("0123456789.、"))[:200])
        i += 1
    if sheets:
        for si, (name, rows) in enumerate(sheets):
            ws = wb.active if si == 0 else wb.create_sheet()
            ws.title = _sheet_name(name, si + 1)
            for r in rows:
                ws.append(r)
            _head(ws)
            for col in ws.columns:            # 列宽按内容自适应（前 50 行封顶），中文≈1.6 字符宽
                w = max((len(str(c.value or "")) for c in col[:50]), default=4)
                ws.column_dimensions[col[0].column_letter].width = min(max(w * 1.6, 8), 48)
            _wm(ws)
    else:                                      # 回答里没有表格：要点落两列清单，保证总有产物
        ws = wb.active
        ws.title = _sheet_name(title or "清单", 1)
        ws.append(["序号", "内容"])
        for n, t in enumerate(outline[:500], 1):
            ws.append([n, t])
        _head(ws)
        ws.column_dimensions["B"].width = 80
        _wm(ws)
    out = f"job{job_id}_{safe_name}.xlsx"
    wb.save(out)
    return out


# ---------- F-A 样式包（D97）：服务端注册表解析成具体值经 extra.style 下发 ----------
# 默认包 gov-red 参数为空 → 上方常量即最终值（纯重构：不传样式行为与 D70 版一致）。
# 注意：本块必须位于 dispatch 之前——函数体在调用期读全局名，重绑即生效；
# 唯一例外 _gw_para 的 line 默认值已改为 None 运行时取值（定义期求值会吃掉覆盖）。
_sty = extra.get("style") or {}


def _rgb(h6):
    return tuple(int(h6[i:i + 2], 16) for i in (0, 2, 4))


if _sty:
    F_TITLE = _sty.get("font_title", F_TITLE)
    F_H1 = _sty.get("font_h1", F_H1)
    F_H2 = _sty.get("font_h2", F_H2)
    F_H3 = _sty.get("font_h3", F_H3)
    F_BODY = _sty.get("font_body", F_BODY)
    F_TBL = _sty.get("font_tbl", F_TBL)
    SZ_TITLE = float(_sty.get("sz_title", SZ_TITLE))
    SZ_BODY = float(_sty.get("sz_body", SZ_BODY))
    SZ_TBL = float(_sty.get("sz_tbl", SZ_TBL))
    SZ_PAGE = float(_sty.get("sz_page", SZ_PAGE))
    LINE_PT = float(_sty.get("line_pt", LINE_PT))
    INDENT2 = str(int(SZ_BODY * 2 * 20))
    ACCENT = str(_sty.get("accent") or "")
    HEAD_FILL = str(_sty.get("head_fill") or "D9D9D9")
    SZ_H1 = float(_sty.get("sz_h1", SZ_BODY))
    SZ_H2 = float(_sty.get("sz_h2", SZ_BODY))
    TITLE_RULE = str(_sty.get("title_rule") or "")       # F-A v2（D141）
    H1_FILL = str(_sty.get("h1_fill") or "")
    FACE_HEAD = str(_sty.get("pdf_face_head") or "sans")
    FACE_BODY = str(_sty.get("pdf_face_body") or "sans")

if job_type == "chatppt":
    out = render_ppt(input_name[:40], extra.get("content", ""), owner,
                     charts=extra.get("charts"))
elif job_type == "chatxls":
    out = render_xls(input_name[:40], extra.get("content", ""), owner)
elif job_type == "chatdoc":
    content = extra.get("content", "")
    title, skip = _doc_title(content, safe_name)
    if skip:                                               # 文头行不重复出现在正文
        content = "\n".join(content.splitlines()[1:])
    if extra.get("fmt") == "pdf":
        out = render_pdf(title, content)
    else:
        doc = std_doc(title)
        if extra.get("toc"):      # D71 标书制作：文头后目录域 + 换页再进正文
            _toc(doc)
        render(doc, content)
        out = f"job{job_id}_{safe_name}.docx"
        doc.save(out)
else:
    doc = std_doc(f"{job_names[job_type]} · {safe_name}")
    body = {
        "fill": "模板填充产物：{{季度}}/{{部门}} 占位符已替换（演示数据）。",
        "watermark": "水印标产物：打印与预览均携带操作人水印。",
        "convert": "格式转换产物（docx 源）；PDF 产物由对话「导出 PDF」直接生成（fpdf2）。",
        "bidcheck": "偏离表：要求 12 项 / 响应 11 项 / 偏离 1 项（演示）。",
    }[job_type]
    doc.add_paragraph(body)
    t = doc.add_table(rows=2, cols=3)
    for i, v in enumerate(["项目", "结果", "说明"]):
        t.rows[0].cells[i].text = v
    t.rows[1].cells[0].text = job_names[job_type]
    t.rows[1].cells[1].text = "完成"
    t.rows[1].cells[2].text = "沙箱内生成 · 已审计"
    out = f"job{job_id}_{safe_name}.docx"
    doc.save(out)
print(out)  # stdout 回传产物文件名（父进程校验后搬走）
