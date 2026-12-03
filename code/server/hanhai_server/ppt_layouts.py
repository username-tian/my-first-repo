# -*- coding: utf-8 -*-
"""演示规格 JSON → PPTX 版式引擎（D159 二 · 线 A）：纯 python-pptx 把「演示规格」渲染成 16:9 演示。

规格契约见 docs/docgen-spec.md 第 1 节（出稿流水线产出、本引擎消费；字段含义不改）。
本文件只依赖标准库 + python-pptx，不得 import 平台其它模块——沙箱 worker 用 importlib 按路径加载
（子进程 import 路径里没有程序包目录）；单测按 hanhai_server.ppt_layouts 导入。

公开接口
- render_spec(spec, out_path, *, theme, style_params, owner, wm, animate, font)
      → {"pages": 页数, "layouts": {版式: 页数}, "warnings": [...]}
- check_fit(spec) → list[str]   不渲染，报「哪页哪字段超长 / 条数越界」
- audit_deck(path) → list[str]  渲染后自检：形状越界 / 文字可能溢出 / 正文越出正文区
- THEMES / LAYOUTS

页面顺序：封面 → 目录 → 结论摘要（有 summary 才出）→ 各章（章节页 + 内容页）→「需要你补充的数据」
（有 todo 才出）→ 依据来源（目录页下方放不下才单独出一页）→ 收尾。
返回值 layouts 的键 = 12 种内容版式名 + 自动页种类（cover / toc / summary / divider / todo / sources / closing）。

排版硬约定（单位 pt；画布 960×540 = 13.333×7.5 英寸；左右边距 43.2pt = 0.6 英寸）
- 三区固定：标题区（章号小字 y25 / 标题 y43 / 副题 y78 / 细线 y107）、正文区 y124–476、页脚 y496。
- 任何文字不溢框、不出页：不量真实字宽，按最保守字宽模拟断行——汉字 / 全角 = 1em，ASCII 按类别取上界
  （大写 0.8、小写与数字 0.65、空格 0.35，MWmw@%#+<>=&~^ 记 1em），并模拟中文禁则「推带」；行距一律写死
  （spcPts），行高可精确算。放不下 → 逐档缩字号 → 仍放不下截断加省略号并记入 warnings。
- 每个 run 同时写 latin 与 eastAsia 字体；文本框零内边距、不自动缩放、顶对齐。
- 形状命名：固定件 title / kicker / subtitle / page-no / brand / mark；条目件 item:<版式>:<序号>:<部件>。
"""
import datetime as _dt
import math
import re
import unicodedata

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls, qn
from pptx.util import Emu, Pt

__all__ = ["THEMES", "LAYOUTS", "render_spec", "check_fit", "audit_deck"]

# 画布与网格（pt）
_SW, _SH = 960.0, 540.0                # 13.333×7.5 英寸
_ML = 43.2                             # 左右页边距 0.6 英寸
_CW = _SW - 2 * _ML                    # 版心宽 873.6
_BODY_Y, _BODY_H = 124.0, 352.0        # 正文区：细线下起，6.61 英寸处收口
_CAP = 56.0                            # 内容块比正文区矮时垂直居中，下移量封顶

_CN = {"bullets": "要点", "cards": "卡片", "steps": "步骤", "timeline": "时间轴", "compare": "对比",
       "composition": "占比", "kpi": "关键数字", "roles": "分工", "funnel": "漏斗", "distribution": "分布",
       "pairs": "配对", "table": "表格"}
LAYOUTS = tuple(_CN)
_RANGE = {"bullets": (3, 6), "cards": (2, 4), "steps": (3, 5), "timeline": (3, 6), "compare": (3, 6),
          "composition": (3, 5), "kpi": (3, 4), "roles": (2, 4), "funnel": (3, 6), "distribution": (3, 8),
          "pairs": (3, 5), "table": (2, 10)}                    # 条数 / 行数上下限（compare、table 计行数）
_FLDS = {"bullets": {"head": 16}, "cards": {"head": 12, "text": 70}, "steps": {"head": 16, "text": 60, "source": 40},
         "timeline": {"time": 12, "head": 16, "text": 60}, "composition": {"label": 10, "text": 40},
         "kpi": {"value": 10, "label": 12, "text": 50}, "roles": {"head": 14, "text": 80, "tag": 8},
         "funnel": {"value": 10, "label": 10, "text": 50}, "distribution": {"label": 8, "note": 60},
         "pairs": {"head": 16, "text": 60}}
_ORD_EN = ("ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE", "TEN")
_ORD_CN = "一二三四五六七八九十"

# 主题表。颜色来源：hanhai_server/styles.py 的 STYLE_PACKS[*]["params"]["ppt"]（bg / title / accent / accent2 /
# body / sub / dark / band / font）——本模块不能 import 平台包，值复制过来，styles.py 改了要同步这里。
# gov-red 在 styles.py 里 params 为空 dict = sandbox_worker._PPT_DEFAULT 常量（字体 Noto Sans SC：Linux 交付端
# 随包携带；Windows 上缺字体时查看端回退系统字体，版式不受影响）。
# business-clean 是规格里的默认主题，styles.py 没有这一套：对标 WorkBuddy 商务演示自定（深藏青 + 中蓝 + 浅灰蓝）。
# en = 章节页小标用英文（CHAPTER ONE），公文包用中文（第一章）；它与其余派生色是引擎自己的键，不来自样式包。
THEMES: dict = {
    "business-clean": {"bg": "FFFFFF", "title": "1A3358", "accent": "234B80", "accent2": "4A73A8",
                       "body": "26282E", "sub": "6B7583", "dark": False, "band": True, "font": "微软雅黑", "en": True},
    "tech-blue": {"bg": "F5F8FC", "title": "1F5AA8", "accent": "1F5AA8", "accent2": "",
                  "body": "262626", "sub": "5A6B7B", "dark": False, "band": True, "font": "微软雅黑", "en": True},
    "business-navy": {"bg": "FFFFFF", "title": "17375E", "accent": "17375E", "accent2": "BF9000",
                      "body": "262626", "sub": "5A6B7B", "dark": False, "band": True, "font": "微软雅黑", "en": True},
    "minimal-bw": {"bg": "FFFFFF", "title": "111111", "accent": "111111", "accent2": "",
                   "body": "333333", "sub": "777777", "dark": False, "band": False, "font": "微软雅黑", "en": True},
    "tech-dark": {"bg": "0B1020", "title": "FFFFFF", "accent": "00C2FF", "accent2": "7B5CFF",
                  "body": "D6DEEB", "sub": "8A96AB", "dark": True, "band": True, "font": "微软雅黑", "en": True},
    "gov-red": {"bg": "FFFFFF", "title": "C00000", "accent": "C00000", "accent2": "",
                "body": "262626", "sub": "6E6E6E", "dark": False, "band": False, "font": "Noto Sans SC", "en": False},
}

_TRANSITION_XML = (
    '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
    '<mc:Choice xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main" Requires="p14">'
    '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'spd="slow" p14:dur="700"><p:fade/></p:transition></mc:Choice><mc:Fallback>'
    '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="slow">'
    '<p:fade/></p:transition></mc:Fallback></mc:AlternateContent>')


# ============================ 文本度量（纯函数，渲染 / 自检 / 单测共用） ============================
_WIDE_ASCII = frozenset("MWmw@%#+<>=&~^")
_OPEN = frozenset("（〔［｛〈《「『【〖〘〙〚｛([{'\"“‘")       # 不能收在行尾
_CLOSE = frozenset("）〕］｝〉》」』】〗〙〚〛｝)]},.;:!?>%’”")  # 不能落在行首
_BAD = re.compile("[\u0000-\u0008\u000b\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\ufe00-\ufe0f"
                  "\u2600-\u27bf\u2b00-\u2bff\U0001f000-\U0001faff]")


def _clean(s) -> str:
    """任意值 → 幻灯片上的纯文本：去控制符 / 表情符号（同 sandbox_worker 的 _PPT_EMOJI 口径），去首尾空白。"""
    s = "" if s is None else str(s).replace("\r\n", "\n").replace("\r", "\n").replace("\t", "  ")
    return _BAD.sub("", s).strip()


_AUTO = 0.25                                          # 中西文间距：查看端在汉字与西文 / 数字相接处自动加约 1/4 em
_NARROW_LOWER = frozenset("ijltfr")                   # 窄的小写字母；其余小写按 Arial Black 的宽字计


def _cw(ch: str) -> float:
    """单字宽（em）的上界估计。数字与 a–z 取到 Arial Black 的字宽：主题字体缺席时查看端常把粗体西文
    回退成它（实测 Noto Sans SC 缺席时 LibreOffice 就这么回退），比常规字体宽一成。"""
    o = ord(ch)
    if o < 128:
        if ch in _WIDE_ASCII:
            return 1.0
        if ch == " ":
            return 0.35
        if "0" <= ch <= "9":
            return 0.7
        if "A" <= ch <= "Z":
            return 0.8
        if "a" <= ch <= "z":
            return 0.6 if ch in _NARROW_LOWER else 0.75
        return 0.5
    if o == 0x00B7:                                   # 间隔号「·」在中文字体里按全角排
        return 1.0
    if o <= 0x024F:
        return 0.8 if unicodedata.category(ch)[0] == "L" else 1.0
    if 0x0370 <= o <= 0x052F or 0x1E00 <= o <= 0x1EFF:
        return 0.9
    return 1.0                                        # 汉字 / 全角 / 各种符号


def _cls(ch: str) -> int:
    """实字类别：1 = 汉字 / 假名 / 谚文与全角标点，2 = 西文与数字，0 = 其它（空白、西文标点、符号）。"""
    o = ord(ch)
    if 0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF or o >= 0x20000:
        return 1
    return 2 if (o < 0x0600 and ch.isalnum()) else 0


def _w_em(s: str) -> float:
    """串宽上界（em）：各字宽之和，再加相接处（中间只隔空白 / 标点也算）的中西文自动间距。"""
    w, last = 0.0, 0
    for c in s:
        if c == "\n":
            continue
        w += _cw(c)
        k = _cls(c)
        if k:
            if last and last != k:
                w += _AUTO
            last = k
    return w


def _wrap(s: str, cap: float) -> int:
    """按最保守字宽模拟断行，返回行数。cap = 每行可容纳的 em 数。
    西文 / 数字串整体不断开（比一行还长才硬断），并模拟中文禁则「推带」：行尾的左括号、下一行行首的右标点
    都往下挪；同一行里汉字与西文 / 数字相接处计入 _AUTO 的中西文自动间距（跨行相接不加）——
    得到的行数是真实渲染（PowerPoint / WPS / LibreOffice）行数的上界。"""
    if not s:
        return 0
    cap = max(cap, 1.0)
    n, i, lines = len(s), 0, 0
    while i < n:
        lines += 1
        cur, j, last = 0.0, i, 0                # last = 本行已放的最后一个实字的类别
        while j < n:
            ch = s[j]
            if ch == "\n":
                break
            if ch == " ":
                if cur + 0.35 > cap:
                    break
                cur += 0.35
                j += 1
                continue
            if ord(ch) < 128:
                k = j
                while k < n and ord(s[k]) < 128 and s[k] != " ":
                    k += 1
                need, last2 = 0.0, last          # 西文 / 数字串整体放得下才放（串内不再断）
                for t in range(j, k):
                    c2 = _cls(s[t])
                    need += _cw(s[t]) + (_AUTO if c2 and last2 and last2 != c2 else 0.0)
                    last2 = c2 or last2
                if need <= cap:
                    if cur + need > cap:
                        break
                    cur, j, last = cur + need, k, last2
                    continue
                while j < k:                     # 比一行还长的串：只能硬断
                    c2 = _cls(s[j])
                    w2 = _cw(s[j]) + (_AUTO if c2 and last and last != c2 else 0.0)
                    if cur + w2 > cap:
                        break
                    cur, last, j = cur + w2, (c2 or last), j + 1
                break
            c2 = _cls(ch)
            w = _cw(ch) + (_AUTO if c2 and last and last != c2 else 0.0)
            if cur + w > cap:
                break
            cur += w
            last = c2 or last
            j += 1
        if j >= n:
            return lines
        if s[j] == "\n":
            i = j + 1
            continue
        e = j
        while e - 1 > i and (s[e - 1] in _OPEN or s[e] in _CLOSE):
            e -= 1
        i = max(e, i + 1)
        while i < n and s[i] == " ":
            i += 1
    return lines


def _cut(s: str, cap: float, max_lines: int) -> tuple:
    """截到 max_lines 行以内：二分找放得下的最长前缀，断点优先落在句末（。；！？），其次分句（，、,:）。
    返回 (新文本, 保留字数)——正好断在句末的不补省略号。"""
    n = len(s)
    max_lines = max(1, max_lines)
    lo, hi = 0, n - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _wrap(s[:mid].rstrip() + "…", cap) <= max_lines:
            lo = mid
        else:
            hi = mid - 1
    k = lo
    for q in range(k, max(1, k - max(6, int(cap * max_lines * 0.4))), -1):
        if s[q - 1] in "。；！？" and _wrap(s[:q].rstrip(), cap) <= max_lines:
            return s[:q].rstrip(), q
    for q in range(k, max(1, k - 6), -1):
        if s[q - 1] in "，、,:" and _wrap(s[:q].rstrip() + "…", cap) <= max_lines:
            return s[:q].rstrip() + "…", q
    while k > 1 and _wrap(s[:k].rstrip() + "…", cap) > max_lines:
        k -= 1
    return s[:k].rstrip() + "…", k


def _two_lines(title: str, cap: float) -> str:
    """封面 / 收尾主标题：一行放得下就一行；放不下在靠中间的标点 / 空格处断成两行，都不行才硬断。"""
    if _wrap(title, cap) <= 1:
        return title
    n, best = len(title), None
    for i in range(1, n):
        if title[i - 1] in " ·，,—:：;；、" or title[i] == " ":
            a, b = title[:i].rstrip(" ·，,、"), title[i:].lstrip(" ·—-")
            if a and b and _wrap(a, cap) <= 1 and _wrap(b, cap) <= 1:
                d = abs(i - n / 2)
                if best is None or d < best[0]:
                    best = (d, a + "\n" + b)
    if best:
        return best[1]
    i = n // 2
    while 0 < i < n and title[i - 1].isascii() and title[i - 1].isalnum() and title[i].isascii() and title[i].isalnum():
        i -= 1                                  # 不拆英文单词 / 数字
    return title[:i] + "\n" + title[i:]


def _tf_height(tf, w_pt: float) -> float:
    """已排好的文本框按同一套度量需要的净高（pt）——渲染后自检用。"""
    total = 0.0
    for p in tf.paragraphs:
        runs = [r for r in p.runs if r.text]
        if not runs:
            continue
        size = max((r.font.size.pt for r in runs if r.font.size), default=12.0)
        ls = p.line_spacing
        pitch = ls.pt if hasattr(ls, "pt") else size * 1.45 * (ls if isinstance(ls, float) else 1.0)
        total += _wrap("".join(r.text for r in runs), w_pt / size) * pitch
        total += (p.space_before.pt if p.space_before else 0.0) + (p.space_after.pt if p.space_after else 0.0)
    return total


# ============================ 配色 ============================
def _mix(a: str, b: str, t: float) -> str:
    """a→b 线性混色（t 为 b 的占比），返回 6 位大写十六进制。"""
    return "".join(f"{int(round(x + (y - x) * t)):02X}" for x, y in zip((int(a[i:i + 2], 16) for i in (0, 2, 4)),
                                                                      (int(b[i:i + 2], 16) for i in (0, 2, 4))))


def _lum(c: str) -> float:
    """相对亮度（sRGB 线性化）：决定色块上压白字还是深色字。"""
    tot = 0.0
    for k, coef in ((0, 0.2126), (2, 0.7152), (4, 0.0722)):
        v = int(c[k:k + 2], 16) / 255.0
        tot += coef * (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
    return tot


class _Theme:
    """主题 = 主题表一项 + 样式包覆盖 + 一组派生色（卡片底 / 细线 / 深色块 / 反白字……）。"""

    def __init__(self, name="", style_params=None, font=""):
        known = name in THEMES
        self.name = name if known else "business-clean"
        self.unknown = bool(name) and not known
        t = dict(THEMES[self.name])
        sp = style_params if isinstance(style_params, dict) else {}
        ppt = sp.get("ppt") if isinstance(sp.get("ppt"), dict) else {}
        no_second = False
        for k, v in ppt.items():                      # 样式包的 ppt 子字典覆盖同名键；accent2 给空串 = 不要副色
            if k == "accent2" and v in (None, ""):
                no_second = True
            elif k in t and v not in (None, ""):
                t[k] = v
        if font:
            t["font"] = font
        if no_second or not t.get("accent2"):            # 没有副色 = 副色就是强调色（要先于下面的合法性校验）
            t["accent2"] = t.get("accent") or ""
        for k in ("bg", "title", "accent", "accent2", "body", "sub"):
            v = str(t.get(k) or "").strip().lstrip("#").upper()
            t[k] = v if re.fullmatch(r"[0-9A-F]{6}", v) else THEMES["business-clean"][k]
        self.bg, self.title, self.accent, self.accent2, self.body, self.sub = (t[k] for k in (
            "bg", "title", "accent", "accent2", "body", "sub"))
        self.font = str(t.get("font") or "微软雅黑")
        self.dark = bool(t.get("dark"))
        self.band = bool(t.get("band"))
        self.en = bool(t.get("en", True))
        # 派生色
        self.ink = _mix(self.bg, self.accent, 0.22) if self.dark else _mix(self.accent, "000000", 0.30)   # 深色块
        self.ink2 = _mix(self.bg, self.accent2, 0.28) if self.dark else self.ink                       # 深色块的渐变终点
        self.card = _mix(self.accent, self.bg, 0.92)      # 卡片底：强调色的极浅色调
        self.card2 = _mix(self.card, self.bg, 0.45)       # 斑马纹浅一档
        self.line = _mix(self.accent, self.bg, 0.78)      # 细线
        self.line2 = _mix(self.accent, self.bg, 0.45)     # 连线 / 箭头
        self.sub2 = _mix(self.sub, self.bg, 0.35)         # 更淡的辅助字
        self.wmc = _mix(self.sub, self.bg, 0.45 if not self.dark else 0.15)   # 页脚水印字
        # 浅色块上的深色字：深色主题取强调色的极暗版；标题色就是强调色的主题（公文红 / 黑白）改用正文深灰——
        # 否则会出「红字压粉红底」；其余用标题色
        if self.dark:
            self.inktext = _mix(self.accent, "000000", 0.75)
        else:
            self.inktext = self.body if self.title == self.accent else self.title
        if self.accent2 == self.accent:
            self.soft = self.sub                       # 没有副色：次强调用辅助字色
        else:
            self.soft = _mix(self.accent2, "FFFFFF", 0.45) if self.dark else self.accent2   # 副标题等次强调色

    def tint(self, i: int, n: int) -> str:
        """强调色到背景色的分级色（第 i / n 档）。"""
        return _mix(self.accent, self.bg, 0.74 * i / max(1, n - 1))

    def on(self, fill: str) -> str:
        """色块上压什么颜色的字。"""
        return "FFFFFF" if _lum(fill) < 0.25 else self.inktext


def _block_y(h: float) -> float:
    """内容块在正文区里的起始 y：整块比正文区矮就居中（下移封顶 _CAP），放不下贴顶。"""
    return _BODY_Y + max(0.0, min((_BODY_H - h) / 2.0, _CAP))


# ============================ 规格读取 ============================
def _s(v) -> str:
    return "" if v is None else str(v).strip()


def _list(v) -> list:
    return v if isinstance(v, (list, tuple)) else []


def _items(page) -> list:
    return [it for it in _list(page.get("items")) if isinstance(it, dict)]


def _num(v):
    try:
        f = float(str(v).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _fmt_num(v: float) -> str:
    return f"{int(round(v)):,}" if abs(v - round(v)) < 1e-9 else f"{v:,.2f}".rstrip("0").rstrip(".")


def _fmt_val(v: float, unit: str) -> str:
    if unit == "%":
        return _fmt_num(v) + "%"
    return f"{_fmt_num(v)} {unit}" if unit else _fmt_num(v)


def _chapters(spec) -> list:
    return [c for c in _list(spec.get("chapters")) if isinstance(c, dict)]


def _today() -> str:
    d = _dt.date.today()
    return f"{d.year} 年 {d.month} 月 {d.day} 日"


def _plan(spec: dict) -> list:
    """先定页序与页码（目录的页码区间、封面上的总页数都要在渲染前知道）。"""
    chapters = _chapters(spec)
    pages = [{"kind": "cover"}]
    toc = {"kind": "toc", "spans": []}
    pages.append(toc)
    summ = spec.get("summary") if isinstance(spec.get("summary"), dict) else {}
    if _s(summ.get("headline")) or [p for p in _list(summ.get("points")) if isinstance(p, dict)]:
        pages.append({"kind": "summary"})
    for ci, ch in enumerate(chapters):
        start = len(pages) + 1
        pages.append({"kind": "divider", "ci": ci})
        for pg in _list(ch.get("pages")):
            if isinstance(pg, dict):
                pages.append({"kind": "content", "ci": ci, "page": pg, "layout": _s(pg.get("layout")).lower()})
        toc["spans"].append((start, len(pages)))
    todo = [_clean(t) for t in _list(spec.get("todo")) if _clean(t)]
    if todo:
        pages.append({"kind": "todo", "items": todo[:12]})
    srcs = [_clean(t) for t in _list(spec.get("sources")) if _clean(t)][:10]
    toc["sources"] = bool(srcs) and _sources_fit(len(chapters), srcs)
    if srcs and not toc["sources"]:
        pages.append({"kind": "sources", "items": srcs})
    pages.append({"kind": "closing"})
    for i, p in enumerate(pages, 1):
        p["no"] = i
    return pages


def _sources_fit(n_ch: int, srcs: list) -> bool:
    """依据来源能否以小字排在目录页章列表下方（与 _pg_toc 的几何一致）。"""
    rows = n_ch * (58.0 if n_ch >= 4 else 68.0) + (n_ch - 1) * 8.0 if n_ch else 0.0
    avail = _BODY_H - (rows + 12.0) - 15.0
    return _wrap("；".join(srcs), _CW / 9.0) * 9.0 * 1.3 <= avail


def _flatten(page: dict) -> list:
    """不认识的版式降级成要点页：把能拿到的文字平铺成整句条目。"""
    out = []
    for it in _items(page):
        vals = [_clean(v) for v in it.values() if isinstance(v, (str, int, float)) and _clean(v)]
        vals += [_clean(p) for v in it.values() if isinstance(v, (list, tuple)) for p in v if _clean(p)]
        if vals:
            out.append({"head": "，".join(vals)})
    for r in _list(page.get("rows")):
        cells = [_clean(c) for c in (r if isinstance(r, (list, tuple)) else [r]) if _clean(c)]
        if cells:
            out.append({"head": " ｜ ".join(cells)})
    return out[:6]


# ============================ 渲染 ============================
def _emu(pt: float) -> Emu:
    return Emu(int(round(pt * 12700)))


def _bare(sh):
    """去掉自选图形自带的主题引用 p:style：其中 effectRef 会让部分查看端（LibreOffice）无视空 effectLst
    照样画投影，细线会糊成灰条。填充 / 线色一律显式写，不依赖主题。"""
    style = sh._element.find(qn("p:style"))
    if style is not None:
        sh._element.remove(style)
    return sh


class _Deck:
    def __init__(self, theme: _Theme, owner="", wm=True, animate=False):
        self.T = theme
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = Emu(12192000), Emu(6858000)     # 16:9
        self.owner = _clean(owner)
        self.wm = bool(wm)
        self.animate = bool(animate)
        self.warnings: list = []
        self.counts: dict = {}
        self.title = ""
        self.total = 0
        self.mark = " · ".join(x for x in ("内部", self.owner, _dt.date.today().isoformat(), "瀚海明微") if x)

    def warn(self, msg: str):
        if msg and msg not in self.warnings:
            self.warnings.append(msg)

    def _count(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1

    def _clamp(self, items: list, lo: int, hi: int, no: int, cn: str, soft=False) -> list:
        """条数截到上限并告警；soft = 降级出来的页，不追加「条数不足」的噪声。"""
        n = len(items)
        if n > hi:
            self.warn(f"第 {no} 页（{cn}）条数越界：{n} 条（应为 {lo}–{hi}），只排前 {hi} 条")
            items = items[:hi]
        elif n < lo and not soft:
            self.warn(f"第 {no} 页（{cn}）条数越界：{n} 条（应为 {lo}–{hi}）")
        return items

    # ---------- 页面与图元 ----------
    def _slide(self):
        sl = self.prs.slides.add_slide(self.prs.slide_layouts[6])       # 空白版式：版面全部自己画
        sl.background.fill.solid()
        sl.background.fill.fore_color.rgb = RGBColor.from_string(self.T.bg)
        if self.animate:
            self._transition(sl)
        return sl

    @staticmethod
    def _transition(slide):
        """淡入切换：python-pptx 没有转场 API，按 PowerPoint 2010+ 自己写出的结构插在 clrMapOvr 之后
        （与 sandbox_worker._ppt_transition 同一写法，这里复制一份——本模块不 import 平台包）。"""
        anchor = slide._element.find(qn("p:clrMapOvr"))
        if anchor is None:
            anchor = slide._element.find(qn("p:cSld"))
        if anchor is not None:
            anchor.addnext(parse_xml(_TRANSITION_XML))

    def _font(self, run, size: float, color: str, bold=False):
        """run 级中西文同字体：latin 与 eastAsia 都写（只写 latin 时中文会落到查看端默认字体）。"""
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = RGBColor.from_string(color)
        run.font.name = self.T.font
        rPr = run._r.get_or_add_rPr()
        latin = rPr.find(qn("a:latin"))
        ea = rPr.find(qn("a:ea"))
        if ea is None:
            ea = latin.makeelement(qn("a:ea"), {})
            latin.addnext(ea)
        ea.set("typeface", self.T.font)

    def _text(self, sl, s: str, x, y, w, h, size, pitch, color, bold=False, align=PP_ALIGN.LEFT, name=""):
        """落一个文本框：零内边距、自动换行、不缩放、顶对齐、行距写死。h 必须是 fit / put 算出来的行高。"""
        box = sl.shapes.add_textbox(_emu(x), _emu(y), _emu(w), _emu(h))
        if name:
            box.name = name
        tf = box.text_frame
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.NONE
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
        tf.vertical_anchor = MSO_ANCHOR.TOP
        for i, para in enumerate(s.split("\n")):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.alignment = align
            p.line_spacing = Pt(pitch)
            p.space_before = Pt(0)
            p.space_after = Pt(0)
            r = p.add_run()
            r.text = para
            self._font(r, size, color, bold)
        return box

    def rect(self, sl, x, y, w, h, fill, name="", shape=MSO_SHAPE.RECTANGLE, grad=None, line=None, lw=0.75,
             radius=None, rot=0):
        """色块 / 线条（线 = 极扁的矩形）。fill=None 只描边；grad = 渐变终点色；radius = 圆角半径（pt）。"""
        sh = _bare(sl.shapes.add_shape(shape, _emu(x), _emu(y), _emu(w), _emu(h)))
        if name:
            sh.name = name
        sh.line.fill.background()
        sh.shadow.inherit = False
        if fill is None:
            sh.fill.background()
        else:
            try:
                if grad:
                    sh.fill.gradient()
                    stops = sh.fill.gradient_stops
                    stops[0].color.rgb = RGBColor.from_string(fill)
                    stops[len(stops) - 1].color.rgb = RGBColor.from_string(grad)
                    sh.fill.gradient_angle = 0.0
                else:
                    sh.fill.solid()
                    sh.fill.fore_color.rgb = RGBColor.from_string(fill)
            except Exception:
                sh.fill.solid()
                sh.fill.fore_color.rgb = RGBColor.from_string(fill)
        if line:
            sh.line.fill.solid()
            sh.line.fill.fore_color.rgb = RGBColor.from_string(line)
            sh.line.width = Pt(lw)
        if radius is not None and shape == MSO_SHAPE.ROUNDED_RECTANGLE:
            sh.adjustments[0] = min(0.5, radius / max(1.0, min(w, h)))
        if rot:
            sh.rotation = rot
        return sh

    def _arrow(self, sl, x1, y1, x2, y2, color, lw=1.25, name=""):
        c = _bare(sl.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, _emu(x1), _emu(y1), _emu(x2), _emu(y2)))
        if name:
            c.name = name
        c.line.fill.solid()
        c.line.fill.fore_color.rgb = RGBColor.from_string(color)
        c.line.width = Pt(lw)
        ln = c._element.spPr.get_or_add_ln()
        ln.append(ln.makeelement(qn("a:tailEnd"), {"type": "triangle", "w": "med", "len": "med"}))
        return c

    # ---------- 文字自适应：估算 → 缩字号 → 截断 ----------
    @staticmethod
    def _cap(h: float, pitch: float, max_lines):
        return max(1, int(max_lines)) if max_lines is not None else max(1, int((h + 0.5) // pitch))

    def pick(self, texts, w, h, sizes, lh=1.3, max_lines=None):
        """一组同款文字共用字号：能全部放进 (w, h) 的最大档，都不行给最小档。"""
        for s in sizes:
            if all(_wrap(t, w / s) <= self._cap(h, s * lh, max_lines) for t in texts):
                return float(s)
        return float(sizes[-1])

    def fit(self, texts, w, h, sizes, lh=1.3, where="", max_lines=None, quiet=False):
        """texts 共用一个字号（pick）。最小档仍放不下的截断加省略号并记 warnings（quiet = 派生文字不记）。
        where 给字符串则用于全部，给列表则逐条对应。返回 (字号, 行距, [(文本, 行数, 是否截断), ...])。"""
        size = self.pick(texts, w, h, sizes, lh, max_lines)
        pitch = size * lh
        cap = self._cap(h, pitch, max_lines)
        locs = list(where) if isinstance(where, (list, tuple)) else [where] * len(texts)
        out = []
        for t, loc in zip(texts, locs):
            lines = _wrap(t, w / size)
            if lines <= cap:
                out.append((t, lines, False))
                continue
            cut, k = _cut(t, w / size, cap)
            out.append((cut, _wrap(cut, w / size), True))
            if not quiet:
                self.warn(f"{loc}：文字超长，已缩到 {size:g}pt 并截断（{len(t)} → {k} 字）")
        return size, pitch, out

    def _draw(self, sl, r, x, y, w, size, pitch, color, bold=False, align=PP_ALIGN.LEFT, name=""):
        """按 fit() 的一条结果落字，返回占高。"""
        if not r[0] or not r[1]:
            return 0.0
        self._text(sl, r[0], x, y, w, r[1] * pitch + 0.5, size, pitch, color, bold, align, name)
        return r[1] * pitch

    def put(self, sl, t, x, y, w, size, pitch, color, bold=False, align=PP_ALIGN.LEFT, name=""):
        """字号已定、肯定放得下的短文字（页码、序号）。"""
        if not t:
            return
        lines = _wrap(t, w / size)
        self._text(sl, t, x, y, w, lines * pitch + 0.5, size, pitch, color, bold, align, name)

    def label(self, sl, t, x, y, w, hb, sizes, color, bold=False, align=PP_ALIGN.LEFT, lh=1.3, name="", where="",
              mid=False, max_lines=None, quiet=False):
        """一条自适应文字排在 (x, y, w, hb)：mid = 在 hb 内垂直居中。返回占高（0 = 空文字没画）。"""
        size, pitch, res = self.fit([t], w, hb, sizes, lh, where, max_lines, quiet)
        if not res[0][0]:
            return 0.0
        yy = y + max(0.0, (hb - res[0][1] * pitch) / 2.0) if mid else y
        return self._draw(sl, res[0], x, yy, w, size, pitch, color, bold, align, name)

    def _fit_lines(self, t, w, sizes, lh, max_lines, where=""):
        """能一行就一行；不行按「靠中间的标点」断行（不出现孤字），返回 (字号, 行距, 文本, 行数)。
        封面 / 收尾的副标题用；各档都放不下才截断。"""
        for s in sizes:
            if _wrap(t, w / s) <= 1:
                return float(s), s * lh, t, 1
        for s in sizes:
            cand = _two_lines(t, w / s)
            if _wrap(cand, w / s) <= max_lines:
                return float(s), s * lh, cand, _wrap(cand, w / s)
        size = float(sizes[-1])
        cut, k = _cut(t, w / size, max_lines)
        self.warn(f"{where}：文字超长，已缩到 {size:g}pt 并截断（{len(t)} → {k} 字）")
        return size, size * lh, cut, _wrap(cut, w / size)

    # ---------- 页头 / 页脚 / 深色块 ----------
    def _header(self, sl, kicker, title, sub="", where=""):
        T = self.T
        if T.band:
            self.rect(sl, 0, 0, _SW, 5.8, T.accent, "band", grad=(T.accent2 if T.dark else None))
        self.rect(sl, _ML, 30.5, 6, 6, T.accent, "kicker-dot")
        self.label(sl, kicker, _ML + 13, 25.0, _CW * 0.6, 15.0, [10.5], T.accent, bold=True, lh=1.43, name="kicker",
                   quiet=True)
        self.label(sl, title, _ML, 43.0, _CW, 31.0, [24, 21, 18], T.title, bold=True, lh=1.25, name="title",
                   where=f"{where} title" if where else "")
        if sub:
            self.label(sl, sub, _ML, 78.0, _CW, 19.0, [12.5, 11.5, 10.5], T.sub, name="subtitle",
                       where=f"{where} kicker" if where else "")
        self.rect(sl, _ML, 107.0, _CW, 0.75, T.line, "rule")
        self.rect(sl, _ML, 106.2, 44, 2.3, T.accent, "rule-accent")

    def _footer(self, sl, no, x0=_ML, show_no=True):
        """页脚：品牌（左）+ 水印「内部 · 操作人 · 日期 · 瀚海明微」（wm=False 不加）+ 页码（右）。"""
        T = self.T
        xr, y = _ML + _CW, 496.0
        self.rect(sl, x0, 487.0, xr - x0, 0.5, T.line, "foot-rule")
        if show_no:
            self.put(sl, f"{no:02d} / {self.total:02d}", xr - 110, y, 110, 9, 11.5, T.accent, bold=True,
                     align=PP_ALIGN.RIGHT, name="page-no")
        free = xr - x0 - (130.0 if show_no else 0.0)
        bw = min(330.0, free * (0.42 if self.wm else 1.0))
        self.label(sl, f"瀚海明微 · {self.title}" if self.title else "瀚海明微", x0, y, bw, 14.0, [9, 8], T.sub,
                   lh=1.25, name="brand", quiet=True)
        if self.wm:
            self.label(sl, self.mark, x0 + bw + 16.0, y, free - bw - 16.0, 14.0, [9, 8], T.wmc, lh=1.25, name="mark",
                       quiet=True)

    def _panel(self, sl, x, note1, note2):
        """封面 / 收尾右侧的深色块：雷达同心圆装饰 + 左下角两行小字。"""
        T = self.T
        w = _SW - x
        self.rect(sl, x, 0, w, _SH, T.ink, "panel", grad=(T.ink2 if T.dark else None))
        ring = _mix(T.ink, "FFFFFF", 0.16 if T.dark else 0.22)
        cx, cy = x + w * 0.60, _SH * 0.44
        rmax = min(cx - x, _SW - cx, cy, _SH - cy)
        self.rect(sl, x, cy - 0.375, w, 0.75, ring, "deco")
        self.rect(sl, cx - 0.375, 0, 0.75, _SH, ring, "deco")
        for k in (0.98, 0.72, 0.46):
            r = rmax * k
            self.rect(sl, cx - r, cy - r, 2 * r, 2 * r, None, "deco", shape=MSO_SHAPE.OVAL, line=ring, lw=0.75)
        self.rect(sl, cx - 3.5, cy - 3.5, 7, 7, "FFFFFF" if T.dark else T.accent2, "deco", shape=MSO_SHAPE.OVAL)
        self.rect(sl, x + 30, 428, 48, 1.2, ring, "deco")
        if note1:
            self.label(sl, note1, x + 30, 442, w - 60, 17.0, [11.5, 10.5, 9.5], "FFFFFF", lh=1.4, name="panel-org",
                       quiet=True)
        self.put(sl, note2, x + 30, 464, w - 60, 10.5, 15.0, _mix("FFFFFF", T.ink, 0.28), name="panel-note")

    def _empty(self, sl, no):
        """没有可排版条目的页：如实写一行，不出空页。"""
        self.warn(f"第 {no} 页：没有可排版的条目")
        self.label(sl, "（本页没有可排版的内容）", _ML, _BODY_Y + _BODY_H / 2 - 12, _CW, 24.0, [14, 12], self.T.sub,
                   align=PP_ALIGN.CENTER, name="empty")

    def _badge(self, sl, x, y, d, text, fill, name, size=12.0, radius=5.0):
        """序号方块（数字另起文本框居中，不走形状自带文本）。"""
        self.rect(sl, x, y, d, d, fill, name + ":badge", shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=radius)
        pitch = size * 1.2
        self.put(sl, text, x, y + (d - pitch) / 2, d, size, pitch, self.T.on(fill), bold=True, align=PP_ALIGN.CENTER,
                 name=name + ":no")

    def _pill(self, sl, x, y, text, name):
        """小标签胶囊。"""
        w = _w_em(text) * 9.0 + 18.0
        self.rect(sl, x, y, w, 17.0, _mix(self.T.accent, self.T.bg, 0.86), name + ":pill",
                  shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=8.5)
        self.put(sl, text, x, y + 2.9, w, 9, 11.2, self.T.accent, bold=True, align=PP_ALIGN.CENTER, name=name + ":tag")

    def _card(self, sl, x, y, w, h, name):
        self.rect(sl, x, y, w, h, self.T.card, name, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=5)

    def _dot(self, sl, cx, cy, d, fill, name):
        self.rect(sl, cx - d / 2, cy - d / 2, d, d, fill, name, shape=MSO_SHAPE.OVAL)

    # ---------- 自动页 ----------
    def render(self, spec: dict, plan: list):
        self.title = _clean(spec.get("title"))[:40]
        self.total = len(plan)
        for pg in plan:
            getattr(self, "_pg_" + pg["kind"])(spec, pg)

    def _pg_cover(self, spec, pg):
        T = self.T
        meta = spec.get("meta") if isinstance(spec.get("meta"), dict) else {}
        n_ch = len(_chapters(spec))
        sl = self._slide()
        self._panel(sl, 614.0, _clean(meta.get("org")), f"共 {n_ch} 章 · {self.total} 页" if n_ch else f"共 {self.total} 页")
        x0, w = 60.0, 500.0
        self.put(sl, "瀚海明微 · HANHAI MINGWEI", x0, 86.0, w, 10.5, 15.0, T.accent, bold=True, name="brand")
        t = _clean(spec.get("title")) or "未命名演示"
        size, txt = 32.0, t
        for s in (44, 40, 36, 32):
            cand = _two_lines(t, w / s)
            if _wrap(cand, w / s) <= 2:
                size, txt = float(s), cand
                break
        if _wrap(txt, w / size) > 2:
            txt, k = _cut(t, w / 32, 2)
            self.warn(f"封面 title：文字超长，已缩到 32pt 并截断（{len(t)} → {k} 字）")
        pitch = size * 1.18
        th = _wrap(txt, w / size) * pitch
        self._text(sl, txt, x0, 128.0, w, th + 0.5, size, pitch, T.title, True, name="title")
        self.rect(sl, x0, 128.0 + th + 22.0, 120, 2.0, T.accent, "rule-accent")
        sub = _clean(spec.get("subtitle"))
        if sub:
            size, pitch, txt, lines = self._fit_lines(sub, w, [16, 14, 12.5], 1.45, 2, "封面 subtitle")
            self._text(sl, txt, x0, 128.0 + th + 48.0, w, lines * pitch + 0.5, size, pitch, T.soft, name="subtitle")
        who = _clean(meta.get("presenter"))
        date = _clean(meta.get("date")) or _today()
        line = "　　".join(x for x in ((f"汇报：{who}" if who else ""), date) if x)
        self.label(sl, line, x0, 458.0, w, 18.0, [11.5, 10.5, 9.5], T.sub, name="meta", quiet=True)
        if self.wm:
            self.label(sl, self.mark, x0, 496.0, 430.0, 14.0, [9, 8], T.wmc, lh=1.25, name="mark", quiet=True)
        self._count("cover")

    def _pg_toc(self, spec, pg):
        T = self.T
        no = pg["no"]
        chapters = _chapters(spec)
        n = len(chapters)
        sl = self._slide()
        self._header(sl, "CONTENTS" if T.en else "篇章结构", "目录", f"共 {n} 章 · {self.total} 页")
        row_h, gap = (58.0 if n >= 4 else 68.0), 8.0
        titles = [_clean(c.get("title")) for c in chapters]
        tags = [_clean(c.get("tagline")) for c in chapters]

        def wl(f):
            return [f"第 {no} 页 目录 第 {i + 1} 章 {f}" for i in range(n)]

        ts, tp, tres = self.fit(titles, 560.0, 27.0, [22, 20, 18], 1.22, wl("title")) if n else (0.0, 0.0, [])
        gs, gp, gres = self.fit(tags, 600.0, 19.0, [12.5, 11.5, 10.5], 1.3, wl("tagline")) if n else (0.0, 0.0, [])
        for i in range(n):
            y = _BODY_Y + i * (row_h + gap)
            self._card(sl, _ML, y, _CW, row_h, f"item:toc:{i + 1}:bg")
            self._badge(sl, _ML + 14, y + (row_h - 36.0) / 2, 36.0, f"{i + 1:02d}", T.tint(i, n), f"item:toc:{i + 1}", size=20)
            self._draw(sl, tres[i], _ML + 66, y + 11.0, 560, ts, tp, T.title, True, name=f"item:toc:{i + 1}:title")
            self._draw(sl, gres[i], _ML + 66, y + row_h - 27.0, 600, gs, gp, T.sub, name=f"item:toc:{i + 1}:tagline")
            a, z = pg["spans"][i]
            self.label(sl, f"P{a:02d} – P{z:02d}", _ML + _CW - 166, y, 150, row_h, [11.5, 10.5], T.soft, bold=True,
                       align=PP_ALIGN.RIGHT, mid=True, name=f"item:toc:{i + 1}:range")
        srcs = [_clean(t) for t in _list(spec.get("sources")) if _clean(t)]
        if srcs and pg["sources"]:
            y = _BODY_Y + n * (row_h + gap) + 12.0
            self.put(sl, "依据来源", _ML, y, 200, 9.5, 13.0, T.sub, bold=True, name="sources-label")
            self.label(sl, "；".join(srcs), _ML, y + 15.0, _CW, _BODY_Y + _BODY_H - y - 15.0, [9], T.sub, lh=1.3, name="sources")
        self._footer(sl, no)
        self._count("toc")

    def _pg_summary(self, spec, pg):
        T = self.T
        no = pg["no"]
        summ = spec.get("summary") if isinstance(spec.get("summary"), dict) else {}
        pts = [p for p in _list(summ.get("points")) if isinstance(p, dict) and (_clean(p.get("title")) or _clean(p.get("text")))]
        if len(pts) > 4:
            self.warn(f"第 {no} 页（结论摘要）条数越界：{len(pts)} 条（应为 3–4），只排前 4 条")
            pts = pts[:4]
        n = len(pts)
        sl = self._slide()
        self._header(sl, "00 结论摘要", _clean(summ.get("headline")) or "结论摘要", f"全篇结论 {n} 条，后文逐章展开", f"第 {no} 页")
        self._footer(sl, no)
        self._count("summary")
        if not n:
            self._empty(sl, no)
            return
        cols, rows = (2, 2) if n == 4 else (n, 1)
        gap = 16.0
        w = (_CW - (cols - 1) * gap) / cols
        stacked = rows == 1
        h = 168.0 if stacked else 120.0
        heads = [_clean(p.get("title")) for p in pts]
        texts = [_clean(p.get("text")) for p in pts]

        def wh(f):
            return [f"第 {no} 页（结论摘要）第 {i + 1} 条 {f}" for i in range(n)]

        hw = w - 32 if stacked else w - 70
        ty = 54.0 if stacked else 17.0
        hs, hp, hres = self.fit(heads, hw, 24.0, [15, 14, 12], 1.25, wh("title"))
        th_max = max(r[1] for r in hres) * hp
        ts, tp, tres = self.fit(texts, w - 32, h - (ty + th_max + 10.0) - 16.0, [12, 11, 10, 9.5], 1.3, wh("text"))
        y0 = _block_y(rows * h + (rows - 1) * gap)
        for i in range(n):
            c, r = i % cols, i // cols
            x, y = _ML + c * (w + gap), y0 + r * (h + gap)
            self._card(sl, x, y, w, h, f"item:summary:{i + 1}:bg")
            self._badge(sl, x + 16, y + 16, 28, f"{i + 1:02d}", T.accent, f"item:summary:{i + 1}")
            self._draw(sl, hres[i], x + (16 if stacked else 54), y + ty, hw, hs, hp, T.title, True, name=f"item:summary:{i + 1}:title")
            self._draw(sl, tres[i], x + 16, y + ty + th_max + 10.0, w - 32, ts, tp, T.body, name=f"item:summary:{i + 1}:text")

    def _pg_divider(self, spec, pg):
        T = self.T
        no, ci = pg["no"], pg["ci"]
        ch = spec["chapters"][ci]
        sl = self._slide()
        self.rect(sl, 0, 0, 300.0, _SH, T.ink, "panel", grad=(T.ink2 if T.dark else None))
        ring = _mix(T.ink, "FFFFFF", 0.16 if T.dark else 0.22)
        for r in (108.0, 80.0, 52.0):
            self.rect(sl, 190.0 - r, 214.0 - r, 2 * r, 2 * r, None, "deco", shape=MSO_SHAPE.OVAL, line=ring, lw=0.75)
        self.rect(sl, 44, 118, 100, 0.75, ring, "deco")
        self.rect(sl, 44, 430, 100, 0.75, ring, "deco")
        label = f"CHAPTER {_ORD_EN[ci]}" if T.en and ci < len(_ORD_EN) else "第" + (_ORD_CN[ci] if ci < 10 else str(ci + 1)) + "章"
        self.put(sl, label, 44, 146, 212, 10, 14, _mix("FFFFFF", T.ink, 0.3), bold=True, name="chapter-label")
        self.label(sl, f"{ci + 1:02d}", 36, 176, 232, 150, [104, 88, 72], "FFFFFF", bold=True, lh=1.0, name="chapter-no")
        x = 352.0
        w = _SW - x - 60
        where = f"第 {no} 页 章节页"
        used = self.label(sl, _clean(ch.get("title")) or "未命名章节", x, 214.0, w, 44.0, [34, 30, 26, 22], T.title,
                          bold=True, lh=1.25, name="title", where=where)
        ry = 214.0 + used + 22.0
        self.rect(sl, x, ry, 90, 2.2, T.accent, "rule-accent")
        tag = _clean(ch.get("tagline"))
        if tag:
            self.label(sl, tag, x, ry + 26.0, w, 43.5, [15, 14, 12.5, 11.5], T.sub, lh=1.45, max_lines=2, name="tagline",
                       where=f"{where} tagline")
        self._footer(sl, no, x0=x)
        self._count("divider")

    def _list_page(self, sl, pg, title, sub, cn, mark):
        """「需要你补充的数据」「依据来源」：带序号 / 复选框的清单（多于 4 / 5 条分两栏）。"""
        no, items = pg["no"], pg["items"]
        T = self.T
        self._header(sl, "附录", title, sub)
        self._footer(sl, no)
        self._count(mark)
        k = len(items)
        if not k:
            self._empty(sl, no)
            return
        cols = 1 if k <= (4 if mark == "todo" else 5) else 2
        per = math.ceil(k / cols)
        gap, col_gap = 10.0, 24.0
        col_w = (_CW - (cols - 1) * col_gap) / cols
        row_h = min((_BODY_H - (per - 1) * gap) / per, 62.0)
        y0 = _block_y(per * row_h)                             # 行距即行高，块高不加间距
        rs, rp, rres = self.fit(items, col_w - 34, row_h - 6, [12, 11, 10.5, 10, 9.5], 1.35,
                                [f"第 {no} 页（{cn}）第 {i + 1} 条" for i in range(k)])
        for i in range(k):
            c, r = divmod(i, per)
            x, y = _ML + c * (col_w + col_gap), y0 + r * row_h
            if mark == "todo":
                self.rect(sl, x, y + rp / 2 - 5.5, 11, 11, T.bg, f"item:todo:{i + 1}:box", shape=MSO_SHAPE.ROUNDED_RECTANGLE,
                          radius=2, line=T.accent, lw=1.0)
            else:
                self.put(sl, f"{i + 1:02d}", x, y + (rp - 12.0) / 2, 24, 10.5, 12.0, T.accent, bold=True, name=f"item:sources:{i + 1}:no")
            self._draw(sl, rres[i], x + 30, y, col_w - 30, rs, rp, T.body, name=f"item:{mark}:{i + 1}:text")
            self.rect(sl, x, y + row_h - 1.0, col_w, 0.5, T.line, f"item:{mark}:{i + 1}:rule")

    def _pg_todo(self, spec, pg):
        self._list_page(self._slide(), pg, "需要你补充的数据", f"共 {len(pg['items'])} 项；补齐后按同一规格重渲染即可更新",
                        "待补数据", "todo")

    def _pg_sources(self, spec, pg):
        self._list_page(self._slide(), pg, "依据来源", f"共 {len(pg['items'])} 条", "依据来源", "sources")

    def _pg_closing(self, spec, pg):
        T = self.T
        meta = spec.get("meta") if isinstance(spec.get("meta"), dict) else {}
        cl = spec.get("closing") if isinstance(spec.get("closing"), dict) else {}
        n_ch = len(_chapters(spec))
        sl = self._slide()
        self._panel(sl, 614.0, _clean(meta.get("org")), f"共 {n_ch} 章 · {self.total} 页" if n_ch else f"共 {self.total} 页")
        x0, w = 60.0, 500.0
        t = _clean(cl.get("text")) or self.title or "瀚海明微"
        size, txt = 22.0, t
        for s in (34, 30, 26, 22):
            cand = _two_lines(t, w / s)
            if _wrap(cand, w / s) <= 2:
                size, txt = float(s), cand
                break
        if _wrap(txt, w / size) > 2:
            txt, k = _cut(t, w / 22, 2)
            self.warn(f"收尾页 closing.text：文字超长，已缩到 22pt 并截断（{len(t)} → {k} 字）")
        th = _wrap(txt, w / size) * size * 1.28
        self._text(sl, txt, x0, 176.0, w, th + 0.5, size, size * 1.28, T.title, True, name="title")
        ry = 176.0 + th + 22.0
        self.rect(sl, x0, ry, 120, 2.0, T.accent, "rule-accent")
        sub = _clean(cl.get("sub"))
        if sub:
            size, pitch, txt, lines = self._fit_lines(sub, w, [14, 12.5, 11.5], 1.45, 2, "收尾页 closing.sub")
            self._text(sl, txt, x0, ry + 24.0, w, lines * pitch + 0.5, size, pitch, T.sub, name="subtitle")
        self.put(sl, f"瀚海明微 · {self.title}" if self.title else "瀚海明微", x0, 438.0, w, 11.5, 16.0, T.accent, bold=True, name="brand")
        self.label(sl, _clean(meta.get("date")) or _today(), x0, 458.0, w, 16.0, [10.5, 9.5], T.sub, name="date", quiet=True)
        if self.wm:
            self.label(sl, self.mark, x0, 496.0, 430.0, 14.0, [9, 8], T.wmc, lh=1.25, name="mark", quiet=True)
        self._count("closing")

    def _pg_content(self, spec, pg):
        page, ci, no = pg["page"], pg["ci"], pg["no"]
        layout = pg["layout"]
        degraded = layout not in _CN
        if degraded:
            self.warn(f"第 {no} 页：不认识的版式「{layout or '空'}」，已降级为要点页")
            page = {"title": page.get("title"), "kicker": page.get("kicker"), "notes": page.get("notes"), "items": _flatten(page)}
            pg["layout"] = layout = "bullets"
        ch = spec["chapters"][ci]
        sl = self._slide()
        where = f"第 {no} 页"
        self._header(sl, f"{ci + 1:02d} {_clean(ch.get('title'))}", _clean(page.get("title")) or _CN[layout],
                     _clean(page.get("kicker")), where)
        if degraded:
            self._lx_bullets(sl, page, no, soft=True)
        else:
            getattr(self, "_lx_" + layout)(sl, page, no)
        self._footer(sl, no)
        notes = _clean(page.get("notes"))
        if notes:
            sl.notes_slide.notes_text_frame.text = notes[:400]
        self._count(layout)

    # ---------- 内容版式：要点 ----------
    def _lx_bullets(self, sl, page, no, soft=False):
        T = self.T
        cn = _CN["bullets"]
        items = self._clamp(_items(page), *_RANGE["bullets"], no, cn, soft)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        pts = [[_clean(p) for p in _list(it.get("points")) if _clean(p)][:3] for it in items]
        for i, it in enumerate(items):
            if len([p for p in _list(it.get("points")) if _clean(p)]) > 3:
                self.warn(f"第 {no} 页（{cn}）第 {i + 1} 条 points 越界：超过 3 条，只排前 3 条")
        heads = [_clean(it.get("head")) for it in items]
        sent = [i for i in range(n) if not pts[i]]          # 没有 points：head 当整句
        duo = [i for i in range(n) if pts[i]]
        k_max = max((len(pts[i]) for i in duo), default=1)
        none = (0.0, 0.0, [])

        def wh(idx, f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in idx]

        def wp():
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 points[{j + 1}]" for i in duo for j in range(len(pts[i]))]

        if n <= 4:                                           # 单列：左「小标题」右「要点」，整句条目通栏
            gap = 10.0
            row_h = min((_BODY_H - (n - 1) * gap) / n, 124.0)
            y0 = _block_y(n * row_h + (n - 1) * gap)
            head_w, px = 224.0, _ML + 278.0
            pt_w = _ML + _CW - px - 32.0
            ss, sp, sres = self.fit([heads[i] for i in sent], _CW - 64, row_h - 24, [13.5, 12.5, 11.5, 10.5], 1.3, wh(sent, "head")) if sent else none
            hs, hp, hres = self.fit([heads[i] for i in duo], head_w, row_h - 24, [15, 14, 12], 1.25, wh(duo, "head")) if duo else none
            ps, pp, pres = self.fit([p for i in duo for p in pts[i]], pt_w, (row_h - 24) / k_max, [12, 11, 10, 9.5], 1.3, wp()) if duo else none
            si = di = pi = 0
            for i in range(n):
                y = y0 + i * (row_h + gap)
                self._card(sl, _ML, y, _CW, row_h, f"item:bullets:{i + 1}:bg")
                if not pts[i]:
                    yy = y + max(12.0, (row_h - sres[si][1] * sp) / 2)
                    self._dot(sl, _ML + 27, yy + sp / 2 - 0.5, 6, T.accent, f"item:bullets:{i + 1}:dot")
                    self._draw(sl, sres[si], _ML + 44, yy, _CW - 64, ss, sp, T.body, name=f"item:bullets:{i + 1}:head")
                    si += 1
                    continue
                self.rect(sl, _ML + 256, y + 16, 0.75, row_h - 32, T.line, f"item:bullets:{i + 1}:divider")
                self._draw(sl, hres[di], _ML + 20, y + max(12.0, (row_h - hres[di][1] * hp) / 2), head_w, hs, hp, T.title, True,
                           name=f"item:bullets:{i + 1}:head")
                di += 1
                block = sum(r[1] for r in pres[pi:pi + len(pts[i])]) * pp + (len(pts[i]) - 1) * 4.0
                yy = y + max(12.0, (row_h - block) / 2)
                for j in range(len(pts[i])):
                    self._dot(sl, px + 2, yy + pp / 2 - 0.5, 4, T.accent2, f"item:bullets:{i + 1}:dot{j + 1}")
                    yy += self._draw(sl, pres[pi + j], px + 12, yy, pt_w, ps, pp, T.body, name=f"item:bullets:{i + 1}:point{j + 1}") + 4.0
                pi += len(pts[i])
        else:                                                # 5–6 条：两列三行卡片
            rows = math.ceil(n / 2)
            gap = 12.0
            w = (_CW - gap) / 2
            h = (_BODY_H - (rows - 1) * gap) / rows
            ss, sp, sres = self.fit([heads[i] for i in sent], w - 44, h - 26, [12, 11, 10, 9.5], 1.3, wh(sent, "head")) if sent else none
            hs, hp, hres = self.fit([heads[i] for i in duo], w - 32, 19.0, [14, 13, 12], 1.25, wh(duo, "head")) if duo else none
            ps, pp, pres = self.fit([p for i in duo for p in pts[i]], w - 44, (h - 51.0) / k_max, [10.5, 10, 9.5, 9], 1.3, wp()) if duo else none
            si = di = pi = 0
            for i in range(n):
                c, r = i % 2, i // 2
                x, y = _ML + c * (w + gap), _BODY_Y + r * (h + gap)
                self._card(sl, x, y, w, h, f"item:bullets:{i + 1}:bg")
                if not pts[i]:
                    self._dot(sl, x + 18.5, y + 13 + sp / 2 - 0.5, 5, T.accent, f"item:bullets:{i + 1}:dot")
                    self._draw(sl, sres[si], x + 28, y + 13, w - 44, ss, sp, T.body, name=f"item:bullets:{i + 1}:head")
                    si += 1
                    continue
                self._draw(sl, hres[di], x + 16, y + 13, w - 32, hs, hp, T.title, True, name=f"item:bullets:{i + 1}:head")
                di += 1
                yy = y + 38.0
                for j in range(len(pts[i])):
                    self._dot(sl, x + 18, yy + pp / 2 - 0.5, 4, T.accent2, f"item:bullets:{i + 1}:dot{j + 1}")
                    yy += self._draw(sl, pres[pi + j], x + 28, yy, w - 44, ps, pp, T.body, name=f"item:bullets:{i + 1}:point{j + 1}") + 2.0
                pi += len(pts[i])

    # ---------- 内容版式：卡片 ----------
    def _lx_cards(self, sl, page, no):
        T = self.T
        cn = _CN["cards"]
        items = self._clamp(_items(page), *_RANGE["cards"], no, cn)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        cols, rows = (2, 2) if n == 4 else (n, 1)
        gap = 16.0
        w = (_CW - (cols - 1) * gap) / cols
        maxh = (_BODY_H - (rows - 1) * gap) / rows
        heads = [_clean(it.get("head")) for it in items]
        texts = [_clean(it.get("text")) for it in items]

        def wh(f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in range(n)]

        hs, hp, hres = self.fit(heads, w - 70, 21.0, [16, 15, 14, 12], 1.25, wh("head"))
        ts, tp, tres = self.fit(texts, w - 36, maxh - 72.0, [12.5, 11.5, 10.5, 10, 9.5], 1.35, wh("text"))
        h = min(maxh, max(124.0, 72.0 + max(r[1] for r in tres) * tp))
        y0 = _block_y(rows * h + (rows - 1) * gap)
        for i in range(n):
            c, r = i % cols, i // cols
            x, y = _ML + c * (w + gap), y0 + r * (h + gap)
            self._card(sl, x, y, w, h, f"item:cards:{i + 1}:bg")
            self._badge(sl, x + 18, y + 16, 28, f"{i + 1:02d}", T.accent, f"item:cards:{i + 1}")
            self._draw(sl, hres[i], x + 56, y + 16 + (28 - hp) / 2, w - 70, hs, hp, T.title, True, name=f"item:cards:{i + 1}:head")
            self._draw(sl, tres[i], x + 18, y + 56, w - 36, ts, tp, T.body, name=f"item:cards:{i + 1}:text")

    # ---------- 内容版式：步骤 / 测算链 ----------
    def _lx_steps(self, sl, page, no):
        T = self.T
        cn = _CN["steps"]
        items = self._clamp(_items(page), *_RANGE["steps"], no, cn)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        heads = [_clean(it.get("head")) for it in items]
        texts = [_clean(it.get("text")) for it in items]
        srcs = [_clean(it.get("source")) for it in items]
        any_src = any(srcs)

        def wh(f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in range(n)]

        gap, pad = 10.0, 4.0
        row_h = min((_BODY_H - (n - 1) * gap) / n, 112.0)
        tw = _CW - 76.0
        hs, hp, hres = self.fit(heads, tw, 20.0, [15, 14, 12], 1.25, wh("head"))
        ss, sp, sres = self.fit(["来源：" + s if s else "" for s in srcs], tw, 14.0, [9.5, 9], 1.3, wh("source")) if any_src else (0.0, 0.0, [(s, 0, False) for s in srcs])
        ts, tp, tres = self.fit(texts, tw, row_h - 2 * pad - hp - 4.0 - (sp + 2.0 if any_src else 0.0), [12, 11, 10, 9.5], 1.3, wh("text"))
        y0 = _block_y(n * row_h + (n - 1) * gap)
        bx, prev = _ML + 16.0, None
        for i in range(n):
            y = y0 + i * (row_h + gap)
            self._card(sl, _ML, y, _CW, row_h, f"item:steps:{i + 1}:bg")
            block = hres[i][1] * hp + 4.0 + tres[i][1] * tp + ((sres[i][1] * sp + 2.0) if any_src else 0.0)
            cy = y + max(pad, (row_h - block) / 2)
            by = cy + (hp - 30.0) / 2
            self._badge(sl, bx, by, 30, str(i + 1), T.accent, f"item:steps:{i + 1}", size=14, radius=6)
            cy += self._draw(sl, hres[i], bx + 42, cy, tw, hs, hp, T.title, True, name=f"item:steps:{i + 1}:head") + 4.0
            cy += self._draw(sl, tres[i], bx + 42, cy, tw, ts, tp, T.body, name=f"item:steps:{i + 1}:text")
            if any_src:
                self._draw(sl, sres[i], bx + 42, cy + 2.0, tw, ss, sp, T.sub2, name=f"item:steps:{i + 1}:source")
            if prev is not None:
                self._arrow(sl, bx + 15, prev + 32.0, bx + 15, by - 3.0, T.line2, name=f"item:steps:{i}:rail")
            prev = by

    # ---------- 内容版式：时间轴 ----------
    def _lx_timeline(self, sl, page, no):
        T = self.T
        cn = _CN["timeline"]
        items = self._clamp(_items(page), *_RANGE["timeline"], no, cn)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        times = [_clean(it.get("time")) for it in items]
        heads = [_clean(it.get("head")) for it in items]
        texts = [_clean(it.get("text")) for it in items]

        def wh(f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in range(n)]

        if n <= 4:                                          # 横向：卡片在上，时间标在轴点下方；卡片高随内容走
            gap = 14.0
            w = (_CW - (n - 1) * gap) / n
            hs, hp, hres = self.fit(heads, w - 32, 37.5, [15, 14, 12.5], 1.25, wh("head"))
            hh = max(r[1] for r in hres) * hp
            ts, tp, tres = self.fit(texts, w - 32, 130.0, [12, 11, 10.5, 10, 9.5], 1.3, wh("text"))
            card_h = max(156.0, 30 + hh + 10 + max(r[1] for r in tres) * tp + 24)
            y0 = _block_y(card_h + 24 + 30 + 16)
            rail_y = y0 + card_h + 24.0
            ds, dp, dres = self.fit(times, w - 8, 17.0, [12, 11, 10, 9.5], 1.25, wh("time"))
            for i in range(n):
                x = _ML + i * (w + gap)
                cx = x + w / 2
                self._card(sl, x, y0, w, card_h, f"item:timeline:{i + 1}:bg")
                self.rect(sl, x + 16, y0 + 16, 26, 3.0, T.tint(i, n), f"item:timeline:{i + 1}:rule")
                self._draw(sl, hres[i], x + 16, y0 + 30, w - 32, hs, hp, T.title, True, name=f"item:timeline:{i + 1}:head")
                self._draw(sl, tres[i], x + 16, y0 + 30 + hh + 10.0, w - 32, ts, tp, T.body, name=f"item:timeline:{i + 1}:text")
                self.rect(sl, cx - 0.5, y0 + card_h, 1.0, 24.0, T.line, f"item:timeline:{i + 1}:tick")
                self._dot(sl, cx, rail_y, 11, T.accent, f"item:timeline:{i + 1}:dot")
                self._dot(sl, cx, rail_y, 3, T.bg, f"item:timeline:{i + 1}:core")
                self._draw(sl, dres[i], x + 4, rail_y + 13.0, w - 8, ds, dp, T.accent, True, PP_ALIGN.CENTER, name=f"item:timeline:{i + 1}:time")
            self.rect(sl, _ML + w / 2, rail_y - 0.5, _CW - w, 1.0, T.line, "rail")
        else:                                               # 5–6 条：纵向时间轴
            gap = 6.0
            row_h = min((_BODY_H - (n - 1) * gap) / n, 66.0)
            y0 = _block_y(n * row_h + (n - 1) * gap)
            rx = _ML + 136.0
            tw = _CW - 170.0
            hh = 18.0
            hs, hp, hres = self.fit(heads, tw, hh, [14, 13, 12], 1.25, wh("head"))
            ts, tp, tres = self.fit(texts, tw, row_h - 8.0 - hh - 4.0, [11.5, 11, 10.5, 10, 9.5], 1.3, wh("text"))
            ds, dp, dres = self.fit(times, 104.0, 17.0, [12.5, 11.5, 10.5, 9.5], 1.25, wh("time"))
            self.rect(sl, rx - 0.5, y0 + 10, 1.0, n * row_h + (n - 1) * gap - 20, T.line, "rail")
            for i in range(n):
                y = y0 + i * (row_h + gap)
                cy = y + row_h / 2
                top = cy - (hh + 4.0 + tres[i][1] * tp) / 2
                self._draw(sl, dres[i], _ML + 14, cy - dp / 2, 104, ds, dp, T.accent, True, PP_ALIGN.RIGHT, name=f"item:timeline:{i + 1}:time")
                self._dot(sl, rx, cy, 10, T.accent, f"item:timeline:{i + 1}:dot")
                self._dot(sl, rx, cy, 3, T.bg, f"item:timeline:{i + 1}:core")
                self._draw(sl, hres[i], rx + 20, top, tw, hs, hp, T.title, True, name=f"item:timeline:{i + 1}:head")
                self._draw(sl, tres[i], rx + 20, top + hh + 4.0, tw, ts, tp, T.body, name=f"item:timeline:{i + 1}:text")

    # ---------- 原生表格（对比矩阵 / 表格共用） ----------
    _TC_ORDER = ("a:lnL", "a:lnR", "a:lnT", "a:lnB", "a:lnTlToBr", "a:lnBlToTr", "a:cell3D", "a:noFill", "a:solidFill",
                 "a:gradFill", "a:blipFill", "a:pattFill", "a:grpFill", "a:headers", "a:extLst")

    @classmethod
    def _cell_bottom_line(cls, cell, color, w_pt):
        """单元格下边线：a:tcPr 的子元素有固定顺序，边线必须排在填充之前。"""
        tcPr = cell._tc.get_or_add_tcPr()
        tag = qn("a:lnB")
        for old in tcPr.findall(tag):
            tcPr.remove(old)
        ln = tcPr.makeelement(tag, {"w": str(int(w_pt * 12700)), "cap": "flat", "cmpd": "sng", "algn": "ctr"})
        sf = ln.makeelement(qn("a:solidFill"), {})
        sf.append(sf.makeelement(qn("a:srgbClr"), {"val": color}))
        ln.append(sf)
        ln.append(ln.makeelement(qn("a:prstDash"), {"val": "solid"}))
        order = [qn(t) for t in cls._TC_ORDER]
        mine = order.index(tag)
        pos = len(tcPr)
        for i, child in enumerate(tcPr):
            if child.tag in order and order.index(child.tag) > mine:
                pos = i
                break
        tcPr.insert(pos, ln)

    def _grid(self, sl, name, x, y, col_ws, head, rows, hdr_h, row_h, hdr_sizes, cell_sizes, head_fill, body_fill,
              head_color, body_color, bolds, aligns, wh, lh=1.25, ml=9.0, mt=5.0):
        """原生表格（查看端可编辑）：样式设为「无样式、无网格」，底色 / 边线 / 字体逐格显式写。
        表头与表体各自全表同字号；放不下的格子截断（记 warnings）。行高按最保守字宽预留，不会被内容撑高。"""
        T = self.T
        ncol, nrow = len(col_ws), len(rows)
        inner = [c - 2 * ml for c in col_ws]
        hs = min(self.pick([head[j]], inner[j], hdr_h - 2 * mt, hdr_sizes, lh) for j in range(ncol))
        cs = min(self.pick([r[j] for r in rows], inner[j], row_h - 2 * mt, cell_sizes, lh) for j in range(ncol))
        gf = sl.shapes.add_table(nrow + 1, ncol, _emu(x), _emu(y), _emu(sum(col_ws)), _emu(hdr_h + nrow * row_h))
        gf.name = name
        tbl = gf.table
        sid = tbl._tbl.tblPr.find(qn("a:tableStyleId"))
        if sid is not None:
            sid.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"          # No Style, No Grid
        tbl.first_row = False
        tbl.horz_banding = False
        for j, c in enumerate(col_ws):
            tbl.columns[j].width = _emu(c)
        tbl.rows[0].height = _emu(hdr_h)
        for i in range(nrow):
            tbl.rows[i + 1].height = _emu(row_h)
        cut = []
        for i in range(nrow + 1):
            hdr = i == 0
            for j in range(ncol):
                cell = tbl.cell(i, j)
                cell.margin_left = cell.margin_right = _emu(ml)
                cell.margin_top = cell.margin_bottom = _emu(mt)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor.from_string(head_fill(j) if hdr else body_fill(i - 1, j))
                self._cell_bottom_line(cell, T.accent if hdr else T.line, 1.25 if hdr else 0.75)
                text = head[j] if hdr else rows[i - 1][j]
                size, pitch, res = self.fit([text], inner[j], (hdr_h if hdr else row_h) - 2 * mt, [hs if hdr else cs], lh, quiet=True)
                if res[0][2]:
                    cut.append(("表头第 " if hdr else f"第 {i} 行第 ") + f"{j + 1} 格（{len(text)} → {len(res[0][0])} 字）")
                p = cell.text_frame.paragraphs[0]
                cell.text_frame.word_wrap = True
                p.alignment = aligns[j]
                p.line_spacing = Pt(pitch)
                r = p.add_run()
                r.text = res[0][0]
                self._font(r, size, head_color(j) if hdr else body_color(j), hdr or bolds[j])
        if cut:                                            # 逐格告警太吵：一张表合并成一条
            self.warn(f"{wh(-1, -1)}：{len(cut)} 个格子放不下，已缩字号并截断：" + "、".join(cut[:4]) + (" 等" if len(cut) > 4 else ""))
        return gf

    def _lx_compare(self, sl, page, no):
        T = self.T
        cn = _CN["compare"]
        cols_all = [_clean(c) for c in _list(page.get("columns"))]
        rows_all = [r for r in _list(page.get("rows")) if isinstance(r, (list, tuple))]
        if len(cols_all) > 3:
            self.warn(f"第 {no} 页（{cn}）列数越界：{len(cols_all)} 列（应为 ≤3），只排前 3 列")
        if not 3 <= len(rows_all) <= 6:
            self.warn(f"第 {no} 页（{cn}）行数越界：{len(rows_all)} 行（应为 3–6）" + ("，只排前 6 行" if len(rows_all) > 6 else ""))
        ncol = min(3, max(len(cols_all), max((len(r) for r in rows_all), default=0), 2))
        cols = (cols_all + ["维度"] + [f"方案 {k + 1}" for k in range(2)])[:ncol]
        rows = []
        for r in rows_all[:6]:
            cells = [_clean(c) for c in r]
            if len(cells) not in (ncol, len(cols_all)):   # 与截断前后的列数都对不上才是真的行列不对应
                self.warn(f"第 {no} 页（{cn}）行列数不对应：某行有 {len(cells)} 格，列数为 {ncol}，已补齐 / 截去")
            rows.append((cells + [""] * ncol)[:ncol])
        if not rows:
            self._empty(sl, no)
            return
        n = len(rows)
        hdr_h = 34.0
        row_h = min((_BODY_H - hdr_h) / n, 84.0)

        def wh(j, i):
            return f"第 {no} 页（{cn}）" if j < 0 else f"第 {no} 页（{cn}）" + (
                f"columns[{j + 1}]" if i < 0 else f"第 {i + 1} 行第 {j + 1} 格")

        dark = T.accent
        lite = _mix(dark, T.bg, 0.30)
        self._grid(
            sl, "compare", _ML, _block_y(hdr_h + n * row_h), [168.0] + [(_CW - 168.0) / (ncol - 1)] * (ncol - 1), cols, rows,
            hdr_h, row_h, [13, 12, 11], [12.5, 11.5, 11, 10, 9.5],
            head_fill=lambda j: T.card if j == 0 else (dark if j == 1 else lite),
            body_fill=lambda i, j: T.card if j == 0 else (T.bg if i % 2 == 0 else T.card2),
            head_color=lambda j: T.sub if j == 0 else T.on(dark if j == 1 else lite),
            body_color=lambda j: T.title if j == 0 else T.body,
            bolds=[True] + [False] * (ncol - 1), aligns=[PP_ALIGN.LEFT] * ncol, wh=wh)

    def _lx_table(self, sl, page, no):
        T = self.T
        cn = _CN["table"]
        cols_all = [_clean(c) for c in _list(page.get("columns"))]
        rows_all = [r for r in _list(page.get("rows")) if isinstance(r, (list, tuple))]
        if len(cols_all) > 6:
            self.warn(f"第 {no} 页（{cn}）列数越界：{len(cols_all)} 列（应为 ≤6），只排前 6 列")
        if not 2 <= len(rows_all) <= 10:
            self.warn(f"第 {no} 页（{cn}）行数越界：{len(rows_all)} 行（应为 2–10）" + ("，只排前 10 行" if len(rows_all) > 10 else ""))
        ncol = min(6, max(len(cols_all), max((len(r) for r in rows_all), default=0), 2))
        cols = (cols_all + [f"列 {k + 1}" for k in range(6)])[:ncol]
        rows = []
        for r in rows_all[:10]:
            cells = [_clean(c) for c in r]
            if len(cells) not in (ncol, len(cols_all)):   # 与截断前后的列数都对不上才是真的行列不对应
                self.warn(f"第 {no} 页（{cn}）行列数不对应：某行有 {len(cells)} 格，列数为 {ncol}，已补齐 / 截去")
            rows.append((cells + [""] * ncol)[:ncol])
        if not rows:
            self._empty(sl, no)
            return
        n = len(rows)
        hdr_h = 32.0
        row_h = min((_BODY_H - hdr_h) / n, 58.0)
        ml, mt = 8.0, 4.0
        # 列宽按内容估宽（表头与该列最长格子），归一化到版心宽
        want = []
        for j in range(ncol):
            e = max(_w_em(cols[j]), max(_w_em(r[j]) for r in rows))
            want.append(min(320.0, max(64.0, e * 11.0 + 2 * ml + 12.0)))
        col_ws = [max(56.0, c * _CW / sum(want)) for c in want]
        col_ws = [c * _CW / sum(col_ws) for c in col_ws]
        num = re.compile(r"[-+−]?\d[\d,.]*(?:[-–—~～]\d[\d,.]*)?(?:%|％|万|亿|千|元|人|天|次|个|条|单|台|年|月|日|倍)?")
        aligns = [PP_ALIGN.LEFT]
        for j in range(1, ncol):
            vals = [r[j].replace(" ", "") for r in rows if r[j]]
            aligns.append(PP_ALIGN.RIGHT if vals and sum(bool(num.fullmatch(v)) for v in vals) >= 0.8 * len(vals) else PP_ALIGN.LEFT)

        def wh(j, i):
            return f"第 {no} 页（{cn}）" if j < 0 else f"第 {no} 页（{cn}）" + (
                f"columns[{j + 1}]" if i < 0 else f"第 {i + 1} 行第 {j + 1} 格")

        self._grid(
            sl, "table", _ML, _block_y(hdr_h + n * row_h), col_ws, cols, rows, hdr_h, row_h, [12, 11, 10], [11, 10.5, 10, 9.5],
            head_fill=lambda j: T.accent, body_fill=lambda i, j: T.bg if i % 2 == 0 else T.card,
            head_color=lambda j: T.on(T.accent), body_color=lambda j: T.body,
            bolds=[False] * ncol, aligns=aligns, wh=wh, ml=ml, mt=mt)

    # ---------- 内容版式：结构占比 ----------
    def _lx_composition(self, sl, page, no):
        T = self.T
        cn = _CN["composition"]
        items = self._clamp(_items(page), *_RANGE["composition"], no, cn)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        unit = _clean(page.get("unit"))
        labels = [_clean(it.get("label")) for it in items]
        texts = [_clean(it.get("text")) for it in items]
        vals = []
        for i, it in enumerate(items):
            v = _num(it.get("value"))
            if v is None:
                self.warn(f"第 {no} 页（{cn}）第 {i + 1} 条 value 不是数字（{it.get('value')!r}），按 0 排")
                v = 0.0
            vals.append(v)
        total = sum(max(v, 0.0) for v in vals) or 1.0
        strs = [_fmt_val(v, unit) for v in vals]

        def wh(f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in range(n)]

        band_h, gap = 64.0, 14.0
        col_w = (_CW - (n - 1) * gap) / n
        ls, lp, lres = self.fit(labels, col_w - 22, 22.5, [18, 16, 14, 12], 1.25, wh("label"))
        vs, vp, vres = self.fit(strs, col_w - 22, 19.0, [15, 14, 12, 11], 1.25, quiet=True)
        ts, tp, tres = self.fit(texts, col_w - 22, 72.0, [12.5, 11.5, 10.5, 10], 1.35, wh("text"))
        th = max(r[1] for r in tres) * tp
        widths = [_CW * max(v, 0.0) / total for v in vals]
        inside = [w >= 14.0 and _wrap(strs[i], (w - 14.0) / 18.0) <= 1 for i, w in enumerate(widths)]
        missing = [i for i in range(n) if not inside[i]]
        above = missing if len(missing) == 1 else []                 # 只有一段放不下：数值标在色带上方
        legend_val = len(missing) >= 2                                # 多段放不下：数值改排在图例里
        block = band_h + 28 + lp + (4.0 + vp if legend_val else 0.0) + 8.0 + th
        y0 = max(_block_y(block), _BODY_Y + (26.0 if above else 0.0))
        x = _ML
        for i in range(n):
            w = widths[i]
            fill = T.tint(i, n)
            self.rect(sl, x, y0, w, band_h, fill, f"item:composition:{i + 1}:seg")
            if inside[i]:
                self.put(sl, strs[i], x, y0 + (band_h - 21.6) / 2, w, 18, 21.6, T.on(fill), bold=True, align=PP_ALIGN.CENTER,
                         name=f"item:composition:{i + 1}:pct")
            elif i in above:
                tw = _w_em(strs[i]) * 15.0 + 12.0                  # 框按文字宽度定，并夹在版心内（窄段常在最边上）
                lx = min(max(x + w / 2 - tw / 2, _ML), _ML + _CW - tw)
                self.put(sl, strs[i], lx, y0 - 22.0, tw, 15, 19.0, T.soft, bold=True, align=PP_ALIGN.CENTER,
                         name=f"item:composition:{i + 1}:pct")
                self.rect(sl, x + w / 2 - 0.5, y0 - 4.0, 1.0, 4.0, T.soft, f"item:composition:{i + 1}:tick")
            x += w
        for i in range(n):
            cx = _ML + i * (col_w + gap)
            ly = y0 + band_h + 28
            self._dot(sl, cx + 6, ly + lp / 2, 12, T.tint(i, n), f"item:composition:{i + 1}:chip")
            self._draw(sl, lres[i], cx + 22, ly, col_w - 22, ls, lp, T.title, True, name=f"item:composition:{i + 1}:label")
            vy = ly + lp
            if legend_val:
                vy += 4.0
                self._draw(sl, vres[i], cx, vy, col_w - 22, vs, vp, T.accent, True, name=f"item:composition:{i + 1}:value")
                vy += vp
            self._draw(sl, tres[i], cx, vy + 8.0, col_w - 22, ts, tp, T.sub, name=f"item:composition:{i + 1}:text")

    # ---------- 内容版式：关键数字 ----------
    def _lx_kpi(self, sl, page, no):
        T = self.T
        cn = _CN["kpi"]
        items = self._clamp(_items(page), *_RANGE["kpi"], no, cn)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        values = [_clean(it.get("value")) for it in items]
        labels = [_clean(it.get("label")) for it in items]
        texts = [_clean(it.get("text")) for it in items]

        def wh(f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in range(n)]

        gap, h = 16.0, 196.0
        w = (_CW - (n - 1) * gap) / n
        y0 = _block_y(h)
        vs, vp, vres = self.fit(values, w - 40, 42.0, [34, 28, 24, 20, 16], 1.2, wh("value"))
        ls, lp, lres = self.fit(labels, w - 40, 20.0, [14, 13, 12, 11], 1.25, wh("label"))
        ts, tp, tres = self.fit(texts, w - 40, h - 136.0, [11.5, 10.5, 10, 9.5, 9], 1.35, wh("text"))
        for i in range(n):
            x = _ML + i * (w + gap)
            self.rect(sl, x, y0, w, h, T.card, f"item:kpi:{i + 1}:bg")
            self.rect(sl, x, y0, w, 3.0, T.accent, f"item:kpi:{i + 1}:rule")
            self._draw(sl, vres[i], x + 20, y0 + 36 + (42.0 - vres[i][1] * vp) / 2, w - 40, vs, vp, T.accent, True, name=f"item:kpi:{i + 1}:value")
            self._draw(sl, lres[i], x + 20, y0 + 90, w - 40, ls, lp, T.title, True, name=f"item:kpi:{i + 1}:label")
            self._draw(sl, tres[i], x + 20, y0 + 118, w - 40, ts, tp, T.sub, name=f"item:kpi:{i + 1}:text")

    # ---------- 内容版式：角色分工 ----------
    def _lx_roles(self, sl, page, no):
        T = self.T
        cn = _CN["roles"]
        items = self._clamp(_items(page), *_RANGE["roles"], no, cn)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        heads = [_clean(it.get("head")) for it in items]
        texts = [_clean(it.get("text")) for it in items]
        tags = [_clean(it.get("tag")) for it in items]
        any_tag = any(tags)

        def wh(f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in range(n)]

        cols, rows = (2, 2) if n == 4 else (n, 1)
        gap = 16.0
        w = (_CW - (cols - 1) * gap) / cols
        maxh = (_BODY_H - (rows - 1) * gap) / rows
        pill_w = max(_w_em(t) * 9.0 + 18.0 for t in tags) if any_tag else 0.0
        hw = w - 84.0 - (pill_w + 10.0 if any_tag else 0.0)        # 头像右侧到标签胶囊之间
        hs, hp, hres = self.fit(heads, hw, 38.0, [15, 14, 12, 11], 1.25, wh("head"))
        top = 16 + 38 + 14
        ts, tp, tres = self.fit(texts, w - 36, 120.0, [12, 11, 10.5, 10, 9.5], 1.35, wh("text"))
        h = min(maxh, max(150.0, top + max(r[1] for r in tres) * tp + 16.0))
        y0 = _block_y(rows * h + (rows - 1) * gap)
        for i in range(n):
            c, r = i % cols, i // cols
            x, y = _ML + c * (w + gap), y0 + r * (h + gap)
            self._card(sl, x, y, w, h, f"item:roles:{i + 1}:bg")
            self.rect(sl, x + 18, y + 16, 38, 38, T.accent, f"item:roles:{i + 1}:avatar", shape=MSO_SHAPE.OVAL)
            self.put(sl, "ABCDE"[i % 5], x + 18, y + 16 + 10.0, 38, 15, 18.0, T.on(T.accent), bold=True, align=PP_ALIGN.CENTER,
                     name=f"item:roles:{i + 1}:letter")
            self._draw(sl, hres[i], x + 66, y + 16 + (38 - hres[i][1] * hp) / 2, hw, hs, hp, T.title, True, name=f"item:roles:{i + 1}:head")
            if tags[i]:
                self._pill(sl, x + w - 16 - _w_em(tags[i]) * 9.0 - 18.0, y + 16 + 10.5, tags[i], f"item:roles:{i + 1}")
            self._draw(sl, tres[i], x + 18, y + top, w - 36, ts, tp, T.body, name=f"item:roles:{i + 1}:text")

    # ---------- 内容版式：漏斗 ----------
    def _lx_funnel(self, sl, page, no):
        T = self.T
        cn = _CN["funnel"]
        items = self._clamp(_items(page), *_RANGE["funnel"], no, cn)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        values = [_clean(it.get("value")) for it in items]
        labels = [_clean(it.get("label")) for it in items]
        texts = [_clean(it.get("text")) for it in items]

        def wh(f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in range(n)]

        fw, fg = 372.0, 3.0                                 # 漏斗满宽 / 带子间隙
        cx = _ML + 196.0
        rx = _ML + 424.0
        rw = _CW - 424.0
        gap = 6.0
        row_h = min((_BODY_H - (n - 1) * gap) / n, 96.0)    # 色带与右侧清单逐行对齐
        y0 = _block_y(n * row_h + (n - 1) * gap)          # 块高含行间距，否则铺满正文区时还会被再下移半格
        band_h = row_h - fg
        ratios = [1.0 - 0.66 * i / n for i in range(n)] + [0.34]   # 线性收口：轮廓是连续的漏斗
        for i in range(n):
            top, bot = ratios[i] * fw, ratios[i + 1] * fw
            y = y0 + i * row_h
            fill = T.tint(i, n)
            sh = self.rect(sl, cx - bot / 2, y, bot, band_h, fill, f"item:funnel:{i + 1}:band", shape=MSO_SHAPE.TRAPEZOID, rot=180)
            sh.adjustments[0] = min(0.5, (bot - top) / 2 / max(1.0, min(bot, band_h)))
            color = T.on(fill)
            vw = (top + bot) / 2 - 20.0                 # 带子中段的可用宽
            lw_ = (vw + bot) / 2 - 14.0                 # 第二行更靠下，带子更窄
            name = f"item:funnel:{i + 1}"
            if band_h >= 36 and _wrap(values[i], vw / 16) <= 1 and _wrap(labels[i], lw_ / 10) <= 1:
                yy = y + (band_h - 31.2) / 2
                self.put(sl, values[i], cx - vw / 2, yy, vw, 16, 19.2, color, bold=True, align=PP_ALIGN.CENTER, name=name + ":value")
                self.put(sl, labels[i], cx - lw_ / 2, yy + 19.2, lw_, 10, 12.0, color, align=PP_ALIGN.CENTER, name=name + ":label")
            else:
                for vs_ in (14.0, 12.0, 11.0, 10.0):
                    if _wrap(values[i], vw / vs_) <= 1:
                        self.put(sl, values[i], cx - vw / 2, y + (band_h - vs_ * 1.2) / 2, vw, vs_, vs_ * 1.2, color, bold=True,
                                 align=PP_ALIGN.CENTER, name=name + ":value")
                        break
        ls, lp, lres = self.fit(labels, 190.0, 17.0, [12.5, 11.5, 10.5], 1.25, wh("label"))
        vs, vp, vres = self.fit(values, rw - 214.0, 17.0, [12.5, 11.5, 10.5], 1.25, wh("value"))
        ts, tp, tres = self.fit(texts, rw - 14, row_h - 23.0, [10.5, 10, 9.5, 9], 1.3, wh("text"))
        for i in range(n):
            y = y0 + i * (row_h + gap)
            self.rect(sl, rx, y + (lp - 8) / 2, 8, 8, T.tint(i, n), f"item:funnel:{i + 1}:chip")
            self._draw(sl, lres[i], rx + 14, y, 190, ls, lp, T.title, True, name=f"item:funnel:{i + 1}:head")
            self._draw(sl, vres[i], rx + 214, y, rw - 214, vs, vp, T.accent, True, name=f"item:funnel:{i + 1}:num")
            self._draw(sl, tres[i], rx + 14, y + 23.0, rw - 14, ts, tp, T.sub, name=f"item:funnel:{i + 1}:text")

    # ---------- 内容版式：分布（原生柱状图） ----------
    def _lx_distribution(self, sl, page, no):
        T = self.T
        cn = _CN["distribution"]
        items = self._clamp(_items(page), *_RANGE["distribution"], no, cn)
        n = len(items)
        unit = _clean(page.get("unit"))
        note = _clean(page.get("note"))
        if not n:
            self._empty(sl, no)
            return
        cats = [_clean(it.get("label")) or " " for it in items]
        vals = []
        for i, it in enumerate(items):
            v = _num(it.get("value"))
            if v is None:
                self.warn(f"第 {no} 页（{cn}）第 {i + 1} 条 value 不是数字（{it.get('value')!r}），按 0 排")
                v = 0.0
            vals.append(v)
        cd = CategoryChartData()
        cd.categories = cats
        cd.add_series(unit or "数值", vals)
        gf = sl.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, _emu(_ML), _emu(_BODY_Y + 20), _emu(_CW), _emu(288), cd)
        gf.name = "chart"
        chart = gf.chart
        chart.has_legend = False
        chart.has_title = False
        chart.font.size = Pt(11)
        chart.font.color.rgb = RGBColor.from_string(T.sub)
        chart.font.name = T.font
        csp = chart._chartSpace                             # 图表区铺底色、不描边：python-pptx 没有图表区格式的 API，按 c:spPr 写
        if csp.find(qn("c:spPr")) is None:
            csp.find(qn("c:chart")).addnext(parse_xml(
                '<c:spPr %s><a:solidFill><a:srgbClr val="%s"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>' % (nsdecls("c", "a"), T.bg)))
        plot = chart.plots[0]
        plot.gap_width = 130 if n <= 3 else (90 if n <= 5 else 60)
        plot.vary_by_categories = False
        plot.has_data_labels = True
        dl = plot.data_labels
        dl.position = XL_LABEL_POSITION.OUTSIDE_END
        dl.number_format = ("#,##0" if all(abs(v - round(v)) < 1e-9 for v in vals) else "#,##0.00") + ('"%"' if unit == "%" else "")
        dl.number_format_is_linked = False
        dl.font.size = Pt(12)
        dl.font.bold = True
        dl.font.name = T.font
        dl.font.color.rgb = RGBColor.from_string(T.title)
        ser = plot.series[0]
        ser.format.fill.solid()
        ser.format.fill.fore_color.rgb = RGBColor.from_string(T.accent)
        ser.format.line.fill.background()
        cat = chart.category_axis
        cat.major_tick_mark = XL_TICK_MARK.NONE
        cat.minor_tick_mark = XL_TICK_MARK.NONE
        cat.has_major_gridlines = False
        cat.format.line.color.rgb = RGBColor.from_string(T.line)
        cat.tick_labels.font.size = Pt(11)
        cat.tick_labels.font.name = T.font
        cat.tick_labels.font.color.rgb = RGBColor.from_string(T.body)
        val = chart.value_axis
        val.visible = False
        val.has_major_gridlines = False
        lo, hi = min(vals), max(vals)
        val.minimum_scale = 0 if lo >= 0 else lo * 1.2
        val.maximum_scale = (hi if hi > 0 else 1) * 1.22
        for d in chart._chartSpace.iter(qn("a:defRPr")):   # 图表文字同样中西文同字体
            latin = d.find(qn("a:latin"))
            if latin is None:
                latin = d.makeelement(qn("a:latin"), {"typeface": T.font})
                d.append(latin)
            ea = d.find(qn("a:ea"))
            if ea is None:
                ea = d.makeelement(qn("a:ea"), {})
                latin.addnext(ea)
            ea.set("typeface", T.font)
        if unit:
            self.put(sl, f"单位：{unit}", _ML, _BODY_Y + 2, 300, 9.5, 12.5, T.sub, name="unit")
        if note:
            self.label(sl, note, _ML, _BODY_Y + 322, _CW, 18.0, [10.5, 9.5, 9], T.sub, name="note", where=f"第 {no} 页（{cn}）note")

    # ---------- 内容版式：问题 → 应对 ----------
    def _lx_pairs(self, sl, page, no):
        T = self.T
        cn = _CN["pairs"]
        items = self._clamp(_items(page), *_RANGE["pairs"], no, cn)
        n = len(items)
        if not n:
            self._empty(sl, no)
            return
        heads = [_clean(it.get("head")) for it in items]
        texts = [_clean(it.get("text")) for it in items]

        def wh(f):
            return [f"第 {no} 页（{cn}）第 {i + 1} 条 {f}" for i in range(n)]

        gap, cap_h, lw, aw = 8.0, 20.0, 300.0, 44.0
        row_h = min((_BODY_H - cap_h - (n - 1) * gap) / n, 116.0)
        y0 = _block_y(cap_h + n * row_h + (n - 1) * gap)
        rx = _ML + lw + aw
        rw = _CW - lw - aw
        hs, hp, hres = self.fit(heads, lw - 32, row_h - 20, [14, 13, 12, 11], 1.25, wh("head"))
        ts, tp, tres = self.fit(texts, rw - 32, row_h - 20, [12.5, 11.5, 10.5, 10, 9.5], 1.3, wh("text"))
        self.put(sl, "问题 / 风险", _ML + 16, y0 + 3, 200, 9.5, 12.5, T.sub, bold=True, name="cap-left")
        self.put(sl, "应对", rx + 16, y0 + 3, 200, 9.5, 12.5, T.sub, bold=True, name="cap-right")
        for i in range(n):
            y = y0 + cap_h + i * (row_h + gap)
            self._card(sl, _ML, y, lw, row_h, f"item:pairs:{i + 1}:left")
            self._draw(sl, hres[i], _ML + 16, y + max(10.0, (row_h - hres[i][1] * hp) / 2), lw - 32, hs, hp, T.title, True,
                       name=f"item:pairs:{i + 1}:head")
            self._arrow(sl, _ML + lw + 11, y + row_h / 2, _ML + lw + aw - 9, y + row_h / 2, T.accent2, lw=1.5, name=f"item:pairs:{i + 1}:arrow")
            self.rect(sl, rx, y, rw, row_h, T.bg, f"item:pairs:{i + 1}:right", line=T.line, lw=0.75)
            self.rect(sl, rx, y, 3.0, row_h, T.accent, f"item:pairs:{i + 1}:stripe")
            self._draw(sl, tres[i], rx + 16, y + max(10.0, (row_h - tres[i][1] * tp) / 2), rw - 32, ts, tp, T.body,
                       name=f"item:pairs:{i + 1}:text")


def render_spec(spec: dict, out_path: str, *, theme: str = "business-clean", style_params: dict | None = None,
                owner: str = "", wm: bool = True, animate: bool = False, font: str = "") -> dict:
    """演示规格 → PPTX。theme = THEMES 的键；style_params = 样式包 params（其 ppt 子字典覆盖同名颜色与字体）；
    owner 进页脚水印；wm=False 不加水印；animate 每页加淡入切换；font 直接指定字体（优先于主题与样式包）。
    返回 {"pages": 总页数, "layouts": {版式: 页数}, "warnings": [...]}。"""
    T = _Theme(theme, style_params, font)
    deck = _Deck(T, owner=owner, wm=wm, animate=animate)
    if T.unknown:
        deck.warn(f"未知主题「{theme}」，已按 business-clean 渲染")
    if not isinstance(spec, dict):
        deck.warn("规格不是对象，按空规格渲染（只有封面 / 目录 / 收尾）")
        spec = {}
    n_todo = len([t for t in _list(spec.get("todo")) if _clean(t)])
    n_src = len([t for t in _list(spec.get("sources")) if _clean(t)])
    if n_todo > 12:
        deck.warn(f"todo 条数越界：{n_todo} 条（上限 12），只排前 12 条")
    if n_src > 10:
        deck.warn(f"sources 条数越界：{n_src} 条（上限 10），只排前 10 条")
    plan = _plan(spec)
    deck.render(spec, plan)
    deck.prs.save(out_path)
    return {"pages": deck.total, "layouts": dict(deck.counts), "warnings": list(deck.warnings)}


def check_fit(spec: dict) -> list:
    """不渲染，按 docgen-spec.md 的上限报「哪页哪字段超长 / 条数越界」。页码 = 渲染后的页码。"""
    spec = spec if isinstance(spec, dict) else {}
    out = []

    def over(label, v, lim):
        s = _clean(v)
        if len(s) > lim:
            out.append(f"{label} 超长：{len(s)}/{lim} 字")

    def cnt(label, n, lo, hi):
        if not lo <= n <= hi:
            out.append(f"{label} 条数越界：{n}（应为 {lo}–{hi}）")

    over("封面 title", spec.get("title"), 24)
    over("封面 subtitle", spec.get("subtitle"), 40)
    meta = spec.get("meta") if isinstance(spec.get("meta"), dict) else {}
    for k, cn in (("presenter", "汇报人"), ("date", "日期"), ("org", "单位")):
        over(f"封面 meta.{k}（{cn}）", meta.get(k), 24)
    summ = spec.get("summary") if isinstance(spec.get("summary"), dict) else None
    if summ is not None:                                  # summary 可缺省；缺省时不查 points
        over("结论摘要 headline", summ.get("headline"), 30)
        pts = [p for p in _list(summ.get("points")) if isinstance(p, dict)]
        cnt("结论摘要 points", len(pts), 3, 4)
        for i, p in enumerate(pts):
            over(f"结论摘要 points[{i + 1}].title", p.get("title"), 16)
            over(f"结论摘要 points[{i + 1}].text", p.get("text"), 60)
    chapters = _chapters(spec)
    cnt("chapters", len(chapters), 3, 5)
    cl = spec.get("closing") if isinstance(spec.get("closing"), dict) else {}
    over("收尾 closing.text", cl.get("text"), 24)
    over("收尾 closing.sub", cl.get("sub"), 40)
    todo = [t for t in _list(spec.get("todo")) if _clean(t)]
    if len(todo) > 12:
        out.append(f"todo 条数越界：{len(todo)}/12")
    for i, t in enumerate(todo):
        over(f"todo[{i + 1}]", t, 40)
    srcs = [t for t in _list(spec.get("sources")) if _clean(t)]
    if len(srcs) > 10:
        out.append(f"sources 条数越界：{len(srcs)}/10")
    for i, t in enumerate(srcs):
        over(f"sources[{i + 1}]", t, 40)
    for pg in _plan(spec):
        no = pg["no"]
        if pg["kind"] == "divider":
            ch = chapters[pg["ci"]]
            over(f"第 {no} 页 章节页 title", ch.get("title"), 12)
            over(f"第 {no} 页 章节页 tagline", ch.get("tagline"), 30)
            cnt(f"第 {pg['ci'] + 1} 章「{_clean(ch.get('title')) or '未命名'}」页数",
                len([p for p in _list(ch.get("pages")) if isinstance(p, dict)]), 2, 5)
        elif pg["kind"] == "content":
            page = pg["page"]
            lay = pg["layout"]
            over(f"第 {no} 页 title", page.get("title"), 30)
            over(f"第 {no} 页 kicker", page.get("kicker"), 24)
            over(f"第 {no} 页 notes", page.get("notes"), 200)
            label = f"第 {no} 页 {lay or '(空)'}"
            if lay not in _CN:
                out.append(f"{label}：版式不认识")
                continue
            items = _items(page)
            if lay not in ("compare", "table"):           # 对比 / 表格按 rows 计数，见下
                cnt(f"{label} items", len(items), *_RANGE[lay])
            for i, it in enumerate(items):
                if lay == "bullets":
                    ps = [p for p in _list(it.get("points")) if _clean(p)]
                    over(f"{label} 第 {i + 1} 条 head", it.get("head"), 60 if not ps else 16)
                    if len(ps) > 3:
                        out.append(f"{label} 第 {i + 1} 条 points 条数越界：{len(ps)}（应为 ≤3）")
                    for j, p in enumerate(ps):
                        over(f"{label} 第 {i + 1} 条 points[{j + 1}]", p, 40)
                else:
                    for f, lim in _FLDS[lay].items():
                        over(f"{label} 第 {i + 1} 条 {f}", it.get(f), lim)
                    if lay in ("composition", "distribution") and _num(it.get("value")) is None:
                        out.append(f"{label} 第 {i + 1} 条 value 不是数字：{it.get('value')!r}")
            if lay == "distribution":
                over(f"{label} note", page.get("note"), 60)
            if lay in ("compare", "table"):
                lim_c, lim_w, (lo, hi), lim_cell = (3, 10, (3, 6), 40) if lay == "compare" else (6, 12, (2, 10), 30)
                cols = [_clean(c) for c in _list(page.get("columns"))]
                if len(cols) > lim_c:
                    out.append(f"{label} columns 数量越界：{len(cols)}（应为 ≤{lim_c}）")
                for j, c in enumerate(cols):
                    over(f"{label} columns[{j + 1}]", c, lim_w)
                rows = [r for r in _list(page.get("rows")) if isinstance(r, (list, tuple))]
                cnt(f"{label} rows", len(rows), lo, hi)
                for i, r in enumerate(rows):
                    cells = [_clean(c) for c in r]
                    if len(cells) != len(cols):
                        out.append(f"{label} 第 {i + 1} 行行列数不对应：{len(cells)} 格 / {len(cols)} 列")
                    for j, c in enumerate(cells):
                        over(f"{label} 第 {i + 1} 行第 {j + 1} 格", c, lim_w if (lay == "compare" and j == 0) else lim_cell)
    return out


_FREE = {"kicker", "kicker-dot", "title", "subtitle", "rule", "rule-accent", "band", "page-no", "brand", "mark", "foot-rule"}
# ↑ 页头 / 页脚固定件，不受正文区约束


def audit_deck(path: str) -> list:
    """渲染后自检：每个形状都在页面内、每段文字按同一套保守度量都放得下自己的框（表格看单元格）、
    标准内容页的正文不越出正文区（标题细线之下、页脚细线之上）。返回问题清单。"""
    prs = Presentation(path)
    sw, sh = Emu(prs.slide_width).pt, Emu(prs.slide_height).pt
    out = []
    for no, sl in enumerate(prs.slides, 1):
        names = {s.name for s in sl.shapes}
        zoned = "foot-rule" in names and "panel" not in names      # 带标准页头页脚、且不是封面 / 章节页 / 收尾
        for shp in sl.shapes:
            if shp.left is None or shp.width is None:
                continue
            x, y, w, h = Emu(shp.left).pt, Emu(shp.top).pt, Emu(shp.width).pt, Emu(shp.height).pt
            if x < -0.5 or y < -0.5 or x + w > sw + 0.5 or y + h > sh + 0.5:
                out.append(f"第 {no} 页 形状「{shp.name}」超出页面：({x:.0f}, {y:.0f})–({x + w:.0f}, {y + h:.0f})")
            if zoned and shp.name not in _FREE:
                if y + h > _BODY_Y + _BODY_H + 6.0:
                    out.append(f"第 {no} 页 形状「{shp.name}」越过正文区下沿 {(_BODY_Y + _BODY_H):.0f}pt：下沿 {y + h:.0f}pt")
                if y < 108.0:
                    out.append(f"第 {no} 页 形状「{shp.name}」伸进标题区：上沿 {y:.0f}pt")
            if getattr(shp, "has_table", False) and shp.has_table:
                tbl = shp.table
                for ri, row in enumerate(tbl.rows):
                    rh = Emu(row.height).pt
                    for ci, col in enumerate(tbl.columns):
                        cell = tbl.cell(ri, ci)
                        need = _tf_height(cell.text_frame, Emu(col.width).pt - Emu(cell.margin_left or 0).pt - Emu(cell.margin_right or 0).pt)
                        avail = rh - Emu(cell.margin_top or 0).pt - Emu(cell.margin_bottom or 0).pt
                        if need > avail + 1.0:
                            out.append(f"第 {no} 页 表格第 {ri + 1} 行第 {ci + 1} 格文字可能溢出：需 {need:.0f}pt，格高 {avail:.0f}pt")
            elif shp.has_text_frame and shp.text_frame.text.strip():
                tf = shp.text_frame
                need = _tf_height(tf, w - Emu(tf.margin_left or 0).pt - Emu(tf.margin_right or 0).pt)
                avail = h - Emu(tf.margin_top or 0).pt - Emu(tf.margin_bottom or 0).pt
                if need > avail + 1.0:
                    out.append(f"第 {no} 页 形状「{shp.name}」文字可能溢出：需 {need:.0f}pt，框高 {avail:.0f}pt")
    return out
