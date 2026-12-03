# -*- coding: utf-8 -*-
"""知识库入库的结构化解析（D157）——先按版面分区，再按区类型还原成带标记的正文。

借的是 RAGFlow DeepDoc 的思路（版面分析 → 区块类型 → 分别解析 → 带上下文的切片），实现是自己的：
不引入模型文件、不引入第三方源码；离线 / 涉密环境运行时不访问网络。

为什么要有它：此前 PDF / Word 入库只抽纯文字层——公文里常见无框线三线表，单元格文字纵向居中，
同一行的字在 y 上错开 5pt，纯文字层读出来是错位的两行（「650 130」与「司局级」各占一行）；
标题层级、页码、表格边界全丢，检索命中与引用都是碎的。

取词两个后端，版面算法只有一套：
- 强：pdfplumber（MIT；装了才用）——逐字坐标 / 字号 / 字体，框线表格直接给外框，字体回退混排的行按字重排；
- 弱：pypdf 的 visitor 回调——每段文字运行的起点 x / y、字号、字体。交付镜像里只有 pypdf 时走这条，
  仍能分行列、认无框线表格（逐字推进按「中文 1 个字宽、西文 0.55 个字宽」估，框线表格靠对齐认）。
两种后端在同一份样例上还原出的表格一致。

输出是带标记的正文（与 xlsx / csv 入库同一种「语言」，由 textproc.split_marked 切片）：
    # 文档标题             ← 第 1 页顶部、字号 ≥ 1.7 倍正文的行；Word 的「标题」样式
    ## 章 / 节级标题        ← 字号大一级，或「第X章 / 第X节」；「一、」→ ###，「（一）」「1.」→ ####
    【第N页】              ← PDF 每页开头
    | 表头 | 表头 |         ← 表格：pipe 表，表头一行 + 分隔行 + 数据行（单元格里的竖线转义）
    | --- | --- |
    | 值 | 值 |
反复出现的页眉页脚、页码不进正文；Word 的页眉页脚只在末尾出现一次。

入口只有 extract_structured：失败返回 (None, 原因)，调用方（routers/kb.py）回落到原来的纯文字层。
页数与耗时设上限（pdfplumber 逐字取坐标约 0.15 秒 / 页，千页文档要两分半钟）——超限同样回落。"""
from __future__ import annotations

import bisect
import os
import re
import statistics
import time
from collections import Counter
from dataclasses import dataclass, field

from . import ocr as _ocr

try:
    import pdfplumber
except Exception:  # noqa: BLE001
    pdfplumber = None

MAX_PAGES = int(os.environ.get("HANHAI_KBPAGES", "300"))              # 超过这个页数不做版面解析
TIME_BUDGET = float(os.environ.get("HANHAI_KBPARSE_SECS", "20"))     # 单篇版面解析的时间上限（秒）

_CJK = r"\u3400-\u9fff\u3000-\u303f\uff00-\uffef"
_CJK_END = re.compile(rf"[{_CJK}]$")
_CJK_START = re.compile(rf"^[{_CJK}]")
_BOLD_FONT = re.compile(r"bold|heavy|black|semibold|simhei", re.I)
_PAGENO = re.compile(r"^\s*[-—–\s]*(第\s*\d+\s*页|\d{1,4}|[IVXLC]{1,6})\s*[-—–/\s]*$", re.I)
_HEAD_NUM = [
    (2, re.compile(r"^\s*第\s*[一二三四五六七八九十百零〇\d]+\s*[章节部分篇编][\s　]*.{0,40}$")),
    (3, re.compile(r"^\s*[一二三四五六七八九十]{1,3}\s*[、.．].{0,40}$")),
    (4, re.compile(r"^\s*[（(]\s*[一二三四五六七八九十]{1,3}\s*[)）].{0,40}$")),
    (4, re.compile(r"^\s*\d{1,2}(?:\.\d{1,2}){0,2}\s+[^\d].{0,40}$")),
]
_NUM_CELL = re.compile(r"^[\s¥￥$%,.．\d０-９×xX/年月日天元人%＋+\-—~～:：]+$")
_PUNCT = re.compile(r"[。，；：、！？;,!?:：()（）《》〈〉〔〕\[\]【】「」『』“”\"'·.．]")
_PARA_START = re.compile(r"^\s*(第\s*[一二三四五六七八九十百零〇\d]+\s*条|[一二三四五六七八九十]{1,3}\s*[、.．]|"
                         r"[（(]\s*[一二三四五六七八九十\d]{1,3}\s*[)）]|\d{1,2}(?:\.\d{1,2}){0,2}\s+[^\d]|"
                         r"[•·◆■□●○▪➢]|[（(]\s*\d{1,2}\s*[)）])")
_SENT_END = ("。", "！", "？", "；", "!", "?", ";")
_HEAD_STYLE = re.compile(r"^(?:Heading|标题)\s*(\d)?$")


@dataclass
class _W:
    """一个词（强后端：pdfplumber 的 word；弱后端：文字运行按空格切开的一段）。"""
    x0: float
    top: float
    x1: float
    bottom: float
    size: float
    bold: bool
    text: str


@dataclass
class _Line:
    words: list[_W] = field(default_factory=list)

    @property
    def top(self) -> float:
        return min(w.top for w in self.words)

    @property
    def bottom(self) -> float:
        return max(w.bottom for w in self.words)

    @property
    def x0(self) -> float:
        return min(w.x0 for w in self.words)

    @property
    def x1(self) -> float:
        return max(w.x1 for w in self.words)

    @property
    def size(self) -> float:
        return statistics.median(w.size for w in self.words)

    @property
    def bold(self) -> bool:
        return all(w.bold for w in self.words)

    @property
    def text(self) -> str:
        return _join(self.words)


def _glue(a: str, b: str, gap: float = 0.0, em: float = 10.0) -> str:
    """两段文字接起来：版面上真有空隙（≥ 0.15 字宽）才留空格；任一侧是中文（含全角标点）直接接；
    其余（英文 / 数字两侧）留一个空格。"""
    if not a:
        return b
    if gap >= 0.15 * em:
        return a + " " + b
    if _CJK_END.search(a) or _CJK_START.match(b):
        return a + b
    return a + " " + b


def _join(words: list[_W]) -> str:
    """一行（或一个单元格）里的词拼回文字，词与词的间隔按版面上的实际空隙算。"""
    out = ""
    for i, w in enumerate(words):
        gap = (w.x0 - words[i - 1].x1) if i else 0.0
        out = _glue(out, w.text, gap, w.size or 10.0) if out else w.text
    return out.strip()


# ---------------- 取词：强后端 ----------------

def _words_pdfplumber(page) -> list[_W]:
    """逐词坐标 + 字号 + 字体（extra_attrs：字号或字体一变就断成另一个词，所以每个词的属性是单值）。"""
    words = []
    for wd in page.extract_words(x_tolerance=1.5, y_tolerance=3, keep_blank_chars=False,
                                 extra_attrs=["size", "fontname"]):
        sz = wd.get("size")
        sz = statistics.median(sz) if isinstance(sz, (list, tuple)) else float(sz or 0)
        font = wd.get("fontname") or ""
        font = " ".join(font) if isinstance(font, (list, tuple)) else str(font)
        words.append(_W(float(wd["x0"]), float(wd["top"]), float(wd["x1"]), float(wd["bottom"]),
                        sz, bool(_BOLD_FONT.search(font)), wd["text"]))
    return words


def _reorder_interleaved(lines: list[_Line], chars: list[dict]) -> list[_Line]:
    """字体回退混排（同一行里两种字体交错出字，例如平台自己生成的文件标题）：按词的起点排序会把字序打乱，
    这种行按「字」的 x 坐标重排。只动词与词在 x 上重叠的行。"""
    if not chars:
        return lines
    tops = [c["top"] for c in chars]
    out = []
    for ln in lines:
        overlap = any(b.x0 < a.x1 - 1.0 for a, b in zip(ln.words, ln.words[1:]))
        if not overlap:
            out.append(ln)
            continue
        a, b = bisect.bisect_left(tops, ln.top - 1.5), bisect.bisect_left(tops, ln.bottom + 1.5)
        cs = sorted((chars[i] for i in range(a, b) if ln.x0 - 1.5 <= chars[i]["x0"] <= ln.x1 + 1.5),
                    key=lambda c: c["x0"])
        ws: list[_W] = []
        for c in cs:
            if c.get("upright") is False:
                continue
            sz, font = float(c.get("size") or 0), str(c.get("fontname") or "")
            bold = bool(_BOLD_FONT.search(font))
            prev = ws[-1] if ws else None
            if prev and prev.bold == bold and abs(prev.size - sz) < 0.3 \
                    and c["x0"] - prev.x1 < 1.5 and c["text"] != " ":
                prev.text += c["text"]
                prev.x1 = float(c["x1"])
                prev.bottom = max(prev.bottom, float(c["bottom"]))
            else:
                ws.append(_W(float(c["x0"]), float(c["top"]), float(c["x1"]), float(c["bottom"]), sz, bold, c["text"]))
        if ws:
            out.append(_Line([w for w in ws if w.text.strip()]))
    return out


def _ruled_tables(page) -> list[tuple]:
    """框线表格（pdfplumber 的线策略）：只取外框，行列自己按坐标重切——与无框线表格同一口径，
    也避免单元格纵向居中造成的错行。"""
    out = []
    try:
        for t in page.find_tables():
            rows = t.extract()
            if rows and any(any(c for c in (r or [])) for r in rows):
                out.append(tuple(float(v) for v in t.bbox))
    except Exception:  # noqa: BLE001
        pass
    return out


# ---------------- 取词：弱后端 ----------------

def _words_pypdf(page) -> list[_W]:
    """pypdf 的 visitor 回调：每段文字运行给起点 x / y、字号、字体。PDF 的 y 轴朝上，这里翻成朝下；
    运行里的字按估算宽度逐个推进（中文 1 个字宽、西文 0.55 个字宽），够分行列、认列分隔。"""
    runs: list[tuple] = []
    height = float(page.mediabox.height)

    def visit(text, cm, tm, font_dict, font_size):
        if not text or not text.strip():
            return
        a, b, c, d, e, f = (float(v) for v in cm)
        x = tm[4] * a + tm[5] * c + e
        y = tm[4] * b + tm[5] * d + f
        scale = (a * a + b * b) ** 0.5
        fs = float(font_size or 0) * scale
        name = str((font_dict or {}).get("/BaseFont", "")) if font_dict else ""
        runs.append((x, y, fs, bool(_BOLD_FONT.search(name)), text, scale))

    page.extract_text(visitor_text=visit)
    words: list[_W] = []
    for x, y, fs, bold, text, scale in runs:
        cx, buf, bx = x, "", x
        for ch in text:
            adv = fs * scale * (1.0 if _CJK_START.match(ch) else 0.55)
            if ch.isspace():
                if buf:
                    words.append(_W(bx, height - y - fs * 0.88, bx + (cx - adv - bx), height - y + fs * 0.22,
                                    fs, bold, buf))
                cx, buf, bx = cx + adv, "", cx + adv
                continue
            if not buf:
                bx = cx
            buf += ch
            cx += adv
        if buf:
            words.append(_W(bx, height - y - fs * 0.88, bx + (cx - bx), height - y + fs * 0.22, fs, bold, buf))
    return words


# ---------------- 版面 ----------------

def _lines_of(words: list[_W]) -> list[_Line]:
    """按 y 聚成行：同一行里的字允许有 0.8 个字高的错位（单元格纵向居中就是这样，行高一些的表能错开半个字）；
    正文的行距 ≥ 1.15 个字高，不会被并到一行。"""
    words = sorted(words, key=lambda w: (w.top, w.x0))
    lines: list[_Line] = []
    for w in words:
        if lines:
            ln = lines[-1]
            if abs(w.top - ln.top) <= 0.6 * max(w.size, 1.0):
                ln.words.append(w)
                continue
        lines.append(_Line([w]))
    for ln in lines:
        ln.words.sort(key=lambda w: w.x0)
    return lines


def _row_cells(ln: _Line, em: float) -> list[list[_W]]:
    """一行按宽间隔（≥ 1.2 em）切成单元格：无框线表格的列间是空的，文字行里没有这么宽的空。"""
    ws = ln.words
    cells, cur = [], [ws[0]]
    for a, b in zip(ws, ws[1:]):
        if b.x0 - a.x1 >= max(9.0, 1.2 * em):
            cells.append(cur)
            cur = []
        cur.append(b)
    cells.append(cur)
    return cells


def _line_gaps(ln: _Line, em: float) -> list[tuple[float, float]]:
    return [(a.x1, b.x0) for a, b in zip(ln.words, ln.words[1:]) if b.x0 - a.x1 >= max(9.0, 1.2 * em)]


def _tabular_runs(lines: list[_Line], em: float) -> list[tuple[int, int]]:
    """对齐式表格（无框线也认）：连续若干行都有宽间隔、且间隔的位置前后对得上（列差不多在同一些 x 上）、
    单元格短（是表不是分栏的正文）。返回 [(起始行, 结束行(不含))]。"""
    out, i, n = [], 0, len(lines)
    cells = [_row_cells(ln, em) if ln.words else [] for ln in lines]
    while i < n:
        if len(cells[i]) < 2:
            i += 1
            continue
        j, seen = i + 1, _line_gaps(lines[i], em)
        while j < n:
            g = _line_gaps(lines[j], em)
            ok = len(cells[j]) >= 2 and lines[j].top - lines[j - 1].bottom < 2.5 * em and any(
                min(hi, hj) - max(lo, lj) > -6 for lo, hi in seen for lj, hj in g)
            if not ok:
                break
            seen += g
            j += 1
        rows = cells[i:j]
        if j - i >= 2 and _valid_table(rows):
            out.append((i, j))
        i = max(j, i + 1)
    return out


def _valid_table(rows: list[list[list[_W]]]) -> bool:
    texts = [t for r in rows for c in r if (t := _join(c)).strip()]
    if len(texts) < len(rows) * 1.5:
        return False
    lens = sorted(len(t) for t in texts)
    numeric = sum(1 for t in texts if _NUM_CELL.match(t))
    return lens[len(lens) // 2] <= 30 or numeric >= len(texts) * 0.5


def _align_columns(rows: list[list[list[_W]]]) -> list[list[str]]:
    """各行的单元格对到同一组列上：以单元格最多的一行定列数；某行单元格更多（表头合并单元格之类）时
    在它的间隔处把列拆开，某行单元格少（有空格）时按 x 重叠最大的列放。"""
    base = max(range(len(rows)), key=lambda r: len(rows[r]))
    spans = [[min(w.x0 for w in c), max(w.x1 for w in c)] for c in rows[base]]
    grid: list[list[list[_W] | None]] = [[None] * len(spans) for _ in rows]
    for ri, row in enumerate(rows):
        for c in row:
            x0, x1 = min(w.x0 for w in c), max(w.x1 for w in c)
            best, k = max((max(0.0, min(x1, hi) - max(x0, lo)), kk) for kk, (lo, hi) in enumerate(spans))
            if best <= 0:                              # 落在现有列之间：新开一列
                k = sum(1 for lo, hi in spans if hi <= x0)
                spans.insert(k, [x0, x1])
                for g in grid:
                    g.insert(k, None)
            elif grid[ri][k] is not None:              # 同一列已有本行的一个单元格：在这一格里拆列
                spans[k][1] = max(w.x1 for w in grid[ri][k])
                k2 = k + 1
                spans.insert(k2, [x0, x1])
                for gg in grid:
                    gg.insert(k2, None)
                k = k2
            grid[ri][k] = c
            spans[k][0] = min(spans[k][0], x0)
            spans[k][1] = max(spans[k][1], x1)
    return [[_join(c) if c else "" for c in g] for g in grid]


def _table_md(rows: list[_Line]) -> str:
    """表格行 → pipe 表（表头一行 + 分隔行 + 数据行）。第一行当表头。"""
    em = statistics.median(ln.size for ln in rows)
    grid = _align_columns([_row_cells(ln, em) for ln in rows])
    ncol = max(len(g) for g in grid)
    grid = [(g + [""] * ncol)[:ncol] for g in grid]
    while ncol > 1 and all(not g[-1].strip() for g in grid):
        grid = [g[:-1] for g in grid]
        ncol -= 1
    if ncol < 2 or len(grid) < 2:
        return "\n".join(ln.text for ln in rows)
    head, body = grid[0], grid[1:]
    if not any(c.strip() for c in head) and body:
        head, body = body[0], body[1:]
    out = ["| " + " | ".join(_cell(c) for c in head) + " |", "|" + " --- |" * ncol]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in body]
    return "\n".join(out)


def _cell(s: str) -> str:
    return (s or "").strip().replace("|", "\\|").replace("\n", " ")[:200]


def _gutter(lines: list[_Line], em: float) -> float | None:
    """双栏版心：多数行在同一个位置被一个宽间隔分成两段长文字——这不是表格，是两栏。"""
    if len(lines) < 8:
        return None
    votes, total = [], 0
    for ln in lines:
        total += 1
        for lo, hi in _line_gaps(ln, em):
            left = [w for w in ln.words if w.x1 <= lo]
            right = [w for w in ln.words if w.x0 >= hi]
            if left and right and len(_join(left)) > 30 and len(_join(right)) > 30:
                votes.append((lo, hi))
    if len(votes) < total * 0.45:
        return None
    votes.sort()
    best, cur = [], []
    for g in votes:
        if cur and g[0] > cur[-1][1] + 6:
            best = cur if len(cur) > len(best) else best
            cur = []
        cur.append(g)
    best = cur if len(cur) > len(best) else best
    if len(best) < max(2, int(len(votes) * 0.5)):
        return None
    return (statistics.median(g[0] for g in best) + statistics.median(g[1] for g in best)) / 2


def _head_level(ln: _Line, body: float, on_first_page_top: bool) -> int:
    """标题层级：0 = 不是标题。≥ 1.7 倍正文的大字 = 文档标题（1）；其余先认编号形态（「第一章」永远是章级，
    不管字号大多少），再按字号分两级（≥ 1.35 → 2，≥ 1.15 → 3），最后是「整行加粗的短行」。"""
    t = ln.text.strip()
    if not t or len(t) > 42 or t.endswith(("。", "；", "，", ",", "！", "？", ":", "：", ";")):
        return 0
    ratio = ln.size / body if body else 1
    if ratio >= 1.7:
        return 1
    for lvl, rx in _HEAD_NUM:                     # 有编号的先认编号：「第一章」永远是章级，不管字号大多少
        if rx.match(t):
            return lvl
    if ratio >= 1.35:
        return 2
    if ratio >= 1.15:
        return 3
    if ln.bold and len(t) <= 20 and ratio >= 1.0 and not _NUM_CELL.match(t):
        return 3
    return 0


def _footer_like(ln: _Line, prev: _Line | None, height: float, em: float, n_lines: int) -> bool:
    """页面最底下的孤立短行（「内部资料 注意保存」这类）：单页文档没法靠「跨页重复」来认。"""
    t = re.sub(r"\s", "", ln.text)
    return (ln.top > 0.90 * height and len(t) <= 14 and not _PUNCT.search(t) and n_lines >= 3
            and (prev is None or ln.top - prev.bottom > 2.5 * em))


def _new_paragraph(prev: _Line, nx: _Line, pitch: float, em: float, left: float, right_edge: float,
                   body: float) -> bool:
    """下一行是不是另起一段。中文版式里可靠的信号依次是：编号开头（第X条 / 一、/（一）/ 1.）、标题行、
    首行缩进、上一行没排到版心右缘、上一行以句末标点收尾且离右缘还远、行距明显大于本页行距。"""
    t = nx.text
    if _PARA_START.match(t) or _head_level(nx, body, False):
        return True
    if nx.x0 >= left + 1.0 * em and len(prev.text) >= 12:
        return True
    if prev.x1 < right_edge - 1.2 * em:
        return True
    if prev.text.rstrip().endswith(_SENT_END) and prev.x1 < right_edge - 0.6 * em:
        return True
    return nx.top - prev.top > 1.45 * pitch


def _layout_page(words: list[_W], height: float, page_no: int, ruled: list[tuple],
                 body: float, chars: list[dict] | None = None) -> str:
    """一页 → 带标记的文本。"""
    if not words:
        return ""
    em = body or 10.0
    lines = _lines_of(words)
    if chars:
        lines = _reorder_interleaved(lines, chars)
    # 页眉页脚带里的页码行不进正文（反复出现的页眉页脚文字由调用方跨页再滤一遍）
    lines = [ln for ln in lines if ln.words
             and not ((ln.top < 0.075 * height or ln.bottom > 0.925 * height) and _PAGENO.match(ln.text))]
    if not lines:
        return ""
    gutter = _gutter(lines, em)
    flows: list[list[_Line]] = [lines]
    if gutter is not None:
        left, right = [], []
        for ln in lines:
            lw = [w for w in ln.words if (w.x0 + w.x1) / 2 < gutter]
            rw = [w for w in ln.words if (w.x0 + w.x1) / 2 >= gutter]
            if lw:
                left.append(_Line(lw))
            if rw:
                right.append(_Line(rw))
        flows = [left, right]
    blocks: list[tuple[float, int, str]] = []      # (top, 栏序, 文本块)
    for fi, fl in enumerate(flows):
        blocks += [(top, fi, b) for top, b in _layout_flow(fl, height, page_no, ruled, body)]
    text = "\n\n".join(b for _t, _f, b in blocks)
    return (f"【第{page_no}页】\n\n" if text else "") + text


def _layout_flow(fl: list[_Line], height: float, page_no: int, ruled: list[tuple],
                 body: float) -> list[tuple[float, str]]:
    """一栏文字 → [(top, 文本块)]：框线表格 → 对齐式（无框线）表格 → 页脚孤行 / 标题 / 段落。
    D161 起单独成函数：扫描件的版面识别（kbparse_ocr）把自己的识别框按同一口径聚成行、分好栏之后，
    每一栏也走这里出段落与标题——PDF 文字与识别框共用同一套段落 / 无框线表格的判定。"""
    em = body or 10.0
    if not fl:
        return []
    long_lines = [ln for ln in fl if len(ln.text) >= 25]
    right_edge = max((ln.x1 for ln in long_lines), default=max(ln.x1 for ln in fl))
    left = Counter(round(ln.x0) for ln in fl if len(ln.text) >= 25).most_common(1)
    left = left[0][0] if left else min(ln.x0 for ln in fl)
    used = [False] * len(fl)
    fblocks: list[tuple[float, str]] = []
    # ① 框线表格（强后端给的外框）：框里的行全部拿走
    for x0, top, x1, bottom in ruled:
        inside = [k for k, ln in enumerate(fl) if not used[k] and ln.x0 >= x0 - 3 and ln.x1 <= x1 + 3
                  and ln.top >= top - 3 and ln.bottom <= bottom + 3]
        if len(inside) >= 2:
            fblocks.append((top, _table_md([fl[k] for k in inside])))
            for k in inside:
                used[k] = True
    # ② 对齐式表格
    rest_idx = [k for k, ln in enumerate(fl) if not used[k]]
    for a, b in _tabular_runs([fl[k] for k in rest_idx], em):
        ks = rest_idx[a:b]
        fblocks.append((fl[ks[0]].top, _table_md([fl[k] for k in ks])))
        for k in ks:
            used[k] = True
    # ③ 其余行：页脚孤行 / 标题 / 段落
    live = [k for k, ln in enumerate(fl) if not used[k]]
    # 本页的行距（相邻行 top 差里较小的一半的中位数）：段间距明显大于它
    tops = [fl[k].top for k in live]
    pitches = sorted(b - a for a, b in zip(tops, tops[1:]) if 0 < b - a < 5 * em)
    pitch = statistics.median(pitches[:max(1, len(pitches) // 2)]) if pitches else 1.6 * em
    pos = 0
    while pos < len(live):
        k = live[pos]
        ln = fl[k]
        pos += 1
        if _footer_like(ln, fl[live[pos - 2]] if pos >= 2 else None, height, em, len(live)):
            continue
        lvl = _head_level(ln, body, page_no == 1 and ln.top < 0.35 * height)
        if lvl == 1 and page_no != 1:
            lvl = 2                                   # 「#」只留给文档标题（第 1 页顶部那个最大的字）
        if lvl:
            fblocks.append((ln.top, "#" * lvl + " " + ln.text.strip()))
            continue
        txt = ln.text
        while pos < len(live):
            nx = fl[live[pos]]
            if _new_paragraph(ln, nx, pitch, em, left, right_edge, body) \
                    or _footer_like(nx, ln, height, em, len(live)):
                break
            txt = _glue(txt, nx.text)
            pos += 1
            ln = nx
        fblocks.append((fl[k].top, txt))
    return sorted(fblocks, key=lambda x: x[0])


def _norm_hf(s: str) -> str:
    return re.sub(r"[\d\s\-—–/年月日第页共]+", "", s)[:40]


def _drop_repeated_edges(pages: list[str]) -> tuple[list[str], int]:
    """跨页滤页眉页脚：每页首尾的短行，去掉数字后在 ≥ 一半的页里重复出现就删；标题行 / 表格行不当页眉页脚。
    返回 (各页正文, 滤掉的不同页眉页脚的种数)。数字版 PDF 与扫描件（kbparse_ocr）共用。"""
    head_foot: Counter = Counter()
    edges = []
    for t in pages:
        ls = [x for x in t.split("\n") if x.strip() and not x.startswith(("【第", "#", "|"))]
        norm = {_norm_hf(x) for x in (ls[:1] + ls[-1:]) if len(x) <= 40}
        edges.append(norm)
        for x in norm:
            head_foot[x] += 1
    need = max(2, (len(pages) + 1) // 2)
    drop = {x for x, n in head_foot.items() if n >= need and x}
    texts = []
    for t in pages:
        ls = [x for x in t.split("\n") if x.strip()]
        mark = ls[0] if ls and ls[0].startswith("【第") else ""
        body_ls = ls[1:] if mark else ls
        # 只看正文的首尾行；标题行 / 表格行不当页眉页脚
        while body_ls and not body_ls[0].startswith(("#", "|")) and len(body_ls[0]) <= 40 \
                and _norm_hf(body_ls[0]) in drop:
            body_ls.pop(0)
        while body_ls and not body_ls[-1].startswith(("#", "|")) and len(body_ls[-1]) <= 40 \
                and _norm_hf(body_ls[-1]) in drop:
            body_ls.pop()
        texts.append("\n".join(([mark] if mark and body_ls else []) + body_ls).strip())
    return texts, len(drop)


_BLANK_PAGE_CHARS = 20      # 整页不足这么多字（只剩页码 / 日期戳）就算没有文字层：扫描页


def _partial_note(p: dict) -> str:
    """扫描件没识别完（张数 / 时长封顶）时写在正文开头的声明（D161）：不悄悄丢页。"""
    return f"【扫描件只识别了前 {int(p.get('done', 0))} 页（共 {int(p.get('total', 0))} 页），其余页未识别】"


def pdf_to_text(path: str, strong: bool | None = None, data: bytes | None = None) -> tuple[str, dict]:
    """PDF → 带标记的正文。返回 (文本, 统计)。先取全篇的字（定全篇正文字号），再逐页排版。
    strong=None 按 pdfplumber 是否可导入自动选后端；测试可强制 False 走弱后端。
    D161：没有文字层的页（扫描页）把页面上的图片识别一遍、做版面（kbparse_ocr），页序不变。
    超过页数 / 时间上限抛 TimeoutError，由 extract_structured 转成回落原因（识别花的时间不计入版面解析的时限）。"""
    use_strong = (pdfplumber is not None) if strong is None else bool(strong and pdfplumber is not None)
    info: dict = {"backend": "pdfplumber" if use_strong else "pypdf"}
    t0 = time.monotonic()
    raw: list[tuple[list[_W], float, list, list]] = []
    if use_strong:
        with pdfplumber.open(path) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise TimeoutError(f"页数 {len(pdf.pages)} 超过 {MAX_PAGES}，不做版面解析")
            for page in pdf.pages:
                raw.append((_words_pdfplumber(page), float(page.height or 0), _ruled_tables(page), list(page.chars)))
    else:
        from pypdf import PdfReader
        rd = PdfReader(path)
        if rd.is_encrypted and not rd.decrypt(""):
            raise ValueError("PDF 带密码保护，读不出内容：请解除密码后再上传")
        if len(rd.pages) > MAX_PAGES:
            raise TimeoutError(f"页数 {len(rd.pages)} 超过 {MAX_PAGES}，不做版面解析")
        for page in rd.pages:
            raw.append((_words_pypdf(page), float(page.mediabox.height), [], []))
    blank = [i for i, (words, *_rest) in enumerate(raw, 1) if sum(len(w.text) for w in words) < _BLANK_PAGE_CHARS]
    ocr_pages: dict[int, list[str]] = {}
    partial: dict = {}
    if blank:
        from . import kbparse_ocr
        got, left = kbparse_ocr.pages(path, ".pdf", data, only=blank)      # 只识别没有文字层的页上的图
        for p in got:
            if p is not None and p.marked:
                ocr_pages.setdefault(p.page_no, []).append(p.marked)
        if left:                                   # 识别没做完：记下来，正文开头写明
            partial = {"done": len(got), "total": len(got) + left}
    ocr_secs = time.monotonic() - t0
    sizes: Counter = Counter()
    for words, _h, _r, _c in raw:
        for w in words:
            sizes[round(w.size)] += len(w.text)
    body = float(sizes.most_common(1)[0][0]) if sizes else 10.0
    pages = []
    for i, (words, height, ruled, chars) in enumerate(raw, 1):
        # 扫描页：版面识别的结果自带「【第N页】」；这一页识别不出字就退回文字层那几个字
        pages.append("\n\n".join(ocr_pages[i]) if i in blank and ocr_pages.get(i)
                    else _layout_page(words, height, i, ruled, body, chars))
        if time.monotonic() - t0 - ocr_secs > TIME_BUDGET:
            raise TimeoutError(f"版面解析超过 {TIME_BUDGET:.0f} 秒（已到第 {i} 页），不做版面解析")
    if ocr_pages:
        info["backend"] += "+ocr"
    info["pages"] = len(pages)
    info["tables"] = sum(1 for t in pages for ln in t.split("\n") if ln.startswith("| --- |"))
    if partial:
        pages.insert(0, _partial_note(partial))
        info["partial"] = partial
    texts, dropped = _drop_repeated_edges(pages)
    return "\n\n".join(x for x in texts if x), {**info, "headings": sum(t.count("\n#") + t.startswith("#") for t in pages),
                                                "dropped_hf": dropped}


def docx_to_text(path: str, data: bytes | None = None) -> tuple[str, dict]:
    """Word → 带标记的正文：按文档顺序走段落与表格（表格不再被挪到全文末尾），
    「标题」样式 → #，「标题 N / Heading N / 大纲级别 N」→ # 重复 N+1 次（# 只留给文档标题），
    没有样式信息的段落按编号形态认（第X章 / 一、/（一））；表格 → pipe 表（合并单元格去重）；
    页眉页脚只在末尾出现一次。
    D161：文字层薄的文档（封面打字、正文是扫描页）把图片逐张识别、做版面（kbparse_ocr），按图片在文档里的
    先后插在原位；文字层够厚的文档不花识别的工夫（配图不是正文）。"""
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    from .formats import images as _img
    doc = Document(path)
    out: list[str] = []
    info: dict = {"backend": "docx", "tables": 0, "headings": 0}
    pending: str | None = None              # 上一段正文：没以句末标点收尾时，可能被硬回车切成了两段

    def flush_pending() -> None:
        nonlocal pending
        if pending is not None:
            out.append(pending)
            pending = None

    # D161：扫描件（文字层相对图片张数太薄）——图片逐张识别 + 版面；取法与 formats.images.docx_images 同一先后
    rec: list = []
    left = 0                                     # 没识别的图片张数（超过 ocr 的张数 / 时长上限）
    n_chars = sum(len(p.text) for p in doc.paragraphs) + sum(len(c.text) for t in doc.tables for r in t.rows
                                                             for c in r.cells)
    if _ocr.is_thin("字" * n_chars, ".docx", path, data):     # 与对话附件同一口径：文字量不足「图片张数 × 200 字」才识别
        from . import kbparse_ocr
        rec, left = kbparse_ocr.pages(path, ".docx", data)
    seen: set = set()                       # 取过的图片部件：同一张图多处引用只算一次（序号才对得上）
    emitted: set = set()

    def picture(p) -> list:
        """这个段落里的图片（按先后）对应的页结果。"""
        got = []
        for node in p._p.iter():
            rid = node.get(_img._R_EMBED) if node.tag == _img._A_BLIP else (
                node.get(_img._R_ID) if node.tag == _img._V_IMAGEDATA else None)
            part = p.part.related_parts.get(rid) if rid else None
            if part is None or str(part.partname) in seen:
                continue
            seen.add(str(part.partname))
            page = next((x for x in rec if x.no == len(seen)), None)
            if page is not None and (page.marked or page.plain.strip()):
                got.append(page)
        return got

    def para_level(p) -> int:
        name = (p.style.name if p.style is not None else "") or ""
        if name.strip().lower() in ("title", "subtitle"):
            return 1
        m = _HEAD_STYLE.match(name.strip())
        if m:
            return (int(m.group(1)) + 1) if m.group(1) else 2
        try:
            ol = p.paragraph_format.outline_level
            if ol is not None and 0 <= int(ol) <= 5:
                return int(ol) + 2
        except Exception:  # noqa: BLE001
            pass
        t = p.text.strip()
        if not t or len(t) > 42 or t.endswith(("。", "；", "，", ",", "！", "？", ":", "：", ";")):
            return 0
        for lvl, rx in _HEAD_NUM:
            if rx.match(t):
                return lvl
        return 0

    def cell_text(cell) -> str:
        parts = [p.text.strip() for p in cell.paragraphs if p.text.strip()]
        for tb in cell.tables:                         # 嵌套表：按行拍平进单元格
            for row in tb.rows:
                seen_c, cells = set(), []
                for c in row.cells:
                    if id(c._tc) in seen_c:
                        continue
                    seen_c.add(id(c._tc))
                    cells.append(c.text.strip())
                if any(cells):
                    parts.append(" / ".join(cells))
        return " ".join(parts).strip()

    def table_md(tb) -> str:
        grid = []
        for row in tb.rows:
            seen_c, cells = set(), []
            for c in row.cells:                       # row.cells 按网格列给：合并单元格在跨的每列重复出现
                if id(c._tc) in seen_c:
                    cells.append("")                  # 被合并覆盖的网格列留空占位：后面的列不错位
                    continue
                seen_c.add(id(c._tc))
                cells.append(cell_text(c))
            if any(cells):
                grid.append(cells)
        if not grid:
            return ""
        ncol = max(len(r) for r in grid)
        grid = [(r + [""] * ncol)[:ncol] for r in grid]
        while ncol > 1 and all(not r[-1].strip() for r in grid):
            grid = [r[:-1] for r in grid]
            ncol -= 1
        if len(grid) == 1 or ncol < 2:
            return " | ".join(_cell(c) for c in grid[0] if c.strip())
        info["tables"] += 1
        lines = ["| " + " | ".join(_cell(c) for c in grid[0]) + " |", "|" + " --- |" * ncol]
        lines += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in grid[1:]]
        return "\n".join(lines)

    for el in doc.element.body.iterchildren():
        if el.tag == qn("w:p"):
            p = Paragraph(el, doc)
            if rec:
                for page in picture(p):
                    flush_pending()
                    out.append(page.marked or f"（图片{page.no}）{page.plain}")
                    emitted.add(page.no)
            t = p.text.strip()
            if not t:
                continue
            lvl = para_level(p)
            if lvl:
                flush_pending()
                out.append("#" * min(lvl, 4) + " " + t)
                info["headings"] += 1
            elif pending is not None and len(pending) >= 30 and not pending.rstrip().endswith(_SENT_END) \
                    and not _PARA_START.match(t):
                pending = _glue(pending, t)            # 硬回车切开的同一段（PDF 转 Word 常见）
            else:
                flush_pending()
                pending = t
        elif el.tag == qn("w:tbl"):
            flush_pending()
            md = table_md(Table(el, doc))
            if md:
                out.append(md)
    flush_pending()
    for page in rec:                                  # 正文里没取到的：页眉页脚里的图片（有的扫描件把整页放在页眉里）
        if page.no not in emitted and (page.marked or page.plain.strip()):
            out.append(page.marked or f"（图片{page.no}）{page.plain}")
    hf = []
    for sec in doc.sections:
        for kind, part in (("页眉", sec.header), ("页脚", sec.footer)):
            try:
                t = " ".join(p.text.strip() for p in part.paragraphs if p.text.strip()).strip()
            except Exception:  # noqa: BLE001
                t = ""
            if t:
                hf.append(f"（{kind}）{t}")
    if hf:
        out.append(" ".join(dict.fromkeys(hf)))
    if rec:
        info["backend"] += "+ocr"                  # 表格 / 标题数按版面识别的结果记（图片里没有 Word 的表格对象）
        info["tables"] += sum(p.tables for p in rec if p is not None)
        info["headings"] += sum(p.headings for p in rec if p is not None)
    if left:                                     # 识别没做完：正文开头写明
        info["partial"] = {"done": len(rec), "total": len(rec) + left}
        out.insert(0, _partial_note(info["partial"]))
    return "\n\n".join(out), info


STRUCT_EXTS = (".pdf", ".docx")


def extract_structured(path: str, data: bytes) -> tuple[str | None, dict]:
    """知识库入库入口：PDF / Word / 位图做版面解析。返回 (带标记的正文, 统计)；不支持或失败返回 (None, {"skip": 原因})。
    按文件头认真实类型（改过扩展名的照常解析，与 textproc 的纯文字层同一口径）——只有对话附件那套解析
    （extract_text_detail）纯文字层之外，知识库入库多走这一遍；对话附件不用它（附件原文要原样给模型 / 重新
    出稿，不能带 # 与表格标记）。
    D161：扫描件也走这里——PDF 没有文字层的页、Word 文字层薄时的图片、直接上传的位图，都做识别 + 版面
    （kbparse_ocr）；调用方（routers/kb.py）拿它和纯文字层比有效字数，够七成才采用，切片才有标题路径。"""
    from . import formats as _fmt
    real = ""
    try:
        real = _fmt.sniff(data)
        if real == "zip":
            real = _fmt.zip_doc_kind(path)
    except Exception:  # noqa: BLE001
        real = ""
    t0 = time.monotonic()
    try:
        if real == "pdf":
            text, info = pdf_to_text(path, data=data)
        elif real == "docx":
            text, info = docx_to_text(path, data)
        else:
            from . import kbparse_ocr
            kind = kbparse_ocr.image_kind(data)
            if not kind:
                return None, {"skip": "type"}
            text, info = kbparse_ocr.marked(kbparse_ocr.pages(path, kind, data)[0])
    except TimeoutError as e:
        return None, {"skip": "limit", "why": str(e)}
    except Exception as e:  # noqa: BLE001
        return None, {"skip": "error", "why": f"{type(e).__name__}: {str(e)[:120]}"}
    if not text or not text.strip():
        return None, {"skip": "empty"}
    return text, {**info, "ms": int((time.monotonic() - t0) * 1000)}
