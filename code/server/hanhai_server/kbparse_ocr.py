# -*- coding: utf-8 -*-
"""扫描件的版面识别（D161）：文字识别给出的框 → 版面 → 带标记的正文。

思路取 RAGFlow DeepDoc（识别 → 版面分析 → 阅读顺序 → 表格结构），代码自己写，只用已经内置的
RapidOCR / OpenCV / NumPy；不引入模型文件、不引入第三方源码，离线 / 涉密环境运行时不访问网络。

为什么要有它：此前扫描件 / 纯图片文档逐页识别后只把纯文本按行接在文字层后面（ocr.layer_text）——
分栏会串行（左右两栏落在同一行的字被读成一行）、有线表格散成一串单元格、标题层级全丢，
切片没有「文档 › 章节」路径，表格也带不上表头。

流水线（一张图 = 一页）：
  ① 识别框 → 词：按字的推进宽度（一行宽度 ÷ 字数）估字号——识别框的高低随笔画上下浮动，拿框高当字号会把
     正文行误认成标题；全页的「正文字号」= 按字数加权的众数，坐标按它归一到 10.5「磅」，
     kbparse 里按字号定的阈值（行聚类、单元格间隔、标题倍数）原样可用；跨行的大字标题先并成一行；
     加粗看墨量（识别结果里没有字体信息）：没有编号的小标题靠它认；
  ② 有线表格：OpenCV 在页面图上找线（形态学开运算，横 / 竖两个方向）→ 相交的线连成网格 →
     中间没有线相隔的相邻小格并成一个格（合并单元格）→ 识别框按中心落进格子，跨竖线的框按字位拆开；
  ③ 无框线表格：复用 kbparse 的对齐式表格判定（列间距 + 跨行对齐 + 单元格短），先认出来的整块当实心区域，
     阅读顺序的切割不会把它劈成几栏；
  ④ 阅读顺序：横向投影里贯穿整块的空白带是栏距 → 先左右分栏；栏内纵向的大空白再分段（递归 XY 切割）；
  ⑤ 栏内的行合并、段落、标题分级、页眉页脚，走 kbparse._layout_flow——与数字版 PDF 同一套判定、
     同一种输出：【第N页】 / # 标题 / 段落 / | pipe 表 |。textproc 的结构化切块（标题路径、表格按行组切并带
     表头）因此对扫描件同样生效。

入口与回落：
- pages()：文档里的内嵌图片逐张识别 + 版面。张数与总时长沿用 ocr 的上限；按文件内容、再按位图内容在进程内
  记忆——知识库入库时 textproc 与 kbparse 各取一次，只识别一遍。
- 只有「像一页纸」的图（长边 ≥ 700 像素、宽高比 0.5～2）才做版面：Page.plain 是按阅读顺序的纯文本
  （对话附件要原样给模型，用这一份），Page.marked 是带标记的正文（知识库入库用）。不像页面的图
  （证件、截图条、小图）不做版面：plain 是识别的原始行、marked 为空，调用方照旧「【图片 n】」接纯文本。"""
from __future__ import annotations

import bisect
import hashlib
import io
import math
import statistics
import time
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field, replace

import numpy as np

from . import kbparse as _kp
from . import ocr as _ocr
from .formats import images as _img

try:
    import cv2
except Exception:  # noqa: BLE001 — 没装 OpenCV 就只认无框线表格
    cv2 = None

PAGE_MIN_SIDE = 700          # 长边不足它的图不当一页纸（证件、截图条、小图）：照旧按行接纯文本
PAGE_RATIO = (0.5, 2.0)      # 宽高比在这个范围之外（横幅 / 竖条）也不当一页纸
EM = 10.5                    # 归一后的正文字号（「磅」）：kbparse 的阈值按它定
GUTTER = 1.5                 # 栏距：贯穿整块的空白带至少这么多个字宽
BAND = 2.0                   # 段距：贯穿整块的横向空白至少这么多个字宽才算另起一段版面
LONG_LINE = 10               # 「像一行正文」的最少字数：分栏的两侧都要有这样的行
PAGE_MEMO = 240              # 按位图记忆的页数上限（只留识别框与版面结果）
DOC_MEMO = 6                 # 按文件记忆的份数上限
_MAGIC = ((b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"), (b"BM", ".bmp"),
          (b"II*\x00", ".tif"), (b"MM\x00*", ".tif"))


def is_page(width: int, height: int) -> bool:
    w, h = float(width or 0), float(height or 0)
    return w > 0 and h > 0 and max(w, h) >= PAGE_MIN_SIDE and PAGE_RATIO[0] <= w / h <= PAGE_RATIO[1]


def image_kind(data: bytes) -> str:
    """按文件头认位图类型（formats.sniff 不认位图）：认不出返回空串。"""
    head = (data or b"")[:16]
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    for magic, ext in _MAGIC:
        if head.startswith(magic):
            return ext
    return ""


@dataclass
class Page:
    """一张图（扫描页）的识别与版面结果。"""
    no: int                          # 文档里第几张图
    page_no: int = 0                 # 所在的真实页序（PDF 按页给；其余同 no）
    width: int = 0
    height: int = 0
    page_like: bool = False          # 像一页纸（做了版面识别）
    body: str = ""                   # 带标记的正文（不含「【第N页】」那一行）；版面做不出来时为空串
    plain: str = ""                  # 纯文本：像页面的图按阅读顺序给（不带标记），其余是识别的原始行
    tables: int = 0
    headings: int = 0
    columns: int = 1

    @property
    def marked(self) -> str:
        """知识库入库用的正文：页标记 + 版面块。"""
        return f"【第{self.page_no or self.no}页】\n\n{self.body}" if self.body else ""


_pages: "OrderedDict[str, Page]" = OrderedDict()
_docs: "OrderedDict[str, tuple]" = OrderedDict()


def _memo(store, key):
    hit = store.get(key)
    if hit is not None:
        store.move_to_end(key)
    return hit


def _remember(store, key, value, cap: int) -> None:
    store[key] = value
    store.move_to_end(key)
    while len(store) > cap:
        store.popitem(last=False)


# ---------- 单页 ----------

def _pixel_key(blob: bytes) -> str:
    """位图的内容指纹：缩成 48×48 灰度后的像素哈希。同一个扫描页放进 Word、放进 PDF、直接存成 PNG，
    文件字节各不相同，像素是一样的——按字节记会重复识别，按像素记只识别一遍。"""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(blob)) as im:
            return hashlib.sha1(im.convert("L").resize((48, 48), Image.BILINEAR).tobytes()).hexdigest()
    except Exception:  # noqa: BLE001 — 解不了码就退回按字节记
        return hashlib.sha1(blob).hexdigest()


def recognize(blob: bytes, no: int, page_no: int = 0) -> Page | None:
    """一张图：识别 + 版面。不是可识别的位图（矢量图 / 图标 / 损坏）返回 None。
    同一张图（像素相同）在进程内只识别一遍——入库时 textproc 与 kbparse 各取一次。"""
    key = _pixel_key(blob)
    hit = _memo(_pages, key)
    if hit is not None:
        return hit if (hit.no == no and hit.page_no == (page_no or no)) else replace(hit, no=no, page_no=page_no or no)
    got = _ocr._blob_boxes(blob)
    if got is None:
        return None
    page = layout(got[2], got[0], got[1], got[3], no, page_no)
    _remember(_pages, key, page, PAGE_MEMO)
    return page


def layout(boxes, width: int, height: int, bitmap: bytes = b"", no: int = 1, page_no: int = 0) -> Page:
    """一页的识别框 → 版面。boxes：[(x0, y0, x1, y1, 文本, 置信度)]（像素，原点在左上）；
    bitmap 是这页的位图字节（找表格线、看墨量判加粗用，没有就只认无框线表格、不认加粗）。单测可以直接喂框。"""
    page = Page(no=no, page_no=page_no or no, width=int(width), height=int(height),
                page_like=is_page(width, height))
    page.plain = "\n".join(b[4].strip() for b in boxes if b and b[4].strip())
    if not page.page_like or not page.plain:
        return page
    sizes, body = _sizes(boxes)
    if body <= 0:
        return page
    s = EM / body                        # 像素 → 「磅」
    words = _words(boxes, s, sizes, _bold_flags(bitmap, boxes, sizes, body))
    words = _merge_wrapped_titles(words)
    tables = [replace(t, x0=t.x0 * s, y0=t.y0 * s, x1=t.x1 * s, y1=t.y1 * s)      # 外框也归一到「磅」
              for t in _fill(find_tables(bitmap, body), boxes, body) if _md(t.grid)] \
        if cv2 is not None and bitmap else []          # 连不成表的线框（不足两行两列）不认，字照常进正文
    rest = [w for w in words if not any(t.x0 <= (w.x0 + w.x1) / 2 <= t.x1
                                        and t.y0 <= (w.top + w.bottom) / 2 <= t.y1 for t in tables)]
    page.body, page.plain, page.tables, page.headings, page.columns = _compose(rest, tables, height * s, page.page_no)
    return page


def _advance_em(x0: float, x1: float, text: str) -> float | None:
    """按字的推进宽度估字号：一行的「宽度 ÷ 字数」。识别框的高低随笔画上下浮动（同一个字号能差 ±15%），
    拿框高当字号会把正文行误认成标题；字宽只跟字号走，稳得多。中文（含全角标点）算 1 个字宽，西文数字算 0.55；
    不足 4 个字的框估不准，返回 None——这种框退回用框高。"""
    n = len(text)
    if n < 4 or x1 <= x0:
        return None
    cjk = sum(1 for c in text if "\u2e80" <= c <= "\u9fff" or "\u3000" <= c <= "\u303f" or "\uff00" <= c <= "\uffef")
    return (x1 - x0) / (cjk + 0.55 * (n - cjk))


def _sizes(boxes) -> tuple[list, float]:
    """每个框的字号估计（像素；无效框记 0），与识别框按下标一一对应；全页的正文字号 = 按字数加权取众数。"""
    sizes, cnt = [], Counter()
    for x0, y0, x1, y1, t, _sc in boxes:
        t = (t or "").strip()
        if not t or y1 <= y0 or x1 <= x0:
            sizes.append(0.0)
            continue
        em = _advance_em(x0, x1, t) or float(y1 - y0)
        sizes.append(em)
        cnt[round(em / 2)] += len(t)
    if not cnt:
        return sizes, 0.0
    top = cnt.most_common(1)[0][0] * 2
    near = [e for e in sizes if e > 0 and abs(e - top) <= 2.5]
    return sizes, float(statistics.median(near))


def _words(boxes, s: float, sizes: list, bolds: list) -> list:
    """识别框 → kbparse 的词（坐标与字号都乘 s，归一到正文字号 10.5）。sizes / bolds 与识别框按下标对应。"""
    out = []
    for k, (x0, y0, x1, y1, t, _sc) in enumerate(boxes):
        t = (t or "").strip()
        if not t or x1 <= x0 or y1 <= y0 or sizes[k] <= 0:
            continue
        out.append(_kp._W(x0 * s, y0 * s, x1 * s, y1 * s, max(sizes[k] * s, 0.6 * EM), bolds[k], t))
    return out


def _bold_flags(bitmap: bytes, boxes, sizes: list, body: float) -> list:
    """加粗的判别（识别结果里没有字体信息，看墨量）：框里暗像素的占比明显高于同字号正文的记为加粗。
    参照值取偏下那一半的中位数——正文占多数，加粗的标题、表头自己不会把参照值抬上去。
    只对 6 个字以上、字号与正文相当的框判；没有位图 / 出错一律不加粗。"""
    none = [False] * len(sizes)
    if cv2 is None or not bitmap:
        return none
    try:
        gray = cv2.imdecode(np.frombuffer(bitmap, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if gray is None:
            return none
        h, w = gray.shape
        bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    except Exception:  # noqa: BLE001
        return none
    valid = [(b, e) for b, e in zip(boxes, sizes) if e > 0]
    hs = [b[3] - b[1] for b, e in valid if abs(e - body) <= 0.1 * body]
    ink = statistics.median(hs) if hs else 0.0
    dens: dict = {}
    for k, (b, e) in enumerate(zip(boxes, sizes)):
        if e <= 0 or len((b[4] or "").strip()) < 6 or abs(e - body) > 0.1 * body \
                or abs((b[3] - b[1]) - ink) > 0.2 * ink:
            continue
        xa, ya, xb, yb = int(max(0, b[0])), int(max(0, b[1])), int(min(w, b[2])), int(min(h, b[3]))
        if xb - xa >= 4 and yb - ya >= 4:
            dens[k] = float(np.count_nonzero(bw[ya:yb, xa:xb])) / ((xb - xa) * (yb - ya))
    ref = sorted(dens.values())
    if len(ref) < 8:
        return none
    base = statistics.median(ref[:len(ref) // 2 + 1])
    return [bool(dens.get(k, 0.0) >= 1.35 * base) for k in range(len(sizes))]


def _merge_wrapped_titles(words: list) -> list:
    """跨行的大字标题并成一行（「…办法（试」+「行）」是一个标题，不是两个）。只动明显大于正文的字，
    且上一行很宽（排满了一行）、下一行紧贴其下、起点对齐、字号相同。"""
    cur = None
    for w in sorted(words, key=lambda w: (w.top, w.x0)):
        if (cur is not None and cur.size >= 1.45 * EM and w.size >= 1.45 * EM
                and cur.x1 - cur.x0 >= 12 * EM and w.top - cur.bottom < 0.7 * cur.size
                and abs(w.size - cur.size) <= 0.15 * cur.size and abs(w.x0 - cur.x0) <= 1.5 * EM):
            cur.text = _kp._glue(cur.text, w.text)
            cur.x1 = max(cur.x1, w.x1)
            cur.bottom = max(cur.bottom, w.bottom)
            w.text = ""
            continue
        cur = w
    return [w for w in words if w.text]


# ---------- 有线表格 ----------

@dataclass
class Table:
    x0: float
    y0: float
    x1: float
    y1: float                                    # 外框（像素）
    rows: list = field(default_factory=list)    # 横线的 y
    cols: list = field(default_factory=list)    # 竖线的 x
    vedge: list = field(default_factory=list)   # vedge[i][j]：第 i 行带里第 j 条竖线在不在（合并单元格中间没有线）
    grid: list = field(default_factory=list)    # 先记 region[行][列] = 格的编号，_fill 之后是填好字的格


def _line_segments(mask, k: int, thick: float, axis: str) -> list:
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask, connectivity=8)
    out = []
    for x, y, w, h, _a in stats[1:]:
        if axis == "h" and w >= k and h <= thick:
            out.append((x, x + w, y + h / 2))               # (起点, 终点, 位置)
        elif axis == "v" and h >= k and w <= thick:
            out.append((y, y + h, x + w / 2))
    return out


def _cluster(segs: list, tol: float) -> list:
    """位置相近的线段归成一条线：[(位置, [(起点, 终点), ...])]，位置取成员的中位数。"""
    groups: list = []
    for a, b, pos in sorted(segs, key=lambda s: s[2]):
        if groups and pos - groups[-1][-1][2] <= tol:
            groups[-1].append((a, b, pos))
        else:
            groups.append([(a, b, pos)])
    return [(statistics.median(m[2] for m in mem), [(m[0], m[1]) for m in mem]) for mem in groups]


def _covers(intervals: list, p: float, tol: float = 0.0) -> bool:
    return any(a - tol <= p <= b + tol for a, b in intervals)


def _frac(intervals: list, a: float, b: float) -> float:
    """区间 [a, b] 被这些线段盖住的比例。"""
    if b <= a:
        return 0.0
    return min(1.0, sum(max(0.0, min(b, e) - max(a, s)) for s, e in intervals) / (b - a))


def find_tables(bitmap: bytes, body_h: float) -> list:
    """OpenCV 在页面图上找有线表格：形态学开运算分别抽出横线 / 竖线 → 相交的线连成网格（至少 2 横 2 竖、
    够大才认——单个汉字的笔画连不成这么大的格）→ 记下每条内部线在不在（合并单元格的中间没有线）。
    只给网格，字由 _fill() 填。线至少要正文字号的两倍长：正文的笔画过不了这道门。"""
    if cv2 is None or not bitmap:
        return []
    gray = cv2.imdecode(np.frombuffer(bitmap, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if gray is None or min(gray.shape) < 64:
        return []
    h, w = gray.shape
    f = min(1.0, math.sqrt(8_000_000 / (w * h)))       # 超过 800 万像素先缩小找线（A4 300dpi 约 870 万）
    if f < 1.0:
        gray = cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_NEAREST)
    k = max(16, int(round(2.0 * body_h * f)))
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    thick = max(6.0, 0.45 * k)
    # 先把线按垂直方向加粗两三个像素再开运算：扫描件的表格线常只有 1 像素粗、还略斜，直接开运算会把它们擦掉
    fatter_h = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 3)))
    fatter_v = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 1)))
    horiz = _line_segments(cv2.morphologyEx(fatter_h, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1))),
                           k, thick, "h")
    vert = _line_segments(cv2.morphologyEx(fatter_v, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, k))),
                          k, thick, "v")
    if len(horiz) < 2 or len(vert) < 2:
        return []
    tol = max(3.0, 0.2 * body_h * f)
    hs, vs = _cluster(horiz, tol), _cluster(vert, tol)
    parent = list(range(len(hs) + len(vs)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for hi, (yh, ivs) in enumerate(hs):                # 横线与竖线相交 → 连在一起
        for vi, (xv, ivy) in enumerate(vs):
            if _covers(ivs, xv, tol) and _covers(ivy, yh, tol):
                parent[find(hi)] = find(len(hs) + vi)
    groups: dict = defaultdict(lambda: ([], []))
    for hi in range(len(hs)):
        groups[find(hi)][0].append(hi)
    for vi in range(len(vs)):
        groups[find(len(hs) + vi)][1].append(vi)
    out = []
    for hidx, vidx in groups.values():
        if len(hidx) < 2 or len(vidx) < 2 or len(hidx) > 200 or len(vidx) > 200:
            continue
        rows = sorted(hs[i][0] for i in hidx)
        cols = sorted(vs[j][0] for j in vidx)
        em = body_h * f
        if cols[-1] - cols[0] < 5 * em or rows[-1] - rows[0] < 2.2 * em:     # 太小：是笔画的交叉，不是表
            continue
        row_iv = {hs[i][0]: hs[i][1] for i in hidx}
        col_iv = {vs[j][0]: vs[j][1] for j in vidx}
        vedge = [[_frac(col_iv[c], r0, r1) >= 0.5 for c in cols] for r0, r1 in zip(rows, rows[1:])]
        hedge = [[_frac(row_iv[r], c0, c1) >= 0.5 for c0, c1 in zip(cols, cols[1:])] for r in rows]
        out.append(Table(x0=cols[0] / f, y0=rows[0] / f, x1=cols[-1] / f, y1=rows[-1] / f,
                         rows=[r / f for r in rows], cols=[c / f for c in cols], vedge=vedge,
                         grid=_regions(vedge, hedge)))
    return out


def _regions(vedge: list, hedge: list) -> list:
    """小格 → 逻辑格：中间没有线相隔的相邻小格并成一个格（合并单元格）。返回 region[行][列] = 格的编号，
    编号按格的（最上行, 最左列）排——也就是阅读顺序。"""
    nr, nc = len(vedge), len(vedge[0]) - 1
    owner = list(range(nr * nc))

    def find(x: int) -> int:
        while owner[x] != x:
            owner[x] = owner[owner[x]]
            x = owner[x]
        return x

    for i in range(nr):
        for j in range(nc):
            if j < nc - 1 and not vedge[i][j + 1]:          # 右边没有竖线：与右邻并格
                owner[find(i * nc + j)] = find(i * nc + j + 1)
            if i < nr - 1 and not hedge[i + 1][j]:          # 下边没有横线：与下邻并格
                owner[find(i * nc + j)] = find((i + 1) * nc + j)
    first: dict = {}
    for i in range(nr):
        for j in range(nc):
            first.setdefault(find(i * nc + j), (i, j))
    order = {r: n for n, r in enumerate(sorted(first, key=lambda r: first[r]))}
    return [[order[find(i * nc + j)] for j in range(nc)] for i in range(nr)]


def _band(lines: list, p: float) -> int:
    """p 落在第几条带（两条相邻的线之间）。"""
    return min(max(bisect.bisect_right(lines, p) - 1, 0), len(lines) - 2)


def _cat(parts) -> str:
    """几段文字接起来（同一格里的几个识别框 / 几行）：中文直接接，两侧都是西文数字才留空格（同 kbparse._glue）。"""
    out = ""
    for p in parts:
        out = _kp._glue(out, p) if out else p
    return out.strip()


def _fill(tables: list, boxes, body_h: float) -> list:
    """把识别框填进表格的格子。框按中心落格；跨过几条「真有竖线」的框按字位拆到两边的格
    （识别把相邻两格的字连成一个框时）；格里的多行按先上后下、先左后右接起来。"""
    for tb in tables:
        nc = len(tb.cols) - 1
        origin: dict = {}                                 # 格的编号 → (最上行, 最左列)：字写在这个小格里
        for i, row in enumerate(tb.grid):
            for j, rid in enumerate(row):
                origin.setdefault(rid, (i, j))
        pieces: dict = defaultdict(list)                  # 格的编号 → [(y, x, 文本)]
        for x0, y0, x1, y1, t, _sc in boxes:
            t = (t or "").strip()
            if not t or not (tb.x0 <= (x0 + x1) / 2 <= tb.x1 and tb.y0 <= (y0 + y1) / 2 <= tb.y1):
                continue
            ri, ci = _band(tb.rows, (y0 + y1) / 2), _band(tb.cols, (x0 + x1) / 2)
            span = [j for j in range(nc) if min(x1, tb.cols[j + 1]) - max(x0, tb.cols[j]) >= 0.2 * (x1 - x0)]
            if len(span) >= 2 and all(tb.vedge[ri][j] for j in range(span[0] + 1, span[-1] + 1)):
                parts: dict = defaultdict(str)
                for n, ch in enumerate(t):                # 字在框里等距排布（中文等宽，西文近似）
                    parts[_band(tb.cols, x0 + (n + 0.5) * (x1 - x0) / len(t))] += ch
                for j, part in parts.items():
                    if part.strip():
                        pieces[tb.grid[ri][j]].append(((y0 + y1) / 2, x0, part))
            else:
                pieces[tb.grid[ri][ci]].append(((y0 + y1) / 2, x0, t))
        grid = [[""] * nc for _ in range(len(tb.rows) - 1)]
        for rid, ps in pieces.items():
            ps.sort()                                    # 先上后下；同一行里先左后右
            lines, cur, last_y = [], [], None
            for y, _x, part in ps:                       # 中心只差小半个字高的算同一行（基线有抖动）
                if last_y is not None and y - last_y > 0.5 * body_h and cur:
                    lines.append(cur)
                    cur = []
                cur.append(part)
                last_y = y
            if cur:
                lines.append(cur)
            i, j = origin[rid]
            grid[i][j] = _cat(_cat(ln) for ln in lines)
        tb.grid = [r for r in grid if any(c for c in r)]     # 整行都没字：表里的空行，去掉
    return tables


def _md(grid: list) -> str:
    """填好字的格 → pipe 表（表头一行 + 分隔行 + 数据行）；不成表（不足两行两列）返回空串。"""
    if not grid:
        return ""
    ncol = max(len(r) for r in grid)
    grid = [(list(r) + [""] * ncol)[:ncol] for r in grid]
    while ncol > 1 and all(not r[-1] for r in grid):
        grid = [r[:-1] for r in grid]
        ncol -= 1
    if ncol < 2 or len(grid) < 2:
        return ""
    return "\n".join(["| " + " | ".join(_kp._cell(c) for c in grid[0]) + " |", "|" + " --- |" * ncol]
                     + ["| " + " | ".join(_kp._cell(c) for c in r) + " |" for r in grid[1:]])

# ---------- 阅读顺序 ----------

@dataclass
class _Item:
    x0: float
    top: float
    x1: float
    bottom: float
    kind: str                                  # seg：文字段；box：实心区域（表格）
    words: list = field(default_factory=list)  # seg / 无框线表：词（交给 _layout_flow 出段落与表）
    text: str = ""                             # 有线表格：pipe 表


def _segments(words: list, height: float) -> list:
    """同一基线上相邻的词并成「文字段」：间隔 ≥ 1 个字宽就断开（单元格之间、栏与栏之间都断）。
    页眉页脚带里的页码行不进正文（与 kbparse._layout_page 同一口径）。"""
    out = []
    for ln in _kp._lines_of(words):
        ws = sorted(ln.words, key=lambda w: w.x0)
        if (ln.top < 0.075 * height or ln.bottom > 0.925 * height) and _kp._PAGENO.match(_kp._join(ws)):
            continue
        cur = [ws[0]]
        for a, b in zip(ws, ws[1:]):
            if b.x0 - a.x1 >= EM:
                out.append(cur)
                cur = []
            cur.append(b)
        out.append(cur)
    return [_Item(min(w.x0 for w in c), min(w.top for w in c), max(w.x1 for w in c), max(w.bottom for w in c), "seg", c)
            for c in out]


def _order(items: list, depth: int = 0, stats: dict | None = None) -> list:
    """阅读顺序（递归 XY 切割）。横向投影里贯穿整块的空白带是栏距 → 先左右分栏，栏内各自再切；没有这样的
    空白带（或两侧不像正文栏）再看纵向的大空白分段。返回按阅读顺序排好的「叶」，每个叶是一组上下相接的
    文字段 / 表格。横跨两栏的标题排在两栏之前。"""
    if len(items) >= 3 and depth < 8:
        cuts, over = _column_cuts(items)
        over_ids = {id(it) for it in over}
        rest = [it for it in items if id(it) not in over_ids]
        if cuts and _two_columns(rest, cuts):
            groups = _split(rest, cuts, "x")
            groups[0] = over + groups[0]                # 横跨两栏的标题、表头行：先于两栏阅读
            if stats is not None and depth == 0:
                stats["cols"] = max(stats.get("cols", 1), len(groups))
            return [leaf for g in groups for leaf in _order(g, depth + 1, stats)]
        cuts = _gaps(items, "y")
        if cuts:
            return [leaf for g in _split(items, cuts, "y") for leaf in _order(g, depth + 1, stats)]
    return [sorted(items, key=lambda it: (it.top, it.x0))]


def _column_cuts(items: list) -> tuple:
    """横向的栏距。现成的栏距找不到时，看看是不是有短段横跨在栏距上（横跨两栏的大标题、作者行）：
    把最宽的几段短段（至多四段）依次摘出去再找，摘到出现栏距为止；栏距得是摘出去的段跨着的才算数，
    单栏的页面摘掉几行也不会凭空出现空白带。返回 (栏距 [(左缘, 右缘), ...], 跨在栏距上的段)。"""
    cuts = _gaps(items, "x")
    if cuts or len(items) < 6:
        return cuts, []
    wide = sorted((it for it in items if it.kind == "seg" and len(_kp._join(it.words)) <= 40),
                  key=lambda it: it.x1 - it.x0, reverse=True)[:4]
    out = list(items)
    for it in wide:
        out = [x for x in out if x is not it]
        cuts = _gaps(out, "x")
        if cuts:
            over = [w for w in items if not any(w is x for x in out)
                    and any(w.x0 < lo - EM and w.x1 > hi + EM for lo, hi in cuts)]
            return (cuts, over) if over else ([], [])
    return [], []


def _gaps(items: list, axis: str) -> list:
    """贯穿整块的空白带：各段在 x（或 y）上的区间的并集里够宽的空隙——并集里没有空隙，说明有文字 / 表格横跨着。"""
    merged = []
    for a, b in sorted((it.x0, it.x1) if axis == "x" else (it.top, it.bottom) for it in items):
        if merged and a <= merged[-1][1] + 0.3 * EM:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    need = (GUTTER if axis == "x" else BAND) * EM
    return [(merged[i][1], merged[i + 1][0]) for i in range(len(merged) - 1) if merged[i + 1][0] - merged[i][1] >= need]


def _two_columns(items: list, cuts: list) -> bool:
    """栏距两侧都得像正文栏：每侧都有像一行正文的长段（≥ LONG_LINE 个字），其中至少一侧有两行以上——
    两侧都是零星的短行不算（右对齐的日期、落款）。无框线表格的列间隔两侧都是短格，不被当成栏。
    一侧只有一段也照样分栏：两栏正文的段落边界不会对齐，按段落切成带以后，带里常常一侧只剩上一段的尾巴。"""
    groups = _split(items, cuts, "x")

    def n_long(g: list) -> int:
        return sum(1 for it in g if it.kind == "seg" and len(_kp._join(it.words)) >= LONG_LINE)

    return (all(g for g in groups) and any(n_long(g) >= 2 for g in groups)
            and all(n_long(g) >= 1 or len(g) == 1 for g in groups))


def _split(items: list, cuts: list, axis: str) -> list:
    groups = [[] for _ in cuts] + [[]]
    for it in items:
        p = (it.x0 + it.x1) / 2 if axis == "x" else (it.top + it.bottom) / 2
        groups[sum(1 for _lo, hi in cuts if p > hi)].append(it)     # 落在第几条空白带的右边 / 下边
    return [g for g in groups if g]


def _paragraph_like(cells: list, em: float) -> bool:
    """一「列」像不像排满的正文栏：够长、左缘齐、大多数行排到栏的右缘。表格的格不会三者都占。"""
    if len(cells) < 3:
        return False
    lens = sorted(len(_kp._join(c)) for c in cells)
    if lens[len(lens) // 2] < 15:
        return False
    x0s = [min(w.x0 for w in c) for c in cells]
    left = statistics.median(x0s)
    if sum(1 for x in x0s if abs(x - left) <= 0.8 * em) < len(cells) * 0.8:
        return False
    right = max(max(w.x1 for w in c) for c in cells)
    wide = max(1.5 * em, 0.12 * (right - left))
    return sum(1 for c in cells if max(w.x1 for w in c) >= right - wide) >= len(cells) * 0.6


def _looks_like_columns(rows: list, em: float) -> bool:
    """对齐式「表格」的某一列其实是正文栏（分栏排版的正文被读成了两三格一行）：不算表。"""
    n = Counter(len(r) for r in rows).most_common(1)[0][0]
    return any(_paragraph_like([r[k] for r in rows if len(r) == n], em) for k in range(n))


def _plain(block: str) -> str:
    """带标记的块 → 纯文本：标题去掉 #，表格行去掉外框竖线与分隔行。"""
    if block.startswith("#"):
        return block.lstrip("#").strip()
    if "\n| --- |" in block:
        return "\n".join(ln.strip().strip("|").strip() for ln in block.split("\n") if "---" not in ln)
    return block


def _compose(words: list, tables: list, height: float, page_no: int) -> tuple:
    """一页的词与有线表格 → (带标记正文, 阅读顺序纯文本, 表格数, 标题数, 栏数)。"""
    lines = _kp._lines_of(words)
    items = [_Item(tb.x0, tb.y0, tb.x1, tb.y1, "box", text=_md(tb.grid)) for tb in tables]
    taken: set = set()
    for a, b in _kp._tabular_runs(lines, EM):        # 先认出的无框线表格：整块当实心区域，切割不会劈开它
        rows = [_kp._row_cells(ln, EM) for ln in lines[a:b]]
        # 只认 3 行以上的：两行对得齐只是巧合——分栏的正文偶尔两行基线挨得近，被并成了一行
        if b - a >= 3 and _kp._valid_table(rows) and not _looks_like_columns(rows, EM):
            ws = [w for ln in lines[a:b] for w in ln.words]
            taken.update(map(id, ws))
            items.append(_Item(min(w.x0 for w in ws), min(w.top for w in ws), max(w.x1 for w in ws),
                               max(w.bottom for w in ws), "box", ws))
    items += _segments([w for w in words if id(w) not in taken], height)
    items = [it for it in items if it.kind == "seg" or it.words or it.text]
    stats: dict = {}
    marked: list = []
    flow: list = []                                   # 上下相接、左右范围重合的文字段 → 同一栏，一起出段落
    span = None

    def emit(lines: list) -> None:
        marked.extend(text for _top, text in _kp._layout_flow(lines, height, page_no, [], EM))

    def flush() -> None:
        if not flow:
            return
        seg: list = []
        for ln in _kp._lines_of([w for it in flow for w in it.words]):
            if _kp._head_level(ln, EM, False):          # 标题自己一段：它比栏宽，不影响下面正文行「有没有排满」的判断
                emit(seg)
                emit([ln])
                seg = []
            else:
                seg.append(ln)
        emit(seg)
        flow.clear()

    for leaf in _order(items, 0, stats):
        for it in sorted(leaf, key=lambda it: (it.top, it.x0)):
            if it.text:                               # 有线表格：自己一块
                flush()
                span = None
                marked.append(it.text)
                continue
            here = (it.x0, it.x1)
            if flow and span and (min(here[1], span[1]) - max(here[0], span[0])
                                  < 0.5 * min(here[1] - here[0], span[1] - span[0])):
                flush()                               # 换了栏：上一栏先出
            flow.append(it)
            span = here
    flush()
    return ("\n\n".join(marked), "\n".join(_plain(b) for b in marked),
            sum(1 for b in marked if "\n| --- |" in b), sum(1 for b in marked if b.startswith("#")),
            stats.get("cols", 1))


# ---------- 整份文档 ----------

def _page_blobs(path: str, kind: str, data: bytes) -> list:
    """[(真实页序, 图片字节)]，按文档先后。PDF 按页取页面上的图片对象（与 formats.images.pdf_images 同一去重口径）；
    直接上传的位图是它自己；多页 tif 逐页转 PNG（与 textproc 的 tif 分支同一写法：位图内容一致才命中记忆）。
    取不了、没有图片返回空表。"""
    try:
        if kind == ".pdf":
            from pypdf import PdfReader
            out, seen = [], set()
            for pno, page in enumerate(PdfReader(path).pages, 1):
                for image in page.images:
                    ref = image.indirect_reference
                    key = (ref.idnum, ref.generation) if ref is not None else None
                    if key is not None and key in seen:
                        continue
                    blob = image.data
                    seen.add(key if key is not None else hash(blob))
                    out.append((pno, blob))
            return out
        if kind in (".png", ".jpg", ".jpeg", ".bmp", ".webp"):
            return [(1, data)]
        if kind in (".tif", ".tiff"):
            from PIL import Image
            out = []
            with Image.open(io.BytesIO(data)) as im:
                for i in range(getattr(im, "n_frames", 1)):
                    im.seek(i)
                    buf = io.BytesIO()
                    im.save(buf, format="PNG")
                    out.append((i + 1, buf.getvalue()))
            return out
        return [(i, b) for i, b in enumerate(_img.embedded(path, kind, data), 1)]
    except Exception:  # noqa: BLE001 — 取图是补救路径：取不了当没有图片
        return []


def pages(path: str, kind: str, data: bytes | None = None, only=None) -> tuple:
    """文档里的内嵌图片逐张识别 + 版面。返回 (每张图的结果, 没识别的张数)：不是位图的图（矢量图 / 图标）为 None。
    only 给了真实页序时只识别这些页上的图（PDF 没有文字层的页），其余为 None 且不算没识别。
    张数与总时长沿用 ocr 的上限；按文件内容在进程内记忆（入库时 textproc 与 kbparse 各取一次，只识别一遍）。"""
    if data is None:
        with open(path, "rb") as f:
            data = f.read()
    only = set(only or ())
    key = hashlib.sha1(kind.encode("utf-8") + b"\0" + data + repr(sorted(only)).encode("utf-8")).hexdigest()
    hit = _memo(_docs, key)
    if hit is not None:
        return hit
    t0 = time.monotonic()
    blobs = _page_blobs(path, kind, data)
    out, left = [], 0
    for i, (pno, blob) in enumerate(blobs):
        if i >= _ocr.MAX_IMAGES or i and time.monotonic() - t0 > _ocr.MAX_SECONDS:
            left = len(blobs) - i
            break
        if only and pno not in only:
            out.append(None)
        else:
            out.append(recognize(blob, i + 1, pno))
    res = (out, left)
    _remember(_docs, key, res, DOC_MEMO)
    return res


def marked(pages: list) -> tuple:
    """各页的带标记正文拼成整篇（跨页重复的页眉页脚与数字版 PDF 同一口径剔除）。返回 (正文, 统计)。"""
    texts, _dropped = _kp._drop_repeated_edges([p.marked for p in pages if p is not None and p.marked])
    live = [p for p in pages if p is not None]
    return "\n\n".join(t for t in texts if t), {"backend": "ocr", "pages": sum(1 for t in texts if t),
                                                "tables": sum(p.tables for p in live),
                                                "headings": sum(p.headings for p in live)}
