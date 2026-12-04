"""沙箱 worker（子进程执行体，D70 公文版式）：stdin 传入任务参数 JSON，产物写到 cwd（临时目录），stdout 回传产物文件名。

由 sandbox._run_job 以「python -P <本文件路径>」拉起（D153 起不再经 -c 传源码：Windows 命令行有 32767 字符上限；
-P 不把脚本目录放进 import 路径，程序包目录同样不会进 worker 的 import 路径）。
本文件只依赖标准库与文档库（python-docx / fpdf2 / Pillow），不得 import 平台其它模块：
它在独立进程里跑，导入 config / db 会把服务端的配置与数据库连接带进文档渲染进程。

版式：docx / PDF 按 GB/T 9704 口径——仿宋三号正文 / 黑体·楷体分级标题 / 固定 28 磅行距 /
首行缩进 2 字符 / 公文页边距 / 页码；加粗真渲染；中文序号（一、/（一）/1.）升级对应标题级；
表格全框线 + 表头灰底加粗五号宋体。
D159 三：job_type = chatspec 按规格 JSON 渲染，kind 四路分派——pptx 走 ppt_layouts，docx / pdf 走
docx_layouts，xlsx 走 xlsx_layouts（都按路径加载）；规格引擎没出成时退回上面的单次渲染器（见 _reflow）。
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


# ---------- PPT 主题与内容净化（D153） ----------
# 此前 render_ppt 只用 python-pptx 默认模板（白底 + 标题 + 项目符号），样式包对 PPT 只改一个标题色；
# 模型写的「配色建议 / 动画说明 / 视觉指令」被逐行打成项目符号、模型规划的封面页排成正文页、条目开头的
# 年份被当成序号删掉（「1997：深蓝…」→「：深蓝…」）——用户反馈「多次要改 PPT 格式都没改」。
_PPT_DEFAULT = {"bg": "FFFFFF", "title": "C00000", "accent": "C00000", "accent2": "",
                "body": "262626", "sub": "6E6E6E", "dark": False, "band": False, "font": "Noto Sans SC"}
_PPT_NOTE = re.compile(r"^(?:备注|讲者提示|演讲提示|口播|讲解|讲授)[:：]\s*(.*)$")     # 讲者提示 → 演讲者备注
# 本地 4B 把设计建议也写成「备注：建议配合深空蓝黑背景与霓虹光效…」——这是设计说明，不是讲者提示
_PPT_NOTE_DESIGN = re.compile(r"配色|底纹|背景|动画|动效|光效|发光|粒子|渐变|字体|版式|视觉|霓虹|科技感")
_PPT_DESIGN = re.compile(
    r"^(?:整体)?(?:配色|颜色|色彩|主色|强调色|底纹|背景|动画|动效|转场|视觉(?:建议|效果|基调|指令|风格|说明)?|"
    r"版式|字体|排版|设计(?:说明|规范|指令)?|风格|光效|发光|渐变|粒子|图标|配图|插图|示意图|视觉基调)"
    r"(?:建议|说明|效果|基调|风格|指令)?\s*[:：]")                           # 设计说明行：不进幻灯片
_PPT_COVER = re.compile(r"^(?:\d{1,2}\s*[\.、·]?\s*)?(?:封面|标题页|首页)(?:页)?\s*(?:[:：｜|—-]\s*(.*))?$")
_PPT_BULLET = re.compile(r"^(?:[-*•·▪–—]+\s+|\d{1,2}[.、)）]\s*|[（(]\d{1,2}[)）]\s*)")   # 两位以内的序号才是序号
_PPT_NUM = re.compile(r"^\d{1,2}\s*(?:[\.、·]\s*)?(?=\s|[\u4e00-\u9fff])")           # 页标题开头的「01 」/「01 · 」（不碰「3D 打印」「2024 年」）
_PPT_EMOJI = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")
# 「视觉基调（全篇）」这类设计说明小标题：其后到空行为止的条目都是设计描述
_PPT_DESIGN_HEAD = re.compile(
    r"^[-*•·\s]*(?:整体)?(?:配色|颜色|色彩|视觉|风格|版式|动画|动效|主色|基调|字体|排版|光效|"
    r"设计说明|设计规范|设计指令)[^：:，。]{0,14}$")
# 模型对用户说的说明（「以下按 PPT 结构组织，采用您偏好的…风格」）：不是幻灯片内容
_PPT_CHATTER = re.compile(r"以下|下面|如下|已按|已根据|按您|采用您|遵循您|请您|您可以|您可以复制|升级版|设计稿")
_PPT_BLANK = re.compile(r"^[\s_＿×xX※*·•—\-–（）()【】\[\]「」“”\"'、，,。.]*$")     # 「____」「××」这类占位不算内容


def _ppt_clean(s):
    """一行文字 → 幻灯片上的纯文本：去 Markdown 记号、表情符号、引用符、列表符。"""
    s = _md(_PPT_EMOJI.sub("", s)).strip()
    s = re.sub(r"^(?:>\s?)+", "", s).strip()
    return _PPT_BULLET.sub("", s).strip()


def _ppt_split(lines):
    """一段正文 → (要点, 讲者备注, 表格块)。设计说明行与小标题块丢弃；代码块（ASCII 示意图）整块丢弃。"""
    bullets, notes, tables, tbl, fence, design = [], [], [], [], False, False
    for raw in lines:
        s = raw.strip()
        if not s:
            design = False
            continue
        if s.startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        t0 = _PPT_EMOJI.sub("", _md(s))
        if design and (s.startswith(("-", "*", "•")) or len(t0) <= 60):
            continue                        # 设计说明块里的条目
        design = False
        m = _PPT_NOTE.match(t0.lstrip(">*- ").strip())
        if m:
            if m.group(1).strip() and not _PPT_NOTE_DESIGN.search(m.group(1)):
                notes.append(m.group(1).strip()[:200])
            continue
        if _PPT_DESIGN.match(t0.lstrip(">*- ").strip()):
            continue
        if len(t0) <= 24 and _PPT_DESIGN_HEAD.match(t0):
            design = True
            continue
        if len(t0) > 12 and _PPT_CHATTER.search(t0) and re.search(
                r"风格|版式|动画|PPT|ppt|演示|视觉|设计|复制|升级", t0):
            continue
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if cells and not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                tbl.append(cells)
            continue
        if tbl:
            tables.append(tbl)
            tbl = []
        t = re.sub(r"\s*[｜|「」]\s*", " ", _ppt_clean(s)).strip()
        if not t or re.fullmatch(r"[-—–=·\s]{3,}", t):
            continue
        if s.startswith("#"):
            t = _ppt_clean(s.lstrip("#"))
        if t:
            bullets.append(t[:90])
    if tbl:
        tables.append(tbl)
    return bullets, notes, tables


def _chart_slide(prs, ch, set_font, wm, th=None):
    """F-A⑤（D97）：原生图表页——chart XML 真对象（查看端可编辑数据），非贴图。
    set_font / wm 由 render_ppt 传入（那里的字体与水印助手）。2026-11-25：这两个名字此前在本函数里
    直接按内层函数名调用——模块级函数看不到别的函数的局部定义，每次都 NameError，被调用处的
    「单图失败跳过」吞掉，图表页从功能上线起就没生成过；本文件外提成真正的模块后才被静态检查查出。
    D153：图表页跟随 PPT 主题（标题色 / 底色；深色主题下图表区铺白底，否则坐标文字看不清）。"""
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Emu as _E
    th = th or _PPT_DEFAULT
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
    sl = prs.slides.add_slide(prs.slide_layouts[6])   # 空白版式
    sl.background.fill.solid()
    sl.background.fill.fore_color.rgb = RGBColor.from_string(th["bg"])
    box = sl.shapes.add_textbox(_E(700000), _E(430000), _E(10800000), _E(800000))
    r = box.text_frame.paragraphs[0].add_run()
    r.text = str(ch.get("title") or "图表")[:40]
    set_font(r, 26, bold=True, color=th["title"])
    gf = sl.shapes.add_chart(kind, _E(700000), _E(1400000), _E(10800000), _E(4600000), cd)
    if th.get("dark"):
        # 深色主题：图表区铺白底。python-pptx 1.0.2 的 Chart 没有 format 属性——此前写 gf.chart.format 会抛
        # AttributeError，被调用处的「单图失败跳过」吞掉，深色主题的图表页一直静默丢失。图表区格式只能按
        # c:spPr 直接写（CT_ChartSpace 的元素顺序：c:chart 之后才是 c:spPr）。
        from pptx.oxml import parse_xml as _px
        from pptx.oxml.ns import nsdecls as _nd, qn as _pqn      # 模块顶部的 qn 是 docx 的，解析不了 c: 前缀
        _csp = gf.chart._chartSpace
        if _csp.find(_pqn("c:spPr")) is None:
            _csp.find(_pqn("c:chart")).addnext(_px(
                '<c:spPr %s><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'
                % _nd("c", "a")))
    if ch.get("note"):
        nb = sl.shapes.add_textbox(_E(700000), _E(6100000), _E(10800000), _E(400000))
        nr = nb.text_frame.paragraphs[0].add_run()
        nr.text = str(ch.get("note"))[:120]
        set_font(nr, 10, color=th["sub"])
    wm(sl)
    return sl


def _ppt_transition(slide):
    """页面切换动效（淡入）：python-pptx 没有转场 API，按 PowerPoint 2010+ 自己写出的结构插入
    （mc:AlternateContent：p14 带时长 / 回退不带时长）。位置固定在 clrMapOvr 之后。"""
    from pptx.oxml import parse_xml
    from pptx.oxml.ns import qn
    el = parse_xml(
        '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
        '<mc:Choice xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main" Requires="p14">'
        '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'spd="slow" p14:dur="700"><p:fade/></p:transition></mc:Choice><mc:Fallback>'
        '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="slow">'
        '<p:fade/></p:transition></mc:Fallback></mc:AlternateContent>')
    sld = slide._element
    anchor = sld.find(qn("p:clrMapOvr"))
    if anchor is None:
        anchor = sld.find(qn("p:cSld"))
    anchor.addnext(el)


def render_ppt(title, content, owner, charts=None):
    """对话回答 → PPT（D81 能力面板 PPT 制作；D153 主题化重写）：16:9，封面 + 内容页（按 #/## 或中文序号
    切分、每页至多 6 条要点）+ 原生图表页；每页右下角操作人水印。
    版式取样式包的 ppt 主题（extra.style.ppt：底色 / 标题条 / 强调色 / 正文字色），没给按默认红头；
    模型写的「封面页」并进封面（标题 / 副标题 / 汇报人 / 日期），讲者提示（备注：）进演讲者备注，
    设计说明行不进幻灯片；extra.animate 时每页加淡入切换。python-pptx 惰性导入。"""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Emu, Pt as PPt

    th = dict(_PPT_DEFAULT)
    if isinstance(_sty.get("ppt"), dict):
        th.update(_sty["ppt"])
    animate = bool(extra.get("animate"))
    dark, band = bool(th.get("dark")), bool(th.get("band"))
    font = th.get("font") or _PPT_DEFAULT["font"]

    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)   # 16:9
    W = prs.slide_width

    def _set_font(run, size, bold=False, gray=False, color=None):
        from pptx.oxml.ns import qn
        run.font.size = PPt(size)
        run.font.bold = bold
        run.font.color.rgb = (RGBColor(0x90, 0x90, 0x90) if gray
                              else RGBColor.from_string(color or th["body"]))
        run.font.name = font               # 查看端缺失时回退系统字体
        rPr = run._r.get_or_add_rPr()
        ea = rPr.find(qn("a:ea"))
        if ea is None:
            ea = rPr.makeelement(qn("a:ea"), {})
            rPr.append(ea)
        ea.set("typeface", font)

    import datetime as _dt
    _mark = f"内部 · {owner} · {_dt.date.today().isoformat()} · 瀚海明微"

    def _wm(slide):
        if not WM:                     # D139：无水印产物不加角标
            return
        box = slide.shapes.add_textbox(Emu(7600000), Emu(6500000), Emu(4400000), Emu(300000))
        p = box.text_frame.paragraphs[0]
        p.alignment = 2                            # 右对齐
        _set_font(p.add_run(), 10, gray=True)
        p.runs[0].text = _mark

    def _bg(slide):
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor.from_string(th["bg"])

    def _rect(slide, x, y, w, h, color=None, grad=False):
        sh = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
        sh.line.fill.background()
        sh.shadow.inherit = False
        try:
            if grad and th.get("accent2"):
                sh.fill.gradient()
                stops = sh.fill.gradient_stops
                stops[0].color.rgb = RGBColor.from_string(th["accent"])
                stops[len(stops) - 1].color.rgb = RGBColor.from_string(th["accent2"])
                sh.fill.gradient_angle = 0.0
            else:
                sh.fill.solid()
                sh.fill.fore_color.rgb = RGBColor.from_string(color or th["accent"])
        except Exception:
            sh.fill.solid()
            sh.fill.fore_color.rgb = RGBColor.from_string(th["accent"])
        return sh

    def _text(slide, x, y, w, h):
        box = slide.shapes.add_textbox(x, y, w, h)
        box.text_frame.word_wrap = True
        return box.text_frame

    def _page_no(slide):
        tf = _text(slide, Emu(700000), Emu(6420000), Emu(3000000), Emu(300000))
        r = tf.paragraphs[0].add_run()
        _set_font(r, 9, color=th["sub"])
        r.text = str(len(prs.slides))

    def _new_slide(with_band=True):
        sl = prs.slides.add_slide(prs.slide_layouts[6])   # 空白版式：版面全部自己画
        _bg(sl)
        if band and with_band:
            _rect(sl, 0, 0, W, Emu(70000), grad=dark)
        if animate:
            _ppt_transition(sl)
        return sl

    def _glow(slide, x, y, d, color, alpha=14000):
        """半透明圆（深色主题的装饰）：python-pptx 没有透明度 API，给 solidFill 的颜色加 a:alpha。"""
        from pptx.oxml.ns import qn
        sh = slide.shapes.add_shape(MSO_SHAPE.OVAL, x, y, d, d)
        sh.line.fill.background()
        sh.shadow.inherit = False
        sh.fill.solid()
        sh.fill.fore_color.rgb = RGBColor.from_string(color)
        clr = sh.fill._xPr.find(qn("a:solidFill")).find(qn("a:srgbClr"))
        clr.append(clr.makeelement(qn("a:alpha"), {"val": str(alpha)}))
        return sh

    def _title(sl, text, size=26):
        tf = _text(sl, Emu(700000), Emu(430000), Emu(10800000), Emu(800000))
        r = tf.paragraphs[0].add_run()
        _set_font(r, size, bold=True, color=th["title"])
        r.text = text[:40]

    # ---- 正文切分：#/##/### 或既有中文序号正则（_CN_H1/H2/H3、_NUM）起 section；首个标题之前的行是前言 ----
    # 2026-11-30（D139 单测实锤）：此前当前 section 只在遇到下一个标题时才入列，首章节永远丢失；
    # 改为每个 section 建出来就入列，正文往同一个对象里追加。
    pre, secs, cur = [], [], None
    for ln in (content or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        m = s.lstrip("#").strip()
        if s.startswith("#") and m:
            cur = [_PPT_EMOJI.sub("", _md(m)).strip(), [], len(s) - len(s.lstrip("#"))]
            secs.append(cur)
        elif _CN_H1.match(s) or _CN_H2.match(s) or ((_NUM.match(s) or _CN_H3.match(s))
                                                     and len(s) <= 30):
            cur = [_md(s)[:40], [], 3]
            secs.append(cur)
        elif cur is None:
            pre.append(s)
        else:
            cur[1].append(s)

    # ---- 封面：模型规划的「封面页」并进封面；标题 / 副标题 / 汇报人 / 日期从封面页与前言里取 ----
    cover_title, sub, reporter, date = "", "", "", ""
    body_of = []
    for i, (t, body, _lv) in enumerate(secs):
        mt = _PPT_COVER.match(_PPT_NUM.sub("", t))
        if mt:
            cover_title = (mt.group(1) or "").strip(" 「」\"'“”")
            body_of = body
            secs.pop(i)
            break
    if secs:                               # 没写封面页时，模型常把「汇报人 / 日期」塞在第一页：挪到封面
        _keep = []
        for raw in secs[0][1]:
            t = _ppt_clean(raw)
            m = (re.search(r"(?:汇报人|主讲人|报告人|演讲人)\s*[:：]\s*([^｜|，,；;]+)", t)
                 if len(t) <= 40 and ("：" in t or ":" in t) else None)
            d = (re.search(r"(?:汇报日期|日期|时间)\s*[:：]\s*([^｜|，,；;]+)", t)
                 if len(t) <= 40 and ("：" in t or ":" in t) else None)
            if m or d:
                if m and not _PPT_BLANK.match(m.group(1)):
                    reporter = reporter or m.group(1).strip()[:30]
                if d and not _PPT_BLANK.match(d.group(1)):
                    date = date or d.group(1).strip()[:30]
                continue
            _keep.append(raw)
        secs[0][1] = _keep
    rest = []
    for raw in pre:
        t = _ppt_clean(raw)
        m = re.match(r"^(?:演示主旨|主旨|副标题|主题|标语)[:：]\s*(.+)$", t)
        if m:
            sub = sub or m.group(1).strip()[:120]
            continue
        m = re.match(r"^(?:主标题|标题)[:：]\s*(.+)$", t)
        if m:
            cover_title = cover_title or m.group(1).strip()[:40]
            continue
        m = re.match(r"^(?:汇报人|主讲人|报告人|演讲人|单位)[:：]\s*(.+)$", t)
        if m and not _PPT_BLANK.match(m.group(1)):
            reporter = reporter or re.split(r"[，,；;]", m.group(1))[0].strip()[:30]
            continue
        m = re.match(r"^(?:日期|时间)[:：]\s*(.+)$", t)
        if m and not _PPT_BLANK.match(m.group(1)):
            date = date or re.split(r"[，,；;]", m.group(1))[0].strip()[:30]
            continue
        rest.append(raw)
    cover_notes = []
    for raw in body_of:                     # 封面页里的汇报人 / 日期 / 副标题 / 开场备注
        t = _ppt_clean(raw)
        m = _PPT_NOTE.match(t)
        if m and m.group(1).strip() and not _PPT_NOTE_DESIGN.search(m.group(1)):
            cover_notes.append(m.group(1).strip()[:200])
        t = _ppt_clean(raw)
        m = re.match(r"^(?:汇报人|主讲人|报告人|演讲人|单位)[:：]\s*(.+)$", t)
        if m and not _PPT_BLANK.match(m.group(1)):
            reporter = reporter or re.split(r"[，,；;]", m.group(1))[0].strip()[:30]
        m = re.match(r"^(?:日期|时间)[:：]\s*(.+)$", t)
        if m and not _PPT_BLANK.match(m.group(1)):
            date = date or re.split(r"[，,；;]", m.group(1))[0].strip()[:30]
        m = re.match(r"^(?:副标题|主题|标语)[:：]\s*(.+)$", t)
        if m and not _PPT_BLANK.match(m.group(1)):
            sub = sub or m.group(1).strip()[:120]
    h1, h1_body = "", []
    for i, (t, body, lv) in enumerate(secs):
        if lv == 1 and t:
            h1, h1_body = t, body
            secs.pop(i)                     # 一级标题当了封面标题：它名下的正文并入前言，不再单独成页
            break
    h1 = re.sub(r"\s*[·•—-]\s*[^·•—-]*(?:演示|PPT|ppt|汇报)[^·•—-]*$", "", h1).strip()[:40]
    deck_title = cover_title or h1 or (title[:40] or "瀚海明微")
    # 前言里剩下的是要点（不是主旨 / 封面信息 / 设计说明）→ 仍出「概述」页
    pre_bullets, pre_notes, pre_tables = _ppt_split(rest + h1_body)
    if not cover_title and not h1 and len(pre_bullets) > 1 and len(pre_bullets[0]) <= 30:
        deck_title, pre_bullets = pre_bullets[0], pre_bullets[1:]   # 首行是短标题：当封面标题，不当要点

    s0 = _new_slide(with_band=False)
    if band:
        _rect(s0, 0, 0, W, Emu(130000), grad=dark)            # 顶部强调条（深色主题：青→紫渐变）
    if dark:
        _rect(s0, 0, 0, Emu(220000), prs.slide_height, grad=True)   # 左侧渐变竖条
        _glow(s0, Emu(8600000), Emu(-1400000), Emu(6200000), th["accent2"], 16000)
        _glow(s0, Emu(10100000), Emu(2600000), Emu(3600000), th["accent"], 12000)
    tf = _text(s0, Emu(950000), Emu(2050000), Emu(10300000), Emu(1300000))
    r = tf.paragraphs[0].add_run()
    _set_font(r, 40, bold=True, color=th["title"])
    r.text = deck_title[:40]
    if sub:
        tf = _text(s0, Emu(1000000), Emu(3450000), Emu(9800000), Emu(1200000))
        r = tf.paragraphs[0].add_run()
        _set_font(r, 18, color=th["sub"])
        r.text = sub
    tf = _text(s0, Emu(1000000), Emu(4850000), Emu(9800000), Emu(500000))
    r = tf.paragraphs[0].add_run()
    _set_font(r, 14, color=th["sub"])
    r.text = "  ·  ".join(x for x in (reporter, date) if x) or ("瀚海明微" if not WM else "")
    if cover_notes:
        s0.notes_slide.notes_text_frame.text = "\n".join(cover_notes)
    _wm(s0)

    def content_slides(sec_title, bullets, notes, tables):
        """要点每 6 条一页；表格块各出一页。"""
        head = _PPT_NUM.sub("", re.sub(r"\s*[｜|「」]\s*", " ", sec_title).strip()).strip()[:40] or "要点"
        for ci in range(0, len(bullets), 6):
            chunk = bullets[ci:ci + 6]
            sl = _new_slide()
            _title(sl, head + ("（续）" if ci else ""))
            _rect(sl, Emu(760000), Emu(1240000), Emu(1100000), Emu(38000),
                  color=th.get("accent2") or th["accent"], grad=dark)   # 标题下短线（商务深蓝用金色）
            longest = max((len(b) for b in chunk), default=0)
            size = 20 if (len(chunk) <= 4 and longest <= 40) else (18 if longest <= 60 else 16)
            tb = _text(sl, Emu(760000), Emu(1500000), Emu(10700000), Emu(4600000))
            for bi, b in enumerate(chunk):
                p = tb.paragraphs[0] if bi == 0 else tb.add_paragraph()
                p.space_after = PPt(10)
                p.line_spacing = 1.1
                r1 = p.add_run()
                _set_font(r1, size, color=th["accent"])
                r1.text = "▍ " if dark else "•  "
                r2 = p.add_run()
                _set_font(r2, size, color=th["body"])
                r2.text = b
            if notes:
                sl.notes_slide.notes_text_frame.text = "\n".join(notes)
            _page_no(sl)
            _wm(sl)
        for rows in tables:
            nrow, ncol = min(len(rows), 8), min(max(len(x) for x in rows), 5)
            sl = _new_slide()
            _title(sl, head + "（续）")
            gf = sl.shapes.add_table(nrow, ncol, Emu(760000), Emu(1500000), Emu(10700000),
                                     Emu(457200 * nrow))
            for ri in range(nrow):
                cells = (rows[ri] + [""] * ncol)[:ncol]
                for ci, c in enumerate(cells):
                    cell = gf.table.cell(ri, ci)
                    cell.text = _md(c)[:40]
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = RGBColor.from_string(th["accent"] if ri == 0 else th["bg"])
                    for p in cell.text_frame.paragraphs:
                        for rr in p.runs:
                            _set_font(rr, 12, bold=(ri == 0),
                                      color=(th["bg"] if not dark else "0B1020") if ri == 0 else th["body"])
            _page_no(sl)
            _wm(sl)

    if pre_bullets or pre_tables:
        content_slides("概述", pre_bullets, pre_notes, pre_tables)
    for sec_title, body, _lv in secs:
        bullets, notes, tables = _ppt_split(body)
        if bullets or tables:
            content_slides(sec_title, bullets, notes, tables)
    if len(prs.slides) == 1 and not (charts or []):
        content_slides("概述", ["（无正文内容）"], [], [])   # 正文抽不出要点：如实写一页，不出「空演示」
    for ch in (charts or []):                 # F-A⑤：原生图表页（可编辑 chart 对象）
        try:
            sl = _chart_slide(prs, ch, _set_font, _wm, th)
            _page_no(sl)
            if animate:
                _ppt_transition(sl)
        except Exception as e:
            # 单图失败不炸整个产物（错误页跳过）；但不再静默——stderr 记一行（stdout 是产物名回传通道，不能占用）
            sys.stderr.write("[sandbox_worker] WARN 图表页生成失败，已跳过：%s: %s\n"
                             % (type(e).__name__, str(e)[:160]))
            continue
    out = f"job{job_id}_{safe_name}.pptx"
    prs.save(out)
    return out


def render_pdf(title, content, note=""):
    """把（类）Markdown 文本渲染成 PDF——fpdf2 + 自托管思源黑体（SIL OFL），
    与 docx 同口径（D70 公文版式）：公文页边距/二号居中文头/三号正文/首行缩进/
    表头灰底/页码；黑体面为思源黑体单一字重，样式包可指定衬线面（NotoSerifSC）与
    标题字号 / 文头分隔线 / 一级标题底色（F-A v2，D141）。
    note：文头下的一行灰色小字说明（D159 三：按规格出 PDF 而本机没有转换组件、退回这里重排时，
    如实标「版式重排」）。"""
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
    if note:                                                # D159 三：降级说明（如「版式重排」）——小字灰色，紧跟文头
        pdf.set_font(face_b, "", 9)
        pdf.set_text_color(107, 107, 107)
        pdf.multi_cell(pdf.epw, 5, _md(note)[:300], align="L")
        pdf.set_text_color(0)
        pdf.ln(2)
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


# ---------- D159 三：按规格渲染 Word / PDF / Excel ----------
# 版式引擎在 docx_layouts.py / xlsx_layouts.py，与 ppt_layouts 一样按路径加载（不进 import 路径）。
# 可用性口径：规格引擎没出成（PDF 没有转换组件 / 引擎抛错）时不让任务失败——规格摊平成（类）Markdown，
# 退回上面对话直出的渲染器（chatdoc / chatxls 那一套）；内容还在，版式退回单次生成的样子，并在产物上如实标注。
REFLOW_NOTE = ("【版式重排】本机没有安装转换组件（LibreOffice），这份 PDF 由平台按文字重排：没有封面和目录，"
               "正文、表格与要点都在。需要完整版式，请安装转换组件后重新出稿。")


def _load_engine(name):
    """按路径加载同目录下的版式引擎：worker 以 -P 启动，包目录不在 import 路径里。"""
    import importlib.util as _ilu
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    _s = _ilu.spec_from_file_location(name, _p)
    _m = _ilu.module_from_spec(_s)
    _s.loader.exec_module(_m)
    return _m


def _spec_title(spec) -> str:
    return str(spec.get("title") or "").strip()[:40] or safe_name


_TOP_SKIP = ("title", "subtitle", "kind", "version", "meta", "pdf", "style", "toc")   # 书名行由渲染器自己排


def _bare_text(spec) -> str:
    """规格摊平的最后手段（引擎的 to_markdown 也抛错时）：把规格里所有成段的文字按出现顺序原样落成段落
    （表格逐行、要点逐条），不保证结构——回退路径上不能再抛错。"""
    out: list[str] = []
    root = spec if isinstance(spec, dict) else {}

    def _walk(node) -> None:
        if isinstance(node, dict):
            for key, val in node.items():
                if node is root and key in _TOP_SKIP:
                    continue
                if key in ("text", "heading", "title", "caption", "label", "value") and isinstance(val, str) and val.strip():
                    out.append(val.strip())
                elif key in ("items", "points") and isinstance(val, list):
                    for it in val:
                        if isinstance(it, str) and it.strip():
                            out.append("• " + it.strip())
                        else:
                            _walk(it)
                elif key == "rows" and isinstance(val, list):
                    for row in val:
                        if isinstance(row, list) and any(c not in (None, "") for c in row):
                            out.append(" | ".join("" if c is None else str(c) for c in row))
                elif isinstance(val, (dict, list)):
                    _walk(val)
        elif isinstance(node, list):
            for it in node:
                if isinstance(it, str) and it.strip():
                    out.append("• " + it.strip())
                else:
                    _walk(it)
    _walk(root)
    return "\n\n".join(out)


def _reflow(mod, spec, kind, why):
    """规格引擎没出成时的回退：Word / PDF 把规格摊平成（类）Markdown 走对话直出的渲染器；Excel 按规格的版面约定
    写最朴素的工作表（公式地址不变）。"""
    sys.stderr.write(f"[sandbox_worker] chatspec({kind}) 退回单次渲染：{why}\n")
    if kind == "xlsx":
        return render_xls_spec_plain(spec), {"engine": "reflow", "reflow": why}
    try:
        text = mod.to_markdown(spec)
    except Exception as e:  # noqa: BLE001 —— 摊平也出错（规格形状太离谱）：只把文字捞出来
        sys.stderr.write(f"[sandbox_worker] 规格摊平也出错，只保留文字：{type(e).__name__}\n")
        text = _bare_text(spec)
    if kind == "pdf":
        return render_pdf(_spec_title(spec), text, note=REFLOW_NOTE), {"engine": "fpdf2", "reflow": why}
    doc = std_doc(_spec_title(spec))
    render(doc, text)
    out = f"job{job_id}_{safe_name}.docx"
    doc.save(out)
    return out, {"engine": "reflow", "reflow": why}


def _plain_text(v) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", "" if v is None else str(v)).strip()


def render_xls_spec_plain(spec):
    """表格规格 → 最朴素的 Excel（规格引擎没出成时的回退）：版面约定不变——第 1 行表名、第 2 行表头、数据从第 3 行起、
    合计行紧接在数据之后；公式原样写成活公式（Excel / WPS 打开时计算）。没有图表和说明页。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    used: set[str] = set()
    sheets = [s for s in ((spec or {}).get("sheets") or []) if isinstance(s, dict)]
    for i, sh in enumerate(sheets):
        ws = wb.active if i == 0 else wb.create_sheet()
        base = re.sub(r"[\[\]:*?/\\]", "", _plain_text(sh.get("name")))[:28].strip("'") or f"表{i + 1}"
        name, n = base, 2
        while name.lower() in used:
            name, n = f"{base[:26]}_{n}", n + 1
        used.add(name.lower())
        ws.title = name
        cols = [c for c in (sh.get("columns") or []) if isinstance(c, dict)]
        keys = [str(c.get("key") or f"c{k + 1}") for k, c in enumerate(cols)]
        rows = [r for r in (sh.get("rows") or []) if isinstance(r, dict)]
        ws.append([_plain_text(sh.get("name"))])
        ws.append([_plain_text(c.get("title")) for c in cols])
        for row in rows:
            ws.append([row.get(k) for k in keys])
        last = 2 + len(rows)
        for tot in sh.get("totals") or []:
            if not isinstance(tot, dict):
                continue
            cells = [_plain_text(tot.get("label")) or "合计"]
            for j, key in enumerate(keys[1:], 2):
                if key in (tot.get("sum") or []):
                    letter = get_column_letter(j)
                    cells.append(f"=SUM({letter}3:{letter}{last})" if rows else None)
                else:
                    cells.append((tot.get("cells") or {}).get(key))
            ws.append(cells)
        for c in ws[2]:
            c.font = Font(bold=True, color=ACCENT or "000000")
            c.fill = PatternFill("solid", fgColor=HEAD_FILL)
        ws.freeze_panes = "A3"
        for j, key in enumerate(keys, 1):
            width = max((sum(2 if ord(ch) > 0x2E7F else 1 for ch in str(r.get(key) or "")) for r in rows), default=6)
            ws.column_dimensions[get_column_letter(j)].width = min(max(width * 1.1 + 2, 8), 42)
        if WM:
            ws.oddFooter.center.text = f"操作人：{owner} · {_today} · 瀚海明微"
            ws.oddFooter.center.size = 8
    if not sheets:
        wb.active.append([_spec_title(spec)])
    out = f"job{job_id}_{safe_name}.xlsx"
    wb.save(out)
    return out


def _audit(mod, fn, out, info):
    """渲染后读回自检（引擎的 audit_*）：问题只记日志，不让任务失败。"""
    try:
        info["audit"] = list(getattr(mod, fn)(out) or [])
    except Exception as e:  # noqa: BLE001
        info["audit"] = [f"自检没有跑完：{type(e).__name__}"]


def render_spec_doc(spec, kind, soffice):
    """文档规格 → Word（kind = docx）或 PDF（kind = pdf），返回 (产物名, 引擎返回的统计)。
    Word：给了 soffice（转换组件的路径）就先实排一遍读出目录页码，没有就按版面估算（Word / WPS 打开时更新域）。
    PDF：两遍法要靠转换组件；没有装 / 转换失败 / 超时 → 退回 fpdf2 重排（文头下标「版式重排」）。"""
    mod = _load_engine("docx_layouts")
    out = f"job{job_id}_{safe_name}.{kind}"
    try:
        if kind == "pdf":
            info = mod.render_pdf(spec, out, style_params=_sty, owner=owner, wm=WM, soffice=soffice or "")
            if info.get("engine") == "unavailable":
                return _reflow(mod, spec, kind, f"没有可用的转换组件：{info.get('reason') or '未安装'}")
        else:
            info = mod.render_spec(spec, out, style_params=_sty, owner=owner, wm=WM, soffice=soffice or "")
    except Exception as e:  # noqa: BLE001 —— 引擎自己的 bug / 规格里有它没料到的形状：退回单次渲染，不让用户空手
        return _reflow(mod, spec, kind, f"规格引擎出错 {type(e).__name__}: {str(e).strip()[:120]}")
    if kind == "docx":                    # PDF 没有 audit_pdf（页数 / 页码在 render_pdf 的返回值里）
        _audit(mod, "audit_docx", out, info)
    return out, info


def render_spec_xls(spec):
    """表格规格 → Excel（公式是活公式、原生图表），返回 (产物名, 统计)。引擎抛错时退回对话直出的 Excel。"""
    mod = _load_engine("xlsx_layouts")
    out = f"job{job_id}_{safe_name}.xlsx"
    try:
        info = mod.render_spec(spec, out, style_params=_sty, owner=owner, wm=WM)
        info["engine"] = "openpyxl"
    except Exception as e:  # noqa: BLE001
        return _reflow(mod, spec, "xlsx", f"规格引擎出错 {type(e).__name__}: {str(e).strip()[:120]}")
    _audit(mod, "audit_xlsx", out, info)
    return out, info


# ---------- D164：按源渲染（出稿子系统，job_type = docstudio）----------
# 渲染层（docstudio/render/）把「源」排成文件：Markdown + 模板 + 选项 → docx / pdf / pptx / xlsx，不连库、不调模型。
# worker 以 -P 启动、包目录不在 import 路径里，而渲染层是真正的包（render/__init__.py 靠相对导入 .base / .word 登记
# 引擎，登记表里写的也是带包名的模块路径），按路径单个加载进不来——安占位包后按包名导入（_load_render）。
# 渲染先在暂存目录里做，成了才把产物挪进工作目录（stdout 报产物名）；不成则清掉暂存目录、非 0 退出、stdout 不报产物，
# stderr 末行是给用户的中文原因（sandbox._run_job 把这一行放进失败通知），技术原因写在它前面。
DS_STAGE = "_ds_out"
DS_FAIL = "出稿失败："
DS_GENERIC = "文件没能生成，请稍后重试或换一种格式"
_DS_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')     # 文件名里放不了的字符（\ / : * ? " < > | 与控制字符）


def _ds_stem(name) -> str:
    """产物文件名里「名字」那一段：任务名去掉路径与扩展名，放不进文件名的字符换成下划线，连续的点并成一个
    （sandbox._run_job 的产物白名单不认带「..」的文件名），限 80 字。"""
    stem = _DS_BAD.sub("_", os.path.splitext(os.path.basename(str(name or "").replace("\\", "/")))[0])
    return re.sub(r"\.{2,}", ".", stem).strip(" .")[:80].rstrip(" .") or "产物"


def _load_render():
    """出稿渲染层（hanhai_server.docstudio.render）：进程里已有就用现成的；包能导入就正常导入；都不行
    （worker 以 -P 启动、包目录不在 import 路径里）给它安占位包后按包名导入——hanhai_server 只借个名字、不给搜索路径
    （db / config 这些平台模块在 worker 里照样导不进来），hanhai_server.docstudio 指向真正的 docstudio 目录。
    这样 render/__init__.py 的相对导入与登记表里的模块路径都按包名解析，各处拿到的是同一份 RenderError / RenderResult。"""
    import importlib
    import importlib.machinery
    import importlib.util
    name = "hanhai_server.docstudio.render"
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    try:
        return importlib.import_module(name)
    except ImportError:
        pass
    root_spec = importlib.machinery.ModuleSpec("hanhai_server", None, is_package=True)
    root_spec.submodule_search_locations = []         # 只借名字：平台包里的其它模块（db / config…）在 worker 里仍然导不进来
    pkg_spec = importlib.machinery.ModuleSpec("hanhai_server.docstudio", None, is_package=True)
    pkg_spec.submodule_search_locations = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "docstudio")]
    for spec in (root_spec, pkg_spec):
        sys.modules[spec.name] = importlib.util.module_from_spec(spec)     # 先登记再导入子包
    return importlib.import_module(name)


def _ds_failure(e, layer) -> str:
    """渲染失败 → 要写进 stderr 的文字：技术原因在前，末行是给用户的中文原因（单行）。"""
    cls = getattr(layer, "RenderError", None)
    if cls is not None and isinstance(e, cls):
        msg = " ".join(str(getattr(e, "message", "") or "").split()) or DS_GENERIC
        return (f"[sandbox_worker] docstudio 渲染失败：{type(e).__name__}: {str(e).strip()[:300]}"
                f"（原因：{str(getattr(e, 'reason', '') or '').strip()[:300]}）\n{DS_FAIL}{msg}\n")
    import traceback
    tb = traceback.format_exc().strip()[-1500:]      # 引擎或渲染层自己出的错：留一段栈，排障用
    return (f"[sandbox_worker] docstudio 渲染失败（引擎或渲染层自己出的错）：\n{tb}\n"
            f"{DS_FAIL}出稿没能完成（{type(e).__name__}），请稍后重试或换一种格式\n")


def _render_docstudio(source, wm, soffice=""):
    """按源渲染：返回 (True, 产物名, 统计, "")；失败返回 (False, "", {}, 要写进 stderr 的文字)。暂存目录无论成败都清掉。
    传给渲染层的是：源的标题 / 模板 / Markdown 原样；options = 源的选项 + 平台下发的 wm + 任务所有者 owner
    （水印以平台按策略解析后下发的为准，不认源里的 wm）+ 平台探测的 soffice（docx / pdf 的目录页码回填与转换
    降级要 LibreOffice；pptx / xlsx 的参数里没有这个键）；style_params 不给（样式由模板决定）。
    产物名 job<任务号>_<名字>.<格式>；引擎回报的产物必须落在暂存目录里、确实是个文件，才算成功。"""
    import shutil
    src = source if isinstance(source, dict) else {}
    fmt = str(src.get("format") or "").strip().lower()
    out = f"job{job_id}_{_ds_stem(input_name)}.{fmt}"
    stage = os.path.realpath(os.path.abspath(DS_STAGE))
    opts = src.get("options")
    layer = None
    try:
        layer = _load_render()
        os.makedirs(stage, exist_ok=True)
        res = layer.render(src.get("markdown") or "", os.path.join(stage, out), format=fmt,
                           title=str(src.get("title") or ""), template=str(src.get("template") or ""),
                           options={**(opts if isinstance(opts, dict) else {}), "wm": bool(wm), "owner": owner,
                                    **({"soffice": str(soffice)} if soffice else {})},
                           style_params=None)
        made = os.path.realpath(os.path.abspath(str(getattr(res, "path", "") or os.path.join(stage, out))))
        try:
            inside = os.path.commonpath([stage, made]) == stage
        except ValueError:                            # 不在同一个盘上：一定不在暂存目录里
            inside = False
        if not inside or not os.path.isfile(made):
            raise layer.RenderError(DS_GENERIC, reason="引擎回报成功，但暂存目录里没有产物文件")
        os.replace(made, out)                         # 成了才落到工作目录；同一个目录树内，原子改名
        pages = getattr(res, "pages", None)
        return True, out, {"format": fmt, "engine": str(getattr(res, "engine", "") or ""), "pages": pages,
                           "warnings": len(getattr(res, "warnings", None) or [])}, ""
    except Exception as e:  # noqa: BLE001 —— 渲染层的 RenderError / 引擎自己出的错 / 回报成功却没有文件，一律在这里收口
        return False, "", {}, _ds_failure(e, layer)
    finally:
        shutil.rmtree(stage, ignore_errors=True)     # 暂存目录连同引擎留下的中间文件、半截文件一起清掉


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
elif job_type == "chatspec":          # D159：按规格 JSON 渲染（版式引擎按路径加载，不进 import 路径）；三起按 kind 四路分派
    _spec = extra.get("spec") or {}
    _kind = str(extra.get("kind") or _spec.get("kind") or "pptx").strip().lower()
    if _kind == "pptx":
        _m = _load_engine("ppt_layouts")
        out = f"job{job_id}_{safe_name}.pptx"
        _info = _m.render_spec(_spec, out, theme=extra.get("theme") or "business-clean",
                               style_params=_sty, owner=owner, wm=WM, animate=bool(extra.get("animate")))
        sys.stderr.write("[sandbox_worker] chatspec %s 页 · %s · 告警 %d%s\n" % (   # 返回值只记日志，stdout 留给产物名
            _info.get("pages"), json.dumps(_info.get("layouts"), ensure_ascii=False, sort_keys=True),
            len(_info.get("warnings") or []),
            "：" + "；".join(str(w) for w in _info["warnings"][:3])[:300] if _info.get("warnings") else ""))
    elif _kind in ("docx", "pdf"):     # D159 三：文档规格 → docx_layouts（Word：目录页码；PDF：两遍法，没有转换组件退回 fpdf2）
        out, _info = render_spec_doc(_spec, _kind, str(extra.get("soffice") or ""))
        _warn = _info.get("audit") or []          # 返回值只记日志，stdout 留给产物名
        sys.stderr.write("[sandbox_worker] chatspec(%s) 引擎 %s%s · 一级标题 %s · 正文 %s 字 · 表格 %s · 页数 %s · 自检 %d%s\n" % (
            _kind, _info.get("engine"), "（" + str(_info.get("reflow")) + "）" if _info.get("reflow") else "",
            _info.get("sections"), _info.get("words"), _info.get("tables"), _info.get("pages"), len(_warn),
            "：" + "；".join(str(w) for w in _warn[:3])[:300] if _warn else ""))
    elif _kind == "xlsx":              # D159 三：表格规格 → xlsx_layouts（活公式 + 原生图表）
        out, _info = render_spec_xls(_spec)
        _warn = _info.get("audit") or []
        sys.stderr.write("[sandbox_worker] chatspec(xlsx) 引擎 %s%s · 工作表 %s · 各表行数 %s · 公式 %s · 图表 %s · 自检 %d%s\n" % (
            _info.get("engine"), "（" + str(_info.get("reflow")) + "）" if _info.get("reflow") else "",
            _info.get("sheets"), json.dumps(_info.get("rows") or [], ensure_ascii=False),
            _info.get("formulas"), _info.get("charts"), len(_warn),
            "：" + "；".join(str(w) for w in _warn[:3])[:300] if _warn else ""))
    else:
        raise RuntimeError(f"规格的 kind「{_kind}」不认识（可用：pptx / docx / pdf / xlsx）")
elif job_type == "docstudio":          # D164：按源渲染（出稿子系统）——渲染层按占位包加载；失败收口成一句中文，不留半截文件
    _ok, out, _info, _why = _render_docstudio(extra.get("source"), WM, str(extra.get("soffice") or ""))
    if not _ok and str(((extra.get("source") or {}) if isinstance(extra.get("source"), dict) else {}).get("format") or "").lower() == "pdf":
        # PDF 排版 / 转换组件在沙箱里出不了稿（Windows 受限模式下 soffice 是 worker 的孙进程，实测会闪退；
        # Linux 部署上主路径是 WeasyPrint 进程内排版，不走这里）：退回对话直出的 fpdf2 渲染器重排，
        # 文头下如实标「版式重排」，不让用户空手——与按规格出 PDF 的回退（_reflow）同一口径。
        _dsrc = extra.get("source") if isinstance(extra.get("source"), dict) else {}
        _dmd = str(_dsrc.get("markdown") or "").strip()
        if _dmd:
            try:
                out = render_pdf(str(_dsrc.get("title") or input_name or "文档"), _dmd,
                                 note=REFLOW_NOTE + "（本机的排版与转换组件没能出这份稿）")
                _ok, _info = True, {"format": "pdf", "engine": "fpdf2", "pages": None, "warnings": 1}
                sys.stderr.write("[sandbox_worker] docstudio(pdf) 退回 fpdf2 重排：{}\n".format(
                    (_why.strip().splitlines() or [""])[-1][:160]))
            except Exception as _re:  # noqa: BLE001 —— 重排也出不了：沿用原失败原因收口
                sys.stderr.write(f"[sandbox_worker] docstudio(pdf) 重排也失败：{type(_re).__name__}: {str(_re)[:160]}\n")
    if not _ok:
        sys.stderr.write(_why)         # 末行 = 给用户的中文原因（任务通知取这一行）；stdout 留给产物名，失败时不报
        sys.exit(1)
    sys.stderr.write("[sandbox_worker] docstudio(%s) 引擎 %s · 页数 %s · 告警 %d\n" % (   # 返回值只记统计，告警原文不进日志
        _info["format"], _info["engine"], _info["pages"] if _info["pages"] is not None else "-", _info["warnings"]))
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
