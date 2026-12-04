# -*- coding: utf-8 -*-
"""文档规格（契约 §2：docx / pdf）的 pydantic 模型、确定性校修与统计。

与 schema.py（演示规格）同一套原则：模型只负责「写什么」，平台负责校修与「放哪里」；长度上限是硬约束。
- 严格模型 DocSpec / DocPlan / 6 种内容块：字段、上限、条数都写在 Field 约束里，是唯一的事实来源。
- coerce_doc() / coerce_doc_plan()：能自动修的就修并记「已自动修」——标题带序号的去掉、层级跳级的降一级、
  空占位（____ / ×× / XX）改成「（待填）」、超长段落按句末拆成多段、表格行截齐到列数（行写短了缺的格子补「（待填）」、
  模型留空的格子写「—」）、条目过多的拆成两块（每块仍不少于 2 条）、条目只有一个的并成段落、内容块类型写错但看得出
  形状的按形状认；修不了的（标题缺失、内容块类型不认识、一节没有任何内容）记「需回炉」。
  自动修的结果必须过得了严格模型（没有「需回炉」⇒ 可直接送渲染）。
- 文档的章节是**平铺**的标题列表（层级写在 level 里）：模型少写一层嵌套就少犯一次括号错误（D159 二撰写模型
  漏括号的教训），二、三级标题的归属由顺序决定。
- 长度按 len() 计（码点数），字段内的换行 / 连续空白先压成单个空格再量（拆段除外）。

schema 与本模块不碰数据库；版式引擎（docx_layouts.py）与对话接入不在 docgen 包里。"""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from .schema import FIXED_PREFIX, REWORK_PREFIX, _clean, _construct, _fmt_err, _MD_BULLET, _MD_MARKS, _squash, clip_text

__all__ = [
    "BLOCK_TYPES", "BLOCK_MODELS", "Block", "ParaBlock", "BulletsBlock", "NumberedBlock", "TableBlock", "CalloutBlock",
    "KpiBlock", "DocSection", "DocSectionPlan", "DocSpec", "DocPlan", "DocMeta", "DocSummary",
    "coerce_doc", "coerce_doc_plan", "coerce_sections", "coerce_blocks", "split_paragraphs", "heading_level_of",
    "fix_placeholders", "placeholder_count",
    "doc_stats", "section_chars", "block_chars", "top_groups", "doc_spec_dict",
    "PARA_MAX", "ITEM_MAX", "CELL_MAX", "TODO_CAP_DOC", "TOP_RANGE", "MIN_TOP_CHARS", "TARGET_RANGE", "KINDS", "STYLES",
]

PARA_MAX = 800                 # 一个自然段的上限
ITEM_MAX = 200                 # 要点条目上限
CELL_MAX = 80                  # 表格每格上限
COL_MAX = 30                   # 表格列名上限
HEADING_MAX = 40
TITLE_MAX = 60
SUBTITLE_MAX = 80
META_MAX = 30
LIST_MAX = 60                  # 待填 / 来源每条上限
TODO_CAP_DOC = 20              # 待填清单封顶（演示是 10；文档长、待填多）
SOURCES_MAX = 12
BLOCKS_MAX = 40                # 一个标题下内容块上限
TOP_RANGE = (4, 12)            # 一级标题数量的审校线（少于 / 多于都点名）
MIN_TOP_CHARS = 300            # 每个一级标题（含二、三级）正文下限
TARGET_RANGE = (300, 3000)     # 规划给的字数目标范围
STYLES = ("report", "gov", "plan")
KINDS = ("docx", "pdf")
_FALSY = ("", "0", "false", "no", "off")


def _T(n: int) -> Field:
    return Field(min_length=1, max_length=n)


def _S(n: int):
    return Annotated[str, Field(min_length=1, max_length=n)]


# ============================ 1. 严格模型（契约 §2） ============================

class DocMeta(BaseModel):
    author: str = Field("", max_length=META_MAX)
    org: str = Field("", max_length=META_MAX)
    date: str = Field("", max_length=24)


class DocSummary(BaseModel):
    headline: str = Field("", max_length=80)
    points: list[_S(200)] = Field(min_length=2, max_length=8)


class ParaBlock(BaseModel):
    type: Literal["para"] = "para"
    text: str = _T(PARA_MAX)


class _ItemsBlock(BaseModel):
    items: list[_S(ITEM_MAX)] = Field(min_length=2, max_length=8)


class BulletsBlock(_ItemsBlock):
    type: Literal["bullets"] = "bullets"


class NumberedBlock(_ItemsBlock):
    type: Literal["numbered"] = "numbered"


class TableBlock(BaseModel):
    type: Literal["table"] = "table"
    caption: str = Field("", max_length=60)
    columns: list[_S(COL_MAX)] = Field(min_length=2, max_length=8)
    rows: list[list[_S(CELL_MAX)]] = Field(min_length=1, max_length=15)
    note: str = Field("", max_length=120)

    @model_validator(mode="after")
    def _aligned(self):
        n = len(self.columns)
        for r in self.rows:
            if len(r) != n:
                raise ValueError(f"表格每行格数应等于列数 {n}")
        return self


class CalloutBlock(BaseModel):
    type: Literal["callout"] = "callout"
    kind: Literal["note", "key", "warn", "tip"] = "note"
    title: str = Field("", max_length=30)
    text: str = _T(200)


class KpiItem(BaseModel):
    value: str = _T(14)                                 # 如「6,000 万」
    label: str = _T(20)
    text: str = Field("", max_length=60)


class KpiBlock(BaseModel):
    type: Literal["kpi"] = "kpi"
    items: list[KpiItem] = Field(min_length=2, max_length=4)


BLOCK_MODELS: dict[str, type[BaseModel]] = {m.model_fields["type"].default: m for m in (
    ParaBlock, BulletsBlock, NumberedBlock, TableBlock, CalloutBlock, KpiBlock)}
BLOCK_TYPES: tuple[str, ...] = tuple(BLOCK_MODELS)
Block = Annotated[ParaBlock | BulletsBlock | NumberedBlock | TableBlock | CalloutBlock | KpiBlock,
                  Field(discriminator="type")]


class _Section(BaseModel):
    level: int = Field(1, ge=1, le=3)
    heading: str = _T(HEADING_MAX)                      # 不带序号（校修会去掉，引擎自己排号）
    target_chars: int = Field(0, ge=0, le=TARGET_RANGE[1])   # 仅一级标题：这一节正文的目标字数（规划给；0 = 没给）


class DocSection(_Section):
    """成稿的一个标题：层级 + 标题 + 内容块。二、三级可以是空块（标题下面直接跟更小的标题）。"""
    blocks: list[Block] = Field(default_factory=list, max_length=BLOCKS_MAX)


class DocSectionPlan(_Section):
    """规划的一个标题：要写的事实 / 待填；按意见重出时 keep = "S3"（沿用上一版第 3 个一级标题整节）。"""
    points: list[_S(200)] = Field(default_factory=list, max_length=10)
    todo: list[_S(LIST_MAX)] = Field(default_factory=list, max_length=6)
    keep: str = Field("", max_length=12)


class _DocTop(BaseModel):
    version: Literal[1] = 1
    kind: Literal["docx", "pdf"] = "docx"
    pdf: bool = False                                   # PDF：kind = "pdf" 且 pdf = true 两处同写（便于按 kind 分派）
    title: str = _T(TITLE_MAX)                          # 封面主标题，也是文件名
    subtitle: str = Field("", max_length=SUBTITLE_MAX)
    meta: DocMeta = Field(default_factory=DocMeta)
    style: str = Field("report", max_length=16)         # report / gov / plan：只影响撰写语气
    toc: bool = True
    summary: DocSummary | None = None
    todo: list[_S(LIST_MAX)] = Field(default_factory=list, max_length=TODO_CAP_DOC)
    sources: list[_S(LIST_MAX)] = Field(default_factory=list, max_length=SOURCES_MAX)

    @field_validator("style")
    @classmethod
    def _known_style(cls, v: str) -> str:
        return v if v in STYLES else "report"

    @model_validator(mode="after")
    def _pdf_flag(self):
        if self.pdf != (self.kind == "pdf"):
            raise ValueError("PDF 规格的 kind 应为 pdf 且 pdf 为 true（Word 两者都不是）")
        return self


class DocSpec(_DocTop):
    """成稿规格：流水线的最终产物，版式引擎的输入。"""
    sections: list[DocSection] = Field(min_length=2, max_length=40)

    @model_validator(mode="after")
    def _levels(self):
        if self.sections[0].level != 1:
            raise ValueError("第一个标题必须是一级（level = 1）")
        for a, b in zip(self.sections, self.sections[1:]):
            if b.level > a.level + 1:
                raise ValueError(f"「{b.heading}」的层级跳级（{a.level} → {b.level}）")
        return self


class DocPlan(_DocTop):
    """规划模型的输出：顶层同成稿规格，sections 每个只有标题 / 要写的事实 / 字数目标 / 待填。"""
    sections: list[DocSectionPlan] = Field(min_length=2, max_length=40)


# ============================ 2. 文本口径 ============================

_TODO_MARK = re.compile(r"[【\[［]\s*待填\s*[】\]］]")
_UNDERSCORE = re.compile(r"[_＿]{2,}")
_CROSS = re.compile(r"(?<![A-Za-z0-9])[×xX\u2715\u2716]{2,}(?![A-Za-z0-9])")
_CN_ONE = "一二三四五六七八九十"
_LV1 = re.compile(r"^(?:第[" + _CN_ONE + r"\d]{1,3}[章节部分篇]\s*|[" + _CN_ONE + r"]{1,3}[、.．]\s*)")
_LV2 = re.compile(r"^[（(][" + _CN_ONE + r"]{1,3}[)）]\s*")
_LV3 = re.compile(r"^\d{1,2}(?:[.．]\s*|[、)）]\s*)(?=\S)")
_END = "。；！？;!?"


def heading_level_of(text) -> int | None:
    """标题文字自带序号时它属于哪一级：「一、」「第三章」→ 1，「（一）」→ 2，「1.」→ 3；看不出来返回 None。"""
    s = str(text or "").strip()
    if _LV1.match(s):
        return 1
    if _LV2.match(s):
        return 2
    if _LV3.match(s) and len(s) <= HEADING_MAX:
        return 3
    return None


def fix_placeholders(text: str) -> tuple[str, int]:
    """一段文字里的空占位改成「（待填）」：返回 (改后的文字, 改了几处)。
    「【待填】」统一成「（待填）」；「____」「＿＿」「××」「XX」也算（Excel 公式 injection 不在此列）。"""
    n = 0

    def _sub(m: re.Match) -> str:
        nonlocal n
        n += 1
        return "（待填）"

    out = _TODO_MARK.sub(_sub, str(text or ""))
    out = _UNDERSCORE.sub(_sub, out)
    return _CROSS.sub(_sub, out), n


def placeholder_count(text: str) -> int:
    """文字里标了「待填」的处数（含残留的下划线占位）。"""
    return len(re.findall(r"（待填）|[_＿]{2,}", str(text or "")))


def split_paragraphs(text: str, limit: int = PARA_MAX) -> list[str]:
    """一段长文字 → 若干自然段：先按换行拆；仍超过 limit 的在句末处拆开（不早于上限的一半处收），
    最多拆到 6 段，余下的截断加省略号。空串不返回。"""
    out: list[str] = []
    for piece in re.split(r"\n+", str(text or "")):
        piece = _squash(piece)
        while piece:
            if len(piece) <= limit:
                out.append(piece)
                break
            room = piece[:limit]
            i = max((k for k, ch in enumerate(room) if ch in _END and k + 1 >= limit // 2), default=-1)
            if i < 0 or len(out) >= 6:
                out.append(clip_text(piece, limit))
                break
            out.append(room[:i + 1].rstrip())
            piece = piece[i + 1:].lstrip()
    return [p for p in out if p]


# ============================ 3. 校修器 ============================

class _Fx:
    """文档校修的问题账本：前缀区分「已自动修」与「需回炉」。"""

    def __init__(self) -> None:
        self.issues: list[str] = []

    def fixed(self, msg: str) -> None:
        self.issues.append(FIXED_PREFIX + msg)

    def rework(self, msg: str) -> None:
        self.issues.append(REWORK_PREFIX + msg)

    def text(self, val, path: str, limit: int, *, required: bool = False, default: str = "", ordinal: bool = True) -> str:
        """一个文字字段 → 规范文本（压空白、去 Markdown 记号与列表符；ordinal=True 再去自带的中文 / 数字序号），截到 limit 内。
        空占位改成「（待填）」。表格单元格用 ordinal=False：「（一）」这样的格子不该被当成序号抹掉。"""
        empty = val is None or val == [] or val == {} or (isinstance(val, str) and not val.strip())
        if empty:
            if required:
                self.rework(f"{path}缺失（必填）")
            return default
        if isinstance(val, list):
            if not all(isinstance(x, str) for x in val):
                self.rework(f"{path}应是文字（收到了带对象的数组）")
                return default
            val = " ".join(val)
            self.fixed(f"{path}是数组，已拼接成一句")
        elif isinstance(val, dict):
            self.rework(f"{path}应是文字（收到对象）")
            return default
        elif not isinstance(val, str):
            val = str(val)
            self.fixed(f"{path}不是文字，已转成文字「{val[:20]}」")
        # 空占位要先改：Markdown 清洗会把「____」当成加粗记号删掉
        text, n = fix_placeholders(_squash(val))
        if n:
            self.fixed(f"{path}有 {n} 处空占位（____ / ××），已改成「（待填）」")
        text = (_MD_BULLET.sub("", _MD_MARKS.sub("", text)) if not ordinal else _clean(text)).strip()
        if not text:
            if required:
                self.rework(f"{path}缺失（必填）")
            return default
        if len(text) > limit:
            n0 = len(text)
            text = clip_text(text, limit)
            self.fixed(f"{path}超过 {limit} 字（原 {n0} 字），已截断")
        return text

    def str_list(self, val, path: str, item_max: int, *, lo: int = 0, hi: int | None = None) -> list[str]:
        """字符串数组字段 → 规范文本列表：对象按字段值取、整串按换行 / 分号拆、空条目去掉、近似的重复条目去掉、
        超上限截掉、少于下限记回炉。"""
        if isinstance(val, dict):
            val = list(val.values())
            self.fixed(f"{path}是对象，已按字段顺序转成数组")
        elif isinstance(val, str):
            val = [x for x in re.split(r"[\n；;]", val) if x.strip()]
            self.fixed(f"{path}不是数组，已按分句拆开")
        elif val is None:
            val = []
        elif not isinstance(val, list):
            self.rework(f"{path}不是数组（收到 {type(val).__name__}）")
            return []
        out: list[str] = []
        for i, it in enumerate(val, 1):
            if isinstance(it, dict):
                it = "：".join(str(v) for v in it.values() if v not in (None, "", [], {}))
            elif isinstance(it, list):
                it = "；".join(str(x) for x in it)
            elif isinstance(it, (int, float)) and not isinstance(it, bool):
                it = str(it)
            t = self.text(it, f"{path}第{i}条", item_max)
            if t and t not in out:
                out.append(t)
        if hi is not None and len(out) > hi:
            n0 = len(out)
            out = out[:hi]
            self.fixed(f"{path}有 {n0}条，超过上限 {hi}，已截掉 {n0 - hi} 条")
        if lo and len(out) < lo:
            self.rework(f"{path}只有 {len(out)} 条，少于下限 {lo}")
        return out


def _lift(raw: dict, keys: tuple[str, ...]) -> dict:
    """内容块的字段被包在内层（{"type": "table", "data": {"columns": …}}）时提到顶层。"""
    if any(k in raw for k in keys):
        return raw
    for wrap in ("data", "content", "body", "fields", "props"):
        inner = raw.get(wrap)
        if isinstance(inner, dict) and any(k in inner for k in keys):
            return {**{k: v for k, v in raw.items() if k != wrap}, **inner}
    return raw


def _int(v, rng: tuple[int, int] | None = None) -> int:
    try:
        n = int(float(str(v).strip()))
    except (TypeError, ValueError):
        return 0
    if not n:
        return 0
    return max(rng[0], min(rng[1], n)) if rng else n


def _paras(text, pos: str, fx: _Fx) -> list[dict]:
    """一段（可能带换行 / 很长的）文字 → 一个或多个 para 块。"""
    out = []
    for k, p in enumerate(split_paragraphs(text), 1):
        t = fx.text(p, f"{pos}第{k}段", PARA_MAX)
        if t:
            out.append({"type": "para", "text": t})
    return out


def _items(raw, pos: str, fx: _Fx, kind: str) -> list[dict]:
    vals = fx.str_list(raw, f"{pos}.items", ITEM_MAX)
    if not vals:
        fx.rework(f"{pos}没有可用的条目")
        return []
    if len(vals) == 1:                                   # 只有一条：当段落
        fx.fixed(f"{pos}只有 1 条，已并成正文段落")
        return [{"type": "para", "text": vals[0]}]
    out = []
    chunks = [vals[k:k + 8] for k in range(0, len(vals), 8)]             # 超过 8 条：拆成多块，不丢
    if len(chunks) > 1 and len(chunks[-1]) == 1:                         # 9 条这类拆完最后一块只剩 1 条（不足 2 条）：从上一块匀一条
        chunks[-1].insert(0, chunks[-2].pop())
    for k, chunk in enumerate(chunks):
        if k:
            fx.fixed(f"{pos}有 {len(vals)} 条，超过一块的上限 8，已拆成多块")
        out.append({"type": kind, "items": chunk})
    return out


def _table(raw: dict, pos: str, fx: _Fx) -> list[dict]:
    raw = _lift(raw, ("columns", "rows"))
    cols_raw = raw.get("columns") or raw.get("headers") or raw.get("header")
    keys = [c.get("key") or c.get("name") or c.get("id") for c in cols_raw if isinstance(c, dict)] if isinstance(cols_raw, list) else []
    titled = [c.get("title") or c.get("name") or c.get("label") or c.get("key") if isinstance(c, dict) else c for c in cols_raw] \
        if isinstance(cols_raw, list) else cols_raw
    cols = fx.str_list(titled, f"{pos}.columns", COL_MAX, lo=2, hi=8)
    if len(cols) < 2:
        return []
    rows_raw = raw.get("rows")
    if isinstance(rows_raw, dict):
        rows_raw = list(rows_raw.values())
        fx.fixed(f"{pos}.rows是对象，已按字段顺序转成数组")
    if not isinstance(rows_raw, list):
        fx.rework(f"{pos}表格缺少行数据（rows）")
        return []
    n = len(cols)
    rows: list[list[str]] = []
    for i, row in enumerate(rows_raw, 1):
        rpos = f"{pos}第{i}行"
        if isinstance(row, dict):
            row = [row.get(k, "") for k in keys] if keys and all(k in row for k in keys if k) else list(row.values())
        elif isinstance(row, str):
            row = re.split(r"[|｜]", row.strip("|｜ "))
        if not isinstance(row, list):
            fx.fixed(f"{rpos}不是数组，已跳过")
            continue
        if len(row) > n:
            fx.fixed(f"{rpos}有 {len(row)} 格，列数是 {n}，多出的已去掉")
        elif row and len(row) < n:
            fx.fixed(f"{rpos}只有 {len(row)} 格，列数是 {n}，缺的已补「（待填）」")
        cells = [fx.text(c, f"{rpos}第{j + 1}格", CELL_MAX, ordinal=False) for j, c in enumerate(row[:n])]
        if not any(cells):                                              # 整行都是空的：不算一行
            continue
        blank = sum(1 for c in cells if not c)
        if blank:                                                       # 严格模型不收空格子：模型留空的写成「—」
            fx.fixed(f"{rpos}有 {blank} 格是空的，已写成「—」")
        cells = [c or "—" for c in cells]
        cells += ["（待填）"] * (n - len(cells))                         # 行写短了缺的格子：标「（待填）」，不悄悄留空
        rows.append(cells)
    if not rows:
        fx.rework(f"{pos}表格没有可用的行")
        return []
    out = []
    for k in range(0, len(rows), 15):                    # 超过 15 行：拆成续表
        if k:
            fx.fixed(f"{pos}有 {len(rows)} 行，超过一张表的上限 15，已拆成续表")
        out.append({"type": "table", "caption": fx.text(raw.get("caption") or raw.get("title"), f"{pos}.caption", 60),
                    "columns": cols, "rows": rows[k:k + 15],
                    "note": fx.text(raw.get("note") or raw.get("source"), f"{pos}.note", 120)})
    return out


def _callout(raw: dict, pos: str, fx: _Fx) -> list[dict]:
    text = fx.text(raw.get("text") or raw.get("content"), f"{pos}.text", 200, required=True)
    if not text:
        return []
    kind = str(raw.get("kind") or raw.get("tone") or "note").strip().lower()
    if kind not in ("note", "key", "warn", "tip"):
        fx.fixed(f"{pos}.kind「{kind}」不在可用值里，已按 note")
        kind = "note"
    return [{"type": "callout", "kind": kind, "title": fx.text(raw.get("title"), f"{pos}.title", 30), "text": text}]


def _kpi(raw: dict, pos: str, fx: _Fx) -> list[dict]:
    items_raw = raw.get("items") or raw.get("cards") or raw.get("metrics")
    if isinstance(items_raw, dict):
        items_raw = [{"value": k, "label": v} for k, v in items_raw.items()]
        fx.fixed(f"{pos}.items是对象，已按「键 = 数值、值 = 名称」转成条目")
    if not isinstance(items_raw, list):
        fx.rework(f"{pos}指标卡缺少条目（items）")
        return []
    items: list[dict] = []
    for i, it in enumerate(items_raw, 1):
        ipos = f"{pos}第{i}张"
        if isinstance(it, str):
            m = re.match(r"^\s*(.+?)\s*[：:｜|]\s*(.+)$", it)
            it = {"value": m.group(1), "label": m.group(2)} if m else {"value": it, "label": ""}
        if not isinstance(it, dict):
            continue
        value = fx.text(it.get("value") or it.get("number") or it.get("num"), f"{ipos}.value", 14, required=True)
        label = fx.text(it.get("label") or it.get("name") or it.get("title"), f"{ipos}.label", 20, required=True)
        if value and label:
            items.append({"value": value, "label": label,
                          "text": fx.text(it.get("text") or it.get("note"), f"{ipos}.text", 60)})
    if len(items) < 2:
        fx.rework(f"{pos}指标卡不足 2 张（可用 2–4 张）")
        return []
    if len(items) > 4:
        fx.fixed(f"{pos}指标卡有 {len(items)} 张，超过上限 4，已截掉 {len(items) - 4} 张")
        items = items[:4]
    return [{"type": "kpi", "items": items}]


def _block(raw, pos: str, fx: _Fx) -> list[dict]:
    """一个内容块原稿 → 0..n 个成稿块 dict（拆段 / 拆块时多于一个）。"""
    if isinstance(raw, str):
        return _paras(raw, pos, fx)
    if isinstance(raw, list):
        if raw and all(isinstance(x, str) for x in raw):
            return _items(raw, pos, fx, "bullets")
        fx.rework(f"{pos}不是内容块（收到数组）")
        return []
    if not isinstance(raw, dict):
        fx.rework(f"{pos}不是 JSON 对象")
        return []
    given = str(raw.get("type") or raw.get("kind") or "").strip().lower()
    t = given
    if t not in BLOCK_MODELS:
        if "items" in raw or "points" in raw:
            t = "bullets"
        elif "columns" in raw or "rows" in raw:
            t = "table"
        elif any(k in raw for k in ("text", "content", "body", "paragraphs")):
            t = "para"
        else:
            fx.rework(f"{pos} type=「{given}」不是可用内容块（可用：{' / '.join(BLOCK_TYPES)}）")
            return []
        fx.fixed(f"{pos}的 type=「{given}」不认识，按形状当成 {t}")
    raw = _lift(raw, ("items", "columns", "text", "value"))
    if t == "para":
        src = raw.get("text")
        if src is None:
            src = raw.get("content") if not isinstance(raw.get("content"), dict) else raw.get("body")
        if isinstance(src, list):
            out = []
            for k, p in enumerate(src, 1):
                out += _paras(p, f"{pos}第{k}段", fx)
            if not out:
                fx.rework(f"{pos}正文段落没有文字")
            return out
        if src in (None, ""):
            fx.rework(f"{pos}正文段落缺少文字（text）")
            return []
        return _paras(src, pos, fx)
    if t in ("bullets", "numbered"):
        return _items(raw.get("items"), pos, fx, t)
    if t == "table":
        return _table(raw, pos, fx)
    if t == "callout":
        return _callout(raw, pos, fx)
    return _kpi(raw, pos, fx)


def coerce_blocks(raw, where: str = "") -> tuple[list[dict], list[str]]:
    """一个标题下的内容块原稿（数组；单个对象 / 一段文字也认）→ (成稿块 dict 列表, issues)。
    坏掉的块不进结果，原因在 issues 里（能按形状认的已自动修）。"""
    fx = _Fx()
    if isinstance(raw, (dict, str)):
        raw = [raw]
    if not isinstance(raw, list):
        fx.rework(f"{where or '内容块'}不是数组")
        return [], fx.issues
    out: list[dict] = []
    for i, it in enumerate(raw, 1):
        out += _block(it, f"{where}第{i}块" if where else f"第{i}块", fx)
    if len(out) > BLOCKS_MAX:
        n0 = len(out)
        out = out[:BLOCKS_MAX]
        fx.fixed(f"{where}有 {n0} 个内容块，超过上限 {BLOCKS_MAX}，已截掉 {n0 - BLOCKS_MAX} 个")
    return out, fx.issues


def coerce_sections(raw_sections, *, plan: bool = False, where: str = "") -> tuple[list[dict], list[str]]:
    """成稿（plan=False）或规划（plan=True）的标题列表 → (标题 dict 列表, issues)。
    层级：显式 level 优先；没给就按标题自带的序号推断；第一个不是一级、中间跳级的，自动修。"""
    fx = _Fx()
    if isinstance(raw_sections, dict):
        raw_sections = list(raw_sections.values())
        fx.fixed(f"{where}sections 是对象，已按字段顺序转成数组")
    if not isinstance(raw_sections, list):
        fx.rework(f"{where}缺少标题列表（sections）")
        return [], fx.issues
    out: list[dict] = []
    for i, raw in enumerate(raw_sections, 1):
        pos = f"{where}第{i}个标题"
        if isinstance(raw, str):
            raw = {"heading": raw}
        if not isinstance(raw, dict):
            fx.rework(f"{pos}不是 JSON 对象")
            continue
        raw_head = raw.get("heading") or raw.get("title") or raw.get("name") or ""
        heading = fx.text(raw_head, f"{pos}.heading", HEADING_MAX, required=True)
        if not heading:
            continue
        lv = raw.get("level")
        level = None
        if isinstance(lv, (int, float)) and not isinstance(lv, bool) and lv == int(lv):
            level = int(lv)
        elif isinstance(lv, str) and lv.strip().isdigit():
            level = int(lv.strip())
        if level is None:
            level = heading_level_of(raw_head) or 1
            if heading_level_of(raw_head):
                fx.fixed(f"{pos}没写 level，按标题序号认成 {level} 级")
        if not 1 <= level <= 3:
            fx.fixed(f"{pos}.level={level} 不在 1–3，已按 1")
            level = 1
        sec: dict[str, Any] = {"level": level, "heading": heading, "target_chars": 0}
        if plan:
            pts = fx.str_list(raw.get("points") or raw.get("facts"), f"{pos}.points", 200, hi=10)
            keep = str(raw.get("keep") or "").strip()
            if not pts and not keep:
                fx.rework(f"{pos}既没有要写的事实（points），也没有沿用上一版的标记（keep）")
                continue
            sec.update(points=pts, todo=fx.str_list(raw.get("todo"), f"{pos}.todo", LIST_MAX, hi=6), keep=keep[:12])
            if level == 1:
                sec["target_chars"] = _int(raw.get("target_chars") or raw.get("chars") or raw.get("words"), TARGET_RANGE)
        else:
            src = raw.get("blocks")
            if src is None:
                src = raw.get("content")
            blocks, iss = coerce_blocks(src, f"{pos}内容块")
            fx.issues += iss
            sec["blocks"] = blocks               # 一个可用块都没有的标题在下面统一记回炉（带标题名）
            if level == 1:
                sec["target_chars"] = _int(raw.get("target_chars"), TARGET_RANGE)
        out.append(sec)
    if out:
        if out[0]["level"] != 1:
            fx.fixed(f"{where}第1个标题不是一级，已按一级")
            out[0]["level"] = 1
        for a, b in zip(out, out[1:]):
            if b["level"] > a["level"] + 1:
                fx.fixed(f"「{b['heading']}」的层级从 {a['level']} 跳到 {b['level']}，已降为 {a['level'] + 1} 级")
                b["level"] = a["level"] + 1
    if not plan:
        for i, sec in enumerate(out):
            nxt = out[i + 1]["level"] if i + 1 < len(out) else 0
            if not sec["blocks"] and nxt <= sec["level"]:     # 空块只允许「下面直接跟更小的标题」
                fx.rework(f"「{sec['heading']}」下面没有任何内容")
    return out, fx.issues


def _truthy(v, default: bool) -> bool:
    if v is None:
        return default
    return v.strip().lower() not in _FALSY if isinstance(v, str) else bool(v)


def _doc_top(raw: dict, fx: _Fx, plan: bool) -> dict:
    kind = str(raw.get("kind") or "docx").strip().lower()
    if kind not in KINDS:
        kind = "docx"
    pdf = _truthy(raw.get("pdf"), kind == "pdf")
    if pdf and kind == "docx":
        kind = "pdf"
        fx.fixed("pdf = true 但 kind 写成了 docx，已按 pdf")
    if kind == "pdf" and not pdf:
        pdf = True
        fx.fixed("kind = pdf 但没写 pdf = true，已补上")
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}

    def _meta(key: str, limit: int) -> str:
        return fx.text(meta.get(key), f"meta.{key}", limit)

    norm = {
        "version": 1, "kind": kind, "pdf": pdf,
        "title": fx.text(raw.get("title"), "title", TITLE_MAX, required=True),
        "subtitle": fx.text(raw.get("subtitle"), "subtitle", SUBTITLE_MAX),
        "meta": {"author": _meta("author", META_MAX), "org": _meta("org", META_MAX), "date": _meta("date", 24)},
        "style": str(raw.get("style") or "report").strip().lower(),
        "toc": _truthy(raw.get("toc"), True),
        "summary": None, "todo": fx.str_list(raw.get("todo"), "todo", LIST_MAX, hi=TODO_CAP_DOC),
        "sources": fx.str_list(raw.get("sources"), "sources", LIST_MAX, hi=SOURCES_MAX),
    }
    if norm["style"] not in STYLES:
        if raw.get("style"):
            fx.fixed(f"style「{raw.get('style')}」不认识，已按 report")
        norm["style"] = "report"
    sm = raw.get("summary")
    if isinstance(sm, str):
        sm = {"headline": sm, "points": raw.get("points") or []}
    if isinstance(sm, dict):
        mark = len(fx.issues)
        pts = fx.str_list(sm.get("points") or sm.get("items"), "summary.points", 200, lo=2, hi=8)
        if len(pts) >= 2:
            norm["summary"] = {"headline": fx.text(sm.get("headline"), "summary.headline", 80), "points": pts}
        else:
            # 摘要是可选页：要点不够就整页不出，这一条降级成「已自动修」（它下面条目的其它问题照留）
            fx.issues = [s for s in fx.issues[:mark]
                         + [x for x in fx.issues[mark:] if not str(x).startswith(REWORK_PREFIX + "summary.points")]]
            fx.fixed("summary 里的要点不足 2 条，已去掉摘要页")
    return norm


def coerce_doc(raw: dict, *, plan: bool = False) -> tuple[Any, list[str]]:
    """一份文档规格 JSON（或规划 JSON）→ (DocSpec | DocPlan, issues)。没有「需回炉」⇒ 严格合法，可直接送渲染；
    有 ⇒ 标题缺失 / 内容块不认识这类结构问题没修下来，调用方带着错误清单回炉或回退。"""
    fx = _Fx()
    if not isinstance(raw, dict):
        fx.rework("顶层不是 JSON 对象")
        raw = {}
    norm = _doc_top(raw, fx, plan)
    sections, iss = coerce_sections(raw.get("sections"), plan=plan)
    cls = DocPlan if plan else DocSpec
    try:
        obj = cls.model_validate({**norm, "sections": sections})
    except ValidationError as e:
        for err in e.errors():
            fx.rework(_fmt_err(err))
        obj = _construct(cls, {**norm, "sections": sections})
    return obj, fx.issues + iss


def coerce_doc_plan(raw: dict) -> tuple[Any, list[str]]:
    """规划模型的输出 → (DocPlan, issues)，口径同 coerce_doc(plan=True)。"""
    return coerce_doc(raw, plan=True)


# ============================ 4. 统计 ============================

def block_chars(b: dict) -> int:
    """一个内容块里的正文字数（表格数单元格里的字；指标卡数数值 / 名称 / 说明）。"""
    t = str(b.get("type") or "")
    if t == "table":
        return sum(len(str(c)) for r in (b.get("rows") or []) for c in (r or []))
    if t in ("bullets", "numbered"):
        return sum(len(str(x)) for x in (b.get("items") or []))
    if t == "kpi":
        return sum(len(str(it.get("value") or "")) + len(str(it.get("label") or "")) + len(str(it.get("text") or ""))
                   for it in (b.get("items") or []) if isinstance(it, dict))
    return len(str(b.get("text") or ""))


def section_chars(sec: dict) -> int:
    """一个标题下的正文字数（不含标题）。"""
    return sum(block_chars(b) for b in (sec.get("blocks") or []) if isinstance(b, dict))


def top_groups(spec) -> list[dict]:
    """成稿 / 规划按一级标题分组：[{"index", "heading", "target", "sections": [该组的标题 dict…], "chars"}]。
    二、三级标题归在它前面最近的一级标题下。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else (spec if isinstance(spec, dict) else {})
    groups: list[dict] = []
    for sec in d.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        if sec.get("level") == 1 or not groups:
            groups.append({"index": len(groups) + 1, "heading": sec.get("heading") or "",
                           "target": int(sec.get("target_chars") or 0), "sections": [], "chars": 0})
        groups[-1]["sections"].append(sec)
        groups[-1]["chars"] += section_chars(sec)
    return groups


def doc_stats(spec) -> dict:
    """文档规格 → 标题数（按层级）、正文字数、表格 / 提示框 / 指标卡 / 段落 / 要点块数。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else (spec if isinstance(spec, dict) else {})
    sections = [s for s in (d.get("sections") or []) if isinstance(s, dict)]
    levels = {lv: sum(1 for s in sections if s.get("level") == lv) for lv in (1, 2, 3)}
    blocks = [b for s in sections for b in (s.get("blocks") or []) if isinstance(b, dict)]
    kinds = {t: sum(1 for b in blocks if b.get("type") == t) for t in BLOCK_TYPES}
    return {"sections": levels[1], "headings": len(sections), "levels": levels,
            "words": sum(block_chars(b) for b in blocks), "tables": kinds["table"], "callouts": kinds["callout"],
            "kpis": kinds["kpi"], "paragraphs": kinds["para"], "items": kinds["bullets"] + kinds["numbered"],
            "blocks": len(blocks)}


_DOC_TOP_ORDER = ("version", "kind", "pdf", "title", "subtitle", "meta", "style", "toc", "summary", "sections",
                  "todo", "sources")
_SEC_ORDER = ("level", "heading", "target_chars", "points", "todo", "keep", "blocks")


def doc_spec_dict(spec) -> dict:
    """文档规格 → dict：顶层、每个标题、每个内容块都按契约 §2 的字段顺序排好（存盘与送渲染用）。"""
    d = spec.model_dump() if isinstance(spec, BaseModel) else dict(spec)
    out = {**{k: d[k] for k in _DOC_TOP_ORDER if k in d}, **{k: v for k, v in d.items() if k not in _DOC_TOP_ORDER}}
    secs = []
    for s in out.get("sections") or []:
        if not isinstance(s, dict):
            continue
        s2 = {**{k: s[k] for k in _SEC_ORDER if k in s}, **{k: v for k, v in s.items() if k not in _SEC_ORDER}}
        if isinstance(s.get("blocks"), list):
            s2["blocks"] = [{"type": b.get("type"), **{k: v for k, v in b.items() if k != "type"}}
                            for b in s["blocks"] if isinstance(b, dict)]
        secs.append(s2)
    out["sections"] = secs
    return out
