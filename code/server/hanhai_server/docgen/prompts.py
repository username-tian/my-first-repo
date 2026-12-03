# -*- coding: utf-8 -*-
"""出稿流水线的提示词：规划（复杂模型）与按章撰写（简单模型），以及各自的修复轮。

原则：
- 两份提示词都把契约 docs/docgen-spec.md 里对应版式的字段表原文附上——模型照表写字段，平台（schema.coerce）
  照同一张表校修。
- 只输出 JSON：允许一个代码围栏，围栏以外不要任何解释文字（解析走 textproc.json_loose）。
- 规划模型定「写什么」：全书主张、分章、每页的判断（结论式标题）、版式、这页要用的事实；撰写模型定
  「写多满」：按版式字段表把每页填到上限附近（验收线：内容页均字数 ≥250）。
- 版式的 JSON 形状从 schema.PAGE_MODELS 现生成，字段名与校验模型不会走样。
- 页数预算（契约 §1.3）：总页数 = 封面 1 + 摘要 1 + 目录 1 + 章节页（= 章数）+ 内容页 + 待填 0–1 + 收尾 1；
  用户点名页数的以用户为准，优先砍内容页。page_budget() 把「N 页」换算成章数与各章内容页数。
"""
from __future__ import annotations

import json
from typing import get_args, get_origin

from pydantic import BaseModel

from .schema import LAYOUTS, PAGE_MODELS, _base, _is_number, _unwrap

# ---------- 契约原文（docs/docgen-spec.md v1，改字段先改契约再同步这里） ----------

PAGE_BUDGET_MD = ("页数预算：完整规划 / 方案 / 汇报 14–20 页 = 封面 1 + 摘要 1 + 目录 1 + 章节页 3–5 + "
                  "内容 8–12 + 待填 0–1 + 收尾 1。")

TOP_FIELDS_MD = """| 字段 | 必填 | 上限 | 说明 |
|---|---|---|---|
| `title` | 是 | 24 字 | 封面主标题；也是文件名（平台去掉文件名非法字符） |
| `subtitle` | 否 | 40 字 | 封面副标题 |
| `meta.*` | 否 | 各 24 字 | 汇报人 / 日期 / 单位；没给日期用出稿当天 |
| `summary` | 否 | headline 30 字；points 3–4 条，title 16 字、text 60 字 | 结论摘要页：目录之后、第一章之前 |
| `chapters` | 是 | 3–5 章；每章 2–5 页 | 章节页自动生成（大号章序号 + 章名 + 一句话 tagline） |
| `chapters[].title` | 是 | 12 字 | 不带「一、」序号（引擎自己排号） |
| `chapters[].tagline` | 否 | 30 字 | 章节页上的一句话 |
| `closing` | 否 | text 24 字、sub 40 字 | 收尾页：一句主张 + 一行补充 |
| `todo` | 否 | 12 条，每条 40 字 | 需用户补填的数据；有条目就自动出一页「需要你补充的数据」放在收尾页之前 |
| `sources` | 否 | 10 条，每条 40 字 | 依据来源（用户材料 / 知识库文档名）；有就出小字脚注页或在目录页下方列出 |
| `theme` | 平台填 | — | 样式包 id（`business-clean` 默认 / `tech-blue` / `business-navy` / `minimal-bw` / `tech-dark` / `gov-red`），模型不写 |"""

PAGE_FIELDS_MD = """| 字段 | 必填 | 上限 | 说明 |
|---|---|---|---|
| `layout` | 是 | — | 1.3 里的 12 种内容版式之一 |
| `title` | 是 | 30 字 | **结论式标题**（一句判断，带数字或主张），不是栏目名 |
| `kicker` | 否 | 24 字 | 标题下的小字副题（这页在看什么） |
| `notes` | 否 | 200 字 | 演讲者备注 |"""

LAYOUT_TABLE_MD = """| `layout` | 用途 | 字段与上限 | 条数 |
|---|---|---|---|
| `bullets` | 两级要点 | `items: [{ head ≤16, points: [≤40 字 × ≤3] }]`（`points` 可空，此时 head ≤60 当整句） | 3–6 |
| `cards` | 并列要点卡片 | `items: [{ head ≤12, text ≤70 }]` | 2–4 |
| `steps` | 步骤 / 测算链 | `items: [{ head ≤16, text ≤60, source ≤40 }]`，`source` 可空 | 3–5 |
| `timeline` | 时间轴 | `items: [{ time ≤12, head ≤16, text ≤60 }]`，按时间先后 | 3–6 |
| `compare` | 对比矩阵 | `columns: [≤3 项，每项 ≤10]`（首项是维度列名）；`rows: [[≤10, ≤40, ≤40] × 3–6 行]` | 3–6 行 |
| `composition` | 结构占比 | `unit`（如 `%` / `万元`）；`items: [{ label ≤10, value 数字, text ≤40 }]`（`text` 可空） | 3–5 |
| `kpi` | 关键数字 | `items: [{ value ≤10（如「3,000 万」）, label ≤12, text ≤50 }]` | 3–4 |
| `roles` | 角色分工 | `items: [{ head ≤14, text ≤80, tag ≤8 }]`，`tag` 可空 | 2–4 |
| `funnel` | 漏斗 | `items: [{ value ≤10（如「300 条」）, label ≤10, text ≤50 }]`，自上而下 | 3–6 |
| `distribution` | 分布（原生柱状图） | `unit`；`items: [{ label ≤8, value 数字 }]`；`note ≤60` 可空 | 3–8 |
| `pairs` | 问题 → 应对 | `items: [{ head ≤16（问题 / 风险）, text ≤60（应对） }]` | 3–5 |
| `table` | 表格 | `columns: [≤6 项，每项 ≤12]`；`rows: [[≤30 字 × 列数] × ≤10 行]` | 2–10 行 |"""

CONTENT_RULES_MD = """- 数字只用三种来源：用户给的、所选知识库检索到的、由前两者推算的（推算要在页内写明算式，例：「单均 150 万 × 20 单 = 3000 万」）。
- 没有依据的数字写成目标并标「（目标）」或「（测算）」，同时登记到 `todo`；**不编造来源、不引用联网信息**（平台离线）。
- 每页只讲一个判断；页标题连起来读就是一份提纲。
- 版式选择：有时间先后 → `timeline`；有步骤或推算 → `steps`；两类以上对象逐项对比 → `compare`；占比 → `composition`；
  单个关键数字组 → `kpi`；人 / 团队分工 → `roles`；逐级收窄 → `funnel`；按期分布 → `distribution`；风险与对策 → `pairs`；
  并列要点 → `cards` 或 `bullets`；确需二维表 → `table`。一份演示里至少用到 5 种版式。"""

# 各版式条数取中上段时的目标条数（写在撰写提示词里；范围以契约表为准）
COUNT_TARGET = {"bullets": "4–5 条", "cards": "3–4 张", "steps": "4–5 步", "timeline": "4–6 个节点",
                "compare": "5–6 行", "composition": "4–5 项", "kpi": "4 个", "roles": "3–4 个角色",
                "funnel": "5–6 级", "distribution": "6–8 根柱", "pairs": "4–5 对", "table": "6–10 行"}
# 各版式的「写满」口径：(长字段名, 每处字数下限, 每处字数上限, 整页正文目标下限, 备注)。
# 字数上限就是契约字段表的上限（单测校验不漂移）；整页目标 = 按建议条数下限、长字段写到上限八成估出来的
# 「标题 + kicker + 条目文字」字数，也是 writer 判断「太薄 → 补写」的线（THIN_CHARS）。
FULLNESS = {
    "bullets": ("points", 30, 40, 290, "head 是 ≤16 字小标题 + points 2–3 条；或 head 一句完整的话 ≤60、points 留空"),
    "cards": ("text", 55, 70, 210, "head ≤12"),
    "steps": ("text", 45, 60, 250, "source 写依据（如「2026 年复盘」「客户访谈」），没有依据就留空，不要只写「（测算）」"),
    "timeline": ("text", 45, 60, 290, "time ≤12、head ≤16，按时间先后"),
    "compare": ("每格", 25, 40, 330, "列名 ≤10；每行第 1 格是维度 ≤10，其后两格各写成一句完整的话"),
    "composition": ("text", 30, 40, 180, "value 是占比数字（合计约 100），没有实数就给（目标）估算，不要写 0；label ≤10；text 写这一项的说明"),
    "kpi": ("text", 40, 50, 230, "value 只放数字或比率（如「3,000 万」「90%」），没有实数就给（测算）/（目标）估算，"
                                 "不要写「—」「（待填）」；label ≤12"),
    "roles": ("text", 65, 80, 230, "head ≤14；tag 可空"),
    "funnel": ("text", 40, 50, 280, "value 只放数量（如「300 条」），没有实数就按线索 / 成交目标给（测算）估算，不要写「（待填）」；"
                                    "label ≤10；比率、待填说明放进 text"),
    "distribution": ("note", 45, 60, 130, "value 是数值，没有实数就给（测算）估算；柱子 6–8 根，label 不超过 8 字的短名"
                                         "（如「军校」「科研单位」「Q1」），不要写（待填）——待填的说明写进 note"),
    "pairs": ("text", 45, 60, 240, "head 是问题 / 风险（≤16），text 是应对"),
    "table": ("每格", 15, 30, 250, "列名 ≤12；每行格数等于列数"),
}
THIN_CHARS = {lay: v[3] for lay, v in FULLNESS.items()}     # 单页正文低于这个字数就让撰写模型补写一次
DEFAULT_THIN_CHARS = 200                                     # 表里没有的版式名（理论上不会出现）


def fullness_text() -> str:
    """撰写提示词里的「各版式写多满」一段（由 FULLNESS 与 COUNT_TARGET 现生成）。
    每处字数给到上限的 95%：简单模型数字数偏松，照上限写多半会超出几字被平台截断，留一点余量句子才收得住。"""
    lines = ["【各版式写多满】（「上限」是契约的硬上限，一个字都不能超；「整页」= 标题 + kicker + 条目里的全部文字；"
             "不到「整页目标」的页会被打回补写）"]
    for lay, (fname, lo, hi, floor, note) in FULLNESS.items():
        s = (f"- {lay}：{COUNT_TARGET[lay]}，{fname} 每处写到 {lo}–{round(hi * 0.95)} 字"
             f"（上限 {hi}，不要超过），整页目标不少于 {floor} 字")
        lines.append(s + (f"；{note}" if note else ""))
    return "\n".join(lines)


def thin_floor(layout) -> int:
    return THIN_CHARS.get(str(layout or ""), DEFAULT_THIN_CHARS)

# 输入体量上限（提示词体积兜底，不是契约上限）
MAX_KB_ITEMS = 12
MAX_KB_CHARS = 500
MAX_ATTACH_CHARS = 6000
MAX_BRIEF_CHARS = 4000
MAX_BRIEF_CHARS_WRITE = 1500
PLAN_POINT_CLIP = 200            # 规划页每条要点事实进撰写提示词前的截断（与 schema.PLAN_POINT_MAX 同值）


# ============================ 页数预算 ============================

def _split(total: int, parts: int) -> list[int]:
    base, rem = divmod(total, parts)
    return [base + 1] * rem + [base] * (parts - rem)


def page_budget(pages_hint: int | None) -> dict:
    """把「用户要 N 页」换算成章数与各章内容页数。

    总页数 = 封面 1 + 摘要 1 + 目录 1 + 章节页（= 章数）+ 内容页 + 待填 0–1 + 收尾 1。
    - 没点名：4 章、内容页 10 页（各章 3 / 3 / 2 / 2），合计 18–19 页，落在契约的 14–20 页里。
    - 点名 N：在契约范围内（3–5 章、每章 2–5 页）尽量贴近 N——章数取让「章数 + 内容页 = N − 固定页」最接近
      每章 3.5 页的那个，内容页数随之确定并在各章间均分。
    - N 太小（<13）：按契约下限走（3 章 × 2 页，并省掉摘要页），最少 12 页；short=True 表示凑不到 N。
    返回 {"hint", "chapters", "content_pages", "split", "summary", "total", "short"}；total 不含待填页。"""
    if not pages_hint or int(pages_hint) <= 0:
        chapters, content, summary, hint = 4, 10, True, None
    else:
        hint = int(pages_hint)
        summary = hint >= 13
        s = hint - (5 if summary else 4)                 # 固定页：封面 / 摘要 / 目录 / 待填 / 收尾（无摘要时少 1）
        if s < 9:                                        # 3 章 × 2 页是契约下限
            chapters, content = 3, 6
        else:
            chapters = min((3, 4, 5), key=lambda c: (abs(s - 3.5 * c), c))
            content = min(max(s - chapters, 2 * chapters), 5 * chapters)
    total = (4 if summary else 3) + chapters + content
    return {"hint": hint, "chapters": chapters, "content_pages": content, "split": _split(content, chapters),
            "summary": summary, "total": total, "short": bool(hint and not total <= hint <= total + 2)}


def budget_text(budget: dict) -> str:
    """页数预算落成本篇的具体要求（给规划模型）。"""
    c, x, split = budget["chapters"], budget["content_pages"], " / ".join(map(str, budget["split"]))
    formula = f"总页数 = 封面 1 + 摘要 {1 if budget['summary'] else 0} + 目录 1 + 章节页 {c} + 内容页 {x} + 待填 0–1 + 收尾 1"
    if budget["hint"] and budget["short"]:
        if budget["hint"] < budget["total"]:
            return (f"用户要求约 {budget['hint']} 页。按上面的预算，至少 3 章、每章至少 2 页，加上封面、目录、章节页、收尾页，"
                    f"最少 12 页：本篇不要 summary，规划 {c} 章、各章内容页依次为 {split}，{formula} ≈ {budget['total']} 页，"
                    f"这是最接近用户要求的合规页数。")
        return (f"用户要求约 {budget['hint']} 页，超出契约上限（5 章 × 每章 5 页）：本篇按上限规划 {c} 章、各章内容页依次为 {split}，"
                f"{formula} ≈ {budget['total']} 页，宁精勿滥。")
    if budget["hint"]:
        return (f"用户要求 {budget['hint']} 页，以用户为准：本篇规划 {c} 章、各章内容页依次为 {split}，{formula} ≈ {budget['total']} 页。")
    return f"本篇规划 {c} 章、各章内容页依次为 {split}，{formula} ≈ {budget['total']} 页（在 14–20 页内）。"


# ============================ 输入整理 ============================

def kb_items(kb_extras) -> list[dict]:
    """主控给的检索片段（[{doc_title, page_no, content}…] 或 retrieve() 的 {"records": […]}）→ 进提示词的片段。"""
    recs = kb_extras.get("records") if isinstance(kb_extras, dict) else kb_extras
    out = []
    for r in recs or []:
        if not isinstance(r, dict):
            continue
        content = str(r.get("content") or "").strip()
        if content:
            out.append({"doc_title": str(r.get("doc_title") or "未命名文档"), "page_no": r.get("page_no") or "",
                        "content": content[:MAX_KB_CHARS]})
        if len(out) >= MAX_KB_ITEMS:
            break
    return out


def _kb_block(kb_extras) -> str:
    items = kb_items(kb_extras)
    if not items:
        return ""
    lines = ["【知识库片段】（只允许引用下面这些片段里的信息，引用时在要点前标〔知识库〕）"]
    for i, it in enumerate(items, 1):
        where = f"第 {it['page_no']} 页：" if it["page_no"] not in ("", None) else ""
        lines.append(f"[{i}]《{it['doc_title']}》{where}{it['content']}")
    return "\n".join(lines) + "\n\n"


def page_id(chapter_no: int, page_no: int) -> str:
    return f"P{chapter_no}.{page_no}"


def previous_outline(previous) -> tuple[str, dict[str, dict]]:
    """上一版规格 → (给规划模型看的提纲文本, {页编号: 这一页的规格 dict})。页编号形如 P2.3（第 2 章第 3 页）。"""
    d = previous if isinstance(previous, dict) else {}
    pages: dict[str, dict] = {}
    summary = d.get("summary") or {}
    closing = d.get("closing") or {}
    lines = [f"全书：{d.get('title') or ''}｜{d.get('subtitle') or ''}",
             f"摘要：{summary.get('headline') or ''}；要点：" + "；".join(
                 f"{p.get('title')}——{p.get('text')}" for p in (summary.get("points") or []) if isinstance(p, dict)),
             f"收尾：{closing.get('text') or ''}｜{closing.get('sub') or ''}",
             "待填：" + "；".join(d.get("todo") or []), "来源：" + "；".join(d.get("sources") or [])]
    for ci, ch in enumerate(d.get("chapters") or [], 1):
        if not isinstance(ch, dict):
            continue
        lines.append(f"C{ci} {ch.get('title') or ''} — {ch.get('tagline') or ''}")
        for pi, p in enumerate(ch.get("pages") or [], 1):
            if isinstance(p, dict):
                pages[page_id(ci, pi)] = p
                lines.append(f"  {page_id(ci, pi)} [{p.get('layout') or ''}] {p.get('title') or ''}")
    return "\n".join(lines), pages


# ============================ 版式表与 JSON 形状 ============================

_LAYOUT_ROW = {ln.split("|")[1].strip().strip("`"): ln for ln in LAYOUT_TABLE_MD.splitlines() if ln.startswith("| `")}


def layout_rows(layouts) -> str:
    """契约 §1.3 里这些版式对应的行（原文），保持契约顺序。"""
    want = [lay for lay in LAYOUTS if lay in set(layouts)]
    return "\n".join(["| `layout` | 用途 | 字段与上限 | 条数 |", "|---|---|---|---|"] + [_LAYOUT_ROW[lay] for lay in want])


def _field_shape(field) -> str:
    """条目里一个字段的占位：数字给 0，数组给 ["…"]，文字给 "…"（都不带英文双引号以外的说明）。"""
    T = _unwrap(field.annotation)
    if _is_number(_base(T)):
        return "0"
    return '["…"]' if get_origin(T) is list else '"…"'


def json_shape(layout: str) -> str:
    """一种版式的 JSON 形状（从严格模型的字段现生成；只示意结构，字段上限见契约表）。"""
    cls = PAGE_MODELS[layout]
    parts = [f'"layout": "{layout}"', '"title": "…"', '"kicker": "…"']
    for name, field in cls.model_fields.items():
        if name in ("layout", "title", "kicker", "notes"):
            continue
        T = _unwrap(field.annotation)
        if get_origin(T) is list:
            item = _unwrap(get_args(T)[0])
            if isinstance(item, type) and issubclass(item, BaseModel):
                inner = ", ".join(f'"{n}": {_field_shape(f)}' for n, f in item.model_fields.items())
                parts.append(f'"{name}": [{{{inner}}}]')
            elif get_origin(item) is list:
                cells = ", ".join(['"…"'] * (3 if layout == "compare" else 2))
                parts.append(f'"{name}": [[{cells}]]')
            else:
                parts.append(f'"{name}": ["…"]')
        elif _is_number(_base(T)):
            parts.append(f'"{name}": 0')
        else:
            parts.append(f'"{name}": "…"')
    parts.append('"notes": "…"')
    return "{" + ", ".join(parts) + "}"


# ============================ 规划 ============================

PLAN_SYSTEM = """你是资深方案总监兼演示文稿总编，负责把用户的一份需求规划成一份可直接成稿的演示大纲。你只做规划：定全书主张、分章、定每一页讲什么判断、用什么版式、依据哪些事实。每一页的正文由撰写模型照你的规划来写，所以规划必须具体到「这一页写哪几件事、数字从哪来」。

硬规则（违反任何一条，这份规划都会被平台打回重做）：
1. 只输出一个 JSON 对象（结构见用户消息），不要输出任何解释、前言或结语；不要用 Markdown 代码围栏以外的任何文字。字符串里不要出现英文双引号（引述用「」），不要换行，不要注释，不要尾逗号。
2. 版式 layout 只能是这 12 种之一：bullets、cards、steps、timeline、compare、composition、kpi、roles、funnel、distribution、pairs、table。整份演示至少用到 5 种版式（建议 6–8 种）；不要连续两页用同一种版式；bullets 与 cards 合计不超过内容页的一半；以数字为主的版式（composition、distribution、kpi）合计不超过内容页的三分之一——这类页天然字少，多了整份演示会显得单薄。
3. 数字只用三种来源：用户给的、所选知识库检索到的、由前两者推算的（推算要在页内写明算式，例：「单均 150 万 × 20 单 = 3000 万」）。没有依据的数字写成目标并标「（目标）」或「（测算）」，同时登记到 todo；不编造来源、不引用联网信息（平台离线）。composition、distribution、kpi、funnel 这四种数字版式只在有数可画时用（用户 / 知识库给了数，或能按算式推出标了（测算）/（目标）的估算）；整页只有（待填）的不要用数字版式，改用 bullets / steps / pairs。funnel 只用于逐级收窄的数量漏斗（线索 → 商机 → 方案 → 成交），步骤、阶段、攻击链用 steps 或 timeline。
4. 每页只讲一个判断；页标题是结论式的一句话（不超过 30 字，尽量带数字或主张），不是栏目名；全部页标题连起来读就是一份提纲。
5. 每页都给 notes：一句讲者提示（这页怎么讲、强调什么，不超过 40 字），撰写阶段会据此扩写成讲者备注。
6. 封面、结论摘要页、目录、章节页、「需要你补充的数据」页、收尾页由平台自动生成，不要在 chapters[].pages 里写它们，也不要给它们留位置。"""

PLAN_SKELETON = """{"version": 1, "kind": "pptx",
 "title": "全书标题（≤24 字）",
 "subtitle": "副标题（≤40 字）",
 "meta": {"presenter": "汇报人（≤24 字；用户说了自己的身份就用上，如「销售负责人」；没说就留空）", "date": "YYYY 年 M 月", "org": "单位（≤24 字；用户说了就用上，没说就留空）"},
 "summary": {"headline": "一句结论（≤30 字）", "points": [
   {"title": "要点名（≤16 字）", "text": "一句话说明（≤60 字）"},
   {"title": "…", "text": "…"}, {"title": "…", "text": "…"}]},
 "chapters": [{"title": "章名（≤12 字，不带序号）", "tagline": "这一章的一句话（≤30 字）", "pages": [
   {"layout": "timeline", "title": "结论式页标题（≤30 字）", "kicker": "这页在看什么（≤24 字）",
    "points": ["〔用户〕一条事实或判断", "〔算式〕单均 150 万 × 20 单 = 3000 万（测算）", "〔待填〕2026 年各产品线完成额"],
    "todo": ["需要用户补填的数据（≤40 字）"], "notes": "一句讲者提示（≤40 字）"}]}],
 "closing": {"text": "一句主张（≤24 字）", "sub": "一行补充（≤40 字）"},
 "todo": ["全篇需要用户补填的数据（每条 ≤40 字，不超过 10 条；同一件事只写一条，写得全一点）"],
 "sources": ["依据来源（每条 ≤40 字，不超过 10 条）"]}"""

REPLAN_RULES = """【重出规则】（按用户意见在上一版基础上重出）
- 只改意见涉及的章 / 页，以及为满足意见必须跟着改的地方；其余内容沿用上一版，不要顺手重写。
- 沿用的页：在规划里只写 {"layout": "上一版这一页的版式", "title": "上一版这一页的标题", "keep": "它的页编号"}，不要写 points。
- 要改写的页、新增的页：照常写 layout、title、kicker、points、notes 等完整规划，不要写 keep。
- 上一版的 title / subtitle / meta / summary / closing / todo / sources 没被意见提及时原样照抄。
- 页数预算仍要满足（章数、每章页数）；意见没有提页数时，总页数尽量与上一版持平。"""


def plan_messages(brief: str, *, kb_extras=None, attach_text=None, previous=None, feedback=None,
                  pages_hint: int | None = None, today: str = "") -> list[dict]:
    """规划提示词（复杂模型）。输出：规划 JSON（DeckPlan 的结构，每页只写 layout / title / kicker / points /
    todo / notes；按意见重出时另有 keep）。"""
    budget = page_budget(pages_hint)
    blocks = ["【任务】把下面的需求规划成一份演示文稿，输出规划 JSON。",
              f"【用户需求】\n{(brief or '').strip()[:MAX_BRIEF_CHARS]}"]
    kb = _kb_block(kb_extras)
    if kb:
        blocks.append(kb.rstrip())
    if attach_text and str(attach_text).strip():
        blocks.append(f"【附件文字】（用户随需求给的文字材料）\n{str(attach_text).strip()[:MAX_ATTACH_CHARS]}")
    outline, _pages = previous_outline(previous)
    if outline and feedback:
        blocks.append(f"【上一版规格】（页编号 P章.页，供下方 keep 引用）\n{outline}\n\n【用户意见】\n{str(feedback).strip()}")
    blocks.append(f"【页数预算】\n{PAGE_BUDGET_MD}\n{budget_text(budget)}\n"
                  f"chapters {budget['chapters']} 章；每章 2–5 页（内容页）。")
    blocks.append(f"【顶层字段与上限】\n{TOP_FIELDS_MD}")
    blocks.append(f"【页面公共字段】\n{PAGE_FIELDS_MD}")
    blocks.append(f"【12 种内容版式】\n{LAYOUT_TABLE_MD}")
    blocks.append(f"【内容口径】\n{CONTENT_RULES_MD}")
    blocks.append(
        "【输出结构】一个 JSON 对象，字段与上限照上面的表；其中 chapters[].pages 的每一页只写下面这些键：\n"
        "- layout：这页用的版式（12 种之一）\n"
        "- title：结论式页标题（≤30 字）\n"
        "- kicker：标题下的小字副题，这页在看什么（≤24 字）\n"
        "- points：这页要写的事实 / 判断 / 数字，3–6 条，每条一句、不超过 40 字；写明来源："
        "〔用户〕…／〔知识库〕…／〔算式〕单均 150 万 × 20 单 = 3000 万（测算）／〔待填〕2026 年各产品线完成额\n"
        "- todo：这页用到的、需要用户补填的数据（每条 ≤40 字；没有就给 []）\n"
        "- notes：一句讲者提示（≤40 字）\n"
        "- keep：只在按意见重出、沿用上一版某页时才写（见重出规则）")
    blocks.append(f"【骨架】（只示意结构；「…」处填内容；chapters 的 pages 只写内容页）\n{PLAN_SKELETON}")
    if outline and feedback:
        blocks.append(REPLAN_RULES)
    if today:
        blocks.append(f"【今天】{today}；meta.date 没有更合适的信息就写「{today}」。")
    return [{"role": "system", "content": PLAN_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}]


def plan_fix_messages(user_prompt: str, bad_plan, errors: list[str]) -> list[dict]:
    """规划没通过校验：带着错误清单让规划模型修一次（输出修正后的完整规划）。"""
    head = ("你上一稿规划没有通过平台校验。下面是错误清单和上一稿，请逐条修正后输出完整的规划 JSON"
            "（全量输出，不是只输出改动的部分）。仍然只输出 JSON。")
    try:
        bad = json.dumps(bad_plan, ensure_ascii=False)
    except (TypeError, ValueError):
        bad = str(bad_plan)
    errs = "\n".join(f"- {e}" for e in errors) or "- （平台没有给出具体条目）"
    user = f"{head}\n\n【错误清单】\n{errs}\n\n【上一稿】\n{bad[:16000]}\n\n【原始要求】\n{user_prompt}"
    return [{"role": "system", "content": PLAN_SYSTEM}, {"role": "user", "content": user}]


# ============================ 撰写 ============================

WRITE_SYSTEM = """你是演示文稿撰稿人，负责把规划好的一章写成可以直接排版的页面。平台已经定好每一页的版式、标题和要写的事实；你的工作是把每一页的字段按版式填满、填准。

硬规则：
1. 只输出一个 JSON 对象：{"pages": [第 1 页, 第 2 页, …]}。页数、顺序、每页的 layout 和 title 必须与规划完全一致：不要增删页、不要改版式、不要改写标题。不要输出任何解释文字；字符串里不要出现英文双引号（引述用「」），不要换行，不要用 Markdown 符号。
2. 每个字段都不超过上限，宁可在句末收住；除字段表里列出的键以外不要加别的键。
3. 写满：按用户消息里的【各版式写多满】把长字段写到上限的 80–95%（宁可略短、句末收住，不要超过上限——超了会被平台截断），条数取每页规划的「建议条数」；每页正文（标题 + kicker + 条目里的全部文字）要到该版式的「整页目标」，不到会被打回补写。
4. 内容只来自规划里的事实和用户需求：把事实扩写成完整、具体、讲得出口的句子，补足背景、做法、依据；数字、来源、算式和「（目标）」「（测算）」标记原样保留。不要新增规划里没有的数字，不要编造来源、案例或政策名称。〔用户〕〔知识库〕〔算式〕〔待填〕这类方括号标注只是规划里的来源记号，不要写进页面文字。
5. bullets 只能是两种写法之一：head 是小标题（≤16 字）+ points 2–3 条（每条 30–40 字）；或 head 是一句完整的话（≤60 字）+ points 留空 []。不要只给小标题不给 points。
6. 每页都写 notes（讲者备注 60–200 字）：在规划给的讲者提示基础上扩写——这页怎么讲、强调什么、和上一页怎么衔接；不要照抄页面上的文字。
7. timeline 按时间先后排列；funnel 自上而下逐级收窄；compare 的第一个列名是维度列，其后是要对比的两方；table 每行格数等于列数。"""


def _clip(s, n: int) -> str:
    return str(s or "").strip()[:n]


def write_messages(chapter_plan: dict, *, deck_title: str, indexes=None) -> list[dict]:
    """撰写提示词（简单模型）。chapter_plan 是规划里的一章（title / tagline / pages），可以带上下文键：
    index（第几章）、total（共几章）、outline（各章标题 [(序号, 标题)]）、brief（用户需求原文）、deck_subtitle。
    indexes = 这一轮要写的页（章内序号，从 1 起）；不给 = 全部不是沿用页的页。输出：{"pages": […]}。"""
    cp = chapter_plan if isinstance(chapter_plan, dict) else {}
    pages = [p for p in (cp.get("pages") or []) if isinstance(p, dict)]
    want = [i for i in range(1, len(pages) + 1) if not pages[i - 1].get("keep_page")]
    if indexes:
        want = [i for i in want if i in set(indexes)]
    layouts = [str(pages[i - 1].get("layout") or "") for i in want]
    blocks = [f"【全书】《{deck_title}》" + (f"　{cp.get('deck_subtitle')}" if cp.get("deck_subtitle") else "")]
    if cp.get("outline"):
        lines = []
        for item in cp["outline"]:
            no, title = (item if isinstance(item, (tuple, list)) else (None, item))
            mark = "（现在写这一章）" if no == cp.get("index") else ""
            lines.append(f"{no}. {title}{mark}" if no else f"- {title}")
        blocks.append("【全书各章】\n" + "\n".join(lines))
    if cp.get("brief"):
        blocks.append(f"【用户需求】\n{_clip(cp['brief'], MAX_BRIEF_CHARS_WRITE)}")
    head = f"第 {cp['index']} 章：" if cp.get("index") else ""
    blocks.append(f"【本章】{head}{cp.get('title') or ''}——{cp.get('tagline') or ''}")
    plans = []
    for k, i in enumerate(want, 1):
        p = pages[i - 1]
        pts = [_clip(x, PLAN_POINT_CLIP) for x in (p.get("points") or []) if str(x or "").strip()]
        todo = [str(x) for x in (p.get("todo") or []) if str(x or "").strip()]
        lines = [f"第 {k} 页｜版式 {p.get('layout')}｜全书第 {cp.get('index') or '?'} 章第 {i} 页",
                 f"标题：{p.get('title') or ''}",
                 f"副题：{p.get('kicker') or '（自己拟一句：这页在看什么，≤24 字）'}",
                 "要写的事实："] + [f"- {x}" for x in pts]
        if todo:
            lines.append("需要用户补填的数据（在页面里用「（待填）」标出，不要替用户编）： " + "；".join(todo))
        lines.append(f"建议条数：{COUNT_TARGET.get(str(p.get('layout')), '按字段表的条数范围取中上段')}"
                     f"｜整页正文目标：不少于 {thin_floor(p.get('layout'))} 字")
        if p.get("notes"):
            lines.append(f"讲者提示（据此扩写 notes）：{p.get('notes')}")
        plans.append("\n".join(lines))
    blocks.append(f"【本章页面规划】（共 {len(want)} 页；按这个顺序输出）\n" + "\n\n".join(plans))
    blocks.append(f"【页面公共字段（每页都有）】\n{PAGE_FIELDS_MD}")
    blocks.append(f"【本章用到的版式：字段与上限】\n{layout_rows(layouts)}")
    blocks.append(fullness_text())
    shapes = "\n".join(f"{lay}: {json_shape(lay)}" for lay in dict.fromkeys(layouts))
    blocks.append(f"【每种版式的 JSON 形状】（只示意结构；条数与字数按硬规则写足；「…」处填内容）\n{shapes}")
    blocks.append(f"【输出】一个 JSON 对象：{{\"pages\": [ … ]}}，pages 里依次是上面 {len(want)} 页，页数相同。")
    return [{"role": "system", "content": WRITE_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}]


def write_fix_messages(chapter_plan: dict, *, deck_title: str, fails: list[dict]) -> list[dict]:
    """撰写稿没通过校验 / 太薄：只重写有问题的页（fails 每项 {"index": 章内序号, "errors": […], "raw": 上一稿, "thin": 字数}），
    按同样的顺序输出 {"pages": […]}。"""
    cp = chapter_plan if isinstance(chapter_plan, dict) else {}
    pages = [p for p in (cp.get("pages") or []) if isinstance(p, dict)]
    layouts, lines = [], []
    for k, f in enumerate(fails, 1):
        i = int(f.get("index") or 0)
        p = pages[i - 1] if 1 <= i <= len(pages) else {}
        layouts.append(str(p.get("layout") or ""))
        raw = f.get("raw")
        if isinstance(raw, (dict, list)):
            raw_txt = json.dumps(raw, ensure_ascii=False)
        else:
            raw_txt = str(raw) if raw else "（没有输出这一页）"
        lines.append(f"第 {k} 页｜版式 {p.get('layout')}｜全书第 {cp.get('index') or '?'} 章第 {i} 页\n"
                     f"标题：{p.get('title') or ''}\n"
                     f"上一稿：{raw_txt[:4000]}\n"
                     "问题：\n" + "\n".join(f"- {e}" for e in (f.get('errors') or ["（无）"])))
    blocks = [f"【全书】《{deck_title}》" + (f"　{cp.get('deck_subtitle')}" if cp.get("deck_subtitle") else ""),
              f"【本章】第 {cp.get('index') or ''} 章：{cp.get('title') or ''}——{cp.get('tagline') or ''}",
              "【没通过平台校验的页面】（共 " + str(len(fails)) + " 页）\n\n" + "\n\n".join(lines),
              "【要求】只重写上面列出的页面，按同样的顺序输出；每页的版式、标题与规划保持一致，问题逐条解决："
              "字段超限的删到上限内，条数不足的补足，行列数对不上的对齐，太薄的按【各版式写多满】写满"
              "（只补文字：条目取足建议条数、长字段写到上限的 80–95%、不要超；不改标题和版式），"
              "数字版式的 value 写成正数（没有实数就按规划给（测算）/（目标）估算）。",
              f"【页面公共字段（每页都有）】\n{PAGE_FIELDS_MD}",
              f"【这些版式的字段与上限】\n{layout_rows(layouts)}",
              fullness_text(),
              "【输出】一个 JSON 对象：{\"pages\": [ … ]}，pages 里依次是上面列出的页面。"]
    return [{"role": "system", "content": WRITE_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}]
