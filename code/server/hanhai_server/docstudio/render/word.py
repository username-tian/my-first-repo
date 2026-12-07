# -*- coding: utf-8 -*-
"""Word 引擎（D164）：规范 Markdown → pandoc（套模板 .docx）→ python-docx 后处理 → .docx。

流程
1. 过一遍 mdcheck.check（幂等；调用方没过校验也能出文件），warnings 并入结果；
2. Markdown 交给 pandoc（-f markdown-smart+east_asian_line_breaks+…：中文段内换行不当硬换行、标点原样、公式转成 Word 原生公式），
   --reference-doc=模板；需要目录时加 --toc（目录标题「目录」）。图片相对路径按 options.base_dir 解析后拷进工作目录再嵌入；
   找不到的 / 网络图片 / pandoc 不认的格式留一段占位文字并写进 warnings，不让整份失败；
3. python-docx 后处理：封面、目录（域 + 缓存条目，updateFields 让 Word / WPS 打开时更新）、页眉页脚与页码域、操作人水印、
   表格（列宽 / 边框 / 表头）、列表项不缩进、图片居中；
4. 存到工作目录，读回确认有内容后才挪到 out_path——任何异常都收口成 RenderError，不留半截文件。

options（没给按默认）
  wm        bool   是否加操作人水印（默认 True；与现有出稿同口径：写在页脚，与页码同排）
  owner     str    水印上的用户名
  cover     bool   是否带封面（默认 True）
  toc       bool   是否带目录（默认 True；正文里章节标题不足 3 个时不出目录）
  toc_depth int    目录收到几级（默认 2 = 章）
  title     str    文档标题（title 参数为空时用；再没有就取 Markdown 的第一个一级标题）
  meta      dict   封面信息：org 单位、subtitle 副标题、date 日期、presenter 汇报人、author 编制人、dept 部门、version 版本、doc_no 文号
  base_dir  str    图片相对路径的起点
  soffice   str    LibreOffice 可执行文件；给了就先实排一遍读出各章页码，回填进目录（复用 docx_layouts.to_pdf / heading_pages）
  today     str    水印与封面上的日期（YYYY-MM-DD；默认今天）
  header    str    页眉左侧的文字（默认「瀚海明微 · 自动生成」）
  pandoc    str    pandoc 可执行文件（优先于环境变量 HANHAI_PANDOC）

运行约束：本文件会跑在沙箱 worker 里，只用标准库 + python-docx；docx_layouts 按路径加载（做法同 sandbox_worker._load_engine），
不 import 平台其它模块。worker 按路径加载本文件时没有包上下文，base.py 与 mdcheck.py 同样按路径加载。
与 mdcheck 一样不写 `from __future__ import annotations`，且本文件不定义 dataclass（原因见 mdcheck 模块头）。"""
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run

try:
    from ..mdcheck import check as _check
    from ..mdcheck import outline as _outline
    from .base import RenderError, RenderResult, Renderer, register
except ImportError:      # 没有包上下文（沙箱 worker 按路径加载本文件）：base.py / mdcheck.py 也按路径加载
    def _load(name: str, path: Path):
        _s = importlib.util.spec_from_file_location(name, str(path))
        _m = importlib.util.module_from_spec(_s)
        sys.modules[name] = _m         # 先登记再执行：base.py 用了 dataclass，不登记会报 AttributeError
        _s.loader.exec_module(_m)
        return _m

    _base = _load("_docstudio_render_base", Path(__file__).resolve().parent / "base.py")
    _mc = _load("_docstudio_mdcheck", Path(__file__).resolve().parent.parent / "mdcheck.py")
    RenderError, RenderResult, Renderer, register = _base.RenderError, _base.RenderResult, _base.Renderer, _base.register
    _check, _outline = _mc.check, _mc.outline

_HERE = Path(__file__).resolve().parent                      # …/docstudio/render
_TEMPLATES = _HERE.parent / "templates" / "word"
NO_PANDOC = "本机没有安装文档转换组件 pandoc"
PANDOC_FROM = "markdown-smart+east_asian_line_breaks+strikeout+raw_attribute+tex_math_dollars+pipe_tables"
DEFAULT_TEMPLATE = "zhidu"
BRAND = "瀚海明微 · 自动生成"
TOC_TITLE = "目录"
MIN_TOC_ENTRIES = 3                                         # 章节标题不足这么多：一页纸的东西，不出目录
PROBE_MARK = "〓"                                            # 探针版正文第一个标题行末尾的记号（只出现在实排页码的中间产物里）
PANDOC_TIMEOUT = 90                                         # 秒
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp"}      # pandoc 的 docx 输出不靠外部程序就能嵌的位图格式
_DEFAULT_LOOK = {"rule": "1F3864", "tbl_pt": 10.5, "tbl_font": "宋体", "tbl_fill": "F2F2F2", "tbl_border": "A6A6A6"}
_META_ALIAS = {"org": ("org", "unit"), "subtitle": ("subtitle",), "date": ("date",), "presenter": ("presenter", "reporter", "speaker"),
               "author": ("author", "writer"), "dept": ("dept", "department"), "version": ("version",), "doc_no": ("doc_no", "docno")}
_RE_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_RE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_RE_WARN = re.compile(r"^\[WARNING\]\s*", re.M)
# OOXML 规定的子元素次序（写错次序 Word 会报文件损坏）
_TBLPR_SEQ = ("w:tblStyle", "w:tblpPr", "w:tblOverlap", "w:bidiVisual", "w:tblStyleRowBandSize", "w:tblStyleColBandSize", "w:tblW", "w:jc",
              "w:tblCellSpacing", "w:tblInd", "w:tblBorders", "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook", "w:tblCaption",
              "w:tblDescription")
_TCPR_SEQ = ("w:cnfStyle", "w:tcW", "w:gridSpan", "w:hMerge", "w:vMerge", "w:tcBorders", "w:shd", "w:noWrap", "w:tcMar",
             "w:textDirection", "w:tcFitText", "w:vAlign", "w:hideMark")
_PPR_AFTER_BDR = ("w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap", "w:overflowPunct", "w:topLinePunct",
                  "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi", "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind",
                  "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment",
                  "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange")


# ============================ 小工具 ============================

def _set(parent, tag: str, seq: tuple[str, ...], **attrs):
    """parent 下按次序放一个 <w:tag>（已有就先删掉），属性自动挂 w: 命名空间。"""
    old = parent.find(qn(tag))
    if old is not None:
        parent.remove(old)
    el = OxmlElement(tag)
    for k, v in attrs.items():
        el.set(qn("w:" + k), str(v))
    parent.insert_element_before(el, *seq[seq.index(tag) + 1:])
    return el


def _field(p, instr: str, cached: str = "") -> None:
    """简单域：begin / instrText / separate / 缓存结果 / end（Word / WPS / LibreOffice 都认）。"""
    for kind in ("begin", "instr", "separate"):
        r = p.add_run()
        if kind == "instr":
            it = OxmlElement("w:instrText")
            it.set(qn("xml:space"), "preserve")
            it.text = f" {instr} "
            r._r.append(it)
        else:
            fc = OxmlElement("w:fldChar")
            fc.set(qn("w:fldCharType"), kind)
            r._r.append(fc)
    if cached:
        p.add_run(cached)
    r = p.add_run()
    fc = OxmlElement("w:fldChar")
    fc.set(qn("w:fldCharType"), "end")
    r._r.append(fc)


def _run(p, text: str, *, size: float | None = None, bold: bool | None = None, italic: bool | None = None, color: str | None = None,
         east: str | None = None) -> object:
    """加一个 run 并显式设字体属性（页眉页脚、封面、表格里的文字不依赖样式继承，各渲染器表现一致）。"""
    r = p.add_run(text)
    if size is not None:
        r.font.size = Pt(size)
    if bold is not None:
        r.font.bold = bold
    if italic is not None:
        r.font.italic = italic
    if color:
        r.font.color.rgb = RGBColor.from_string(color)
    if east:
        rf = r._r.get_or_add_rPr().get_or_add_rFonts()
        rf.set(qn("w:eastAsia"), east)
        rf.set(qn("w:hint"), "eastAsia")
    return r


def _disp_len(text: str) -> int:
    """显示宽度：全角字符算 2。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _clean(s: object, limit: int = 0) -> str:
    """文字进文档前过一遍：控制字符去掉，首尾空白去掉，可限长。"""
    out = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\u202a-\u202e]", "", "" if s is None else str(s)).strip()
    return out[:limit] if limit and len(out) > limit else out


def _note(warnings: list[str], text: str) -> None:
    if text and text not in warnings:
        warnings.append(text)


def _bundled() -> list[str]:
    """仓库自带的 tools/pandoc/bin/pandoc：从本文件所在的目录往上找（部署后包不在仓库里也不报错，只是找不到）。"""
    exe = ".exe" if os.name == "nt" else ""
    return [str(p / "tools" / "pandoc" / "bin" / ("pandoc" + exe)) for p in _HERE.parents]


def find_pandoc(explicit: str = "") -> str:
    """pandoc 可执行文件：显式给的 / 环境变量 HANHAI_PANDOC → 仓库 tools/pandoc/bin → PATH；都没有返回空串。"""
    env = (os.environ.get("HANHAI_PANDOC") or "").strip().strip('"')
    for cand in (explicit.strip().strip('"'), env, *_bundled(), shutil.which("pandoc") or ""):
        if cand and os.path.isfile(cand):
            return cand
    return ""


# ============================ 模板与选项 ============================

def _template(template: str) -> tuple[Path, str, str]:
    """→ (模板文件, 模板 id, 给用户的提示)。template 是内置模板 id，或一个存在的 .docx 文件路径；都不算就用默认模板。"""
    name = (template or "").strip()
    if name.lower().endswith(".docx"):
        path = Path(name)
        if path.is_file():
            return path, "", ""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name) and (_TEMPLATES / f"{name}.docx").is_file():
        return _TEMPLATES / f"{name}.docx", name, ""
    fallback = _TEMPLATES / f"{DEFAULT_TEMPLATE}.docx"
    if not fallback.is_file():
        raise RenderError("Word 模板文件缺失，请联系管理员", reason=f"template not found: {fallback}")
    return fallback, DEFAULT_TEMPLATE, f"没有叫「{_clean(name, 40)}」的模板，已按默认模板出稿" if name else ""


_LOOKS: dict[str, dict] = {}


def _look(template_id: str) -> dict:
    """模板的外观参数（封面装饰线颜色、表格字号 / 字体 / 表头底色）：templates/word/look.json；缺的按默认。"""
    if not _LOOKS:
        try:
            _LOOKS.update(json.loads((_TEMPLATES / "look.json").read_text(encoding="utf-8")))
        except (OSError, ValueError, AttributeError):
            pass
    look = dict(_DEFAULT_LOOK)
    for key, val in {**(_LOOKS.get("_default") or {}), **(_LOOKS.get(template_id) or {})}.items():
        if val not in (None, ""):
            look[key] = val
    return look


def _meta(opts: dict) -> dict:
    """封面信息：认英文键与常见别名，值一律转成去过控制字符的文字。"""
    raw = opts.get("meta") if isinstance(opts.get("meta"), dict) else {}
    return {key: _clean(next((raw[n] for n in names if raw.get(n) is not None and str(raw[n]).strip()), ""), 60)
            for key, names in _META_ALIAS.items()}


def _title_line(lines: list[str]) -> int | None:
    """第一个一级标题所在的行（不算围栏代码里的）；没有返回 None。"""
    fence = None
    for i, ln in enumerate(lines):
        m = _RE_FENCE.match(ln)
        if m:
            fence = None if fence == m.group(1)[0] else (fence or m.group(1)[0])
        elif fence is None and ln.startswith("# "):
            return i
    return None


# ============================ Markdown 预处理 ============================

_ZH_TERMS = {"Abstract": "摘要", "Appendix": "附录", "Bibliography": "参考文献", "Cc": "抄送", "Chapter": "章", "Contents": "目录",
             "Encl": "附件", "Figure": "图", "Glossary": "术语表", "Index": "索引", "Listing": "代码", "ListOfFigures": "插图目录",
             "ListOfTables": "表格目录", "Page": "页", "Part": "部分", "Preface": "前言", "Proof": "证明", "References": "参考文献",
             "See": "见", "SeeAlso": "另见", "Table": "表", "To": "至"}


def _missing_image(alt: str, target: str) -> str:
    return "【图片未能插入：" + (_clean(alt, 40) or _clean(Path(urlsplit(target).path).name, 40) or "未命名图片") + "】"


def _place_image(alt: str, target: str, base_dir: str, media: Path, n: list[int], warnings: list[str]) -> str:
    """图片引用 → 占得下的就用（拷进工作目录、改成相对路径），否则留占位文字；原因写进 warnings。"""
    parts = urlsplit(target)
    if parts.scheme.lower() in ("http", "https", "ftp", "ftps"):
        _note(warnings, "离线环境不能引用网络图片，已留占位文字：" + _clean(target, 60))
        return _missing_image(alt, target)
    if parts.scheme.lower() == "data":
        return f"![{alt}]({target})"                     # 内嵌数据 pandoc 自己认得
    rel = unquote(parts.path) if len(parts.scheme) > 1 else target
    path = Path(rel)
    if not path.is_absolute():
        path = Path(base_dir or ".") / rel
    path = path.resolve()
    root = Path(base_dir or ".").resolve()
    if not path.is_relative_to(root):                    # 只认 base_dir 里的图：工作目录之外的本地引用一律不取
        _note(warnings, "图片引用不在本篇的图片目录里，已留占位文字：" + _clean(rel, 60))
        return _missing_image(alt, target)
    if not path.is_file():
        _note(warnings, "图片文件找不到，已留占位文字：" + _clean(rel, 60))
        return _missing_image(alt, target)
    ext = path.suffix.lower()
    if ext not in _IMAGE_EXT:
        _note(warnings, f"图片格式 {ext or '（无扩展名）'} 没法嵌进 Word（支持 png / jpg / gif / bmp），已留占位文字：" + _clean(rel, 60))
        return _missing_image(alt, target)
    n[0] += 1
    dst = media / f"img{n[0]}{ext}"
    shutil.copyfile(path, dst)
    return f"![{alt}]({dst.relative_to(media.parent).as_posix()})"      # pandoc 的工作目录就是 media 的上一级


def _cell_br(line: str) -> str:
    """表格行里的 <br>（行内代码里的不动）→ pandoc 的原生 openxml 行内块：写进单元格就是一个 Word 换行。
    必须包成完整的 run：裸的 <w:br/> 不在 <w:r> 里，不合 OOXML 结构，Word 会判文件损坏。"""
    return re.sub(r"`+[^`]*`+|<br\s*/?>", lambda m: m.group(0) if m.group(0).startswith("`") else "`<w:r><w:br/></w:r>`{=openxml}",
                  line, flags=re.I)


def _prepare(md: str, work: Path, base_dir: str, warnings: list[str]) -> Path:
    """写 pandoc 的输入文件：图片落盘并改写路径、表格单元格里的 <br> 换成 Word 原生换行；另备好中文题注用词的数据目录。"""
    media = work / "media"
    media.mkdir(parents=True, exist_ok=True)
    n_img = [0]
    fence = None
    lines = []
    for ln in md.split("\n"):
        m = _RE_FENCE.match(ln)
        if m:
            fence = None if fence == m.group(1)[0] else (fence or m.group(1)[0])
        elif fence is None:
            if "![" in ln:
                ln = _RE_IMAGE.sub(lambda g: _place_image(g.group(1), g.group(2), base_dir, media, n_img, warnings), ln)
            if ln.lstrip().startswith("|") and "<" in ln:
                ln = _cell_br(ln)
        lines.append(ln)
    data = work / "pandoc_data" / "translations"
    data.mkdir(parents=True, exist_ok=True)
    (data / "zh.yaml").write_text("".join(f"{k}: {v}\n" for k, v in _ZH_TERMS.items()), encoding="utf-8")
    src = work / "src.md"
    src.write_text("\n".join(lines), encoding="utf-8")
    return src


# ============================ pandoc ============================

def _pandoc(pandoc: str, work: Path, src: Path, dst: Path, tpl: Path, entries: list[tuple[int, str]], toc_depth: int,
            warnings: list[str]) -> None:
    """Markdown → .docx。pandoc 的告警（公式没转过去之类）并进 warnings；失败、超时、起不来都收口成 RenderError。"""
    cmd = [pandoc, src.name, "-f", PANDOC_FROM, "-t", "docx", "--reference-doc", str(tpl), "--data-dir", "pandoc_data",
           "-M", "lang=zh-CN"]
    if entries:
        cmd += ["--toc", f"--toc-depth={toc_depth}", "-M", f"toc-title={TOC_TITLE}", "-o", str(dst)]
    else:
        cmd += ["-o", str(dst)]
    try:
        r = subprocess.run(cmd, cwd=str(work), capture_output=True, timeout=PANDOC_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RenderError("文档转换超时，请稍后重试或换一种格式", reason=f"pandoc 超过 {PANDOC_TIMEOUT} 秒没有结束") from None
    except OSError as e:
        raise RenderError("文档转换组件启动不了，请联系管理员", reason=f"{type(e).__name__}: {e}"[:300]) from None
    if r.returncode != 0 or not dst.is_file() or dst.stat().st_size == 0:
        why = r.stderr.decode("utf-8", "replace").strip()[-300:] or f"pandoc 退出码 {r.returncode}"
        raise RenderError("文档转换组件出错了，请稍后重试或换一种格式", reason=why)
    for piece in _RE_WARN.split(r.stderr.decode("utf-8", "replace"))[1:6]:
        text = " ".join(piece.split())[:160]
        if text:
            _note(warnings, "转换提示：" + text)


# ============================ 后处理：页面 / 目录 / 封面 / 页眉页脚 ============================

def _text_width_pt(sec) -> float:
    return (sec.page_width - sec.left_margin - sec.right_margin) / 12700      # EMU → 磅


def _page_setup(doc) -> None:
    """模板没写页面设置时（自定义模板）补 A4 与常用页边距；正文宽度按整页算。"""
    sec = doc.sections[0]
    if sec.page_width is None:
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.top_margin = sec.bottom_margin = Cm(2.54)
        sec.left_margin, sec.right_margin = Cm(3.0), Cm(2.6)
    if sec.header_distance is None:
        sec.header_distance, sec.footer_distance = Cm(1.5), Cm(1.75)


def _toc(doc, entries: list[tuple[int, str]], page_map: dict | None, text_w: float, probe: str = "") -> bool:
    """pandoc 的目录域里是空的：把条目填进域结果。有页码（或探针版）就排右对齐制表位、点线与页码；没有页码只列章节——
    点线后面空着更难看。Word / WPS / LibreOffice 打开时看到的都是完整目录，在 Word / WPS 里更新域会按真实分页重排。
    probe = 给探针版（只为实排页码的那一遍）用的记号字符，加在正文第一个标题行末尾。返回文档开头是不是目录。"""
    body = doc.element.body
    first = body[0] if len(body) else None
    if first is None or first.tag != qn("w:sdt"):
        return False
    content = first.find(qn("w:sdtContent"))
    field_p = next((p for p in content.findall(qn("w:p")) if p.find(f".//{qn('w:instrText')}") is not None), None)
    if field_p is None:
        return False
    instr = field_p.find(f".//{qn('w:instrText')}").text or 'TOC \\o "1-2" \\h \\z \\u'
    content.remove(field_p)
    made = []
    numbered = page_map is not None or bool(probe)          # 探针版按「有页码」的版式排（占位 0），分页才与成品一致
    for i, (lvl, text) in enumerate(entries):
        p = doc.add_paragraph(style=_toc_style(doc, lvl))
        if numbered:                                       # 有页码才排右对齐制表位与点线；没有就只列章节，免得点线后面空着
            p.paragraph_format.tab_stops.add_tab_stop(Pt(text_w), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
        if i == 0:
            for kind in ("begin", "instr", "separate"):      # dirty：标记域结果是旧的，Word 打开时会更新
                r = p.add_run()
                if kind == "instr":
                    it = OxmlElement("w:instrText")
                    it.set(qn("xml:space"), "preserve")
                    it.text = instr
                    r._r.append(it)
                else:
                    fc = OxmlElement("w:fldChar")
                    fc.set(qn("w:fldCharType"), kind)
                    if kind == "begin":
                        fc.set(qn("w:dirty"), "true")
                    r._r.append(fc)
        _run(p, text)
        if numbered:
            _run(p, "\t" + str(page_map.get(i, "")) if page_map is not None else "\t0")
        if i == len(entries) - 1:
            fc = OxmlElement("w:fldChar")
            fc.set(qn("w:fldCharType"), "end")
            p.add_run()._r.append(fc)
        made.append(p._p)
    for el in made:                                          # add_paragraph 加在文末，挪进目录的内容控件
        content.append(el)
    return True


def _toc_style(doc, lvl: int):
    """目录条目的样式：内置模板带 toc 1 / toc 2；自定义模板没有就用默认段落样式（制表位是直接写在段落上的，不受影响）。"""
    name = f"toc {min(lvl, 2)}"
    try:
        doc.styles[name]
        return name
    except KeyError:
        return None


def _page_break_before(el) -> None:
    """让某个块从新的一页开始：段落直接设 pageBreakBefore；表格等前面垫一个 1 磅的空段。"""
    if el.tag == qn("w:p"):
        Paragraph(el, None).paragraph_format.page_break_before = True
    else:
        p = OxmlElement("w:p")
        el.addprevious(p)
        para = Paragraph(p, None)
        para.paragraph_format.page_break_before = True
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(0)
        para.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        para.paragraph_format.line_spacing = Pt(1)
        r = para.add_run()
        r.font.size = Pt(1)


def _gap(doc, pt: float):
    """封面上撑开 vertical 空间的空行（固定行高）。"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.space_before = pf.space_after = Pt(0)
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    pf.line_spacing = Pt(pt)
    p.add_run().font.size = Pt(1)
    return p


def _style_face(doc, name: str) -> tuple[str, float]:
    """模板里某个段落样式的中文字体与字号（没写就按宋体 22 磅）。"""
    try:
        st = doc.styles[name]
    except KeyError:
        return "宋体", 22.0
    rpr = st.element.rPr
    rf = rpr.find(qn("w:rFonts")) if rpr is not None else None
    east = rf.get(qn("w:eastAsia")) if rf is not None else None
    size = st.font.size.pt if st.font.size is not None else 22.0
    return east or "宋体", size


def _cover(doc, title: str, meta: dict, look: dict, date_text: str, text_w: float) -> list:
    """封面：单位 / 标题 / 装饰线 / 副标题 / 汇报人等信息 / 日期。用模板的 Title / Subtitle / Author / Date 样式——
    改模板里的样式就能改封面。返回封面各段落的 XML（调用方挪到文档最前面）。"""
    east, tpt = _style_face(doc, "Title")
    aeast, apt = _style_face(doc, "Author")
    made = [_gap(doc, 96)]
    if meta["org"]:
        p = doc.add_paragraph(style=_or_none(doc, "Author"))
        _run(p, meta["org"], size=round(apt * 1.1), bold=True, east=aeast, color=look.get("org"))
        made += [p, _gap(doc, 18)]
    p = doc.add_paragraph(style=_or_none(doc, "Title"))
    p.paragraph_format.line_spacing = 1.25
    _run(p, title, size=min(40.0, round(tpt * 1.6)), east=east)
    made.append(p)
    rule = doc.add_paragraph()
    pf = rule.paragraph_format
    pf.left_indent = pf.right_indent = Pt(text_w * 0.3)
    pf.space_before, pf.space_after = Pt(6), Pt(14)
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    pf.line_spacing = Pt(2)
    bdr = OxmlElement("w:pBdr")
    e = OxmlElement("w:bottom")
    for k, v in (("w:val", "single"), ("w:sz", "12"), ("w:space", "1"), ("w:color", look["rule"])):
        e.set(qn(k), v)
    bdr.append(e)
    rule._p.get_or_add_pPr().insert_element_before(bdr, *_PPR_AFTER_BDR)
    made.append(rule)
    if meta["subtitle"]:
        p = doc.add_paragraph(style=_or_none(doc, "Subtitle"))
        made.append(p)
        _run(p, meta["subtitle"], east=east)
    made.append(_gap(doc, 150))
    who = next((f"{label}：{meta[k]}" for k, label in (("presenter", "汇报人"), ("author", "编制")) if meta[k]), "")
    for line in (who, "部门：" + meta["dept"] if meta["dept"] else "", "版本：" + meta["version"] if meta["version"] else "",
                 "文号：" + meta["doc_no"] if meta["doc_no"] else ""):
        if line:
            p = doc.add_paragraph(style=_or_none(doc, "Author"))
            p.paragraph_format.space_after = Pt(6)
            _run(p, line, size=apt, bold=False, east=aeast)
            made.append(p)
    p = doc.add_paragraph(style=_or_none(doc, "Date"))
    p.paragraph_format.space_before = Pt(10)
    _run(p, date_text, size=apt, bold=False, east=aeast)
    made.append(p)
    return [p._p for p in made]


def _or_none(doc, style: str):
    try:
        doc.styles[style]
        return style
    except KeyError:
        return None


def _furniture(doc, title: str, *, wm: bool, owner: str, today: str, header_text: str, cover: bool) -> None:
    """页眉（左侧平台名 / 右侧文档标题，带底线）与页脚（左 = 操作人水印，右 =「第 X 页 共 Y 页」PAGE / NUMPAGES 域）。
    水印沿用现有出稿的写法与措辞。带封面时首页不排页眉页脚。"""
    sec = doc.sections[0]
    text_w = Pt(_text_width_pt(sec))
    if cover:
        sec.different_first_page_header_footer = True
    hp = sec.header.paragraphs[0]
    for r in list(hp.runs):
        r._r.getparent().remove(r._r)
    hp.paragraph_format.tab_stops.clear_all()
    hp.paragraph_format.tab_stops.add_tab_stop(text_w, WD_TAB_ALIGNMENT.RIGHT)
    if header_text:
        _run(hp, _clean(header_text, 40), size=9, color="7F7F7F")
        _run(hp, "\t", size=9)
        if title:
            _run(hp, _clean(title, 30), size=9, color="7F7F7F")
        bdr = OxmlElement("w:pBdr")
        e = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "4"), ("w:space", "2"), ("w:color", "BFBFBF")):
            e.set(qn(k), v)
        bdr.append(e)
        hp._p.get_or_add_pPr().insert_element_before(bdr, *_PPR_AFTER_BDR)
    fp = sec.footer.paragraphs[0]
    for r in list(fp.runs):
        r._r.getparent().remove(r._r)
    fp.paragraph_format.tab_stops.clear_all()
    fp.paragraph_format.tab_stops.add_tab_stop(text_w, WD_TAB_ALIGNMENT.RIGHT)
    if wm:
        _run(fp, f"水印：{_clean(owner, 40) or '未记录操作人'} / {today}（操作人水印，导出自动附加）", size=7, italic=True, color="7F7F7F")
    _run(fp, "\t", size=9)
    _run(fp, "第 ", size=9, color="595959")
    _field(fp, "PAGE", "1")
    _run(fp, " 页 共 ", size=9, color="595959")
    _field(fp, "NUMPAGES", "1")
    _run(fp, " 页", size=9, color="595959")
    for r in fp.runs:                                       # 域的几个空 run 也带上字号与颜色，免得回退成默认大小
        if r.font.size is None:
            r.font.size = Pt(9)
            r.font.color.rgb = RGBColor.from_string("595959")


# ============================ 后处理：表格 / 列表 / 图片 / 设置 ============================

def _col_widths(lens: list[int], total: int) -> list[int]:
    """各列宽度（twips）：按内容显示宽度的平方根分配（长文列不至于把短列挤没），每列至少放得下三个字；加起来正好是正文宽度。"""
    weights = [max(n, 3) ** 0.5 for n in lens]
    widths = [max(900, int(total * w / sum(weights))) for w in weights]
    over = sum(widths) - total
    if over > 0:
        pool = sum(w - 900 for w in widths)
        if pool > over:
            widths = [900 + int((w - 900) * (1 - over / pool)) for w in widths]
        else:
            widths = [max(1, total * w // sum(widths)) for w in widths]
    widths[-1] += total - sum(widths)                     # 取整的零头补在最后一列
    return widths


def _fix_table(tbl, look: dict, total: int) -> None:
    """一张表：铺满正文宽度、列宽按内容分配、全线边框、表头加粗压底色并跨页重复、单元格文字用模板的表格字号字体。
    这些直接写在表格上而不是靠 Table 样式的条件格式——Word / WPS / LibreOffice（平台预览）表现才一致。"""
    rows = tbl.findall(qn("w:tr"))
    grid = tbl.tblGrid
    cols = grid.findall(qn("w:gridCol")) if grid is not None else []
    ncols = len(cols)
    if not rows or ncols < 1:
        return
    lens, spans = [0] * ncols, []
    for row in rows:
        j, row_spans = 0, []
        for tc in row.findall(qn("w:tc")):
            tcpr = tc.tcPr
            gs = tcpr.find(qn("w:gridSpan")) if tcpr is not None else None
            span = max(1, int(gs.get(qn("w:val")) or 1)) if gs is not None else 1
            n = max((_disp_len("".join(t.text or "" for t in p.iter(qn("w:t")))) for p in tc.findall(qn("w:p"))), default=0)
            for k in range(j, min(ncols, j + span)):
                lens[k] = max(lens[k], n)
            row_spans.append(span)
            j += span
        spans.append(row_spans)
    simple = all(sum(s) == ncols and 1 in s and all(x == 1 for x in s) for s in spans)    # 没有合并单元格：列宽可以逐格写
    widths = _col_widths(lens, total) if simple else []
    tblpr = tbl.tblPr if tbl.tblPr is not None else tbl.get_or_add_tblPr()
    if simple:
        _set(tblpr, "w:tblW", _TBLPR_SEQ, type="dxa", w=total)
        _set(tblpr, "w:tblLayout", _TBLPR_SEQ, type="fixed")
        for gc, w in zip(cols, widths):
            gc.set(qn("w:w"), str(w))
    _set(tblpr, "w:jc", _TBLPR_SEQ, val="center")
    _set(tblpr, "w:tblInd", _TBLPR_SEQ, w=0, type="dxa")
    borders = _set(tblpr, "w:tblBorders", _TBLPR_SEQ)
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{side}")
        for k, v in (("w:val", "single"), ("w:sz", 4), ("w:space", 0), ("w:color", look["tbl_border"])):
            e.set(qn(k), str(v))
        borders.append(e)
    mar = _set(tblpr, "w:tblCellMar", _TBLPR_SEQ)
    for side, w in (("top", 40), ("left", 100), ("bottom", 40), ("right", 100)):
        e = OxmlElement(f"w:{side}")
        e.set(qn("w:w"), str(w))
        e.set(qn("w:type"), "dxa")
        mar.append(e)
    _set(tblpr, "w:tblLook", _TBLPR_SEQ, firstRow=1, lastRow=0, firstColumn=0, lastColumn=0, noHBand=1, noVBand=1)
    for row, row_spans in zip(rows, spans):
        head = row.find(f"{qn('w:trPr')}/{qn('w:tblHeader')}") is not None
        j = 0
        for tc, span in zip(row.findall(qn("w:tc")), row_spans):
            tcpr = tc.get_or_add_tcPr()
            if simple:
                _set(tcpr, "w:tcW", _TCPR_SEQ, w=sum(widths[j:j + span]), type="dxa")
            _set(tcpr, "w:vAlign", _TCPR_SEQ, val="center")
            if head:
                _set(tcpr, "w:shd", _TCPR_SEQ, val="clear", color="auto", fill=look["tbl_fill"])
            j += span
            for r in tc.iter(qn("w:r")):
                run = Run(r, None)
                run.font.size = Pt(float(look["tbl_pt"]))
                rf = r.get_or_add_rPr().get_or_add_rFonts()
                rf.set(qn("w:eastAsia"), look["tbl_font"])
                if head:
                    run.font.bold = True
            for p in tc.findall(qn("w:p")):
                pf = Paragraph(p, None).paragraph_format
                pf.space_before = pf.space_after = Pt(0)
                pf.line_spacing = 1.0
                pf.first_line_indent = Pt(0)
                if head:
                    pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
    # 表格与前后段落之间至少留 6 磅（公文模板段落间距是 0，不留会贴在一起）
    for sib, attr in ((tbl.getprevious(), "space_after"), (tbl.getnext(), "space_before")):
        if sib is not None and sib.tag == qn("w:p"):
            pf = Paragraph(sib, None).paragraph_format
            cur = getattr(pf, attr)
            if cur is None or cur < Pt(6):
                setattr(pf, attr, Pt(6))


def _tables(doc, look: dict, text_w: float) -> None:
    """正文里的每张数据表（pandoc 给图片做的无边框框图不算）。"""
    for tbl in list(doc.element.body.iter(qn("w:tbl"))):
        st = tbl.tblPr.find(qn("w:tblStyle")) if tbl.tblPr is not None else None
        if st is None or (st.get(qn("w:val")) or "").lower() != "figuretable":
            _fix_table(tbl, look, int(text_w * 20))


def _lists(doc) -> None:
    """列表项不吃正文样式的首行缩进（松散列表的条目用的是正文样式）：首行缩进清零，缩进仍由编号定义给。"""
    for p in doc.element.body.iter(qn("w:p")):
        ppr = p.pPr
        if ppr is not None and ppr.numPr is not None:
            ind = ppr.get_or_add_ind()
            ind.set(qn("w:firstLine"), "0")
            ind.set(qn("w:firstLineChars"), "0")


def _images(doc) -> None:
    """图片段落居中，并和紧跟的图题不分开。"""
    for p in doc.element.body.iter(qn("w:p")):
        if p.find(f".//{qn('w:drawing')}") is not None:
            pf = Paragraph(p, None).paragraph_format
            pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
            pf.first_line_indent = Pt(0)
            pf.keep_with_next = True


def _update_fields(doc) -> None:
    """打开文档时更新域（Word / WPS 据此刷新目录与页码）。"""
    e = OxmlElement("w:updateFields")
    e.set(qn("w:val"), "true")
    doc.settings.element.append(e)


def _date_text(today: str, given: str) -> str:
    if given:
        return given
    try:
        d = dt.date.fromisoformat(today)
    except ValueError:
        d = dt.date.today()
    return f"{d.year}年{d.month}月{d.day}日"


def _finish(doc, *, title: str, meta: dict, look: dict, cover: bool, entries: list[tuple[int, str]], page_map: dict | None,
            wm: bool, owner: str, today: str, header_text: str, probe: str = "", mark: dict | None = None) -> None:
    """pandoc 的输出 → 成品：目录、封面、页眉页脚、表格、列表、图片、域更新设置。
    probe / mark 只给实排页码的探针版用：正文第一个标题行末尾加一个记号字符，记号连同行文字写进 mark["label"]。"""
    _page_setup(doc)
    text_w = _text_width_pt(doc.sections[0])
    body = doc.element.body
    has_toc = bool(entries) and _toc(doc, entries, page_map, text_w, probe)
    first = body[0] if len(body) else None                    # 目录（有的话），否则正文的第一块
    start = body[1] if has_toc and len(body) > 1 else first   # 正文的第一块
    if start is not None and (not cover or not entries):      # 没封面、或正文没有章标题：正文开头排一行标题，免得第一页没有题目
        tp = doc.add_paragraph(style=_or_none(doc, "Title"))
        _run(tp, title, east=_style_face(doc, "Title")[0])
        start.addprevious(tp._p)
        start = tp._p
        if not has_toc:
            first = tp._p                                  # 没有目录时封面要插在标题行之前
    if cover and first is not None:
        for el in _cover(doc, title, meta, look, _date_text(today, meta["date"]), text_w):
            first.addprevious(el)
        _page_break_before(first)
    if has_toc and start is not None:
        _page_break_before(start)
    _furniture(doc, title, wm=wm, owner=owner, today=today, header_text=header_text, cover=cover)
    _tables(doc, look, text_w)
    _lists(doc)
    _images(doc)
    if has_toc:
        _update_fields(doc)
    doc.core_properties.title = title[:250] or "未命名文档"
    doc.core_properties.author = BRAND.split(" · ")[0]
    if probe:
        for p in body.findall(qn("w:p")):                 # 探针版：正文第一个标题行末尾加记号（目录里的条目在控件里，不在此列）
            sty = p.pPr.pStyle.val if p.pPr is not None and p.pPr.pStyle is not None else ""
            if sty.startswith("Heading"):
                para = Paragraph(p, None)
                para.add_run(probe)
                if mark is not None:
                    mark["label"] = para.text
                break


def _front_pages(layouts, pdf: str, label: str, cover: bool) -> int:
    """封面与目录一共占了几页（= 正文第一个标题所在页码减一）。heading_pages 靠「页面上有没有点线」区分目录页与正文页，
    正文第一页里出现省略号就会认错，所以这里先按探针记号把正文起点找准（记号只出现在正文那个标题行末尾，目录条目里隔着页码）。"""
    guess = (1 if cover else 0) + 1
    if not label:
        return guess
    try:
        return max(layouts.heading_pages(pdf, [{"index": 0, "heading": label, "label": label}], 1)["pages"][0] - 1, 1 if cover else 0)
    except Exception:  # noqa: BLE001 —— 找不准就按「封面 + 一页目录」算，交给 heading_pages 自己的校正
        return guess


def _layouts():
    """按路径加载 docx_layouts（与 sandbox_worker._load_engine 同一做法）：复用它的 LibreOffice 转 PDF 与「各标题在第几页」。
    文件不在（部署布局不同）就返回 None，调用方退回不带页码的目录。"""
    path = _HERE.parents[1] / "docx_layouts.py"
    if not path.is_file():
        return None
    mod = sys.modules.get("docx_layouts")
    if mod is None:
        spec = importlib.util.spec_from_file_location("docx_layouts", str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["docx_layouts"] = mod
    return mod


def _verify(path: Path) -> None:
    """读回成品：打不开、或一个字的正文都没有，都当失败（不输出空文件）。"""
    d = Document(str(path))
    text = sum(len(p.text) for p in d.paragraphs) + sum(len(c.text) for t in d.tables for r in t.rows for c in r.cells)
    if not text:
        raise RenderError("生成的内容是空的，没有输出文件", reason="docx has no text")


# ============================ 引擎 ============================

class WordRenderer(Renderer):
    """Markdown + 模板 → .docx（流程、选项见模块头）。不连库、不调模型；同样的输入出同样的内容。"""
    format = "docx"

    def render(self, markdown: str, out_path: str, *, title: str = "", template: str = "", options: dict | None = None,
               style_params: dict | None = None) -> RenderResult:
        opts = dict(options or {})
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".docstudio_word_", dir=str(out.parent)))
        try:
            result = self._build(str(markdown), out, opts, str(title or ""), str(template or ""), work)
            os.replace(result.path, str(out))                # 成品读回确认无误后才落到 out_path（同一分区，原子替换）
            result.path = str(out)
            return result
        except RenderError:
            raise
        except Exception as e:  # noqa: BLE001 —— 引擎内部的任何异常都收口成 RenderError，调用方只认这一种
            raise RenderError("文件没能生成，请稍后重试或换一种格式", reason=f"{type(e).__name__}: {e}"[:300]) from e
        finally:
            shutil.rmtree(work, ignore_errors=True)           # 工作目录连同半截文件一起清掉

    def _build(self, markdown: str, out: Path, opts: dict, title: str, template: str, work: Path) -> RenderResult:
        warnings: list[str] = []
        checked = _check(markdown, "docx")                    # 调用方没过校验也能出文件：这里自己过一遍（幂等）
        warnings += checked.warnings
        if not checked.markdown.strip():
            raise RenderError("没有可渲染的内容")
        pandoc = find_pandoc(str(opts.get("pandoc") or ""))
        if not pandoc:
            raise RenderError(NO_PANDOC, reason="HANHAI_PANDOC / 仓库 tools/pandoc / PATH 里都找不到 pandoc")
        tpl, tpl_id, note = _template(template)
        _note(warnings, note)
        look = _look(tpl_id)
        # 标题：title 参数 → options.title → Markdown 的第一个一级标题（它只排封面 / 标题行，不在正文里重复）
        depth = max(1, min(4, int(opts.get("toc_depth") or 2)))
        heads = _outline(checked.markdown, depth)
        has_h1 = bool(heads) and heads[0][0] == 1
        doc_title = _clean(title, 80) or _clean(opts.get("title"), 80) or (heads[0][1] if has_h1 else "") or "未命名文档"
        entries = heads[1:] if has_h1 else heads
        lines = checked.markdown.split("\n")
        ti = _title_line(lines)
        body_md = "\n".join(lines[:ti] + lines[ti + 1:]) if ti is not None else checked.markdown
        want_toc = opts.get("toc", True) is not False
        if not want_toc or len(entries) < MIN_TOC_ENTRIES:
            if want_toc:
                _note(warnings, f"正文只有 {len(entries)} 个章节标题，没有出目录")
            entries = []
        today = str(opts.get("today") or dt.date.today().isoformat())
        cover = opts.get("cover", True) is not False
        meta = _meta(opts)
        wm, owner = opts.get("wm", True) is not False, str(opts.get("owner") or "")
        header_text = BRAND if opts.get("header") is None else str(opts.get("header"))
        src = _prepare(body_md, work, str(opts.get("base_dir") or ""), warnings)

        def build(page_map: dict | None, name: str, probe: str = "", mark: dict | None = None) -> Path:
            raw, done = work / f"{name}.raw.docx", work / f"{name}.docx"
            _pandoc(pandoc, work, src, raw, tpl, entries, depth, warnings)
            doc = Document(str(raw))
            _finish(doc, title=doc_title, meta=meta, look=look, cover=cover, entries=entries, page_map=page_map, wm=wm,
                    owner=owner, today=today, header_text=header_text, probe=probe, mark=mark)
            doc.save(str(done))
            _verify(done)
            return done

        page_map, pages = None, None
        soffice = str(opts.get("soffice") or "").strip()
        if entries and soffice:                               # 先实排一遍读出各章页码，再把页码填进目录
            layouts = _layouts()
            if layouts is None:
                _note(warnings, "没找到版式模块 docx_layouts，目录页码没有回填（在 Word / WPS 里打开时会自动更新）")
            else:
                try:
                    mark: dict = {}
                    pdf, why = layouts.to_pdf(str(build(None, "probe", PROBE_MARK, mark)), str(work / "pdf"), soffice=soffice)
                    if not pdf:
                        raise RuntimeError(why or "转换失败")
                    heads = [{"index": i, "heading": t, "label": t} for i, (_, t) in enumerate(entries)]
                    found = layouts.heading_pages(pdf, heads, _front_pages(layouts, pdf, mark.get("label", ""), cover))
                    page_map, pages = found["pages"], found["total"]
                except Exception as e:  # noqa: BLE001 —— 实排只是锦上添花：失败就不带页码，不影响出稿
                    _note(warnings, "目录页码没能实排（" + _clean(e, 80) + "），在 Word / WPS 里打开时会自动更新")
        if entries and page_map is None:
            _note(warnings, "目录里没有排页码：在 Word / WPS 里打开文档时会自动更新出页码")
        final = build(page_map, "out")
        return RenderResult(path=str(final), engine="pandoc+python-docx", warnings=warnings, pages=pages)


register("docx", "hanhai_server.docstudio.render.word:WordRenderer")
