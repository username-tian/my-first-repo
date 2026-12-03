# -*- coding: utf-8 -*-
"""审校（确定性，不调模型）：成稿规格的全篇检查 + 给主控验收用的 score_hints（契约 §4.4）。

查什么：
- 重复标题（章名、页标题各自比；去空白与标点后相同即算重复）——只记录，不改。
- 每章页数越界（2–5）、章数越界（3–5）——只记录（成稿规格到这里应已合法，这两项是宽松输入时的兜底）。
- todo 去重——真去：重复条目从规格里拿掉（判定见 near_duplicate：同一件事换个说法也算），报告里列出拿掉了哪些。
- 同一数字在不同页写法不一致（3,000 万 / 3000万 / 0.3 亿）——只记备注不改内容：报告里列出来，
  并在写法与全书首次出现不同的那一页的 notes 末尾追加一句【审校】备注（不超 200 字上限）。
- 版式种类数、内容页均字数（标题 + kicker + 条目文字）、空 notes 的页数、timeline / funnel 的顺序。
- score_hints：逐项对照契约线（14–20 页、≥5 种版式）与 D159 验收线（均字数 ≥250、≥6 种版式）给出结论，
  passed = 页数达标 且 版式 ≥5 种 且 均字数 ≥250 且 章数 / 章内页数合规。

review() 接受 DeckSpec 或等价的 dict；传入的是 dict 时就地改 todo / notes，传的是模型时改回模型上。"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import BaseModel

from .schema import clip_text, norm_text, numeric_shortfall, page_chars, spec_stats

MIN_PAGES, MAX_PAGES = 14, 20       # 契约 §1.3：完整规划 / 方案 / 汇报 14–20 页
MIN_TOTAL = 12                     # 契约能出的最少页数：封面 + 目录 + 3 章 ×（章节页 + 2 内容页）+ 收尾；待填页另算
MIN_LAYOUTS = 5                     # 契约 §1.4：一份演示里至少用到 5 种版式
ACCEPT_LAYOUTS = 6                  # D159 验收线
MIN_AVG_CHARS = 250                 # D159 验收线：内容页均字数
CHAPTERS = (3, 5)
CHAPTER_PAGES = (2, 5)
NOTES_MAX = 200
TODO_CAP = 10                      # 待填清单封顶（契约上限 12；多了读者不看）
THIN_HALF = 130                     # 单页正文低于验收线的一半，单独点名
REVIEW_TAG = "【审校】"

_OK, _WARN, _BAD = "[达标]", "[提示]", "[未达标]"


@dataclass
class ReviewReport:
    pages: int = 0                          # 观众看到的总页数（含自动页）
    content_pages: int = 0
    chapters: int = 0
    layouts: dict = field(default_factory=dict)
    layout_kinds: int = 0
    avg_chars: float = 0.0
    min_chars: int = 0
    thin_pages: list = field(default_factory=list)            # 正文 < 验收线一半的页 ["第2章第3页 96 字"]
    empty_notes: list = field(default_factory=list)           # 空 notes 的页 ["第2章第3页"]
    duplicate_titles: list = field(default_factory=list)      # [[标题, [页位置…]], …]
    chapter_pages: list = field(default_factory=list)         # ["第3章 6 页（应 2–5）"]
    chapter_count: str = ""                                   # 章数越界说明，空 = 合规
    todo_duplicates: list = field(default_factory=list)       # 已去掉的重复待填
    number_inconsistencies: list = field(default_factory=list)  # ["数字 30000000：第2章第1页「3,000 万」；第3章第2页「3000万」"]
    order_notes: list = field(default_factory=list)           # timeline / funnel 顺序备注
    numberless_pages: list = field(default_factory=list)      # 数字版式里 value 不是数的页 ["第2章第1页 funnel：3/5 个 value 不是数"]
    notes_appended: int = 0                                   # 写进页 notes 的【审校】备注条数
    score_hints: list = field(default_factory=list)
    passed: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


_TITLE_NOISE = re.compile(r"[\s，。、；：！？,.!?;:·•「」『』“”\"'（）()\[\]【】\-—–~～]")
_NUM = re.compile(r"\d[\d,，]*(?:\.\d+)?\s*(十万|百万|千万|亿|万|千)?")
_SCALE = {"千": 1e3, "万": 1e4, "十万": 1e5, "百万": 1e6, "千万": 1e7, "亿": 1e8}
_SKIP = {"notes", "points", "todo", "keep", "keep_page"}      # 数字扫描不看的键：讲者备注与规划字段
_YM = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月")
_YQ = re.compile(r"(\d{4})\s*[QＱ]([1-4])")
_Y = re.compile(r"(\d{4})\s*年?")
_Q = re.compile(r"^[QＱ]\s*([1-4])")
_WORDS = (("上半年", 0.5), ("年中", 0.75), ("下半年", 0.9), ("年末", 1.0), ("年初", 0.1))


def _norm_title(s) -> str:
    return _TITLE_NOISE.sub("", str(s or "")).lower()


def _grams(s: str) -> set[str]:
    return {s[k:k + 2] for k in range(len(s) - 1)}


def _common_run(a: str, b: str) -> int:
    """最长公共连续片段的长度（待填都是短句，O(len·len) 够用）。"""
    best = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def near_duplicate(a, b) -> bool:
    """两条文字是不是「同一件事换个说法」：去掉标点空白后相同、互相包含，字符二元组 Jaccard ≥ 0.6，
    或一方含有另一方一段连续 ≥ 6 字的片段，就算同一条。"""
    x, y = _norm_title(a), _norm_title(b)
    if not x or not y:
        return False
    if x == y or x in y or y in x:
        return True
    gx, gy = _grams(x), _grams(y)
    if gx and gy and len(gx & gy) / len(gx | gy) >= 0.6:
        return True
    return _common_run(x, y) >= 6


def dedupe_todo(items) -> tuple[list, list]:
    """待填清单去重保序 → (留下的, 去掉的)。重复 = near_duplicate；两条算同一条时留写得长（信息多）的那条。"""
    kept: list = []
    dropped: list = []
    for t in items:
        if not _norm_title(t):
            continue
        hit = next((k for k, x in enumerate(kept) if near_duplicate(t, x)), None)
        if hit is None:
            kept.append(t)
        elif len(str(t)) > len(str(kept[hit])):
            dropped.append(kept[hit])
            kept[hit] = t
        else:
            dropped.append(t)
    return kept, dropped


def _leaf(v) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [t for x in v.values() for t in _leaf(x)]
    if isinstance(v, list):
        return [t for x in v for t in _leaf(x)]
    return []


def _texts(page: dict) -> list[str]:
    """一页里算「内容」的文字：标题、kicker、条目里的全部文字（bullets 条目里的 points 是正文，照常扫）；
    不看 notes 与规划字段（页这一层的 points / todo / keep）。"""
    return [t for k, x in page.items() if k not in _SKIP for t in _leaf(x)]


def _canon(m: re.Match) -> tuple[Any, str]:
    raw, scale = m.group(0), m.group(1)
    digits = re.sub(r"[,，\s]", "", re.match(r"[\d,，.]+", raw).group(0))
    value = float(digits) * _SCALE.get(scale or "", 1)
    if value.is_integer() and "." not in digits:
        value = int(value)
    return value, re.sub(r"\s+", "", raw)


def _time_key(s: str):
    """时间轴上的时间文字 → 可比较的键 (年, 年内位置)；认不出返回 None。
    认：2027Q3 / 2027 年 7 月 / 2027 / Q3 / 上半年·年中·下半年·年初·年末。"""
    s = str(s or "").strip()
    if (m := _YQ.search(s)):
        return (int(m.group(1)), int(m.group(2)))
    if (m := _YM.search(s)):
        return (int(m.group(1)), int(m.group(2)) / 12)
    if (m := _Y.search(s)):
        return (int(m.group(1)), 0)
    if (m := _Q.match(s)):
        return (0, int(m.group(1)))
    for word, v in _WORDS:
        if s.startswith(word):
            return (0, v)
    return None


def _first_number(s: str):
    m = re.search(r"-?\d[\d,，]*(?:\.\d+)?", str(s or ""))
    return float(m.group(0).replace(",", "").replace("，", "")) if m else None


def _append_note(page: dict, text: str) -> bool:
    """在页 notes 末尾追加一句审校备注；放不下（200 字上限）就不加。返回是否加了。"""
    cur = str(page.get("notes") or "").rstrip()
    room = NOTES_MAX - len(cur) - (1 if cur else 0)
    if room < 12:
        return False
    note = clip_text(norm_text(text), room)
    page["notes"] = (cur + "\n" + note) if cur else note
    return True


def review(spec, pages_hint: int | None = None) -> ReviewReport:
    """成稿规格 → ReviewReport。todo 去重与【审校】备注会写回 spec（dict 就地改；模型改在模型上），其余只记录。"""
    is_model = isinstance(spec, BaseModel)
    d = spec.model_dump() if is_model else (spec if isinstance(spec, dict) else {})
    st = spec_stats(d)
    chapters = [ch for ch in d.get("chapters") or [] if isinstance(ch, dict)]
    rep = ReviewReport(pages=st["pages"], content_pages=st["content_pages"], chapters=len(chapters),
                       layouts=st["layouts"], layout_kinds=st["layout_kinds"], avg_chars=st["avg_chars"],
                       min_chars=st["min_chars"])

    seats: list[tuple[str, dict]] = []          # (位置, 页 dict)
    for ci, ch in enumerate(chapters, 1):
        if not CHAPTER_PAGES[0] <= len(ch.get("pages") or []) <= CHAPTER_PAGES[1]:
            rep.chapter_pages.append(f"第{ci}章 {len(ch.get('pages') or [])} 页（应 {CHAPTER_PAGES[0]}–{CHAPTER_PAGES[1]}）")
        for pi, p in enumerate(ch.get("pages") or [], 1):
            if isinstance(p, dict):
                seats.append((f"第{ci}章第{pi}页", p))
    if not CHAPTERS[0] <= len(chapters) <= CHAPTERS[1]:
        rep.chapter_count = f"共 {len(chapters)} 章（应 {CHAPTERS[0]}–{CHAPTERS[1]}）"

    # 重复标题：章名、页标题各自比
    seen: dict[str, list[str]] = {}
    for ci, ch in enumerate(chapters, 1):
        k = _norm_title(ch.get("title"))
        if k:
            seen.setdefault("章:" + k, []).append(f"第{ci}章")
    for pos, p in seats:
        k = _norm_title(p.get("title"))
        if k:
            seen.setdefault("页:" + k, []).append(pos)
    rep.duplicate_titles = [[k[2:], v] for k, v in seen.items() if len(v) > 1]

    # todo 去重（真去）
    kept, dropped = dedupe_todo(d.get("todo") or [])
    rep.todo_duplicates = dropped

    # 空备注 / 太薄的页
    for pos, p in seats:
        if not str(p.get("notes") or "").strip():
            rep.empty_notes.append(pos)
        n = page_chars(p)
        if n < THIN_HALF:
            rep.thin_pages.append(f"{pos} {n} 字")

    # 同一数字在不同页写法不一致：只记备注
    forms: dict[Any, dict[str, list[str]]] = {}
    for pos, p in seats:
        for t in _texts(p):
            for m in _NUM.finditer(t):
                value, surface = _canon(m)
                forms.setdefault(value, {}).setdefault(surface, []).append(pos)
    for value, by_form in forms.items():
        if len(by_form) < 2:
            continue
        ordered = list(by_form.items())
        first = ordered[0][0]
        parts = [f"{'、'.join(dict.fromkeys(locs))}「{surf}」" for surf, locs in ordered]
        rep.number_inconsistencies.append(f"数字 {value}：" + "；".join(parts))
        first_where = "、".join(list(dict.fromkeys(ordered[0][1]))[:2])
        for surf, locs in ordered[1:]:
            for pos in dict.fromkeys(locs):
                page = next(p for q, p in seats if q == pos)
                other = "本页前面写作" if pos in ordered[0][1] else f"{first_where}写作"
                if _append_note(page, f"{REVIEW_TAG}数字写法与全书首次出现的不一致：此处「{surf}」，"
                                      f"{other}「{first}」——建议统一。"):
                    rep.notes_appended += 1

    # timeline / funnel 顺序
    for pos, p in seats:
        items = p.get("items") or []
        if p.get("layout") == "timeline" and items:
            keys = [_time_key(str(it.get("time") or "")) for it in items if isinstance(it, dict)]
            # 全部认得出、且都带年或都不带年（混着比会误报）才比先后
            if len(keys) == len(items) and all(keys) and len({k[0] > 0 for k in keys}) == 1:
                if any(a > b for a, b in zip(keys, keys[1:])):
                    rep.order_notes.append(f"{pos} timeline 的时间没有按先后排列")
        if p.get("layout") == "funnel" and items:
            vals = [_first_number(str(it.get("value") or "")) for it in items if isinstance(it, dict)]
            if len(vals) == len(items) and all(v is not None for v in vals) and any(a < b for a, b in zip(vals, vals[1:])):
                rep.order_notes.append(f"{pos} funnel 没有自上而下逐级收窄")

    # 数字版式没有数可画（撰写阶段已经修过一轮，这里兜底点名）
    for pos, p in seats:
        short = numeric_shortfall(p)
        if short:
            rep.numberless_pages.append(f"{pos} {p.get('layout')}：{short}/{len(p.get('items') or [])} 个 value 不是数")

    # 写回：去重后的 todo
    if rep.todo_duplicates:
        if is_model:
            spec.todo = list(kept)  # type: ignore[attr-defined]
        else:
            d["todo"] = kept
    if is_model and rep.notes_appended:
        idx = 0
        for ch in spec.chapters:  # type: ignore[attr-defined]
            for page in ch.pages:
                new = seats[idx][1].get("notes")
                if new is not None and new != page.notes:
                    page.notes = new
                idx += 1

    rep.score_hints = _hints(rep, pages_hint)
    rep.passed = (not rep.chapter_count and not rep.chapter_pages and rep.layout_kinds >= MIN_LAYOUTS
                  and rep.avg_chars >= MIN_AVG_CHARS and _pages_ok(rep.pages, pages_hint))
    return rep


def _eff_hint(pages_hint: int | None) -> int:
    """用户点名的页数；低于契约下限的按下限算（做不到 10 页，出了 12–13 页不算超）。"""
    return max(int(pages_hint), MIN_TOTAL) if pages_hint else 0


def _pages_ok(pages: int, pages_hint: int | None) -> bool:
    h = _eff_hint(pages_hint)
    return h - 1 <= pages <= h + 2 if h else MIN_PAGES <= pages <= MAX_PAGES


def _hints(rep: ReviewReport, pages_hint: int | None) -> list[str]:
    pages_tag = _OK if _pages_ok(rep.pages, pages_hint) else _WARN
    where = (f"用户要求 {pages_hint} 页" + (f"（低于契约下限 {MIN_TOTAL} 页，按 {MIN_TOTAL} 页算）"
                                          if pages_hint < MIN_TOTAL else "")) if pages_hint else f"契约 {MIN_PAGES}–{MAX_PAGES} 页"
    lay_tag = _BAD if rep.layout_kinds < MIN_LAYOUTS else (_OK if rep.layout_kinds >= ACCEPT_LAYOUTS else _WARN)
    chars_tag = _BAD if rep.avg_chars < MIN_AVG_CHARS else _OK
    structural = "；".join(x for x in (rep.chapter_count, "、".join(rep.chapter_pages)) if x)
    out = [
        f"{pages_tag} 页数 {rep.pages}（{where}；内容页 {rep.content_pages} 页 / {rep.chapters} 章）",
        f"{lay_tag} 版式 {rep.layout_kinds} 种：{'、'.join(f'{k}×{v}' for k, v in rep.layouts.items())}"
        f"（契约 ≥{MIN_LAYOUTS}，验收线 ≥{ACCEPT_LAYOUTS}）",
        f"{chars_tag} 内容页均字数 {rep.avg_chars:g}（验收线 ≥{MIN_AVG_CHARS}；最薄一页 {rep.min_chars} 字）",
        f"{_OK if not rep.empty_notes else _WARN} 讲者备注：{rep.content_pages - len(rep.empty_notes)} 页有、{len(rep.empty_notes)} 页为空",
        f"{_OK if not rep.duplicate_titles else _WARN} 重复标题 {len(rep.duplicate_titles)} 组",
        f"{_BAD if structural else _OK} 章数与章内页数：{rep.chapters} 章" + (f"；{structural}" if structural else ""),
        f"{_OK if not rep.todo_duplicates and not rep.number_inconsistencies else _WARN} 待填重复 {len(rep.todo_duplicates)} 条、"
        f"数字写法不一致 {len(rep.number_inconsistencies)} 处（只记备注）",
    ]
    if rep.thin_pages:
        out.append(f"{_WARN} 偏薄的页（不足 {THIN_HALF} 字）：{'；'.join(rep.thin_pages)}")
    if rep.order_notes:
        out.append(f"{_WARN} " + "；".join(rep.order_notes))
    if rep.numberless_pages:
        out.append(f"{_WARN} 数字版式没有数可画：{'；'.join(rep.numberless_pages)}")
    return out
