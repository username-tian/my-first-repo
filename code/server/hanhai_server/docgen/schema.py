# -*- coding: utf-8 -*-
"""出稿规格（docs/docgen-spec.md v1）的 pydantic 模型、确定性校修与统计。

契约的第一原则：模型只负责「写什么」，平台负责「放哪里」；所有长度上限是硬约束——流水线在送渲染前
校验并截断，版式引擎可以信任字段长度。本模块就是契约的机器可读版：

- 严格模型（DeckSpec / Chapter / 12 种内容版式页，按 layout 判别的联合）：字段、上限、条数全部写在
  Field 约束里，是唯一的事实来源；coerce() 不另抄一张上限表，直接读这些约束做自动修。
- coerce()：能自动修的就修——多出的条目截掉、超长字段句末优先截断、可选字段缺失补空、结构给错但
  能确定转换的（数字写成字符串、行写成对象、字段包在内层）就地转换；修不了的（版式名不认识、
  items 少于下限、compare 行列数对不上、必填字段缺失）记成「需回炉」，该页不进结果。
- 口径：没有「需回炉」条目 ⇒ 返回的 DeckSpec 严格合法，可直接渲染；有 ⇒ 只能给调用方看结构。
- 长度按 len() 计（码点数：汉字 1、ASCII 1），字段内的换行 / 连续空白先压成单个空格再量
  （讲者备注 notes 保留段落换行）。

docx / xlsx 只放了最小占位模型（原样往返，不做校修），线 6 再扩。
"""
from __future__ import annotations

import copy
import re
import types
from collections import Counter
from typing import Annotated, Any, ClassVar, Literal, Union, get_args, get_origin

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from pydantic.fields import FieldInfo

__all__ = [
    "LAYOUTS", "PAGE_MODELS", "Page", "DeckSpec", "Chapter", "DeckPlan", "ChapterPlan", "PagePlan",
    "DocSpec", "SheetSpec", "FIXED_PREFIX", "REWORK_PREFIX",
    "coerce", "coerce_plan", "coerce_pages", "coerce_pages_detail", "coerce_page", "is_rework", "rework_issues",
    "fixed_issues", "spec_stats", "spec_dict", "page_chars", "clip_text", "norm_text",
]

FIXED_PREFIX = "已自动修："
REWORK_PREFIX = "需回炉："

# 契约没有给上限、但引擎需要确定长度的两个字段：单位（「%」「万元」）与平台填的样式包 id
UNIT_MAX = 8
THEME_MAX = 32
# 规划页（PagePlan）里的要点事实：不是契约字段，是平台给撰写提示词的输入，限长只为兜住提示词体积
PLAN_POINT_MAX = 200
PLAN_POINTS_MAX = 10


def is_rework(issue: str) -> bool:
    return str(issue).startswith(REWORK_PREFIX)


def rework_issues(issues) -> list[str]:
    return [s for s in issues if is_rework(s)]


def fixed_issues(issues) -> list[str]:
    return [s for s in issues if str(s).startswith(FIXED_PREFIX)]


def _T(n: int) -> FieldInfo:
    """必填文字：非空、不超过 n 字。"""
    return Field(min_length=1, max_length=n)


def _S(n: int):
    """数组里的文字元素（待填 / 来源 / 列名 / points）：非空、不超过 n 字。"""
    return Annotated[str, Field(min_length=1, max_length=n)]


# ============================ 1. 严格模型（契约 §1） ============================

class Meta(BaseModel):
    presenter: str = Field("", max_length=24)
    date: str = Field("", max_length=24)
    org: str = Field("", max_length=24)


class SummaryPoint(BaseModel):
    title: str = _T(16)
    text: str = _T(60)


class Summary(BaseModel):
    headline: str = Field("", max_length=30)
    points: list[SummaryPoint] = Field(min_length=3, max_length=4)


class Closing(BaseModel):
    text: str = Field("", max_length=24)
    sub: str = Field("", max_length=40)


class _DeckTop(BaseModel):
    """顶层公共部分：成稿规格（DeckSpec）与规划（DeckPlan）只差 chapters 里装的是什么。"""
    version: Literal[1] = 1
    kind: Literal["pptx"] = "pptx"
    title: str = _T(24)                                 # 封面主标题，也是文件名
    subtitle: str = Field("", max_length=40)
    meta: Meta = Field(default_factory=Meta)
    summary: Summary | None = None
    closing: Closing | None = None
    todo: list[_S(40)] = Field(default_factory=list, max_length=12)
    sources: list[_S(40)] = Field(default_factory=list, max_length=10)


class _Page(BaseModel):
    """页面公共字段（契约 §1.2）：title 是结论式标题；kicker / notes 可空。"""
    title: str = _T(30)
    kicker: str = Field("", max_length=24)
    notes: str = Field("", max_length=200)


class BulletItem(BaseModel):
    head: str = _T(60)
    points: list[_S(40)] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def _head_limit(self):
        # 契约：points 非空时 head ≤16；points 留空时 head ≤60 当整句
        if self.points and len(self.head) > 16:
            raise ValueError("带 points 时 head 不超过 16 字（points 留空时 head 才可到 60 字）")
        return self


class BulletsPage(_Page):
    layout: Literal["bullets"] = "bullets"
    items: list[BulletItem] = Field(min_length=3, max_length=6)


class CardItem(BaseModel):
    head: str = _T(12)
    text: str = _T(70)


class CardsPage(_Page):
    layout: Literal["cards"] = "cards"
    items: list[CardItem] = Field(min_length=2, max_length=4)


class StepItem(BaseModel):
    head: str = _T(16)
    text: str = _T(60)
    source: str = Field("", max_length=40)


class StepsPage(_Page):
    layout: Literal["steps"] = "steps"
    items: list[StepItem] = Field(min_length=3, max_length=5)


class TimelineItem(BaseModel):
    time: str = _T(12)
    head: str = _T(16)
    text: str = _T(60)


class TimelinePage(_Page):
    layout: Literal["timeline"] = "timeline"
    items: list[TimelineItem] = Field(min_length=3, max_length=6)


class ComparePage(_Page):
    """对比矩阵：首列是维度列名，其后是两类对象；每行格数必须等于列数。"""
    layout: Literal["compare"] = "compare"
    columns: list[_S(10)] = Field(min_length=2, max_length=3)
    rows: list[list[str]] = Field(min_length=3, max_length=6)

    @model_validator(mode="after")
    def _aligned(self):
        n = len(self.columns)
        for r in self.rows:
            if len(r) != n:
                raise ValueError(f"对比矩阵每行格数应等于列数 {n}")
            if len(r[0]) > 10 or any(len(c) > 40 for c in r[1:]):
                raise ValueError("对比矩阵格长：首列 ≤10 字，其余 ≤40 字")
        return self


class CompositionItem(BaseModel):
    label: str = _T(10)
    value: int | float
    text: str = Field("", max_length=40)


class CompositionPage(_Page):
    layout: Literal["composition"] = "composition"
    unit: str = Field("", max_length=UNIT_MAX)
    items: list[CompositionItem] = Field(min_length=3, max_length=5)


class KpiItem(BaseModel):
    value: str = _T(10)                                 # 如「3,000 万」
    label: str = _T(12)
    text: str = _T(50)


class KpiPage(_Page):
    layout: Literal["kpi"] = "kpi"
    items: list[KpiItem] = Field(min_length=3, max_length=4)


class RoleItem(BaseModel):
    head: str = _T(14)
    text: str = _T(80)
    tag: str = Field("", max_length=8)


class RolesPage(_Page):
    layout: Literal["roles"] = "roles"
    items: list[RoleItem] = Field(min_length=2, max_length=4)


class FunnelItem(BaseModel):
    value: str = _T(10)                                 # 如「300 条」
    label: str = _T(10)
    text: str = _T(50)


class FunnelPage(_Page):
    layout: Literal["funnel"] = "funnel"
    items: list[FunnelItem] = Field(min_length=3, max_length=6)


class DistributionItem(BaseModel):
    label: str = _T(8)
    value: int | float


class DistributionPage(_Page):
    layout: Literal["distribution"] = "distribution"
    unit: str = Field("", max_length=UNIT_MAX)
    items: list[DistributionItem] = Field(min_length=3, max_length=8)
    note: str = Field("", max_length=60)


class PairItem(BaseModel):
    head: str = _T(16)                                  # 问题 / 风险
    text: str = _T(60)                                  # 应对


class PairsPage(_Page):
    layout: Literal["pairs"] = "pairs"
    items: list[PairItem] = Field(min_length=3, max_length=5)


class TablePage(_Page):
    layout: Literal["table"] = "table"
    columns: list[_S(12)] = Field(min_length=1, max_length=6)
    rows: list[list[str]] = Field(min_length=2, max_length=10)

    @model_validator(mode="after")
    def _aligned(self):
        n = len(self.columns)
        for r in self.rows:
            if len(r) != n:
                raise ValueError(f"表格每行格数应等于列数 {n}")
            if any(len(c) > 30 for c in r):
                raise ValueError("表格每格 ≤30 字")
        return self


# 12 种内容版式，按 layout 判别（契约 §1.3 的顺序）
PAGE_MODELS: dict[str, type[BaseModel]] = {m.model_fields["layout"].default: m for m in (
    BulletsPage, CardsPage, StepsPage, TimelinePage, ComparePage, CompositionPage,
    KpiPage, RolesPage, FunnelPage, DistributionPage, PairsPage, TablePage)}
LAYOUTS: tuple[str, ...] = tuple(PAGE_MODELS)
Page = Annotated[BulletsPage | CardsPage | StepsPage | TimelinePage | ComparePage | CompositionPage
                 | KpiPage | RolesPage | FunnelPage | DistributionPage | PairsPage | TablePage,
                 Field(discriminator="layout")]


class Chapter(BaseModel):
    KEEP_PARTIAL: ClassVar[bool] = True                 # 校修口径：坏了一页留章不丢，标「需回炉」
    title: str = _T(12)                                 # 不带「一、」序号（校修会去掉，引擎自己排号）
    tagline: str = Field("", max_length=30)
    pages: list[Page] = Field(min_length=2, max_length=5)


class DeckSpec(_DeckTop):
    """成稿规格：流水线的最终产物，版式引擎的输入。theme 由平台填，模型不写（校修会清掉模型给的）。"""
    chapters: list[Chapter] = Field(min_length=3, max_length=5)
    theme: str = Field("", max_length=THEME_MAX)


# ============================ 2. 规划模型（规划阶段的输出，撰写阶段的输入） ============================

class PagePlan(BaseModel):
    """一页的规划：版式 + 结论式标题 + 这页要写的事实。成稿页的字段（items 等）由撰写模型按它补全。"""
    layout: str
    title: str = _T(30)
    kicker: str = Field("", max_length=24)
    points: list[_S(PLAN_POINT_MAX)] = Field(default_factory=list, max_length=PLAN_POINTS_MAX)  # 该页要点事实
    todo: list[_S(40)] = Field(default_factory=list, max_length=6)   # 该页用到的待填数据
    notes: str = Field("", max_length=200)               # 讲者提示要点（可空，撰写阶段扩写）
    keep: str = Field("", max_length=12)                 # 按意见重出时：沿用上一版的某页（编号如 P2.3）

    @field_validator("layout")
    @classmethod
    def _known_layout(cls, v: str) -> str:
        if v not in PAGE_MODELS:
            raise ValueError(f"layout「{v}」不是可用版式")
        return v

    @model_validator(mode="after")
    def _has_content(self):
        if not self.points and not self.keep:
            raise ValueError("这一页既没有要点事实（points），也没有沿用上一版的页（keep）")
        return self


class ChapterPlan(BaseModel):
    KEEP_PARTIAL: ClassVar[bool] = True
    title: str = _T(12)
    tagline: str = Field("", max_length=30)
    pages: list[PagePlan] = Field(min_length=2, max_length=5)


class DeckPlan(_DeckTop):
    chapters: list[ChapterPlan] = Field(min_length=3, max_length=5)


# ============================ 3. 文档 / 表格占位（线 6 再扩） ============================

class DocSpec(BaseModel):
    """Word 规格的最小占位：只保证 JSON 能原样往返，不做字段校修。"""
    version: Literal[1] = 1
    kind: Literal["docx"] = "docx"
    title: str = ""
    subtitle: str = ""
    meta: dict[str, str] = Field(default_factory=dict)
    style: str = ""
    toc: bool = False
    sections: list[dict[str, Any]] = Field(default_factory=list)
    todo: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)


class SheetSpec(BaseModel):
    """Excel 规格的最小占位。"""
    version: Literal[1] = 1
    kind: Literal["xlsx"] = "xlsx"
    title: str = ""
    sheets: list[dict[str, Any]] = Field(default_factory=list)
    todo: list[str] = Field(default_factory=list)


# ============================ 4. 文本口径 ============================

_HARD_END = "。；！？;!?"
_SOFT_PAUSE = "，,、：:"
_CLOSERS = "”’」』）)]】》"
_MD_MARKS = re.compile(r"\*\*|__|`")
_MD_BULLET = re.compile(r"^[•·▪◆■●○]\s*|^[-–—]\s+(?=\S)")
# 规划里的来源记号（〔用户〕〔知识库〕〔算式〕〔待填〕）：只该出现在规划的 points 里，成稿文字里一律去掉
_PLAN_MARK = re.compile(r"〔[^〕]{1,10}〕")
# 自带序号：「一、」「（一）」「第 3 章」「1. 」「2、」——引擎自己排号；阿拉伯数字加点必须后跟空白，
# 免得把「1.5 倍」截成「5 倍」
_ORDINAL = re.compile(
    r"^(?:第[一二三四五六七八九十\d]{1,3}[章节部分篇]\s*"
    r"|[（(][\d一二三四五六七八九十]{1,3}[)）]\s*"
    r"|[一二三四五六七八九十]{1,3}[、.．]\s*"
    r"|\d{1,2}(?:[.．]\s+|[、)）]\s*))")


def _squash(s: str, keep_nl: bool = False) -> str:
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").replace("\u3000", " ")
    if keep_nl:
        s = re.sub(r"[ \t]+", " ", s)
        s = re.sub(r" *\n *", "\n", s)
        s = re.sub(r"\n{3,}", "\n\n", s)
    else:
        s = re.sub(r"\s+", " ", s)
    return s.strip()


_PAIRS = {"（": "）", "(": ")", "「": "」", "【": "】", "《": "》", "“": "”"}


def _unclosed(s: str) -> int:
    """s 里最外层那个没合上的开括号的位置；都合上了返回 -1。"""
    stack: list[int] = []
    for k, ch in enumerate(s):
        if ch in _PAIRS:
            stack.append(k)
        elif stack and ch == _PAIRS[s[stack[-1]]]:
            stack.pop()
    return stack[0] if stack else -1


def _close_brackets(cut: str) -> str:
    """截断后的文字落在括号里面（「…报价空间更大（待填：具体价格」）：退到那个没合上的括号之前，
    不交出半截括号。括号里才是正文、退回去会丢掉一半以上的，就照原样交出去。"""
    k = _unclosed(cut)
    if k < 0:
        return cut
    t = cut[:k].rstrip(_SOFT_PAUSE + "；; ")
    return t if len(t) * 2 >= len(cut) else cut


def clip_text(s: str, n: int, *, keep_nl: bool = False) -> str:
    """截到 n 字以内，句末优先：上限内最靠后的句末标点处收（不早于一半处），其次句内停顿，
    都没有就硬截并补省略号（上限 ≥6 字时省略号占 1 字）。截口落在括号里就退到括号之前。"""
    if len(s) <= n:
        return s
    room = s[:n]
    half = max(4, n // 2)
    ends = _HARD_END + ("\n" if keep_nl else "")
    i = max((k for k, ch in enumerate(room) if ch in ends and k + 1 >= half), default=-1)
    if i >= 0:
        j = i + 1                                   # 句末标点保留，紧随其后的收尾引号 / 括号一并带上
        while j < n and room[j] in _CLOSERS:
            j += 1
        return _close_brackets(room[:j].rstrip())
    i = max((k for k, ch in enumerate(room) if ch in _SOFT_PAUSE and k + 1 >= half), default=-1)
    if i >= 0:
        cand = room[:i].rstrip()
        cut = _close_brackets(cand)                                 # 停在句内停顿处：逗号本身不留
        j = max(cut.rfind("，"), cut.rfind(","))
        if room[i] == "、" and j >= half and len(cut) - j - 1 <= 6 and cut == cand:
            cut = cut[:j].rstrip()      # 停在顿号上、后面只带了一小截（「…，负责从立项」）：不成句，退到上一个逗号
        return cut
    if n >= 6:
        return _close_brackets(room[:n - 1].rstrip() + "…")
    return room.rstrip()


class _Missing:
    pass


_MISSING = _Missing()


# ============================ 5. 反射小工具：从 Field 约束里读上限 ============================

def _unwrap(tp):
    """X | None → X；其余原样（真正的联合如 int | float 保留）。"""
    origin = get_origin(tp)
    if origin is Union or origin is types.UnionType:
        args = [a for a in get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return tp


def _bounds(field) -> tuple[int | None, int | None]:
    """Field(min_length=…, max_length=…) → (下限, 上限)：字符串按字，列表按条。"""
    lo = hi = None
    for m in field.metadata:
        v = getattr(m, "max_length", None)
        if v is not None:
            hi = v
        v = getattr(m, "min_length", None)
        if v is not None:
            lo = v
    return lo, hi


def _type_max(tp) -> int | None:
    """list[Annotated[str, Field(max_length=N)]] 里每个元素的上限（约束挂在 FieldInfo.metadata 里）。"""
    best = None
    for m in getattr(tp, "__metadata__", ()):
        for mm in (m.metadata if isinstance(m, FieldInfo) else (m,)):
            v = getattr(mm, "max_length", None)
            if v is not None:
                best = v if best is None else min(best, v)
    return best


def _is_pages(field) -> bool:
    """pages: list[Page]：按 layout 判别的联合包在列表元素类型里，discriminator 元数据在那层。"""
    args = get_args(field.annotation)
    return bool(args) and any(getattr(m, "discriminator", "") == "layout"
                              for m in getattr(args[0], "__metadata__", ()))


def _base(tp):
    """Annotated[str, …] → str；其余原样。"""
    return get_args(tp)[0] if get_origin(tp) is Annotated else tp


def _is_number(tp) -> bool:
    origin = get_origin(tp)
    if origin is Union or origin is types.UnionType:
        return all(a in (int, float) for a in get_args(tp))
    return tp in (int, float)


def _default(field):
    return copy.deepcopy(field.get_default(call_default_factory=True))


def _placeholder(field, v):
    """必填字段没修下来时先放个占位，让结构还能组装（这一页 / 这份规格已带「需回炉」）。"""
    if v is not _MISSING and v is not None and not isinstance(v, dict):
        return v
    T = _unwrap(field.annotation)
    if get_origin(T) is list:
        return []
    if isinstance(T, type) and issubclass(T, BaseModel):
        return {}
    if _is_number(T):
        return 0
    if get_origin(T) is Literal or T is Literal:
        return _default(field)
    return ""


def _child_pos(parent: str, name: str, i: int) -> str:
    n = i + 1
    if name == "chapters":
        return f"第{n}章"
    if name == "pages":
        return f"{parent}第{n}页"
    if name in ("items", "rows"):
        return f"{parent}第{n}条"
    if name == "todo":
        return f"{parent}待填第{n}条" if parent else f"待填清单第{n}条"
    if name == "sources":
        return f"{parent}来源第{n}条" if parent else f"来源清单第{n}条"
    if name == "columns":
        return f"{parent}第{n}列"
    return f"{parent}.{name}第{n}个" if parent else f"{name}第{n}个"


def _block_label(name: str, pos: str) -> str:
    return {"summary": "摘要", "closing": "收尾"}.get(name) or (f"{pos}.{name}" if pos else name)


def _fmt_err(err: dict) -> str:
    return ".".join(str(x) for x in err.get("loc", ())) + "：" + str(err.get("msg", ""))


def _body(issue: str) -> str:
    """issue 去掉「已自动修：」「需回炉：」前缀后的正文。"""
    return issue[len(REWORK_PREFIX):] if is_rework(issue) else issue[len(FIXED_PREFIX):]


def _item_like(d: dict) -> bool:
    """items 给了单个对象：它是一条（字段是文字），还是一张「序号 → 条目」的表。"""
    return any(not isinstance(v, dict) for v in d.values()) or not d


def _lift_fields(raw: dict, cls) -> dict:
    """版式字段被包在一层（{"layout":…, "title":…, "data": {"items": […]}}）时提到顶层。"""
    need = [n for n in cls.model_fields if n not in ("title", "kicker", "notes", "layout")]
    if any(n in raw for n in need):
        return raw
    for key in ("data", "body", "content", "props", "fields"):
        inner = raw.get(key)
        if isinstance(inner, dict) and any(n in inner for n in need):
            return {**{k: v for k, v in raw.items() if k != key}, **{n: inner[n] for n in need if n in inner}}
    return raw


# compare / table 每一格的上限，按列位置取（最后一个对之后的列都生效）；与各页 model_validator 同口径
_MATRIX_LIMITS = {ComparePage: (10, 40, 40), TablePage: (30,)}
# 模型爱用的别名 → 契约字段
_ALIASES = {"kicker": ("subtitle",), "notes": ("note", "speaker_notes")}


def _facts_from_page(page: dict) -> list[str]:
    """规划模型没写 points、直接把这一页写成了成稿页（items，或 columns + rows）：把条目文字提成要点事实，
    一条一句（≤ PLAN_POINT_MAX 字），撰写模型照样拿得到这些内容。提不出东西返回空列表。"""
    out: list[str] = []

    def add(s) -> None:
        t = norm_text(s, PLAN_POINT_MAX)
        if len(t) >= 6 and t not in out:
            out.append(t)

    items = page.get("items")
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict):
                lead = " ".join(str(it[k]).strip() for k in ("time", "value", "label", "head")
                                if isinstance(it.get(k), str) and it[k].strip())
                body = [str(it[k]).strip() for k in ("text", "source") if isinstance(it.get(k), str) and it[k].strip()]
                if isinstance(it.get("points"), list):
                    body += [str(p).strip() for p in it["points"] if isinstance(p, str) and p.strip()]
                add("：".join(x for x in (lead, "；".join(body)) if x))
            else:
                add(it)
    rows, cols = page.get("rows"), page.get("columns")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, list):
                cells = [str(c).strip() for c in row if str(c).strip()]
                if len(cells) >= 3 and isinstance(cols, list) and len(cells) == len(cols):
                    add(cells[0] + "：" + "｜".join(cells[1:]))          # 对比表：维度：我方｜对方
                elif cells:
                    add("｜".join(cells))
    for key in ("note", "text"):
        if isinstance(page.get(key), str):
            add(page[key])
    return out


# ============================ 6. 校修器 ============================

class _Fixer:
    """按严格模型的约束做确定性校修；issues 按出现顺序累积，前缀区分「已自动修」与「需回炉」。"""

    def __init__(self, keep_marks: bool = False) -> None:
        self.issues: list[str] = []
        self.keep_marks = keep_marks      # True = 校修的是规划（points 里的〔用户〕这类来源记号要留着给撰写模型看）

    def fixed(self, msg: str) -> None:
        self.issues.append(FIXED_PREFIX + msg)

    def rework(self, msg: str) -> None:
        self.issues.append(REWORK_PREFIX + msg)

    def _since(self, mark: int) -> str:
        """mark 之后记下的第一条问题的正文（去前缀），给「整块去掉」当原因。"""
        for s in self.issues[mark:]:
            return _body(s)
        return ""

    # ---------- 入口 ----------

    def deck(self, raw: Any, cls: type[BaseModel]) -> Any:
        if isinstance(raw, BaseModel):
            raw = raw.model_dump()
        if not isinstance(raw, dict):
            self.rework("顶层不是 JSON 对象")
            raw = {}
        norm, ok = self._model(cls, raw, "")
        try:
            return cls.model_validate(norm)
        except ValidationError as e:
            # 走到这里说明还有修不了的结构问题（章数、章内页数）：如实记下，返回尽力而为的版本。
            # 遍历已经逐条记过「需回炉」时，pydantic 的同一条报错不再重复
            if not any(is_rework(s) for s in self.issues):
                for err in e.errors():
                    self.rework(_fmt_err(err))
            return _construct(cls, norm)

    def page(self, raw: Any, pos: str) -> tuple[Any, bool]:
        """一页 → (成稿页模型, 是否可用)。不可用时 issue 已记（需回炉），返回 (None, False)。"""
        if isinstance(raw, BaseModel):
            raw = raw.model_dump()
        if not isinstance(raw, dict):
            self.rework(f"{pos}不是 JSON 对象")
            return None, False
        layout = str(raw.get("layout") or raw.get("type") or "").strip().lower()
        cls = PAGE_MODELS.get(layout)
        if cls is None:
            self.rework(f"{pos} layout=「{layout}」不是可用版式（可用：{' / '.join(LAYOUTS)}）")
            return None, False
        lifted = _lift_fields(raw, cls)
        if lifted is not raw:
            self.fixed(f"{pos}的版式字段包在内层对象里，已提到顶层")
        raw = lifted
        if cls in _MATRIX_LIMITS and not self._matrix(raw, cls, pos):
            return None, False
        norm, ok = self._model(cls, raw, pos)
        if not ok:
            return None, False
        norm["layout"] = layout
        try:
            return cls.model_validate(norm), True
        except ValidationError as e:
            for err in e.errors():
                self.rework(f"{pos} {_fmt_err(err)}")
            return None, False

    # ---------- 通用遍历 ----------

    def _model(self, cls: type[BaseModel], raw: dict, pos: str) -> tuple[dict, bool]:
        out: dict[str, Any] = {}
        ok = True
        for name, field in cls.model_fields.items():
            val = raw.get(name, _MISSING)
            if val is _MISSING:
                for alias in _ALIASES.get(name, ()):
                    if alias in raw:
                        val = raw[alias]
                        break
            mark = len(self.issues)
            v, sub_ok = self._value(field, val, pos, name)
            if sub_ok:
                out[name] = v
            elif field.is_required():
                out[name] = _placeholder(field, v)
                ok = False
            else:
                # 可选块（摘要 / 收尾）：里面修不了就整块去掉，这一条降级成「已自动修」
                reason = self._since(mark)
                del self.issues[mark:]
                out[name] = _default(field)
                self.fixed(f"{_block_label(name, pos)}不合规（{reason}），已去掉")
        return out, ok

    def _value(self, field, val, pos: str, name: str) -> tuple[Any, bool]:
        path = f"{pos}.{name}" if pos else name
        T = _unwrap(field.annotation)
        if get_origin(T) is list or _is_pages(field):
            return self._list(field, val, pos, name, path)
        if isinstance(T, type) and issubclass(T, BaseModel):
            if val is _MISSING or val is None:
                if field.is_required():
                    self.rework(f"{path}缺失（必填）")
                    return {}, False
                return _default(field), True
            if not isinstance(val, dict):
                self.rework(f"{path}不是 JSON 对象")
                return {}, False
            return self._model(T, val, path)
        if get_origin(T) is Literal:
            args = get_args(T)
            return (val, True) if val in args else (_default(field), True)
        if _is_number(_base(T)):
            return self._number(val, path)
        if _base(T) is bool:
            return bool(val), True
        if _base(T) is str:
            return self._str(val, field, path, name)
        return val, True

    def _list(self, field, val, pos: str, name: str, path: str) -> tuple[list, bool]:
        if isinstance(val, dict):
            vals = [val] if _item_like(val) else list(val.values())
            self.fixed(f"{path}是对象，已按{'一条' if _item_like(val) else '字段顺序'}转成数组")
        elif isinstance(val, list):
            vals = [x for x in val if not (isinstance(x, str) and not x.strip())]   # 空条目先去掉，再按上限截，多留真内容
        elif val is _MISSING or val is None or (isinstance(val, str) and not val.strip()):
            vals = []
        elif isinstance(val, str) and not field.is_required():
            vals = [val]
            self.fixed(f"{path}不是数组，已按一条处理")
        else:
            self.rework(f"{path}不是数组（收到 {type(val).__name__}）")
            return [], not field.is_required()
        lo, hi = _bounds(field)
        n0 = len(vals)
        if hi is not None and n0 > hi:
            vals = vals[:hi]
            self.fixed(f"{path}有 {n0} 条，超过上限 {hi}，已截掉 {n0 - hi} 条")
        args = get_args(field.annotation)
        T = _unwrap(args[0]) if args and not _is_pages(field) else None
        out = []
        clean = True
        for i, it in enumerate(vals):
            ipos = _child_pos(pos, name, i)
            mark = len(self.issues)
            v, item_ok = self.page(it, ipos) if _is_pages(field) else self._item(T, it, ipos, name)
            if item_ok:
                out.append(v)
                continue
            new = self.issues[mark:]
            del self.issues[mark:]
            if v is None:
                if _is_pages(field) or T is PagePlan:
                    # 页是内容：丢一页就是内容损失，原样保留「需回炉」，不降级成「已自动修」
                    self.issues.extend(new)
                    continue
                # 条目不完整（缺必填 / 不是对象）：去掉这一条，原因并进一条「已自动修」
                # （优先引用导致丢弃的「需回炉」那条）；空条目静默去掉
                cause = next((s for s in new if is_rework(s)), new[0] if new else "")
                if cause:
                    self.fixed(f"{ipos}不完整（{_body(cause)}），已去掉")
            else:
                # 章这类容器：里面能用的页留着、问题原样保留（交给回炉），不因为坏了一页丢掉整章
                out.append(v)
                self.issues.extend(new)
                clean = False
        if lo is not None and len(out) < lo:
            self.rework(f"{path}只有 {len(out)} 条，少于下限 {lo}")
            return out, False
        return out, clean

    def _item(self, T, it: Any, pos: str, name: str = "") -> tuple[Any, bool]:
        if isinstance(T, type) and issubclass(T, BaseModel):
            if not isinstance(it, dict):
                self.rework(f"{pos}不是 JSON 对象")
                return None, False
            if T is BulletItem:
                it = self._bullet(it, pos)
            elif T is PagePlan:
                lay = str(it.get("layout") or "").strip().lower()
                if lay not in PAGE_MODELS:
                    self.rework(f"{pos} layout=「{lay}」不是可用版式（可用：{' / '.join(LAYOUTS)}）")
                    return None, False
                it = {**it, "layout": lay}
                if not it.get("points") and not str(it.get("keep") or "").strip():
                    facts = _facts_from_page(it)
                    if facts:
                        it = {**it, "points": facts[:PLAN_POINTS_MAX]}
                        self.fixed(f"{pos}没写要点事实、直接写成了成稿页，已把条目提成 {len(it['points'])} 条要点")
                if not it.get("points") and not str(it.get("keep") or "").strip():
                    self.rework(f"{pos}既没有要点事实（points），也没有沿用上一版的页（keep）")
                    return None, False
            v, ok = self._model(T, it, pos)
            if ok or getattr(T, "KEEP_PARTIAL", False):
                return v, ok
            return None, False
        if get_origin(T) is list:                           # 表格行：一格里一段文字
            if isinstance(it, dict):
                it = list(it.values())
            elif isinstance(it, str):
                it = re.split(r"[|｜]", it)
            if not isinstance(it, list):
                self.rework(f"{pos}不是数组")
                return [], False
            return [self._text(c) for c in it], True
        if _base(T) is str or _base(T) is Any:
            if it is None or it == [] or it == {} or (isinstance(it, str) and not it.strip()):
                return None, False                           # 空条目：静默去掉
            marks_ok = self.keep_marks and name == "points"
            if not marks_ok and isinstance(it, str) and _PLAN_MARK.search(it):
                self.fixed(f"{pos}带了规划用的来源记号〔…〕，已去掉")
            text = self._text(it, marks_ok=marks_ok)
            if not text:
                return None, False
            hi = _type_max(T) if _base(T) is not Any else None
            if hi is not None and len(text) > hi:
                self.fixed(f"{pos}超过 {hi} 字（原 {len(text)} 字），已截断")
                text = clip_text(text, hi)
            return text, True
        return it, True

    def _bullet(self, it: dict, pos: str) -> dict:
        """两级要点的特殊口径：points 非空时 head ≤16（长了截小标题，不丢 points）。"""
        pts = it.get("points")
        pts = [p for p in pts if isinstance(p, str) and p.strip()] if isinstance(pts, list) else []
        head = it.get("head")
        if pts and isinstance(head, str):
            text = _squash(head)
            if len(_clean(head)) > 16:
                it = dict(it)
                it["head"] = clip_text(_clean(head), 16)
                self.fixed(f"{pos}.head带 points 时上限 16 字（原 {len(text)} 字），已截断")
        return it

    def _str(self, val, field, path: str, name: str = "") -> tuple[str, bool]:
        if isinstance(val, list) and val and all(isinstance(x, str) for x in val):
            val = "；".join(x for x in val if x.strip())
            self.fixed(f"{path}是数组，已拼接成一句")
        empty = (val is _MISSING or val is None or val == [] or val == {}
                 or (isinstance(val, str) and not val.strip()))
        if empty:
            if field.is_required():
                self.rework(f"{path}缺失（必填）")
                return "", False
            return _default(field), True          # 缺 kicker / notes 等可选字段：补空
        if isinstance(val, (dict, list)) or isinstance(val, bool):
            self.rework(f"{path}应是文字（收到 {type(val).__name__}）")
            return "", False
        if not isinstance(val, str):
            self.fixed(f"{path}不是文字，已转成文字「{str(val)[:20]}」")
        keep_nl = name == "notes"
        marks_ok = self.keep_marks and name == "points"
        if not marks_ok and _PLAN_MARK.search(val if isinstance(val, str) else ""):
            self.fixed(f"{path}带了规划用的来源记号〔…〕，已去掉")
        text = self._text(val, keep_nl=keep_nl, marks_ok=marks_ok)
        if not text:
            if field.is_required():
                self.rework(f"{path}缺失（必填）")
                return "", False
            return _default(field), True
        if name == "theme":
            return "", True                       # 样式包由平台填：模型给的一律清空
        lo, hi = _bounds(field)
        if hi is not None and len(text) > hi:
            n0 = len(text)
            text = clip_text(text, hi, keep_nl=keep_nl)
            self.fixed(f"{path}超过 {hi} 字（原 {n0} 字），已截断")
        return text, True

    def _number(self, val, path: str) -> tuple[int | float, bool]:
        if isinstance(val, bool) or val is _MISSING or val is None or val == "":
            self.rework(f"{path}缺失或不是数字")
            return 0, False
        if isinstance(val, (int, float)):
            return val, True
        if isinstance(val, str):
            m = re.search(r"-?\d[\d,，]*(?:\.\d+)?", val)
            if m:
                raw = m.group().replace(",", "").replace("，", "")
                v = float(raw)
                v = int(v) if re.fullmatch(r"-?\d+", raw) else v
                self.fixed(f"{path}由「{val.strip()[:16]}」解析为 {v}")
                return v, True
        self.rework(f"{path}不是数字（收到「{str(val)[:16]}」）")
        return 0, False

    def _text(self, val, keep_nl: bool = False, marks_ok: bool = False) -> str:
        s = val if isinstance(val, str) else str(val)
        s = _clean(_squash(s, keep_nl))
        return s if marks_ok else _PLAN_MARK.sub("", s).strip()

    def _matrix(self, raw: dict, cls, pos: str) -> bool:
        """compare / table 的列名与行：列数超上限时列名与每行一起截到上限；行写成对象 / 竖线串时转成
数组；行长与列数对不上 → 需回炉（契约 §4.3）。就地改写 raw 的 columns / rows。"""
        limits = _MATRIX_LIMITS[cls]
        path_c, path_r = f"{pos}.columns", f"{pos}.rows"
        cols = raw.get("columns")
        if isinstance(cols, str):
            cols = [c for c in re.split(r"[|｜]", cols)]
            self.fixed(f"{path_c}是文字，已按竖线拆成列名")
        if not isinstance(cols, list):
            self.rework(f"{path_c}缺失或不是数组")
            return False
        cols = [self._text(c) for c in cols if str(c if not isinstance(c, (dict, list)) else "").strip()]
        hi = _bounds(cls.model_fields["columns"])[1]
        if hi is not None and len(cols) > hi:
            n0 = len(cols)
            cols = cols[:hi]
            self.fixed(f"{path_c}有 {n0} 列，超过上限 {hi}，已截掉 {n0 - hi} 列（各行同步截短）")
        rows = raw.get("rows")
        if isinstance(rows, dict):
            rows = list(rows.values())
        if not isinstance(rows, list):
            self.rework(f"{path_r}缺失或不是数组")
            return False
        out = []
        for i, row in enumerate(rows):
            rpos = _child_pos(pos, "rows", i)
            if isinstance(row, dict):
                row = list(row.values())
                self.fixed(f"{rpos}是对象，已按字段顺序排成一行")
            elif isinstance(row, str):
                row = re.split(r"[|｜]", row)
                self.fixed(f"{rpos}是文字，已按竖线拆成一行")
            if not isinstance(row, list):
                self.rework(f"{rpos}不是数组")
                return False
            if len(row) == 1 and isinstance(row[0], str) and re.search(r"[|｜]", row[0]):
                row = re.split(r"[|｜]", row[0])              # 整行写成了一根竖线串
            if hi is not None and len(row) > hi:
                row = row[:hi]
            if len(row) != len(cols):
                self.rework(f"{rpos}有 {len(row)} 格，列数是 {len(cols)}，行列数对不上")
                return False
            cells = []
            for j, c in enumerate(row):
                text = self._text(c)
                lim = limits[min(j, len(limits) - 1)]
                if len(text) > lim:
                    self.fixed(f"{rpos}第{j + 1}格超过 {lim} 字，已截断")
                    text = clip_text(text, lim)
                cells.append(text)
            out.append(cells)
        raw["columns"], raw["rows"] = cols, out
        return True


def _clean(s: str) -> str:
    s = _MD_MARKS.sub("", s)
    s = _MD_BULLET.sub("", s)
    return _ORDINAL.sub("", s).strip()


def _construct(cls, data):
    """不校验地逐层组装：校修已尽力、仍有「需回炉」时的尽力而为版本（只给调用方看结构，不能渲染）。"""
    if not isinstance(data, dict):
        return data
    kwargs = {}
    for name, field in cls.model_fields.items():
        if name not in data:
            continue
        v = data[name]
        T = _unwrap(field.annotation)
        if isinstance(T, type) and issubclass(T, BaseModel):
            if isinstance(v, dict):
                v = _construct(T, v)
        elif get_origin(T) is list and isinstance(v, list):
            it = _unwrap(get_args(T)[0]) if get_args(T) else None
            if isinstance(it, type) and issubclass(it, BaseModel):
                v = [_construct(it, x) if isinstance(x, dict) else x for x in v]
        kwargs[name] = v
    return cls.model_construct(**kwargs)


# ============================ 7. 对外函数 ============================

def coerce(raw: dict) -> tuple[DeckSpec, list[str]]:
    """一份规格 JSON → (DeckSpec, issues)。自动修的都在 issues 里记「已自动修」；
    没有「需回炉」⇒ DeckSpec 严格合法，可直接送渲染；有 ⇒ 章数 / 章内页数这类结构问题没修下来。"""
    fx = _Fixer()
    return fx.deck(raw, DeckSpec), fx.issues


def coerce_plan(raw: dict) -> tuple[DeckPlan, list[str]]:
    """规划模型的输出 → (DeckPlan, issues)，口径同 coerce()。"""
    fx = _Fixer(keep_marks=True)
    return fx.deck(raw, DeckPlan), fx.issues


def coerce_pages_detail(raw_pages: Any, where: str = "") -> list[tuple[BaseModel | None, list[str]]]:
    """一章的 pages（撰写模型的输出）逐页校修：按输入顺序返回 [(成稿页 | None, 这一页的 issues)]。
    None = 这一页需回炉，原因在该页的 issues 里。where 如「第 2 章」，用在 issue 的位置前缀上。"""
    out = []
    for i, raw in enumerate(raw_pages if isinstance(raw_pages, list) else []):
        fx = _Fixer()
        page, _ok = fx.page(raw, _child_pos(where, "pages", i))
        out.append((page, fx.issues))
    return out


def coerce_pages(raw_pages: Any, where: str = "") -> tuple[list[BaseModel], list[str]]:
    """一章的 pages → (合法页列表, issues)；不合法的页不在返回列表里。"""
    per = coerce_pages_detail(raw_pages, where)
    return [p for p, _ in per if p is not None], [s for _, iss in per for s in iss]


def coerce_page(raw: Any, pos: str = "") -> tuple[BaseModel | None, list[str]]:
    """一页 → (成稿页模型 | None, 这一页的 issues)。"""
    fx = _Fixer()
    page, _ok = fx.page(raw, pos)
    return page, fx.issues


def norm_text(s: Any, limit: int | None = None) -> str:
    """模型给的文字 → 规范文本（压空白、去 Markdown 强调符与自带序号）；给了 limit 就按句末优先截到上限内。"""
    text = _clean(_squash("" if s is None else str(s)))
    return clip_text(text, limit) if limit is not None and len(text) > limit else text


# 以数值为画面主体的版式：条目的 value 必须有数可画（全页都是「（待填）」「—」或 0 的，渲染出来是空的）
NUMERIC_LAYOUTS = frozenset({"composition", "distribution", "kpi", "funnel"})
_NUM_HEAD = re.compile(r"^\s*[\d０-９][\d０-９,，.．]*")
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


def is_positive_value(v) -> bool:
    """条目的 value 是不是一个正数：数字，或以数字开头的量（「300 条」「3,000 万」「70%」）。
    「（待填）」「—」「第 1 步」、0、空 都不算。"""
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return v > 0
    m = _NUM_HEAD.match(str(v if v is not None else ""))
    if not m:
        return False
    try:
        return float(m.group(0).translate(_FULLWIDTH_DIGITS).replace(",", "").replace("，", "")) > 0
    except ValueError:
        return False


def numeric_shortfall(page: dict) -> int:
    """数字版式里 value 不是正数的条目数（不是数字版式或没有条目 → 0）。"""
    items = page.get("items") if isinstance(page, dict) else None
    if not isinstance(items, list) or page.get("layout") not in NUMERIC_LAYOUTS:
        return 0
    return sum(1 for it in items if not (isinstance(it, dict) and is_positive_value(it.get("value"))))


# 统计「条目文字」时不计的页级字段（notes 是讲者备注；points / todo / keep 是规划字段）
_SKIP_KEYS = {"layout", "title", "kicker", "notes", "points", "todo", "keep"}


def _leaf_chars(v) -> int:
    if isinstance(v, str):
        return len(_squash(v))
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        return len(str(v))
    if isinstance(v, dict):
        return sum(_leaf_chars(x) for x in v.values())
    if isinstance(v, list):
        return sum(_leaf_chars(x) for x in v)
    return 0


def page_chars(page) -> int:
    """一页的字数口径：标题 + kicker + 条目文字（数字按写出来的位数算）。规划页只算得出标题部分。"""
    d = page.model_dump() if isinstance(page, BaseModel) else page
    if not isinstance(d, dict):
        return 0
    n = _leaf_chars(d.get("title")) + _leaf_chars(d.get("kicker"))
    return n + sum(_leaf_chars(v) for k, v in d.items() if k not in _SKIP_KEYS)


def spec_stats(spec) -> dict:
    """规格（成稿或规划；dict 或模型）→ 页数、各版式计数、内容页均字数、空 notes 页数。
    pages 是观众看到的总页数：封面 1 + 摘要 0–1 + 目录 1 + 章节页（= 章数）+ 内容页 + 待填 0–1 + 收尾 0–1。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else spec
    d = d if isinstance(d, dict) else {}
    chapters = d.get("chapters") or []
    pages = [p for ch in chapters if isinstance(ch, dict) for p in (ch.get("pages") or [])]
    layouts = Counter(str(p.get("layout") or "") for p in pages if isinstance(p, dict))
    chars = [page_chars(p) for p in pages]
    auto = (1 + (1 if d.get("summary") else 0) + 1 + len(chapters)
            + (1 if d.get("todo") else 0) + (1 if d.get("closing") else 0))
    return {
        "pages": auto + len(pages), "content_pages": len(pages), "auto_pages": auto,
        "chapters": len(chapters),
        "layouts": dict(layouts.most_common()), "layout_kinds": len(layouts),
        "avg_chars": round(sum(chars) / len(chars), 1) if chars else 0.0,
        "min_chars": min(chars) if chars else 0,
        "empty_notes": sum(1 for p in pages if not str(p.get("notes") or "").strip()),
    }


_TOP_ORDER = ("version", "kind", "title", "subtitle", "meta", "summary", "chapters",
              "closing", "todo", "sources", "theme")
_PAGE_ORDER = ("layout", "title", "kicker")


def _ordered(d: dict, order: tuple) -> dict:
    return {**{k: d[k] for k in order if k in d}, **{k: v for k, v in d.items() if k not in order}}


def spec_dict(spec) -> dict:
    """规格 → dict：顶层与每页都按契约 §1 的字段顺序排好（layout / title / kicker 在前，notes 在最后），
    存盘与送渲染用。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else dict(spec)
    out = _ordered(d, _TOP_ORDER)
    for ch in out.get("chapters") or []:
        if isinstance(ch, dict) and isinstance(ch.get("pages"), list):
            ch["pages"] = [_ordered(p, _PAGE_ORDER) if isinstance(p, dict) else p for p in ch["pages"]]
    return out
