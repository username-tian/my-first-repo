# -*- coding: utf-8 -*-
"""PDF 引擎（D164）：规范 Markdown → HTML + CSS 模板 → 排版引擎 → .pdf。

链路
1. 过一遍 mdcheck.check（幂等；调用方没过校验也能出文件），warnings 并入结果；
2. 主路径（排版引擎可用）：Markdown → HTML（本文件自带的小转换器，只认 mdcheck 规范后的那几种写法，纯标准库）
   + 内置 CSS 模板（docstudio/templates/pdf/<模板>.css，四套与 Word 同名）→ WeasyPrint 排成 PDF：封面、目录、正文。
   目录页码用 CSS target-counter 由排版引擎一遍排出（不用先排一遍再回填）；页眉、页脚、操作人水印、页码由本文件按选项生成
   一小段 CSS（值放在 CSS 变量 --hh-… 里，模板决定怎么排它们），封面那页这几个值自动置空。
   图片相对路径按 options.base_dir 解析后拷进工作目录；网络图片 / 找不到的 / 不支持的格式留占位文字并写进 warnings。
   公式：仓库依赖里没有公式排版库，WeasyPrint 也不支持 MathML——按近似写法排印（希腊字母等常见符号换成 Unicode、上下标换成
   上下标文字、分式写成 a/b），认不出的写法原样排源码；只要文档里有公式就写一条告警。
3. 降级（排版引擎不可用：没装 weasyprint、缺原生排版库，或排版时出错）：Markdown → 与 docx_layouts.build_docx 兼容的规格 dict
   （markdown_to_spec，纯函数）→ docx_layouts.render_pdf（LibreOffice 两遍法，目录页码靠先排一遍读出来）。
4. 两条路都不通 → RenderError（中文原因，口径与 word.py 一致）。
5. 先写工作目录，读回确认有内容后才挪到 out_path——任何异常都收口成 RenderError，不留半截文件。

可重复：同样的输入出同样的文件。HTML / CSS 里不写当前时间；成品再过一遍 PDF 归一（stable_pdf）——排版引擎给嵌入字体的
head.modified 盖的是当前时间，LibreOffice 会写创建时间、文件 ID 与 XMP 元数据，这些字段钉成固定值或去掉。

options（没给按默认；与 word.py 同名同义）
  wm        bool   是否加操作人水印（默认 True；写在页脚，与页码同排）
  owner     str    水印上的用户名
  cover     bool   是否带封面（默认 True；降级路径的版式引擎总会出封面，关不掉，记一条告警）
  toc       bool   是否带目录（默认 True；章节标题不足 3 个时不出目录）
  toc_depth int    目录收到几级（默认 2 = 章；降级路径的目录层级由版式引擎自己定）
  title     str    文档标题（title 参数为空时用；再没有就取 Markdown 的第一个一级标题）
  meta      dict   封面信息：org 单位、subtitle 副标题、date 日期、presenter 汇报人、author 编制人、dept 部门、version 版本、doc_no 文号
  base_dir  str    图片相对路径的起点
  today     str    水印与封面上的日期（YYYY-MM-DD；默认今天）
  header    str    页眉左侧的文字（默认「瀚海明微 · 自动生成」）
  soffice   str    LibreOffice 可执行文件（降级路径用）：显式给的 → 环境变量 HANHAI_SOFFICE → PATH → 常见安装位置
  pango_dir str    排版引擎的原生库目录（Windows 上 Pango 等 DLL 所在的目录）：显式给的 → 环境变量 HANHAI_PANGO_DIR；
                   只在导入 weasyprint 因缺原生库失败时才用。Linux 上这些库在系统路径里，不用配。

运行约束：本文件会跑在沙箱 worker 里，模块导入时只用标准库（weasyprint 在函数里按需导入，缺了只是走降级）；
docx_layouts 按路径加载（做法同 sandbox_worker._load_engine），不 import 平台业务模块（db / config / routers / main）。
worker 按路径加载本文件时没有包上下文，base.py 与 mdcheck.py 同样按路径加载。
与 mdcheck 一样不写 `from __future__ import annotations`，且本文件不定义 dataclass（原因见 mdcheck 模块头）。"""
import array
import datetime as dt
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unicodedata
from html import escape
from pathlib import Path
from urllib.parse import unquote, urlsplit

try:
    from ..mdcheck import check as _check
    from ..mdcheck import outline as _outline
    from .base import RenderError, RenderResult, Renderer, register
except ImportError:      # 没有包上下文（沙箱 worker 按路径加载本文件）：base.py / mdcheck.py 也按路径加载
    def _load(name: str, path: Path):
        _s = importlib.util.spec_from_file_location(name, str(path))
        _m = importlib.util.module_from_spec(_s)
        sys.modules[name] = _m         # 先登记再执行：这两个文件用了 dataclass，不登记会报 AttributeError
        _s.loader.exec_module(_m)
        return _m

    _base = _load("_docstudio_render_base", Path(__file__).resolve().parent / "base.py")
    _mc = _load("_docstudio_mdcheck", Path(__file__).resolve().parent.parent / "mdcheck.py")
    RenderError, RenderResult, Renderer, register = _base.RenderError, _base.RenderResult, _base.Renderer, _base.register
    _check, _outline = _mc.check, _mc.outline

__all__ = ["BRAND", "DEFAULT_TEMPLATE", "NO_COMPONENT", "PdfRenderer", "body_html", "find_soffice", "markdown_to_spec", "stable_pdf",
           "to_html"]

_HERE = Path(__file__).resolve().parent                      # …/docstudio/render
_TEMPLATES = _HERE.parent / "templates" / "pdf"
DEFAULT_TEMPLATE = "zhidu"
BRAND = "瀚海明微 · 自动生成"
TOC_TITLE = "目录"
MIN_TOC_ENTRIES = 3                                         # 章节标题不足这么多：一页纸的东西，不出目录
NO_COMPONENT = "本机没有安装排版组件（WeasyPrint）或文档转换组件（LibreOffice）"
CONVERT_FAILED = "文档转换组件出错了，请稍后重试或换一种格式"
EMPTY_PDF = "生成的内容是空的，没有输出文件"
FALLBACK_NOTE = "本机没有可用的排版组件，这份 PDF 由文档转换组件（LibreOffice）转换生成：公式、图片、代码块只能按文字排印"
FALLBACK_ENGINE_NOTE = "排版组件出错了，已改用文档转换组件（LibreOffice）出稿"
COVER_NOTE = "文档转换组件出的稿总带封面，没有按「不带封面」出"
MATH_NOTE = "公式没有排版组件，按近似写法排印（符号换成 Unicode、上下标换成上下标文字、分式写成 a/b）"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp"}      # 排版引擎不靠外部程序就能嵌的图片格式
FAMILIES = {"HH Sans": "NotoSansSC-VF.ttf", "HH Serif": "NotoSerifSC-VF.ttf", "HH Mono": "JetBrainsMono-VF.ttf"}   # 平台自托管字体
FONT_DIRS = ("static/fonts", "portal/public/fonts")         # 自托管字体所在目录（交付包 / 开发树）
FONT_EPOCH = 3786825600                                     # 嵌入字体的修改时间钉成这个值（2020-01-01，自 1904 年起算的秒数）
_META_ALIAS = {"org": ("org", "unit"), "subtitle": ("subtitle",), "date": ("date",), "presenter": ("presenter", "reporter", "speaker"),
               "author": ("author", "writer"), "dept": ("dept", "department"), "version": ("version",), "doc_no": ("doc_no", "docno")}

# 块级
_RE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_RE_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*$")
_RE_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_RE_ITEM = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+(.*))?$")
_RE_QUOTE = re.compile(r"^((?: {0,3}>)+[ \t]?)(.*)$")
_RE_SEP = re.compile(r"^\s*\|?[ \t]*:?-+[ :]?(?:[ \t]*\|[ \t]*:?-+[ :]?)*[ \t]*\|?[ \t]*$")
_RE_UNFINISHED = re.compile(r"[，,、（(]$")     # 上一行停在这些标点后：下一行多半是折行续文
_RE_LANG = re.compile(r"[^A-Za-z0-9+#_-]+")
# 行内
_RE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)
_RE_MATH = re.compile(r"(?<![\$\\])\$(?!\$|\s)([^$\n]+?)(?<!\s)\$(?!\$)")      # 与 mdcheck 认行内公式的写法一致
_RE_IMG = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_RE_LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_RE_STRONG = re.compile(r"\*\*(.+?)\*\*|__(.+?)__", re.S)
_RE_DEL = re.compile(r"~~(.+?)~~", re.S)
_RE_EM = re.compile(r"(?<![\w*])\*(?![\s*])(.+?)(?<![\s*])\*(?![\w*])", re.S)
_RE_ESC = re.compile(r"\\([!-/:-@\[-`{-~])")        # 反斜杠 + ASCII 标点 = 标点本身
_RE_SLOT = re.compile("\x00(\\d+)\x00")              # 行内转换时暂存代码 / 公式 / 图片 / 链接的占位
_RE_MARK = re.compile("\x01(\\d+)\x01")              # _marks 里暂存转义标点的占位（与上面不混用）
_BR = "\x00B\x00"                                    # 硬换行的占位
_RE_LINK_OK = re.compile(r"^(?:https?:|mailto:|ftp:|[#/.\u4e00-\u9fff\w-])", re.I)    # 链接地址：网络地址、锚点、相对路径
_RE_CELL_BR = re.compile(r"\s*<br\s*/?>\s*", re.I)   # 表格单元格里的 <br>（校验器特意留下没换）
_RE_ORDINAL = re.compile(  # 标题开头的序号（降级路径的版式引擎会自己排号，先去掉免得出现两遍）
    r"^\s*(?:第[一二三四五六七八九十百零〇\d]+[章部分节条篇]|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|"
    r"\d+(?:\.\d+)*[.．、）)])\s*")
_SUMMARY_NAMES = {"摘要", "内容摘要", "执行摘要", "概要", "要点概览"}
_RE_CMD = re.compile(r"([A-Za-z]+|.)")
_RE_TOKEN = re.compile(r"[\w.]+")
_SYM = {  # LaTeX 命令 → Unicode
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ",
    "vartheta": "ϑ", "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ",
    "tau": "τ", "upsilon": "υ", "phi": "ϕ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ",
    "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "times": "×", "div": "÷", "cdot": "·", "pm": "±", "mp": "∓", "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "equiv": "≡", "propto": "∝", "infty": "∞", "partial": "∂", "nabla": "∇", "sum": "∑", "prod": "∏", "int": "∫",
    "cup": "∪", "cap": "∩", "in": "∈", "notin": "∉", "subset": "⊂", "subseteq": "⊆", "supset": "⊃", "supseteq": "⊇",
    "emptyset": "∅", "varnothing": "∅", "forall": "∀", "exists": "∃", "neg": "¬", "lnot": "¬", "land": "∧", "wedge": "∧",
    "lor": "∨", "vee": "∨", "to": "→", "rightarrow": "→", "leftarrow": "←", "Rightarrow": "⇒", "Leftarrow": "⇐", "leftrightarrow": "↔",
    "Leftrightarrow": "⇔", "circ": "∘", "bullet": "•", "star": "⋆", "oplus": "⊕", "otimes": "⊗", "angle": "∠", "perp": "⊥",
    "parallel": "∥", "ldots": "…", "cdots": "⋯", "dots": "…", "prime": "′", "degree": "°", "%": "%", "{": "{", "}": "}",
}
_TEXTY = ("text", "mathrm", "operatorname", "mathbf", "mathit", "textbf", "mathsf", "textrm", "boldsymbol")
_SPACES = {"quad": "\u2003", "qquad": "\u2003\u2003", ",": "\u2009", ";": "\u2005", "!": "", ":": "\u2005", " ": " "}


# ============================ 小工具 ============================

def _clean(s: object, limit: int = 0) -> str:
    """文字进文档前过一遍：控制字符与零宽字符去掉，首尾空白去掉，可限长。"""
    out = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\u202a-\u202e]", "", "" if s is None else str(s)).strip()
    return out[:limit] if limit and len(out) > limit else out


def _note(warnings: list[str], text: str) -> None:
    if text and text not in warnings:
        warnings.append(text)


def _truthy(opts: dict, key: str, default: bool) -> bool:
    """与 word.py 同一口径：只有明确给了 False 才算关。"""
    return opts.get(key, default) is not False


def _esc(s: str) -> str:
    return escape(s, quote=False)


def _css_str(s: str) -> str:
    """文字 → CSS 字符串（给 content: 用）：反斜杠、引号转义，换行写成 \\a。"""
    s = _clean(s, 120).replace("\\", "\\\\").replace('"', '\\"')
    return '"' + re.sub(r"[\r\n]+", "\\a ", s) + '"'


def _indent(s: str) -> int:
    return len(s) - len(s.lstrip(" \t"))


def _wide(ch: str) -> bool:
    """汉字 / 全角标点：两侧是这样的字符时，软换行处不补空格。"""
    return unicodedata.east_asian_width(ch) in "WF" or ch in "，。、；：？！）」』”’》"


def _join_lines(lines: list[str]) -> str:
    """段落里的各行连起来：行尾反斜杠是硬换行（mdcheck 把行尾两个空格统一成了它）；其余是软换行——
    两侧有一侧是汉字 / 全角标点就直接相连，否则补一个空格（中文段内换行不当硬换行，与 Word 引擎同一口径）。"""
    out = ""
    for k, ln in enumerate(lines):
        nxt = ln.strip()
        if not k:
            out = nxt
            continue
        prev = out.rstrip()
        if prev.endswith("\\"):
            out = prev[:-1].rstrip() + _BR + nxt
            continue
        edge = (bool(prev) and _wide(prev[-1])) or (bool(nxt) and _wide(nxt[0]))
        out = prev + ("" if edge else " ") + nxt
    return out


def _is_ordered(m: "re.Match") -> bool:
    return m.group(2) not in "-*+"


def _date_text(today: str, given: str) -> str:
    if given:
        return given
    try:
        d = dt.date.fromisoformat(today)
    except ValueError:
        d = dt.date.today()
    return f"{d.year}年{d.month}月{d.day}日"


# ============================ 模板与选项 ============================

def _template(template: str) -> tuple[Path, str, str]:
    """→ (模板文件, 模板 id, 给用户的提示)。template 是内置模板 id，或一个存在的 .css 文件路径；都不算就用默认模板。"""
    name = (template or "").strip()
    if name.lower().endswith(".css"):
        path = Path(name)
        if path.is_file():
            return path, "", ""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name) and (_TEMPLATES / f"{name}.css").is_file():
        return _TEMPLATES / f"{name}.css", name, ""
    fallback = _TEMPLATES / f"{DEFAULT_TEMPLATE}.css"
    if not fallback.is_file():
        raise RenderError("PDF 模板文件缺失，请联系管理员", reason=f"template not found: {fallback}")
    return fallback, DEFAULT_TEMPLATE, f"没有叫「{_clean(name, 40)}」的模板，已按默认模板出稿" if name else ""


_LOOKS: dict[str, dict] = {}


def _look(template_id: str) -> dict:
    """模板的外观参数（templates/pdf/look.json，按模板 id 合并 _default；做法同 word/look.json）。主路径的样式全在 .css 里，
    这里放的是降级路径要用的那一套：版式引擎 docx_layouts 认的字体 / 字号 / 行距 / 强调色（键同样式包参数），
    让没有排版组件时出的稿也看得出是哪套模板。缺的按默认。"""
    if not _LOOKS:
        try:
            _LOOKS.update(json.loads((_TEMPLATES / "look.json").read_text(encoding="utf-8")))
        except (OSError, ValueError, AttributeError):
            pass
    out = dict(_LOOKS.get("_default") or {})
    out.update({k: v for k, v in (_LOOKS.get(template_id) or {}).items() if v not in (None, "")})
    return out


def _meta(opts: dict) -> dict:
    """封面信息：认英文键与常见别名，值一律转成去过控制字符的文字。"""
    raw = opts.get("meta") if isinstance(opts.get("meta"), dict) else {}
    return {key: _clean(next((raw[n] for n in names if raw.get(n) is not None and str(raw[n]).strip()), ""), 60)
            for key, names in _META_ALIAS.items()}


def find_soffice(explicit: str = "") -> str:
    """LibreOffice 可执行文件：显式给的 → 环境变量 HANHAI_SOFFICE → PATH → 常见安装位置 → 仓库 tools/libreoffice；
    都没有返回空串（候选表与 preview.soffice_path 相同，这里不 import 平台模块）。"""
    exe = ".exe" if os.name == "nt" else ""
    cands = [explicit.strip().strip('"'), (os.environ.get("HANHAI_SOFFICE") or "").strip().strip('"')]
    cands += [shutil.which(n) or "" for n in ("soffice", "libreoffice", "soffice.com")]
    if os.name == "nt":
        cands += [r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"]
    cands += ["/usr/bin/soffice", "/usr/bin/libreoffice", "/opt/libreoffice/program/soffice"]
    cands += [str(p / "tools" / "libreoffice" / "program" / ("soffice" + exe)) for p in _HERE.parents]
    return next((c for c in cands if c and os.path.isfile(c)), "")


def find_fonts() -> list[tuple[str, Path]]:
    """平台自托管字体 [(CSS 家族名, 文件)]：static/fonts（交付包）或 portal/public/fonts（开发树），从本文件所在目录往上找。"""
    out = []
    for family, fname in FAMILIES.items():
        found = next((p / sub / fname for p in _HERE.parents for sub in FONT_DIRS if (p / sub / fname).is_file()), None)
        if found is not None:
            out.append((family, found))
    return out


def _engine(opts: dict) -> tuple[object, str]:
    """→ (排版引擎模块 | None, 不可用的原因)。能导入 weasyprint 就用；没装、或缺原生排版库（Windows 上常见的
    libgobject / Pango 一类，报的是 OSError）都算不可用。缺原生库时，如果给了原生库目录就加进 DLL 搜索路径再试一次。"""
    try:
        import weasyprint
        return weasyprint, ""
    except Exception as e:  # noqa: BLE001 —— ImportError / OSError 都算不可用
        why = " ".join(f"{type(e).__name__}: {e}".split())[:200]
    dll_dir = str(opts.get("pango_dir") or os.environ.get("HANHAI_PANGO_DIR") or "").strip().strip('"')
    if dll_dir and os.path.isdir(dll_dir) and hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(dll_dir)
            import weasyprint
            return weasyprint, ""
        except Exception as e:  # noqa: BLE001
            why += " | " + " ".join(f"{dll_dir}: {type(e).__name__}: {e}".split())[:200]
    return None, why


def _layouts():
    """按路径加载 docx_layouts（与 sandbox_worker._load_engine 同一做法）：复用它的 LibreOffice 转 PDF 与两遍法。
    文件不在（部署布局不同）就返回 None，调用方按「没有转换组件」处理。"""
    path = _HERE.parents[1] / "docx_layouts.py"
    if not path.is_file():
        return None
    mod = sys.modules.get("docx_layouts")
    if mod is None:
        spec = importlib.util.spec_from_file_location("docx_layouts", str(path))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["docx_layouts"] = mod
        spec.loader.exec_module(mod)
    return mod


# ============================ Markdown → 块 ============================

def _cells(line: str) -> list[str]:
    """管道行 → 单元格（去掉首尾竖线、按未转义的 | 切分、去空白）。"""
    s = line.strip().replace("\\|", "\x00")
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.replace("\x00", "\\|").strip() for c in s.split("|")]


def _aligns(sep_cells: list[str]) -> list[str]:
    out = []
    for c in sep_cells:
        c = c.strip()
        left, right = c.startswith(":"), c.endswith(":")
        out.append("center" if left and right else "right" if right else "left" if left else "")
    return out


def _starts_block(line: str) -> bool:
    s = line.strip()
    return bool(_RE_FENCE.match(line) or _RE_HEADING.match(line) or _RE_HR.match(line) or _RE_QUOTE.match(line)
                or _RE_ITEM.match(line) or s == "$$" or (s.startswith("$$") and s.endswith("$$") and len(s) > 4))


def _parse_list(lines: list[str], i: int, depth: int) -> tuple[tuple, int]:
    """lines[i] 是列表的第一项 → (列表块, 下一行的下标)。
    列表块 = 从第一项起、直到出现不属于它的行：缩进不深于首项的普通文字，或首项这一层换了一种符号的项。
    中间的空行后面还是本列表的内容（下一项、更深一层的项或续行）就是松散列表。各项的内容行再解析成子块（嵌套列表）。"""
    n = len(lines)
    first = _RE_ITEM.match(lines[i])
    base, ordered = len(first.group(1)), _is_ordered(first)
    j, loose = i, False
    while j < n:
        if not lines[j].strip():
            k = j
            while k < n and not lines[k].strip():
                k += 1
            m2 = _RE_ITEM.match(lines[k]) if k < n else None
            if k < n and (_indent(lines[k]) > base or (m2 and _indent(lines[k]) == base and _is_ordered(m2) == ordered)):
                loose, j = True, k
                continue
            break
        m2 = _RE_ITEM.match(lines[j])
        if m2:
            if _indent(lines[j]) < base or (_indent(lines[j]) == base and _is_ordered(m2) != ordered):
                break
        elif _indent(lines[j]) <= base and not _RE_UNFINISHED.search(lines[j - 1].rstrip()):
            break
        j += 1
    items: list[dict] = []
    for k in range(i, j):
        m2 = _RE_ITEM.match(lines[k])
        if m2 and _indent(lines[k]) == base and _is_ordered(m2) == ordered:
            col = m2.start(4) if m2.group(4) is not None else base + len(m2.group(2)) + 1
            items.append({"first": m2.group(4) or "", "col": col, "rest": []})
        elif items:
            items[-1]["rest"].append(re.sub(r"^ {0,%d}" % items[-1]["col"], "", lines[k]))
    parsed = [(it["first"], _parse(it["rest"], depth + 1)) for it in items]
    return ("list", ordered, int(first.group(2)[:-1]) if ordered else 1, loose, parsed), j


def _parse(lines: list[str], depth: int = 0) -> list[tuple]:
    """规范 Markdown 的各行 → 块列表。块是元组，第一项是类型：
    ("heading", 级别, 文字) ("para", 各行) ("list", 是否编号, 起始号, 是否松散, [(首行文字, 子块列表), …])
    ("quote", 子块列表) ("table", 表头, 各列对齐, 数据行) ("code", 语言, 内容) ("math", 源码) ("hr",)"""
    out: list[tuple] = []
    i, n = 0, len(lines)
    while i < n:
        ln = lines[i]
        s = ln.strip()
        if not s:
            i += 1
            continue
        m = _RE_FENCE.match(ln)
        if m:
            close = re.compile(r"^ {0,3}%s{%d,}[ \t]*$" % (re.escape(m.group(1)[0]), len(m.group(1))))
            j = i + 1
            while j < n and not close.match(lines[j]):
                j += 1
            code = "\n".join(x.replace("\t", "    ") for x in lines[i + 1:j]).rstrip()
            out.append(("code", _RE_LANG.sub("", m.group(2).strip())[:20], code))
            i = j + 1
            continue
        if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
            out.append(("math", s[2:-2].strip()))
            i += 1
            continue
        if s == "$$":
            j = i + 1
            while j < n and lines[j].strip() != "$$":
                j += 1
            out.append(("math", "\n".join(lines[i + 1:j]).strip()))
            i = j + 1
            continue
        m = _RE_HEADING.match(ln)
        if m:
            out.append(("heading", len(m.group(1)), m.group(2).strip()))
            i += 1
            continue
        if _RE_HR.match(ln):
            out.append(("hr",))
            i += 1
            continue
        if _RE_QUOTE.match(ln):
            j = i + 1
            while j < n and _RE_QUOTE.match(lines[j]):
                j += 1
            out.append(("quote", _parse([_RE_QUOTE.match(x).group(2) for x in lines[i:j]], depth + 1)))
            i = j
            continue
        if _RE_ITEM.match(ln):
            blk, i = _parse_list(lines, i, depth)
            out.append(blk)
            continue
        if s.startswith("|") and i + 1 < n and "|" in lines[i + 1] and _RE_SEP.match(lines[i + 1]):
            j = i + 2
            while j < n and "|" in lines[j] and lines[j].strip() and not _RE_SEP.match(lines[j]):
                j += 1
            out.append(("table", _cells(lines[i]), _aligns(_cells(lines[i + 1])), [_cells(lines[k]) for k in range(i + 2, j)]))
            i = j
            continue
        j = i + 1                                              # 段落：到空行、或到另一种块的开始为止（折行续文不算）
        while j < n and lines[j].strip() and not (_starts_block(lines[j]) and not _RE_UNFINISHED.search(lines[j - 1].rstrip())):
            j += 1
        out.append(("para", [x.strip() for x in lines[i:j]]))
        i = j
    return out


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


# ============================ 行内：文字 → HTML / 纯文字 ============================

class _Ctx:
    """一次转换里跨块共用的东西：告警、图片的落点。"""

    def __init__(self, warnings: list[str], base_dir: str = "", media: Path | None = None) -> None:
        self.warnings = warnings
        self.base_dir = base_dir
        self.media = media
        self.n_img = 0
        self.math = False            # 文档里出现过公式


def _brace(src: str, i: int):
    """src[i] 起的一个 {…} 组（返回时去掉花括号）或单个记号 / 单条命令 → (内容, 下一个下标)；没有返回 None。"""
    if i >= len(src):
        return None
    if src[i] == "{":
        depth, j = 0, i
        while j < len(src):
            depth += (src[j] == "{") - (src[j] == "}")
            if depth == 0:
                return src[i + 1:j], j + 1
            j += 1
        return None
    if src[i] == "\\":
        m = _RE_CMD.match(src, i + 1)
        return (src[i:m.end()], m.end()) if m else None
    return src[i], i + 1


def _wrap(x: str) -> str:
    """分式 / 根号的分子分母：单个记号不加括号，否则加括号。"""
    return x if _RE_TOKEN.fullmatch(re.sub(r"<[^>]+>", "", x)) else f"({x})"


def _math(src: str, html: bool) -> str | None:
    """公式源码（LaTeX 写法）→ 近似的可读写法：常见命令换成 Unicode，上下标换成上下标文字，分式写成 a/b。
    html=True 输出带 <sup> / <sub> 的 HTML；否则是纯文字（上下标写成 ^(…) / _(…)）。
    认不出的命令、配不平的花括号、夹着 $ 的都返回 None（调用方按源码排）。"""

    def run(s: str) -> str | None:
        out: list[str] = []
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == "\\":
                m = _RE_CMD.match(s, i + 1)
                if not m:
                    return None
                name, i = m.group(1), m.end()
                if name in ("frac", "dfrac", "tfrac"):
                    a = _brace(s, i)
                    b = _brace(s, a[1]) if a else None
                    x, y = (run(a[0]), run(b[0])) if a and b else (None, None)
                    if x is None or y is None:
                        return None
                    out.append(f"{_wrap(x)}/{_wrap(y)}")
                    i = b[1]
                elif name in _TEXTY:
                    g = _brace(s, i)
                    if not g:
                        return None
                    out.append(_esc(g[0]) if html else g[0])
                    i = g[1]
                elif name == "sqrt":
                    g = _brace(s, i)
                    x = run(g[0]) if g else None
                    if x is None:
                        return None
                    out.append(f"√({_wrap(x)})")
                    i = g[1]
                elif name in ("left", "right", "displaystyle", "limits", "nolimits"):
                    pass
                elif name in _SPACES:
                    out.append(_SPACES[name])
                elif name in _SYM:
                    out.append(_SYM[name])
                else:
                    return None
            elif ch in "^_":
                g = _brace(s, i + 1)
                x = run(g[0]) if g else None
                if x is None:
                    return None
                if html:
                    out.append(f"<sup>{x}</sup>" if ch == "^" else f"<sub>{x}</sub>")
                else:
                    out.append(f"^{_wrap(x)}" if ch == "^" else f"_({_wrap(x)})")
                i = g[1]
            elif ch == "{":
                g = _brace(s, i)
                x = run(g[0]) if g else None
                if x is None:
                    return None
                out.append(x)
                i = g[1]
            elif ch in "}$":
                return None
            else:
                out.append(_esc(ch) if html else ch)
                i += 1
        return "".join(out)

    return run(src.strip()) if src.strip() else None


def math_html(src: str) -> str:
    """一段公式 → HTML（近似写法；认不出的按源码排，带 math-src 样式）。"""
    got = _math(src, html=True)
    return f'<span class="math">{got}</span>' if got is not None else f'<span class="math math-src">{_esc(src.strip())}</span>'


def _plain(s: str) -> str:
    """行内 Markdown → 纯文字（标题文字、图片说明这些只要文字的地方用）：去掉粗体 / 斜体 / 删除线标记与反斜杠转义，
    代码、公式、链接只留内容，图片留说明。"""
    s = _RE_CODE.sub(lambda m: m.group(2), s)
    s = _RE_MATH.sub(lambda m: m.group(1), s)
    s = _RE_IMG.sub(lambda m: m.group(1), s)
    s = _RE_LINK.sub(lambda m: m.group(1), s)
    s = _RE_DEL.sub(lambda m: m.group(1), s)
    s = _RE_STRONG.sub(lambda m: m.group(1) or m.group(2), s)
    s = _RE_EM.sub(lambda m: m.group(1), s)
    s = _RE_ESC.sub(lambda m: m.group(1), s)
    return re.sub(r"\s+", " ", s).strip()


def _missing_image(alt: str, target: str) -> str:
    return "【图片未能插入：" + (_clean(alt, 40) or _clean(Path(urlsplit(target).path).name, 40) or "未命名图片") + "】"


def _image(alt: str, target: str, ctx: _Ctx) -> str:
    """图片引用 → <img>；占不下的留占位文字，原因写进告警。网络图片一律不取（离线环境）。"""
    parts = urlsplit(target)
    scheme = parts.scheme.lower()
    if scheme in ("http", "https", "ftp", "ftps"):
        _note(ctx.warnings, "离线环境不能引用网络图片，已留占位文字：" + _clean(target, 60))
        return _esc(_missing_image(alt, target))
    if scheme == "data":
        if re.match(r"data:image/(?:png|jpe?g|gif|bmp|webp);base64,", target, re.I):
            return f'<img src="{escape(target, quote=True)}" alt="{_esc(alt)}" />'
        _note(ctx.warnings, "图片不是支持的位图格式（png / jpg / gif / bmp / webp），已留占位文字：" + _clean(alt, 40))
        return _esc(_missing_image(alt, target))
    rel = unquote(parts.path) if len(scheme) > 1 else target
    path = Path(rel)
    if not path.is_absolute():
        path = Path(ctx.base_dir or ".") / rel
    path = path.resolve()
    root = Path(ctx.base_dir or ".").resolve()
    if not path.is_relative_to(root):                    # 只认 base_dir 里的图：工作目录之外的本地引用一律不取
        _note(ctx.warnings, "图片引用不在本篇的图片目录里，已留占位文字：" + _clean(rel, 60))
        return _esc(_missing_image(alt, target))
    if not path.is_file():
        _note(ctx.warnings, "图片文件找不到，已留占位文字：" + _clean(rel, 60))
        return _esc(_missing_image(alt, target))
    ext = path.suffix.lower()
    if ext not in IMAGE_EXT:
        _note(ctx.warnings, f"图片格式 {ext or '（无扩展名）'} 没法嵌进 PDF（支持 png / jpg / gif / bmp / svg / webp），已留占位文字："
             + _clean(rel, 60))
        return _esc(_missing_image(alt, target))
    if ctx.media is None:                                    # 没给落点：直接引用原文件
        return f'<img src="{path.resolve().as_uri()}" alt="{_esc(alt)}" />'
    ctx.n_img += 1
    name = f"img{ctx.n_img}{ext}"
    shutil.copyfile(path, ctx.media / name)
    return f'<img src="media/{name}" alt="{_esc(alt)}" />'


def _marks(text: str) -> str:
    """行内标记（粗体 / 斜体 / 删除线 / 反斜杠转义）→ HTML，其余文字转义。text 里已经没有代码、公式、图片、链接。"""
    saved: list[str] = []

    def keep(html: str) -> str:
        saved.append(html)
        return f"\x01{len(saved) - 1}\x01"

    text = _RE_ESC.sub(lambda m: keep(_esc(m.group(1))), text)
    text = _esc(text)
    text = _RE_STRONG.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", text)
    text = _RE_DEL.sub(r"<del>\1</del>", text)
    text = _RE_EM.sub(r"<em>\1</em>", text)
    return _RE_MARK.sub(lambda m: saved[int(m.group(1))], text)


def _inline(text: str, ctx: _Ctx) -> str:
    """一段行内 Markdown → HTML。顺序：代码 → 公式 → 图片 → 链接 → 转义与粗斜体，最后把暂存的占位换回来。"""
    saved: list[str] = []

    def keep(html: str) -> str:
        saved.append(html)
        return f"\x00{len(saved) - 1}\x00"

    text = _RE_CODE.sub(lambda m: keep("<code>" + _esc(" ".join(m.group(2).split())) + "</code>"), text)

    def _math_span(m: "re.Match") -> str:
        ctx.math = True
        return keep(math_html(m.group(1)))

    text = _RE_MATH.sub(_math_span, text)
    text = _RE_IMG.sub(lambda m: keep(_image(_plain(m.group(1)), m.group(2).strip(), ctx)), text)

    def _link(m: "re.Match") -> str:
        url = m.group(2).strip()
        if not _RE_LINK_OK.match(url):
            return _marks(m.group(1))
        return keep(f'<a href="{escape(url, quote=True)}">{_marks(m.group(1))}</a>')

    text = _RE_LINK.sub(_link, text)
    text = _marks(text)
    return _RE_SLOT.sub(lambda m: saved[int(m.group(1))], text).replace(_BR, "<br />")


def _inline_text(text: str, ctx: _Ctx) -> str:
    """一段行内 Markdown → 纯文字（降级路径用）：链接只留文字，图片留说明，公式按近似写法，硬换行换成换行符。"""
    saved: list[str] = []

    def keep(s: str) -> str:
        saved.append(s)
        return f"\x00{len(saved) - 1}\x00"

    def _math_text(m: "re.Match") -> str:
        ctx.math = True
        return keep(_math(m.group(1), html=False) or m.group(1).strip())

    text = _RE_CODE.sub(lambda m: keep(m.group(2)), text)
    text = _RE_MATH.sub(_math_text, text)
    text = _RE_IMG.sub(lambda m: keep("【图片：" + (_plain(m.group(1)) or "未命名图片") + "】"), text)
    text = _RE_LINK.sub(lambda m: keep(_plain(m.group(1))), text)
    text = _plain(text)
    return _RE_SLOT.sub(lambda m: saved[int(m.group(1))], text).replace(_BR, "\n")


# ============================ 块 → HTML ============================

def _table_html(header: list[str], aligns: list[str], rows: list[list[str]], ctx: _Ctx) -> str:
    n = len(header) or 1
    aligns = (aligns + [""] * n)[:n]

    def cell(text: str, tag: str, k: int) -> str:
        style = f' style="text-align:{aligns[k]}"' if aligns[k] else ""
        return f"<{tag}{style}>{_inline(_RE_CELL_BR.sub(_BR, text), ctx)}</{tag}>"

    out = ['<table class="tbl"><thead><tr>'] + [cell(h, "th", k) for k, h in enumerate((header + [""] * n)[:n])]
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>" + "".join(cell(c, "td", k) for k, c in enumerate((row + [""] * n)[:n])) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _list_html(ordered: bool, start: int, loose: bool, items: list, ctx: _Ctx) -> str:
    """列表 → <ul> / <ol>。紧凑列表的条目不包 <p>；松散列表、或条目里不止一段时包 <p>。嵌套列表作为条目的子块排在条目里。"""
    tag = "ol" if ordered else "ul"
    out = [f'<{tag} class="lst"' + (f' start="{start}"' if ordered and start != 1 else "") + ">"]
    for first, sub in items:
        blocks = ([("para", [first])] if first.strip() or not sub else []) + sub
        inner: list[str] = []
        for blk in blocks:
            if blk[0] == "para":
                html = _inline(_join_lines(blk[1]), ctx)
                inner.append(f"<p>{html}</p>" if loose or len(blocks) > 1 else html)
            else:
                inner.append(_block_html(blk, ctx))
        out.append("<li>" + "".join(inner) + "</li>")
    out.append(f"</{tag}>")
    return "".join(out)


def _block_html(blk: tuple, ctx: _Ctx) -> str:
    """一个块 → HTML（列表条目的那一段由调用方决定包不包 <p>）。"""
    kind = blk[0]
    if kind == "para":
        lines = blk[1]
        if len(lines) == 1 and _RE_IMG.fullmatch(lines[0]):    # 整段只有一张图：单独一行、居中
            return '<p class="fig">' + _inline(lines[0], ctx) + "</p>"
        return f"<p>{_inline(_join_lines(lines), ctx)}</p>"
    if kind == "list":
        return _list_html(blk[1], blk[2], blk[3], blk[4], ctx)
    if kind == "quote":
        return "<blockquote>" + "".join(_block_html(b, ctx) for b in blk[1]) + "</blockquote>"
    if kind == "table":
        return _table_html(blk[1], blk[2], blk[3], ctx)
    if kind == "code":
        lang = f' class="language-{blk[1]}"' if blk[1] else ""
        return f"<pre><code{lang}>{_esc(blk[2])}</code></pre>"
    if kind == "math":
        ctx.math = True
        got = _math(blk[1], html=True)
        return f'<div class="formula">{got}</div>' if got is not None else f'<div class="formula math-src">{_esc(blk[1])}</div>'
    if kind == "hr":
        return '<hr class="rule" />'
    return ""


def body_html(markdown: str, ctx: _Ctx, *, toc_depth: int = 2) -> tuple[str, list[tuple[int, str, str]]]:
    """正文 Markdown → (HTML, 目录条目 [(级别, 标题文字, 锚点 id)])。各级标题按出现次序起 id（h-1、h-2…）。"""
    out: list[str] = []
    entries: list[tuple[int, str, str]] = []
    n_head = 0
    for blk in _parse(markdown.split("\n")):
        if blk[0] == "heading":
            n_head += 1
            hid = f"h-{n_head}"
            if blk[1] <= toc_depth:
                entries.append((blk[1], _plain(blk[2]), hid))
            out.append(f'<h{blk[1]} id="{hid}">{_inline(blk[2], ctx)}</h{blk[1]}>')
        else:
            out.append(_block_html(blk, ctx))
    return "\n".join(out), entries


# ============================ 文档拼装 ============================

def furniture_css(header: str, title: str, wm: str) -> str:
    """页眉 / 页脚要用的几个值，以 CSS 变量交给模板：模板里写 @top-left { content: var(--hh-head) } 之类。
    封面那页（page: cover）这几个值置空，模板不用为封面另写规则。"""
    return (f":root {{ --hh-head: {_css_str(header)}; --hh-title: {_css_str(title)}; --hh-wm: {_css_str(wm)}; "
            "--hh-pageno: \"第 \" counter(page) \" 页 共 \" counter(pages) \" 页\"; }\n"
            '@page cover { --hh-head: ""; --hh-title: ""; --hh-wm: ""; --hh-pageno: ""; }\n')


def fonts_css() -> str:
    """平台自托管字体登记成固定家族名（HH Sans 黑体面 / HH Serif 宋体面 / HH Mono 等宽），模板的字体栈里带上它们：
    机器上没装仿宋 / 宋体 / 黑体 / 微软雅黑时，汉字仍有字可排，不至于变成方框。"""
    return "".join(f'@font-face {{ font-family: "{family}"; src: url("{path.as_uri()}"); }}\n' for family, path in find_fonts())


def cover_html(title: str, meta: dict, date_text: str) -> str:
    """封面：单位 / 标题 / 装饰线 / 副标题 / 汇报人等信息 / 日期（与 Word 引擎的封面同序）。"""
    out = ['<section class="cover">']
    if meta.get("org"):
        out.append(f'<p class="cover-org">{_esc(meta["org"])}</p>')
    out.append(f'<h1 class="cover-title">{_esc(title)}</h1><div class="cover-rule"></div>')
    if meta.get("subtitle"):
        out.append(f'<p class="cover-subtitle">{_esc(meta["subtitle"])}</p>')
    who = next((f"{label}：{meta[k]}" for k, label in (("presenter", "汇报人"), ("author", "编制")) if meta.get(k)), "")
    lines = [who, "部门：" + meta["dept"] if meta.get("dept") else "", "版本：" + meta["version"] if meta.get("version") else "",
             "文号：" + meta["doc_no"] if meta.get("doc_no") else ""]
    if any(lines):
        out.append('<div class="cover-meta">' + "".join(f"<p>{_esc(x)}</p>" for x in lines if x) + "</div>")
    out.append(f'<p class="cover-date">{_esc(date_text)}</p></section>')
    return "".join(out)


def toc_html(entries: list[tuple[int, str, str]]) -> str:
    """目录：每条一个指向标题锚点的链接，页码由模板的 target-counter 排出来。"""
    base = min((e[0] for e in entries), default=2)
    items = "".join(f'<li class="toc-entry lvl-{level - base}"><a href="#{hid}">{_esc(text)}</a></li>' for level, text, hid in entries)
    return f'<nav class="toc"><h1 class="toc-title">{TOC_TITLE}</h1><ul class="toc-list">{items}</ul></nav>'


def to_html(markdown: str, *, title: str = "", template: str = "", meta: dict | None = None, cover: bool = True, toc: bool = True,
            toc_depth: int = 2, header: str = BRAND, wm: str = "", base_dir: str = "", media: Path | None = None,
            warnings: list[str] | None = None, today: str = "") -> str:
    """规范 Markdown → 完整的 HTML 文档（纯函数：同样的输入得到同样的 HTML）。
    第一个一级标题是文档标题（只排封面 / 标题行，不在正文里重复）。toc 为 False 不出目录；章节标题不足 3 个也不出，并记一条告警。
    media 给了：图片拷到这个目录下再引用（相对路径 media/…）；没给：直接引用原文件。
    warnings 给了：转换中发现的问题（图片排不了、公式按近似排印）记进去。"""
    warns = [] if warnings is None else warnings
    ctx = _Ctx(warns, base_dir, media)
    lines = ("" if markdown is None else str(markdown)).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    info = dict(meta or {})
    ti = _title_line(lines)
    doc_title = _clean(title, 80) or (_plain(lines[ti][2:]) if ti is not None else "") or "未命名文档"
    body = "\n".join(lines[:ti] + lines[ti + 1:]) if ti is not None else "\n".join(lines)
    body, entries = body_html(body, ctx, toc_depth=max(1, min(6, int(toc_depth or 2))))
    if toc is False or len(entries) < MIN_TOC_ENTRIES:
        if toc is not False:
            _note(warns, f"正文只有 {len(entries)} 个章节标题，没有出目录")
        entries = []
    if ctx.math:
        _note(warns, MATH_NOTE)
    tpl_id = re.fullmatch(r"[A-Za-z0-9_-]{1,32}", (template or "").strip())
    parts = [f'<!DOCTYPE html>\n<html lang="zh-CN" data-template="{tpl_id.group(0) if tpl_id else DEFAULT_TEMPLATE}">\n<head>\n'
             f'<meta charset="utf-8" />\n<title>{_esc(doc_title)}</title>\n<meta name="author" content="瀚海明微" />\n</head>\n<body>\n']
    if cover is not False:
        parts.append(cover_html(doc_title, info, _date_text(today, info.get("date", ""))) + "\n")
    if entries:
        parts.append(toc_html(entries) + "\n")
    parts.append('<main class="body">\n')
    if cover is False or not entries:                        # 没封面、或正文没有章标题：正文开头排一行标题，免得第一页没有题目
        parts.append(f'<h1 class="doc-title">{_esc(doc_title)}</h1>\n')
    parts.append(body + "\n</main>\n</body>\n</html>\n")
    return "".join(parts)


# ============================ Markdown → 文档规格（降级路径） ============================

def _cut_section(blocks: list[tuple]) -> tuple[list[tuple], list[tuple]]:
    """块列表（第一个是章标题）→ (第一章的块, 第一章之后的块)。"""
    end = next((k for k in range(1, len(blocks)) if blocks[k][0] == "heading"), len(blocks))
    return blocks[1:end], blocks[end:]


def _summary_of(section: list[tuple]) -> dict | None:
    """一章只有段落 / 要点 → 内容摘要 {headline, points}；有别的块返回 None（按普通章出）。"""
    points: list[str] = []
    for blk in section:
        if blk[0] == "para":
            points.append(_plain(_join_lines(blk[1])))
        elif blk[0] == "list":
            points += [_plain(first) for first, _ in blk[4]]
        else:
            return None
    points = [p for p in (_clean(x, 200) for x in points) if p]
    return {"headline": points[0][:60], "points": points[1:12]} if points else None


def _spec_blocks(blk: tuple, ctx: _Ctx) -> list[dict]:
    """一个块 → 版式引擎的块列表（嵌套列表的内容接在外层列表之后，层级不保留）。"""
    kind = blk[0]
    if kind == "para":
        lines = blk[1]
        if len(lines) == 1 and _RE_IMG.fullmatch(lines[0]):
            _note(ctx.warnings, "文档转换组件出的稿里嵌不了图片，图片改排成一行说明")
            return [{"type": "para", "text": "【图片：" + (_plain(_RE_IMG.fullmatch(lines[0]).group(1)) or "未命名图片") + "】"}]
        return [{"type": "para", "text": _inline_text(_join_lines(lines), ctx)}]
    if kind == "list":
        out = [{"type": "numbered" if blk[1] else "bullets", "items": [_inline_text(first, ctx) for first, _ in blk[4]]}]
        for _, sub in blk[4]:
            for b in sub:
                out.extend(_spec_blocks(b, ctx))
        return out
    if kind == "quote":
        texts = []
        for b in blk[1]:
            if b[0] == "para":
                texts.append(_inline_text(_join_lines(b[1]), ctx))
            elif b[0] == "list":
                texts += [_inline_text(first, ctx) for first, _ in b[4]]
        return [{"type": "callout", "title": "", "text": "\n".join(t for t in texts if t)}]
    if kind == "code":
        return [{"type": "callout", "title": "代码" + (f"（{blk[1]}）" if blk[1] else ""), "text": blk[2]}]
    if kind == "math":
        ctx.math = True
        return [{"type": "callout", "title": "公式", "text": _math(blk[1].replace("\n", " "), html=False) or blk[1]}]
    if kind == "table":
        n = max([len(blk[1])] + [len(r) for r in blk[3]] or [1])
        return [{"type": "table", "columns": (blk[1] + [""] * n)[:n], "caption": "", "note": "",
                 "rows": [[_RE_CELL_BR.sub("\n", c) for c in (r + [""] * n)[:n]] for r in blk[3]]}]
    return []                                               # 分隔线：不出


def markdown_to_spec(markdown: str, *, title: str = "", meta: dict | None = None, toc: bool = True,
                     warnings: list[str] | None = None) -> dict:
    """规范 Markdown → 与 docx_layouts.build_docx 兼容的文档规格 dict（纯函数；降级路径用）。映射：
    二级标题 = 一级章（版式引擎自己排号「一、」「（一）」「1.」），三级 = 二级，更深 = 三级；标题开头已有的序号去掉，免得排两遍；
    段落 → para；短横线列表 → bullets，数字列表 → numbered（嵌套列表的内容接在外层列表之后，层级不保留）；
    管道表格 → table（列数取最宽的一行，窄的补空）；引用 → callout；代码块、公式块 → callout（标题「代码」/「公式」）；
    图片 → 一行「【图片：说明】」并告警；分隔线不出。
    第一个章标题之前的引言并入第一章（版式引擎的每一段正文都挂在一个带序号的标题下，单独成节会多出一个光秃秃的序号）；
    全文没有章标题时，整个正文作为一节、标题用文档标题。开头是「摘要」一章且只有段落 / 要点时，它排成版式引擎的「内容摘要」页。"""
    warns = [] if warnings is None else warnings
    ctx = _Ctx(warns)
    info = dict(meta or {})
    doc_title = _clean(title, 80) or "未命名文档"
    lines = ("" if markdown is None else str(markdown)).replace("\r\n", "\n").split("\n")
    ti = _title_line(lines)                                # 第一个一级标题是文档标题：只排封面，不进正文
    blocks = _parse(lines[:ti] + lines[ti + 1:] if ti is not None else lines)
    summary = None
    if blocks and blocks[0][0] == "heading" and blocks[0][1] == 2 and _RE_ORDINAL.sub("", blocks[0][2]).strip() in _SUMMARY_NAMES:
        first, rest = _cut_section(blocks)
        summary = _summary_of(first)
        if summary:
            blocks = rest
    sections: list[dict] = []
    lead: list[dict] = []                                    # 第一个章标题之前的块
    for blk in blocks:
        if blk[0] == "heading":
            sections.append({"level": max(1, min(3, blk[1] - 1)), "heading": _RE_ORDINAL.sub("", _plain(blk[2])).strip(), "blocks": []})
        else:
            (sections[-1]["blocks"] if sections else lead).extend(_spec_blocks(blk, ctx))
    if lead:
        if sections:
            sections[0]["blocks"] = lead + sections[0]["blocks"]
        else:
            sections = [{"level": 1, "heading": doc_title, "blocks": lead}]
    return {"version": 1, "kind": "pdf", "title": doc_title, "subtitle": info.get("subtitle", ""), "toc": toc is not False,
            "meta": {"org": info.get("org", ""), "author": info.get("author", ""), "date": info.get("date", "")},
            "summary": summary, "sections": sections, "todo": [], "sources": []}


# ============================ 排版与成品 ============================

def _offline_fetcher(wp) -> object:
    """给排版引擎用的取资源函数：只认本地文件（file:）与内嵌数据（data:）——离线环境，排版过程中不联网。
    WeasyPrint 70 起抓取器是一个类（URLFetcher，可限定协议）；更早的版本是「给 URL、返回内容」的函数。"""
    try:
        return wp.urls.URLFetcher(allowed_protocols=("file", "data"))
    except (AttributeError, TypeError):
        default = wp.urls.default_url_fetcher

        def fetch(url, *args, **kwargs):
            if urlsplit(url).scheme.lower() in ("http", "https", "ftp", "ftps"):
                raise OSError("离线环境不能引用网络资源：" + url[:120])
            return default(url, *args, **kwargs)

        return fetch


def _typeset(wp, html: str, css_text: str, base: Path) -> tuple[bytes, int]:
    """HTML + CSS → (PDF 字节, 页数)。样式表与文档共用一个字体配置，@font-face 才找得到。"""
    from weasyprint.text.fonts import FontConfiguration
    font_config = FontConfiguration()
    fetcher = _offline_fetcher(wp)
    sheet = wp.CSS(string=css_text, font_config=font_config, url_fetcher=fetcher)
    doc = wp.HTML(string=html, base_url=str(base), url_fetcher=fetcher).render(stylesheets=[sheet], font_config=font_config)
    return doc.write_pdf(), len(doc.pages)


def _pin_font(data: bytes) -> bytes | None:
    """嵌入的 TrueType / OpenType 字体：head 表里的修改时间钉成固定值，并把校验和改回去。不是这类字体返回 None。"""
    if len(data) < 12 or data[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf"):
        return None
    buf = bytearray(data)
    for k in range(struct.unpack_from(">H", buf, 4)[0]):
        tag, _checksum, off, _length = struct.unpack_from(">4sIII", buf, 12 + 16 * k)
        if tag == b"head" and off + 36 <= len(buf):
            struct.pack_into(">I", buf, off + 8, 0)             # checkSumAdjustment 先清零再算
            struct.pack_into(">Q", buf, off + 28, FONT_EPOCH)    # modified
            words = array.array("I")
            words.frombytes(bytes(buf) + b"\0" * (-len(buf) % 4))
            words.byteswap()
            struct.pack_into(">I", buf, off + 8, (0xB1B0AFBA - sum(words)) & 0xFFFFFFFF)
            return bytes(buf)
    return None


def stable_pdf(data: bytes) -> bytes:
    """成品 PDF 归一成可重复的形态：嵌入字体里的修改时间钉成固定值，去掉创建 / 修改时间、文件 ID 与 XMP 元数据。
    做不了（没有 pypdf，或这份 PDF 的结构不认识）就原样返回——文件照样能用，只是不保证逐字节可重复。"""
    try:
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import StreamObject
        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
        for ref in getattr(writer, "_objects", None) or []:
            try:
                obj = ref.get_object() if ref is not None else None
                if isinstance(obj, StreamObject) and ("/Length1" in obj or obj.get("/Subtype") in ("/Type1C", "/CIDFontType0C", "/OpenType")):
                    pinned = _pin_font(obj.get_data())
                    if pinned is not None:
                        obj.set_data(pinned)
            except Exception:  # noqa: BLE001 —— 这一个字体流改不动就算了，别的照改
                pass
        info = getattr(writer, "metadata", None)                # LibreOffice 写的创建时间
        for key in ("/CreationDate", "/ModDate"):
            if info is not None and key in info:
                del info[key]
        root = getattr(writer, "_root_object", None)
        if root is not None and "/Metadata" in root:
            del root["/Metadata"]                               # XMP 元数据里同样有时间与文档 ID
        if hasattr(writer, "_ID"):
            writer._ID = None
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
    except Exception:  # noqa: BLE001 —— 归一只是锦上添花：失败了不影响出稿
        return data


def _verify(data: bytes) -> None:
    """读回成品：不是 PDF、或小得不像一份文档，都当失败（不输出空文件）。"""
    if not data.startswith(b"%PDF-") or len(data) < 800:
        raise RenderError(EMPTY_PDF, reason=f"pdf output is {len(data)} bytes")


# ============================ 引擎 ============================

class PdfRenderer(Renderer):
    """Markdown + 模板 → .pdf（流程、选项见模块头）。不连库、不调模型；同样的输入出同样的文件。"""
    format = "pdf"

    def render(self, markdown: str, out_path: str, *, title: str = "", template: str = "", options: dict | None = None,
               style_params: dict | None = None) -> RenderResult:
        opts = dict(options or {})
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".docstudio_pdf_", dir=str(out.parent)))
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
        checked = _check(markdown, "pdf")                      # 调用方没过校验也能出文件：这里自己过一遍（幂等）
        warnings += checked.warnings
        if not checked.markdown.strip():
            raise RenderError("没有可渲染的内容")
        tpl_path, tpl_id, note = _template(template)
        _note(warnings, note)
        depth = max(1, min(6, int(opts.get("toc_depth") or 2)))
        heads = _outline(checked.markdown, depth)
        has_h1 = bool(heads) and heads[0][0] == 1
        doc_title = _clean(title, 80) or _clean(opts.get("title"), 80) or (heads[0][1] if has_h1 else "") or "未命名文档"
        n_entries = len(heads) - (1 if has_h1 else 0)          # 正文里进目录的章节标题数
        want_toc = _truthy(opts, "toc", True)
        today = str(opts.get("today") or dt.date.today().isoformat())
        cover, wm, owner = _truthy(opts, "cover", True), _truthy(opts, "wm", True), str(opts.get("owner") or "")
        meta = _meta(opts)
        header_text = _clean(BRAND if opts.get("header") is None else str(opts.get("header")), 40)
        mark = f"水印：{_clean(owner, 40) or '未记录操作人'} / {today}（操作人水印，导出自动附加）" if wm else ""
        media = work / "media"
        media.mkdir(parents=True, exist_ok=True)
        html = to_html(checked.markdown, title=doc_title, template=tpl_id, meta=meta, cover=cover, toc=want_toc, toc_depth=depth,
                       header=header_text, wm=mark, base_dir=str(opts.get("base_dir") or ""), media=media, warnings=warnings, today=today)
        engine, why = _engine(opts)
        if engine is not None:
            try:
                css_text = tpl_path.read_text(encoding="utf-8") + "\n" + furniture_css(header_text, _clean(doc_title, 30), mark) + fonts_css()
                data, pages = _typeset(engine, html, css_text, work)
                _verify(data)
                return RenderResult(path=self._save(stable_pdf(data), work), engine="weasyprint", warnings=warnings, pages=pages)
            except RenderError:
                raise
            except Exception as e:  # noqa: BLE001 —— 排版引擎自己出的错：改走降级路径，不让用户空手
                _note(warnings, f"{FALLBACK_ENGINE_NOTE}（{type(e).__name__}）")
                why = why or "排版时出错"
        if not any(w.startswith(FALLBACK_ENGINE_NOTE) for w in warnings):
            _note(warnings, FALLBACK_NOTE)
        soffice, layouts = find_soffice(str(opts.get("soffice") or "")), _layouts()
        missing = [text for text, absent in ((f"weasyprint 不可用（{why}）", True), ("没有找到 LibreOffice", not soffice),
                                             ("版式模块 docx_layouts 不在", layouts is None)) if absent]
        if not soffice or layouts is None:                    # 两条路都走不通才报「没有组件」；weasyprint 那条进 reason 备查
            raise RenderError(NO_COMPONENT, reason="；".join(missing)[:300])
        if not cover:
            _note(warnings, COVER_NOTE)
        spec = markdown_to_spec(checked.markdown, title=doc_title, meta=meta, toc=want_toc and n_entries >= MIN_TOC_ENTRIES,
                                warnings=warnings)
        tmp = work / "out.pdf"
        info = layouts.render_pdf(spec, str(tmp), style_params=_look(tpl_id), owner=owner, wm=wm, soffice=soffice,
                                  converter=layouts.to_pdf, today=today)
        if info.get("engine") == "unavailable" or not tmp.is_file() or tmp.stat().st_size == 0:
            raise RenderError(CONVERT_FAILED, reason=_clean(info.get("reason") or "LibreOffice 没有产出文件", 200))
        data = stable_pdf(tmp.read_bytes())
        _verify(data)
        return RenderResult(path=self._save(data, work), engine="libreoffice", warnings=warnings, pages=info.get("pages"))

    @staticmethod
    def _save(data: bytes, work: Path) -> str:
        path = work / "out.pdf"
        path.write_bytes(data)
        return str(path)


register("pdf", "hanhai_server.docstudio.render.pdf:PdfRenderer")
