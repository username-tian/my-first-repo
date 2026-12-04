# -*- coding: utf-8 -*-
"""Markdown 规范校验器（D164）：模型写的 Markdown → 规范 Markdown + 错误清单 + 自动修正说明。

口径见 docs/docstudio-design.md §3.2。纯标准库、纯函数、幂等（对已规范的文本再校验一次不再改动）；
各渲染引擎（Word / PDF / PPT）吃的都是它输出的 markdown，所以这里只做「确定是对的」修正，拿不准的不动。

规范
- 第一个一级标题是文档标题；章用二级、节用三级，不跳级；正文是段落 / 列表 / 管道表格 / 引用，公式用 $…$ / $$…$$。
- 自动修正（warnings，每条说明改了什么）：
  换行统一成 LF；去 BOM、零宽字符与控制字符；整篇被 ``` 包住时去掉外层围栏；去开头的 YAML 元数据块；
  标题写法（#标题 → # 标题、去掉结尾的 #、空标题行删除、下划线式标题改成 #）；正文里的一级标题整体降一级、
  跳级的降回上一级之下；标题前的开场白（短、无结构）删掉；列表符号统一成 -，顶层列表顶格；
  表格补分隔行 / 分隔行挪到表头下 / 行补齐或截到表头列数 / 粘在一起的两张表分开；
  HTML：<br> 变硬换行（反斜杠换行），其余标签转义成可见文字；去掉段首缩进与行尾空白（行尾两个空格的硬换行统一成反斜杠）；
  相邻两块之间补一个空行、连续空行并成一个（标题后保持原样；围栏代码与 $$ 公式块里面不动）。
- 修不了（errors，给模型重写或给用户看）：没有一级标题；标题之前有正文；正文为空 / 只有标题 / 过短；表格列结构对不上。
- 不动：中文全角标点与用词、围栏代码与公式块的内容、表格单元格里的 <br>（单元格放不下硬换行，各引擎自己处理）。

注意：本模块不写 `from __future__ import annotations`——沙箱 worker 按路径加载模块时不登记 sys.modules，
那种加载方式下带该导入的 @dataclass 会直接报 AttributeError（12-04 实测）；类型标注在 3.10+ 直接写就能用。"""
import re
from dataclasses import dataclass, field

__all__ = ["CheckResult", "check", "outline", "title_of"]

MIN_BODY_CHARS = {"docx": 30, "pdf": 30, "pptx": 10, "xlsx": 0}    # 正文至少多少字（演示与表格线放宽；xlsx 不看 markdown）
MAX_HEADING = 6
STAT_KEYS = ("headings", "paragraphs", "chars", "tables", "lists", "formulas", "images", "quotes", "code_blocks", "list_blocks")
NO_TITLE = "没有一级标题：文档第一行需要是标题（写成「# 标题」），章用「## 」，节用「### 」"
_HASH_MSG = "标题写法规范化（{n} 处：# 后补空格 / 去掉结尾的 # / 删掉空标题 / 下划线式改成 #）"
_MAX_MATH_LINES = 40                      # $$ 块最多跨这么多行，再长就当普通文字（免得一个落单的 $$ 把后文全护住）
_TALK_MAX_LINES, _TALK_MAX_CHARS = 2, 80  # 标题前的「开场白」最多这么长才自动删
_TITLE_MAX_CHARS = 40                     # 下划线式标题：上面那行不超过这么多字才认成标题，否则当成分割线

_RE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_RE_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*))?[ \t]*$")     # 规范写法：# 后面有空格
_RE_TIGHT = re.compile(r"^ {0,3}(#{1,6})([^# \t].*)$")                 # #标题：# 后面直接跟字
_RE_CLOSE_HASH = re.compile(r"[ \t]+#+[ \t]*$")
_RE_SETEXT = re.compile(r"^ {0,3}(=+|-{3,})[ \t]*$")
_RE_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_RE_ITEM = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+)(.*)$")
_RE_EMPTY_ITEM = re.compile(r"^([ \t]*)([-*+])$")
_RE_QUOTE = re.compile(r"^((?: {0,3}>)+[ \t]?)(.*)$")
_RE_SEP = re.compile(r"^\s*\|?[ \t]*:?-+[ :]?(?:[ \t]*\|[ \t]*:?-+[ :]?)*[ \t]*\|?[ \t]*$")
_RE_TABLE_LINE = re.compile(r"^\s*\||\|\s*$|\|.*\|")
_RE_TOKEN = re.compile(r"`+[^`]*`+|<[^<>]{1,400}>")
_RE_BR = re.compile(r"<br\s*/?>", re.I)
_TAGS = ("p br hr div span b i u s em strong sub sup small big font color center h1 h2 h3 h4 h5 h6 ul ol li dl dt dd "
         "table thead tbody tfoot tr td th caption img a code pre blockquote del ins mark kbd samp var abbr cite q "
         "section article header footer nav aside main details summary html head body title meta link script style "
         "iframe video audio source figure figcaption")
_RE_TAG = re.compile(r"</?(?:%s)(?:\s+[a-zA-Z_:][-\w:.]*(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)*\s*/?>"
                     % "|".join(sorted(_TAGS.split(), key=len, reverse=True)), re.I)
_RE_UNFINISHED = re.compile(r"[，,、（(]$")     # 上一行停在这些标点后：下一行多半是折行续文
_RE_CHATTER = re.compile(r"好的|以下是|以下为|下面是|下面为|下面给|为您|根据您|按照?您|按要求|当然|希望|如需|如有|请查收|请查阅")
_RE_LEAD = re.compile(r"^[ \t\u3000]+")
_RE_TRAIL = re.compile(r"[ \t\u3000]+$")
_RE_YAML_KV = re.compile(r"^[ \t]*(?:[A-Za-z_][\w.-]*:|-\s)")
_RE_INLINE_MATH = re.compile(r"(?<![\$\\])\$(?!\$|\s)([^$\n]+?)(?<!\s)\$(?!\$)")
_RE_IMAGE = re.compile(r"!\[[^\]]*\]\(")
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))


@dataclass
class CheckResult:
    markdown: str = ""                                  # 修正后的文本（修不了的原样保留）
    errors: list[str] = field(default_factory=list)     # 修不了的：给模型重写或给用户看的中文说明
    warnings: list[str] = field(default_factory=list)   # 自动修了什么
    stats: dict[str, int] = field(default_factory=dict) # headings / paragraphs / chars / tables / lists / formulas / images …


class _Notes:
    """自动修正的记录：同一类改动合并成一条，按首次出现的顺序输出。"""

    def __init__(self) -> None:
        self._items: dict[str, list] = {}

    def add(self, key: str, template: str, n: int = 1, extra: str = "") -> None:
        it = self._items.setdefault(key, [template, 0, ""])
        it[1] += n
        if extra:
            it[2] = extra

    def lines(self) -> list[str]:
        return [t.format(n=n, extra=extra) for t, n, extra in self._items.values()]


# ============================ 小工具 ============================

def _split(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _indent(s: str) -> int:
    return len(s) - len(s.lstrip(" \t"))


def _plain(s: str) -> str:
    """去掉行内标记，留下看得见的文字（标题、统计用）。"""
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]*)\]\[[^\]]*\]", r"\1", s)
    s = re.sub(r"(\*\*|__|~~)(.+?)\1", r"\2", s)
    s = re.sub(r"(?<![\w*])\*(?![\s*])(.+?)(?<![\s*])\*(?![\w*])", r"\1", s)
    return s.replace("`", "").strip()


def _heading_at(line: str) -> tuple[int, str]:
    """ATX 标题行 → (级别, 标题文字)。调用方先用正则判过这是标题行。"""
    m = _RE_HEADING.match(line)
    if m:
        return len(m.group(1)), _RE_CLOSE_HASH.sub("", m.group(2) or "").strip()
    m = _RE_TIGHT.match(line)
    return len(m.group(1)), _RE_CLOSE_HASH.sub("", m.group(2)).strip()


def _mode(nums: list[int]) -> int:
    return max(set(nums), key=nums.count) if nums else 1


def _is_sep(line: str) -> bool:
    return "|" in line and bool(_RE_SEP.match(line))


def _cells(line: str) -> list[str]:
    """管道行 → 单元格（去掉首尾竖线、按未转义的 | 切分、去空白）。"""
    s = line.strip().replace("\\|", "\x00")
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.replace("\x00", "\\|").strip() for c in s.split("|")]


def _fmt_row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _snippet(cells: list[str]) -> str:
    return "、".join(c for c in cells if c)[:30] or "（空表头）"


# ============================ 扫描：每行的块类型 ============================

def _alone(lines: list[str], kinds: list[str], i: int) -> bool:
    """#标题 这种没空格的写法只在「前面是空行 / 文首，后面是空行 / 标题 / 文末」时才认成标题。"""
    if i > 0 and kinds[i - 1] != "blank":
        return False
    if i == len(lines) - 1 or not lines[i + 1].strip():
        return True
    nxt = lines[i + 1]
    return bool(_RE_HEADING.match(nxt) or _RE_TIGHT.match(nxt) or _RE_SETEXT.match(nxt))


def _title_like(line: str) -> bool:
    s = _plain(line.strip())
    return 0 < len(s) <= _TITLE_MAX_CHARS and s[-1] not in "。；;！!？?，,：:、"


def _lazy(prev: str) -> bool:
    """列表项 / 引用后面紧跟一行没缩进的文字：上一行停在逗号等处才算折行续文；否则当新的一段（中间补空行）。"""
    return bool(_RE_UNFINISHED.search(prev.rstrip()))


def _scan(lines: list[str]) -> tuple[list[str], list[bool]]:
    """每行的块类型与「受保护」标记（围栏代码、$$ 公式块：里面不做任何修正）。"""
    n = len(lines)
    kinds, prot = ["blank"] * n, [False] * n
    i = 0
    while i < n:
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        m = _RE_FENCE.match(lines[i])
        if m:
            mark = m.group(1)
            close = re.compile(r"^ {0,3}%s{%d,}[ \t]*$" % (re.escape(mark[0]), len(mark)))
            j = i + 1
            while j < n and not close.match(lines[j]):
                j += 1
            j = min(j, n - 1)
            for k in range(i, j + 1):
                kinds[k], prot[k] = "fence", True
            i = j + 1
            continue
        if s == "$$":
            j = i + 1
            while j < n and lines[j].strip() != "$$" and j - i <= _MAX_MATH_LINES:
                j += 1
            if j < n and lines[j].strip() == "$$":
                for k in range(i, j + 1):
                    kinds[k], prot[k] = "math", True
                i = j + 1
                continue
        if len(s) > 4 and s.startswith("$$") and s.endswith("$$"):
            kinds[i], prot[i] = "math", True
            i += 1
            continue
        if _RE_HEADING.match(lines[i]) or (_RE_TIGHT.match(lines[i]) and _alone(lines, kinds, i)):
            kinds[i] = "heading"
        elif _RE_SETEXT.match(lines[i]) and i > 0 and kinds[i - 1] == "para" and _title_like(lines[i - 1]):
            kinds[i - 1], kinds[i] = "heading", "setext"
        elif _RE_HR.match(lines[i]):
            kinds[i] = "hr"
        elif _RE_QUOTE.match(lines[i]):
            kinds[i] = "quote"
        elif _RE_ITEM.match(lines[i]) or _RE_EMPTY_ITEM.match(lines[i]):
            m2 = _RE_ITEM.match(lines[i]) or _RE_EMPTY_ITEM.match(lines[i])
            kinds[i] = "bullet" if m2.group(2) in "-*+" else "ordered"
        elif "|" in s and _RE_TABLE_LINE.search(lines[i]):
            kinds[i] = "table"
        else:
            kinds[i] = "para"
        i += 1
    return kinds, prot


def _segments(lines: list[str], kinds: list[str]) -> list[tuple[str, int, int]]:
    """连续的行归成块：[(类型, 起始行, 结束行的下一行)]。列表块吞掉自己的续行；顶层换了符号种类就算另一张列表。"""
    segs: list[tuple[str, int, int]] = []
    i, n = 0, len(lines)
    while i < n:
        k = kinds[i]
        if k == "blank":
            i += 1
            continue
        if k in ("bullet", "ordered"):
            base, typ, j = _indent(lines[i]), k, i + 1
            while j < n:
                if kinds[j] in ("bullet", "ordered"):
                    if _indent(lines[j]) <= base and kinds[j] != typ:
                        break
                elif not (kinds[j] == "para" and (_indent(lines[j]) > 0 or _lazy(lines[j - 1]))):
                    break
                j += 1
            segs.append(("list", i, j))
            i = j
            continue
        if k == "quote":
            j = i + 1
            while j < n and (kinds[j] == "quote" or (kinds[j] == "para" and _lazy(lines[j - 1]))):
                j += 1
            segs.append(("quote", i, j))
            i = j
            continue
        j = i + 1
        while j < n and kinds[j] == k:
            j += 1
        segs.append((k, i, j))
        i = j
    return segs


def _plan(levels: list[int]) -> tuple[list[int], bool, int]:
    """各级标题的原始级别 → (归一后的级别, 正文是否整体降了一级, 跳级被降下来的个数)。
    有一级标题时：正文里再出现的一级标题及其后各级顺延一级；比上一级深出两级以上的，降到上一级之下。
    没有一级标题时不挪动（只保证不跳级，第一个标题保持原级别）。"""
    out = list(levels)
    t = next((k for k, lv in enumerate(out) if lv == 1), None)
    start = 0 if t is None else t + 1
    prev = None if t is None else 1
    shifted = jumps = 0
    if t is not None and 1 in out[start:]:
        for k in range(start, len(out)):
            out[k] = min(MAX_HEADING, out[k] + 1)
        shifted = 1
    for k in range(start, len(out)):
        if prev is not None and out[k] > prev + 1:
            out[k] = prev + 1
            jumps += 1
        prev = out[k]
    return out, bool(shifted), jumps


# ============================ 各步修正 ============================

def _drop_yaml(lines: list[str], notes: _Notes) -> list[str]:
    """开头的 YAML 元数据块（--- / 键: 值 / ---）：渲染出来是一堆「键: 值」，删掉。"""
    first = next((k for k, ln in enumerate(lines) if ln.strip()), None)
    if first is None or lines[first].strip() != "---":
        return lines
    for j in range(first + 1, min(len(lines), first + 30)):
        if lines[j].strip() in ("---", "..."):
            if any(":" in lines[q] for q in range(first + 1, j)):
                del lines[first:j + 1]
                notes.add("yaml", "去掉了开头的 YAML 元数据块")
            break
        if lines[j].strip() and not _RE_YAML_KV.match(lines[j]):
            break
    return lines


def _unwrap_fence(lines: list[str], notes: _Notes) -> list[str]:
    """整篇被一对 ``` 围栏包住（小模型常见）：去掉外层围栏。围栏带语言名（如 python）的不动。"""
    idx = [k for k, ln in enumerate(lines) if ln.strip()]
    if len(idx) < 2:
        return lines
    a, b = idx[0], idx[-1]
    m = _RE_FENCE.match(lines[a])
    if not m or m.group(2).strip().lower() not in ("", "markdown", "md"):
        return lines
    if not re.fullmatch(r" {0,3}`{3,}[ \t]*", lines[b]) or lines[b].strip()[0] != m.group(1)[0]:
        return lines
    if not any(not lines[k].strip() for k in range(a + 1, b)):
        return lines                                   # 中间一个空行都没有：这就是一个代码块，不是包装
    del lines[b]
    del lines[a]
    notes.add("wrap", "去掉了包住整篇内容的外层代码围栏")
    return lines


def _pre_clean(lines: list[str], notes: _Notes) -> list[str]:
    """零宽 / 控制字符、行首制表符（围栏与公式块里不动）。做完行内容变了，后面要重新扫描。"""
    _, prot = _scan(lines)
    n_zero = n_tab = 0
    for i, ln in enumerate(lines):
        if prot[i]:
            continue
        new = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", ln.translate(_ZERO_WIDTH))
        n_zero += len(ln) - len(new)
        m = re.match(r"\t+", new)
        if m:
            new = "    " * len(m.group(0)) + new[m.end():]
            n_tab += 1
        lines[i] = new
    if n_zero:
        notes.add("zero", "去掉了 {n} 个零宽 / 控制字符", n_zero)
    if n_tab:
        notes.add("tab", "行首制表符换成空格（{n} 行）", n_tab)
    return lines


def _fix_heading_syntax(lines: list[str], notes: _Notes) -> list[str]:
    """标题行统一成「# 级别 + 空格 + 文字」；空标题删除；下划线式标题改成 #。"""
    kinds, _ = _scan(lines)
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        if kinds[i] == "setext":
            i += 1
            continue
        if kinds[i] != "heading":
            out.append(lines[i])
            i += 1
            continue
        setext = i + 1 < n and kinds[i + 1] == "setext"
        lv, text = (1 if "=" in lines[i + 1] else 2, lines[i].strip()) if setext else _heading_at(lines[i])
        if not text:
            notes.add("hash", _HASH_MSG)
            i += 1
            continue
        canon = "#" * lv + " " + text
        if canon != lines[i]:
            notes.add("hash", _HASH_MSG)
        out.append(canon)
        i += 1
    return out


def _fix_structure(lines: list[str], errors: list[str], notes: _Notes) -> list[str]:
    """标题层级 + 标题前的内容（开场白删掉；成段的内容报错、不删）。"""
    kinds, _ = _scan(lines)
    hs = [(i, _heading_at(ln)[0]) for i, ln in enumerate(lines) if kinds[i] == "heading"]
    t = next((k for k, (_, lv) in enumerate(hs) if lv == 1), None)
    ti, talk = 0, False
    if t is None:
        errors.append(NO_TITLE)                     # 没有标题行：层级照旧归一（只降跳级的），不整体挪动
    else:
        ti = hs[t][0]
        pre = [(i, ln) for i, ln in enumerate(lines[:ti]) if ln.strip()]
        if pre:
            shown = " / ".join(_plain(ln.strip()) for _, ln in pre)
            talk = (len(pre) <= _TALK_MAX_LINES and all(kinds[i] == "para" for i, _ in pre)
                    and len(shown) <= _TALK_MAX_CHARS and _RE_CHATTER.search(shown))
            if talk:
                notes.add("talk", "删掉了标题前的开场白：「{extra}」", extra=shown)
            else:
                errors.append(f"第一个一级标题之前有 {len(pre)} 行正文：规范要求第一行就是文档标题（「# 标题」），正文写在标题之后")
    plan, shifted, jumps = _plan([lv for _, lv in hs])
    if shifted:
        notes.add("shift", "正文里又出现了一级标题：已整体降一级（一级标题只用于文档标题），其后的各级标题跟着顺延")
    if jumps:
        notes.add("jump", "{n} 个标题跳了级，已降到上一级之下", jumps)
    out = list(lines)
    for (i, old), new in zip(hs, plan):
        if new != old:
            out[i] = "#" * new + " " + _heading_at(lines[i])[1]
    return out[ti:] if talk else out


def _aligns(sep_cells: list[str]) -> list[str]:
    out = []
    for c in sep_cells:
        c = c.strip()
        left, right = c.startswith(":"), c.endswith(":")
        out.append(":---:" if left and right else "---:" if right else ":---" if left else "---")
    return out


def _fix_table(seg: list[str], errors: list[str], notes: _Notes) -> list[str]:
    """一段连续的含竖线的行 → 规范的管道表格。不像表格的原样返回；列结构对不上的记错误、不改动。"""
    if all(_is_sep(x) for x in seg):                     # 全是分隔行：不是表格（多半是想画分割线），不动
        return seg
    seps = [j for j, x in enumerate(seg) if _is_sep(x)]
    if len(seps) > 1:                       # 两张表粘在一起（中间没有空行）：从第二张的表头前切开，各修各的
        cut = max(1, seps[1] - 1)
        head2 = _snippet(_cells(seg[cut]))
        notes.add(f"tbl-split-{id(seg):x}", "表格：把粘在一起的两张表分开（第二张的表头是「{extra}」）", extra=head2)
        return _fix_table(seg[:cut], errors, notes) + [""] + _fix_table(seg[cut:], errors, notes)
    cells = [_cells(x) for x in seg]
    msg: list[str] = []
    if seps:
        k = seps[0]
        if k == 0:
            header, old_sep = None, []
            n = _mode([len(c) for c in cells[1:]] or [1])
        else:
            header, n = cells[0], len(cells[0])
            old_sep = _cells(seg[k])
            if k > 1:
                msg.append("分隔行不在表头下面，已挪到表头下面")
        data = [q for q in range(1, len(seg)) if q != k]
    else:
        if not (len(seg) >= 2 and all(x.strip().startswith("|") and x.strip().endswith("|") for x in seg)):
            return seg                      # 不像表格（可能是带竖线的文字）：不动
        header, n, old_sep = cells[0], len(cells[0]), []
        data = list(range(1, len(seg)))
        msg.append("补上分隔行")
    rows = [cells[q] for q in data]
    if header is not None and rows:
        wide = [r for r in rows if len(r) > n and any(c for c in r[n:])]
        if len(wide) * 2 > len(rows):       # 多数数据行都比表头宽：是表头没对齐，截掉会丢内容，交给模型重写
            errors.append(f"表格「{_snippet(header)}」的列对不上：表头只有 {n} 列，多数数据行却有 "
                          f"{_mode([len(r) for r in wide])} 列，没法自动补齐；请让表头与数据行的列数一致（每一列都用 | 隔开）")
            return seg
    padded = cut = 0
    fixed: list[list[str]] = []
    for r in rows:
        if len(r) < n:
            r, padded = r + [""] * (n - len(r)), padded + 1
        elif len(r) > n:
            r, cut = r[:n], cut + 1
        fixed.append(r)
    if padded:
        msg.append(f"{padded} 行补齐到 {n} 列")
    if cut:
        msg.append(f"{cut} 行多出的单元格截掉")
    if old_sep and len(old_sep) != n:
        msg.append(f"分隔行按表头改成 {n} 列")
    if msg:
        notes.add(f"tbl-{id(seg):x}", "表格「{extra}」：" + "，".join(msg), extra=_snippet(header or []))
    out: list[str] = []
    if header is not None:
        out.append(seg[0])
    if old_sep and len(old_sep) == n:
        out.append(seg[seps[0]])            # 分隔行列数对得上：保留原行（对齐方式不变）
    else:
        out.append(_fmt_row((_aligns(old_sep) + ["---"] * n)[:n]))
    for q, r in zip(data, fixed):
        out.append(seg[q] if r == cells[q] else _fmt_row(r))
    return out


def _fix_tables(lines: list[str], errors: list[str], notes: _Notes) -> list[str]:
    kinds, _ = _scan(lines)
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        if kinds[i] != "table":
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < n and kinds[j] == "table":
            j += 1
        out.extend(_fix_table(lines[i:j], errors, notes))
        i = j
    return out


def _fix_lists(lines: list[str], notes: _Notes) -> list[str]:
    """列表符号统一成 -；顶层列表顶格（缩进 4 格以上的列表会被 pandoc 当成代码块）。块内相对缩进不变。"""
    kinds, _ = _scan(lines)
    out = list(lines)
    for kind, i0, i1 in _segments(lines, kinds):
        if kind != "list":
            continue
        base = _indent(lines[i0])
        if base:
            notes.add("list-indent", "去掉了列表整体的前置缩进（{n} 处）")
        for k in range(i0, i1):
            m = _RE_ITEM.match(lines[k]) or _RE_EMPTY_ITEM.match(lines[k])
            if m and m.lastindex == 4:
                indent, marker, sp, rest = m.groups()
                if marker in ("*", "+"):
                    marker = "-"
                    notes.add("bullet", "列表符号统一成 -（{n} 处）")
                out[k] = indent[base:] + marker + sp + rest
            elif m:
                indent, marker = m.groups()
                out[k] = indent[base:] + ("-" if marker in ("*", "+") else marker)
            else:
                out[k] = lines[k][min(_indent(lines[k]), base):]
    return out


def _html(s: str, br: str, notes: _Notes) -> str:
    """HTML 标签处理：<br> 换成 br（段内硬换行 / 标题里空格 / 单元格里保留 <br>），其余标签转义成可见文字；
    行尾的 <br> 去掉（行本身就换行）。行内代码里的原样保留。"""
    out, pos = [], 0
    for m in _RE_TOKEN.finditer(s):
        tok = m.group(0)
        if tok.startswith("`"):
            continue
        new = tok
        if _RE_BR.fullmatch(tok):
            new = "" if not s[m.end():].strip() else br
            if new != tok:
                notes.add("br", "<br> 处理成换行（{n} 处）")
        elif _RE_TAG.fullmatch(tok):
            new = tok.replace("<", "&lt;").replace(">", "&gt;")
            notes.add("tag", "HTML 标签转义成可见文字（{n} 处；标签不是规范写法，请改用 Markdown 标记）")
        out.append(s[pos:m.start()])
        out.append(new)
        pos = m.end()
    out.append(s[pos:])
    return "".join(out)


def _fix_inline(lines: list[str], kinds: list[str], notes: _Notes) -> list[str]:
    """段首缩进、行尾空白（行尾两个空格的硬换行统一成反斜杠）、HTML 标签。按块处理；块与块之间的空行原样保留。"""
    out: list[str] = []
    pos = 0
    for kind, i0, i1 in _segments(lines, kinds):
        out.extend(lines[pos:i0])
        pos = i1
        seg = lines[i0:i1]
        if kind in ("fence", "math", "hr"):
            out.extend(seg)
            continue
        if kind == "table":
            out.extend(_html(x, "<br>", notes) for x in seg)
            continue
        br = " " if kind == "heading" else "\\\n"     # 段内 <br> = 硬换行（反斜杠换行，pandoc / CommonMark 都认）
        for pos_in, ln in enumerate(seg):
            more = pos_in < len(seg) - 1
            if kind == "heading":
                marks, _, body = ln.partition(" ")
                first = cont = marks + " "
            elif kind == "list":
                m = _RE_ITEM.match(ln) or _RE_EMPTY_ITEM.match(ln)
                if m and m.lastindex == 4:
                    ind, mark, sp, body = m.groups()
                    first, cont = ind + mark + sp, " " * len(ind + mark + sp)
                elif m:
                    ind, mark = m.groups()
                    first, cont, body = ind + mark + " ", " " * (len(ind) + len(mark) + 1), ""
                else:                               # 列表项的续行：缩进原样保留
                    ind = _indent(ln)
                    first = cont = ln[:ind]
                    body = ln[ind:]
            elif kind == "quote":
                m = _RE_QUOTE.match(ln)
                if m:
                    first, body = m.group(1), m.group(2)
                    cont = first if first.endswith(" ") else first + " "
                else:                               # 引用块的懒续行（行首没写 >）：补上引用符号，免得渲染时并进上一行
                    first = cont = "> "
                    body = ln.strip()
                    notes.add("quote-cont", "引用块里行首没写 > 的续行补上了 >（{n} 行）")
            else:
                lead = _RE_LEAD.match(ln)
                body = ln[lead.end():] if lead else ln
                if lead and body:
                    notes.add("indent", "去掉了段首缩进（{n} 处）")
                first = cont = ""
            body = body.lstrip("\u3000")
            m2 = _RE_TRAIL.search(body)
            if m2:
                hard = "  " in m2.group(0)
                body = body[:m2.start()]
                if hard and more:
                    body += "\\"                    # 行尾两个空格 = 硬换行，统一写成反斜杠（编辑器不会把它吃掉）
                notes.add("trail", "去掉了行尾空白（{n} 处）")
            pieces = _html(body, br, notes).split("\n")
            out.append((first + pieces[0]).rstrip() if kind != "list" else first + pieces[0])
            out.extend(cont + p.lstrip() for p in pieces[1:])
    out.extend(lines[pos:])
    return out


def _hygiene(lines: list[str], notes: _Notes) -> list[str]:
    """相邻两块之间恰好一个空行（标题后面保持原样），连续空行并成一个，首尾空行去掉。"""
    kinds, _ = _scan(lines)
    out: list[str] = []
    prev_kind, prev_end = None, -1
    added = merged = 0
    for kind, i0, i1 in _segments(lines, kinds):
        gap = i0 - prev_end - 1                     # 两块之间原有的空行数
        if out:
            if prev_kind == "heading":
                if gap > 0:
                    out.append("")
                if gap > 1:
                    merged += 1
            else:
                if gap == 0:
                    added += 1
                elif gap > 1:
                    merged += 1
                out.append("")
        out.extend(lines[i0:i1])
        prev_kind, prev_end = kind, i1 - 1
    if added:
        notes.add("gap-add", "相邻两块之间补了空行（{n} 处）", added)
    if merged:
        notes.add("gap-merge", "连续空行并成一个（{n} 处）", merged)
    return out


# ============================ 统计、错误与对外接口 ============================

def _visible(line: str, kind: str) -> str:
    """一行里看得见的文字（统计字数用）。"""
    if kind == "heading":
        return _heading_at(line)[1]
    if kind == "list":
        m = _RE_ITEM.match(line) or _RE_EMPTY_ITEM.match(line)
        return (m.group(4) if m.lastindex == 4 else "") if m else line.strip()
    if kind == "quote":
        return _RE_QUOTE.match(line).group(2)
    if kind == "table":
        return "".join(_cells(line))
    if kind == "hr":
        return ""
    return line.strip()


def _measure(lines: list[str], kinds: list[str], segs: list[tuple[str, int, int]], title_idx: int | None) -> tuple[dict[str, int], int, int]:
    """统计 + 正文字数 + 正文里的标题行数。字数：去空白后的字符数，已去掉 Markdown 标记；各级标题不计入正文字数。"""
    st: dict[str, int] = dict.fromkeys(STAT_KEYS, 0)
    body_heads = 0
    for kind, i0, i1 in segs:
        if kind == "heading":
            st["headings"] += i1 - i0
            body_heads += (i1 - i0) - (1 if i0 <= (title_idx if title_idx is not None else -1) < i1 else 0)
            continue
        if kind == "para":
            st["paragraphs"] += 1
        elif kind == "list":
            st["list_blocks"] += 1
            st["lists"] += sum(1 for k in range(i0, i1) if kinds[k] in ("bullet", "ordered"))
        elif kind == "table":
            # 有分隔行、也有别的行才算一张表（全是分隔行的是想画分割线）
            st["tables"] += 1 if any(_is_sep(lines[k]) for k in range(i0, i1)) and any(not _is_sep(lines[k]) for k in range(i0, i1)) else 0
        elif kind == "quote":
            st["quotes"] += 1
        elif kind == "fence":
            st["code_blocks"] += 1
        elif kind == "math":
            st["formulas"] += 1
        for k in range(i0, i1):
            if kinds[k] == "fence":
                if _RE_FENCE.match(lines[k]):
                    continue
                text = lines[k].strip()
            elif kinds[k] == "math":
                text = lines[k].replace("$$", "")
            else:
                text = _plain(_visible(lines[k], kind))
                st["images"] += len(_RE_IMAGE.findall(lines[k]))
                st["formulas"] += len(_RE_INLINE_MATH.findall(lines[k]))
            st["chars"] += sum(1 for ch in text if not ch.isspace())
    return st, st["chars"], body_heads


def _content_errors(body_chars: int, body_heads: int, title_idx: int | None, min_chars: int) -> list[str]:
    if body_chars == 0:
        if title_idx is None:
            return ["正文为空：没有收到任何内容"]
        if body_heads:
            return ["只有标题没有正文：各级标题下面没有任何段落、列表、表格或公式，请把每一节的内容写出来"]
        return ["正文为空：文档只有一个标题，标题下面没有任何内容，请写出正文"]
    if body_chars < min_chars:
        return [f"正文过短：正文只有 {body_chars} 字（至少 {min_chars} 字），内容明显不完整，请写完整后再给出"]
    return []


def _prepared(markdown: str) -> list[str]:
    """title_of / outline 用的轻量整理：去 YAML 块、外层围栏，标题写法规范化（不做修正，只求认得出标题）。"""
    lines = _split("" if markdown is None else str(markdown))
    notes = _Notes()
    lines = _unwrap_fence(_drop_yaml(lines, notes), notes)
    return _fix_heading_syntax(lines, notes)


def check(markdown: str, format: str = "docx") -> CheckResult:
    """校验并自动修正。format 只影响「正文过短」的门槛（docx / pdf 30 字，pptx 10 字，xlsx 不看 markdown）。"""
    res = CheckResult()
    fmt = (format or "docx").strip().lower()
    notes = _Notes()
    text = "" if markdown is None else str(markdown)
    if text.startswith("\ufeff"):
        text = text[1:]
        notes.add("bom", "去掉了开头的 BOM")
    n_cr = text.count("\r")
    lines = _split(text)
    if n_cr:
        notes.add("newline", "换行符统一成 LF（{n} 处）", n_cr)
    if not any(ln.strip() for ln in lines):
        res.markdown, res.stats, res.warnings = "", dict.fromkeys(STAT_KEYS, 0), notes.lines()
        if fmt != "xlsx":
            res.errors.append("正文为空：没有收到任何内容")
        return res
    lines = _drop_yaml(lines, notes)
    lines = _unwrap_fence(lines, notes)
    lines = _pre_clean(lines, notes)
    lines = _fix_heading_syntax(lines, notes)
    lines = _fix_structure(lines, res.errors, notes)
    lines = _fix_tables(lines, res.errors, notes)
    lines = _fix_lists(lines, notes)
    lines = _fix_inline(lines, _scan(lines)[0], notes)
    lines = _hygiene(lines, notes)
    kinds, _ = _scan(lines)
    segs = _segments(lines, kinds)
    title_idx = next((i for i, ln in enumerate(lines) if kinds[i] == "heading" and _heading_at(ln)[0] == 1), None)
    st, body_chars, body_heads = _measure(lines, kinds, segs, title_idx)
    res.markdown, res.stats, res.warnings = "\n".join(lines), st, notes.lines()
    if fmt != "xlsx":
        res.errors += [e for e in _content_errors(body_chars, body_heads, title_idx, MIN_BODY_CHARS.get(fmt, 30)) if e not in res.errors]
    return res


def title_of(markdown: str) -> str:
    """第一个一级标题的文字；没有就返回空串。"""
    lines = _prepared(markdown)
    kinds, _ = _scan(lines)
    for i, ln in enumerate(lines):
        if kinds[i] == "heading" and _heading_at(ln)[0] == 1:
            return _plain(_heading_at(ln)[1])
    return ""


def outline(markdown: str, max_level: int = 2) -> list[tuple[int, str]]:
    """文档大纲 [(级别, 标题文字)]：含文档标题（一级），只收级别 ≤ max_level 的；级别按校验器的口径归一。"""
    lines = _prepared(markdown)
    kinds, _ = _scan(lines)
    hs = [(i, _heading_at(ln)[0]) for i, ln in enumerate(lines) if kinds[i] == "heading"]
    plan = _plan([lv for _, lv in hs])[0]
    return [(lv, _plain(_heading_at(lines[i])[1])) for (i, _), lv in zip(hs, plan) if lv <= max_level]
