# -*- coding: utf-8 -*-
"""文档（docx / pdf）与表格（xlsx）出稿流水线的提示词：规划（复杂模型）、按部分撰写（简单模型）与各自的修复轮。

与 prompts.py（演示）同一套原则：把契约 docs/docgen-spec.md §2 / §3 的字段表原文附进提示词，模型照表写字段，
平台照同一张表校修；只输出 JSON；规划模型定「写什么」，撰写模型定「写多满」。
- 文档：规划给平铺的标题列表（level / heading / points / target_chars）；撰写按一级标题分部分写（一个一级标题连同
  它的二、三级是一次调用），输出 {"sections": [{"level", "heading", "blocks": […]}]}。
- 表格：规划给工作簿设计（表 / 列 / 行要求 / 公式模板 / 合计 / 图表）；撰写按表只填数据，输出 {"rows": […]}；
  公式由平台按规划逐行套用。
篇幅预算（doc_budget）：没点名时全文正文 5000–8000 字、一级标题 6–9 个；用户点名的以用户为准。"""
from __future__ import annotations

import json
import re

from .prompts import MAX_ATTACH_CHARS, MAX_BRIEF_CHARS, _kb_block

# ============================ 文档 ============================

DOC_TOP_FIELDS_MD = """| 字段 | 必填 | 上限 | 说明 |
|---|---|---|---|
| `title` | 是 | 60 字 | 文档标题（封面与文件名）；写成规范的产品 / 方案名称，不写「关于……的通知」以外的客套 |
| `subtitle` | 否 | 80 字 | 副标题（一句话说明范围或口径） |
| `meta.*` | 否 | 各 30 字 | author 编制人 / org 单位 / date 日期（YYYY 年 M 月）；用户说了身份、单位就用上，没说留空 |
| `style` | 否 | — | 文体：`report` 商务报告 / `gov` 公文 / `plan` 方案书（默认 report） |
| `summary` | 否 | headline 80 字；points 3–6 条、每条 ≤120 字 | 「内容摘要」页：一句总判断 + 几条要点（结论先行） |
| `sections` | 是 | 4–40 个标题 | **平铺**的标题列表，按出现顺序；层级写在 `level`（1 / 2 / 3）里，不要嵌套 |
| `sections[].level` | 是 | 1–3 | 第一个标题必须是 1；后面只能是与前一个相同或大 1 的层级（不能从 1 直接跳到 3） |
| `sections[].heading` | 是 | 40 字 | 标题文字，**不带序号**（平台自己排「一、」「（一）」「1.」） |
| `sections[].target_chars` | 一级标题必填 | 300–3000 | 这一级标题（连同它下面的二、三级）正文的目标字数 |
| `sections[].points` | 是 | 3–8 条，每条 ≤40 字 | 这一部分要写的事实 / 判断 / 数字 / 要放的内容块 |
| `sections[].todo` | 否 | 每条 ≤40 字 | 这一部分用到的、需要用户补填的数据（没有就不写） |
| `todo` | 否 | 20 条，每条 ≤60 字 | 全篇需要用户补填的数据（同一件事只写一条） |
| `sources` | 否 | 12 条，每条 ≤60 字 | 依据来源（用户材料 / 知识库文档名 / 推算） |"""

DOC_BLOCK_TABLE_MD = """| `type` | 用途 | 字段与上限 | 条数 |
|---|---|---|---|
| `para` | 正文段落 | `text` ≤800 字（一个自然段，不换行） | — |
| `bullets` | 无序要点 | `items: [≤200 字]` | 2–8 |
| `numbered` | 有序步骤 / 措施 | `items: [≤200 字]`（平台排「1. 2. 3.」） | 2–8 |
| `table` | 表格 | `caption` ≤60 字；`columns: [≤30 字]`；`rows: [[≤80 字 × 列数]]`；`note` ≤120 字（口径 / 来源） | 2–8 列，1–15 行 |
| `callout` | 提示框 | `kind` ∈ `note` 提示 / `key` 要点 / `warn` 注意 / `tip` 做法；`title` ≤30 字；`text` ≤200 字 | — |
| `kpi` | 指标卡 | `items: [{ value ≤14（如「6,000 万」）, label ≤20, text ≤60 }]` | 2–4 |"""

DOC_CONTENT_RULES_MD = """- 数字只用三种来源：用户给的、所选知识库检索到的、由前两者推算的（推算要在正文里写明算式，例：「单均 150 万 × 20 单 = 3000 万（测算）」）。没有依据的数字写成目标并标「（目标）」或「（测算）」，同时登记到 `todo`；**不编造来源、不引用联网信息**（平台离线）。
- 同一个指标全篇只用一种写法（「3,000 万」不再写成「3000 万」「0.3 亿」）；每个数字只在一处定义，别处引用。
- **不留空占位**：拿不到的数字在原位写「（待填）」并在 `todo` 登记一条；不写「____」「××」「XX」。
- 每个自然段 80–300 字、写完整的句子；先给判断再给依据和做法；正文里不用 Markdown 记号、不用英文双引号（引述用「」）、不用表情符号。
- 一份完整的规划 / 方案 / 报告至少 2 张表（写明表名、列、要比较的行）、1 个提示框（放最关键的一句话结论或注意事项）、1 组指标卡（有数可写时）。在规划里用「【表】表名：列…；行…」「【提示框】……」「【指标卡】……」标在某一部分的 points 里。"""

DOC_PLAN_SYSTEM = """你是资深文稿总编，负责把用户的一份需求规划成一份可直接成稿的文档大纲（Word 文档或 PDF 文档）。你只做规划：定题目、各级标题、每一部分写什么判断与事实、在哪里放表格 / 提示框 / 指标卡、每一部分的字数目标。正文由撰写模型照你的规划来写，所以规划必须具体到「这一部分写哪几件事、数字从哪来」。

硬规则（违反任何一条，这份规划都会被平台打回重做）：
1. 只输出一个 JSON 对象（结构见用户消息），不要输出任何解释、前言或结语；不要用 Markdown 代码围栏以外的任何文字。字符串里不要出现英文双引号（引述用「」），不要换行，不要注释，不要尾逗号。
2. sections 是**平铺**的标题列表，按文档里出现的顺序排列；每个标题用 level 表示层级（1 一级 / 2 二级 / 3 三级），不要把下级标题嵌套到上级标题里面。第一个标题 level = 1；之后每个标题的 level 只能等于前一个或比前一个大 1；heading 只写标题文字，不带「一、」「（一）」「1.」这些序号（平台自己排）。结构要匀称：每个一级标题下面 2–4 个二级标题，二级下面只在确有必要时分三级（全文三级标题不超过二级标题数的一半），不要出现只有一个下级标题的上级标题。
3. 每个 level = 1 的标题都要给 target_chars（这一部分正文的目标字数，包含它下面的二、三级），各部分合计贴近用户消息里的篇幅预算。每个标题都给 points：这一部分要写的事实 / 判断 / 数字 / 要放的内容块，3–8 条，每条一句、不超过 40 字；写明来源：〔用户〕…／〔知识库〕…／〔算式〕单均 150 万 × 20 单 = 3000 万（测算）／〔待填〕2026 年各产品线完成额。
4. 页标题连起来读就是一份提纲：每个标题是一个有内容的主题词或判断（如「目标测算」「人员配置与分工」「军校客户的准入门槛」），不写「其他」「相关内容」「结语」这类空标题；全文不出现重复的标题。
5. 封面、目录、「内容摘要」页、文末「待填事项」由平台自动生成，不要在 sections 里给它们留位置；摘要写在顶层 summary 里。
6. 文体：style 取 report（商务报告：结论先行、分点陈述、数据说话）、gov（公文：规范用语、庄重简洁）、plan（方案书：目标—举措—保障）之一；用户点名了文体、文种（通知 / 方案 / 总结 / 规划 / 报告……）按用户的来。"""

DOC_PLAN_SKELETON = """{"version": 1, "kind": "docx",
 "title": "文档标题（≤60 字）",
 "subtitle": "副标题（≤80 字，可留空）",
 "meta": {"author": "编制人（≤30 字；用户说了自己的身份就用上，没说留空）", "org": "单位（≤30 字；没说留空）", "date": "YYYY 年 M 月"},
 "style": "report",
 "summary": {"headline": "一句总判断（≤80 字）", "points": ["要点一（≤120 字）", "要点二", "要点三"]},
 "sections": [
   {"level": 1, "heading": "一级标题（≤40 字，不带序号）", "target_chars": 900,
    "points": ["〔用户〕一条事实或判断", "〔算式〕单均 150 万 × 20 单 = 3000 万（测算）", "【表】表名：列 A、列 B、列 C；行……", "【提示框】这一部分最关键的一句话"],
    "todo": ["需要用户补填的数据（≤40 字；没有就不写这个键）"]},
   {"level": 2, "heading": "二级标题", "points": ["〔用户〕要写的事实", "〔知识库〕检索到的依据"]},
   {"level": 2, "heading": "二级标题", "points": ["〔待填〕需要用户补的数据", "【指标卡】全年目标 / 同比 / 人数"]},
   {"level": 1, "heading": "一级标题", "target_chars": 800, "points": ["……"]},
   {"level": 2, "heading": "二级标题", "points": ["……"]}],
 "todo": ["全篇需要用户补填的数据（每条 ≤60 字，不超过 20 条；同一件事只写一条）"],
 "sources": ["依据来源（每条 ≤60 字，不超过 12 条）"]}"""

DOC_REPLAN_RULES = """【重出规则】（按用户意见在上一版基础上重出）
- 只改意见涉及的部分，以及为满足意见必须跟着改的地方；其余部分沿用上一版，不要顺手重写。
- 沿用的一级标题：在规划里只写 {"level": 1, "heading": "上一版这个一级标题的标题", "target_chars": 上一版的字数目标, "keep": "S<它的序号>"}，不要写 points，也不要再写它下面的二、三级标题（平台整节照搬）。
- 要改写的部分、新增的部分：照常写完整的规划（一级标题连同它下面的二、三级）。意见没有提篇幅时，各部分的字数目标尽量与上一版持平。
- 上一版的 title / subtitle / meta / style / summary / todo / sources 没被意见提及时原样照抄。"""

WRITE_DOC_SYSTEM = """你是文稿撰稿人，负责把规划好的一部分内容写成可以直接排版的正文。平台已经定好每一个标题、它的层级、要写的事实和字数目标；你的工作是把每个标题下面的内容块写出来、写足、写准。

硬规则：
1. 只输出一个 JSON 对象：{"sections": [{"level": 1, "heading": "…", "blocks": [ … ]}, …]}。标题的数量、顺序、level 必须与规划完全一致，heading 照抄规划里的标题文字（不带序号）；不要增删标题、不要改写标题。不要输出任何解释文字；字符串里不要出现英文双引号（引述用「」），不要换行，不要用 Markdown 符号和表情符号。
2. blocks 是排在这个标题下的内容块数组，按顺序；每个块的 type 只能是 para / bullets / numbered / table / callout / kpi 之一，字段照【内容块】表，每个字段都不超过上限，除表里列出的键以外不要加别的键。每个标题至少 1 个内容块（下面直接跟更小的标题时可以是空数组）。
3. 写足：用户消息里给了这一部分的正文目标字数（±20%）。「正文」= 这一部分所有内容块里的文字；每个自然段（para）80–300 字，写成完整、具体、能直接用的句子；要点条目 40–200 字；不要只给小标题或一句话。
4. 内容只来自规划里的事实和用户需求：把事实扩写成有判断、有依据、有做法的正文，补足背景、口径、步骤；数字、来源、算式和「（目标）」「（测算）」「（待填）」标记原样保留。不要新增规划里没有的数字，不要编造来源、案例、政策名称或人名。〔用户〕〔知识库〕〔算式〕〔待填〕这类方括号标注只是规划里的来源记号，不要写进正文。
5. 不留空占位（不要写「____」「××」）；规划里标〔待填〕的数字，正文里写「（待填）」。
6. 规划里标了【表】的地方要写出 table 块：columns 2–8 列、rows 1–15 行，每行格数等于列数，每格不超过 60 字，数字列右对齐由平台处理；【提示框】写成 callout 块（kind 按含义选，text 一两句话）；【指标卡】写成 kpi 块（2–4 张，value 只放数字或比率，没有实数就写（测算）/（目标）估算，不要写「—」）。
7. 文体按用户消息里的【文体】来；全文用同一种口吻，不写「综上所述本节简要介绍」之类的话，不在正文里说「本文档」「本章将」。"""


def _clip(s, n: int) -> str:
    return str(s or "").strip()[:n]


_CN = "一二三四五六七八九十"


def cn_no(n: int) -> str:
    """1–99 → 中文数字（一、十二、二十三）。"""
    if n <= 10:
        return _CN[n - 1]
    if n < 20:
        return "十" + _CN[n - 11]
    t, o = divmod(n, 10)
    return _CN[t - 1] + "十" + (_CN[o - 1] if o else "")


def numbered(level: int, heading: str, n1: int, n2: int, n3: int) -> str:
    """标题按平台口径排号：一级「一、」、二级「（一）」、三级「1.」——只给提示词与摘要用，成稿规格里不带序号。"""
    if level == 1:
        return f"{cn_no(n1)}、{heading}"
    if level == 2:
        return f"（{cn_no(n2)}）{heading}"
    return f"{n3}. {heading}"


def outline_lines(sections: list[dict]) -> list[str]:
    """平铺的标题列表 → 带序号的大纲行（缩进表示层级）。"""
    n1 = n2 = n3 = 0
    out = []
    for s in sections:
        lv = int(s.get("level") or 1)
        if lv == 1:
            n1, n2, n3 = n1 + 1, 0, 0
        elif lv == 2:
            n2, n3 = n2 + 1, 0
        else:
            n3 += 1
        out.append(("    " * (lv - 1)) + numbered(lv, str(s.get("heading") or ""), n1, n2, n3))
    return out


# ============================ 篇幅预算 ============================

_TOTAL_RE = re.compile(r"(\d{1,2}(?:\.\d)?)\s*万字|(\d{1,2})\s*千(?:多)?字|(\d{3,5})\s*字")
# 说的是局部而非全篇的篇幅（「每段 200 字」「每个章节不超过 1500 字」「摘要 300 字以内」）：不算全文篇幅
_PART_RE = re.compile(r"(?:每|各)[段条页个章节部分行张块句项]{0,3}\s*[:：]?\s*(?:不超过|不多于|约|大约|控制在|写)?\s*"
                      r"\d{1,5}(?:\s*[到至\-—~～]\s*\d{1,5})?\s*字|摘要\s*[:：]?\s*\d{1,5}\s*字")
_CN_DIGIT = {c: i for i, c in enumerate("零一二三四五六七八九")}
_CN_DIGIT["两"] = 2
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}
_CN_CHARS = "零一二两三四五六七八九十百千"
_CN_WAN_RE = re.compile(rf"([{_CN_CHARS}]{{1,4}})\s*万\s*([{_CN_CHARS}]{{1,4}})?\s*字")
_CN_QIAN_RE = re.compile(rf"([{_CN_CHARS}]{{1,4}})\s*千\s*([{_CN_CHARS}]{{1,4}})?\s*字")
DEFAULT_TOTAL = 6000
TOTAL_RANGE = (1500, 15000)
SHORT_KW = ("简短", "写短", "短一些", "简明", "一页纸", "简要", "精简", "不要太长")
LONG_KW = ("写详细", "详细", "尽量长", "越详细", "充分展开", "长文", "写长", "扩写")


def _cn_int(s: str) -> int:
    """中文数字（一到九千九百九十九：「五」「十二」「三千五百」）→ 整数；认不出返回 0。"""
    total, cur, seen = 0, 0, False
    for ch in s:
        if ch in _CN_DIGIT:
            cur, seen = _CN_DIGIT[ch], True
        elif ch in _CN_UNIT:
            total, cur, seen = total + (cur or 1) * _CN_UNIT[ch], 0, True
        else:
            return 0
    return total + cur if seen else 0


def _hinted_total(q: str) -> int:
    """需求原话里点名的全篇字数（0 = 没点名）：「3000 字」「不少于 3000 字」「1.5 万字」「三千五百字」都认。"""
    q = _PART_RE.sub("", q)
    m = _TOTAL_RE.search(q)
    if m:
        if m.group(1):
            return int(round(float(m.group(1)) * 10000))
        if m.group(2):
            return int(m.group(2)) * 1000
        return int(m.group(3))
    m = _CN_WAN_RE.search(q) or _CN_QIAN_RE.search(q)
    if m:
        unit = 10000 if "万" in m.group(0) else 1000
        head = _cn_int(m.group(1)) * unit
        return head + min(_cn_int(m.group(2) or ""), unit - 1) if head else 0
    return 0


def doc_budget(brief: str) -> dict:
    """需求原话 → 篇幅预算 {"total", "sections", "per": [各部分目标字数], "hint"}。
    没点名：全文正文 6000 字、7 个一级标题（各约 850 字）；点名「不少于 / 大约 N 字」以 N 为准（1500–15000）；
    「写详细 / 写短一些」在默认上下浮动；一级标题数按每部分 700–1000 字切。"""
    q = str(brief or "")
    hint = _hinted_total(q)
    total = hint or (8000 if any(k in q for k in LONG_KW) else 3500 if any(k in q for k in SHORT_KW) else DEFAULT_TOTAL)
    total = max(TOTAL_RANGE[0], min(TOTAL_RANGE[1], total))
    sections = max(3, min(12, round(total / 850)))
    base = max(300, int(round(total / sections / 50.0)) * 50)          # 各部分目标取整到 50 字，读起来像人定的
    return {"total": total, "sections": sections, "per": [base] * sections, "hint": hint,
            "short": total < 4500, "long": total > DEFAULT_TOTAL}


def budget_text(b: dict) -> str:
    per = " / ".join(str(x) for x in b["per"])
    how = (f"用户点名了篇幅（约 {b['hint']} 字）" if b["hint"] else
           "用户要求写详细" if b["long"] and not b["hint"] else "用户要求简短" if b["short"] else "用户没有点名篇幅")
    return (f"{how}：全文正文约 {b['total']} 字，分 {b['sections']} 个一级标题，各一部分的目标字数依次约为 {per}"
            f"（写在 target_chars 里，可按内容轻重上下浮动一成）。")


# ============================ 规划 ============================

def previous_doc_outline(previous) -> tuple[str, list[dict]]:
    """上一版文档规格 → (给规划模型看的提纲文本, 按一级标题分组的列表)。S 序号 = 一级标题的序号。"""
    from .schema_doc import doc_stats, top_groups
    d = previous if isinstance(previous, dict) else {}
    groups = top_groups(d)
    if not groups:
        return "", []
    st = doc_stats(d)
    lines = [f"题目：{d.get('title') or ''}｜副标题：{d.get('subtitle') or ''}",
             f"全文 {st['words']} 字、{st['sections']} 个一级标题、{st['tables']} 张表",
             f"摘要：{(d.get('summary') or {}).get('headline') or ''}", "待填：" + "；".join(d.get("todo") or [])]
    for g in groups:
        lines.append(f"S{g['index']}（{g['chars']} 字 / 目标 {g['target'] or '-'}）")
        lines += ["    " + x for x in outline_lines(g["sections"])]
    return "\n".join(lines), groups


def plan_doc_messages(brief: str, *, kind: str = "docx", kb_extras=None, attach_text=None, previous=None, feedback=None,
                      today: str = "") -> list[dict]:
    """文档规划提示词（复杂模型）。输出：规划 JSON（DocPlan 的 dict 形态）。kind = docx / pdf。"""
    budget = doc_budget(brief)
    blocks = [f"【任务】把下面的需求规划成一份{'PDF 文档' if kind == 'pdf' else 'Word 文档'}的大纲，输出规划 JSON。",
              f"【用户需求】\n{_clip(brief, MAX_BRIEF_CHARS)}"]
    kb = _kb_block(kb_extras)
    if kb:
        blocks.append(kb.rstrip())
    if attach_text and str(attach_text).strip():
        blocks.append(f"【附件文字】（用户随需求给的文字材料）\n{str(attach_text).strip()[:MAX_ATTACH_CHARS]}")
    outline, _groups = previous_doc_outline(previous)
    if outline and feedback:
        blocks.append(f"【上一版规格】（S 序号 = 一级标题的序号，供下方 keep 引用）\n{outline}\n\n【用户意见】\n{str(feedback).strip()}")
    blocks.append(f"【篇幅预算】\n{budget_text(budget)}\n全文正文 = 各一级标题正文之和；表格、要点条目的字数都算在内。")
    blocks.append(f"【顶层字段与上限】\n{DOC_TOP_FIELDS_MD}")
    blocks.append(f"【内容块（正文由撰写模型写，规划里只需用【表】【提示框】【指标卡】标出放在哪里）】\n{DOC_BLOCK_TABLE_MD}")
    blocks.append(f"【内容口径】\n{DOC_CONTENT_RULES_MD}")
    blocks.append(
        "【输出结构】一个 JSON 对象，字段与上限照上面的表；其中 sections 平铺，每个标题只写下面这些键：\n"
        "- level：1 / 2 / 3\n"
        "- heading：标题文字（≤40 字，不带序号）\n"
        "- target_chars：仅 level = 1 的标题写（这一部分的正文目标字数）\n"
        "- points：3–8 条，每条一句、不超过 40 字，带来源记号：〔用户〕…／〔知识库〕…／〔算式〕…（测算）／〔待填〕…；"
        "要放表格 / 提示框 / 指标卡的地方用【表】【提示框】【指标卡】起头写一条\n"
        "- todo：这一部分用到的待填数据（每条 ≤40 字；没有就不写）\n"
        "- keep：只在按意见重出、沿用上一版某个一级标题整节时才写（见重出规则）")
    blocks.append(f"【骨架】（只示意结构；「…」处填内容）\n{DOC_PLAN_SKELETON}")
    if outline and feedback:
        blocks.append(DOC_REPLAN_RULES)
    if today:
        blocks.append(f"【今天】{today}；meta.date 没有更合适的信息就写「{today}」。")
    blocks.append('【kind】顶层 "kind" 写 "docx"' + ('、"pdf" 写 true。' if kind == "pdf" else "。"))
    return [{"role": "system", "content": DOC_PLAN_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}]


def plan_doc_fix_messages(user_prompt: str, bad_plan, errors: list[str]) -> list[dict]:
    """文档规划没通过校验：带着错误清单让规划模型修一次（输出修正后的完整规划）。"""
    head = ("你上一稿规划没有通过平台校验。下面是错误清单和上一稿，请逐条修正后输出完整的规划 JSON"
            "（全量输出，不是只输出改动的部分）。仍然只输出 JSON。")
    try:
        bad = json.dumps(bad_plan, ensure_ascii=False)
    except (TypeError, ValueError):
        bad = str(bad_plan)
    errs = "\n".join(f"- {e}" for e in errors) or "- （平台没有给出具体条目）"
    user = f"{head}\n\n【错误清单】\n{errs}\n\n【上一稿】\n{bad[:16000]}\n\n【原始要求】\n{user_prompt}"
    return [{"role": "system", "content": DOC_PLAN_SYSTEM}, {"role": "user", "content": user}]


# ============================ 撰写 ============================

_DOC_BLOCK_SHAPES = {
    "para": '{"type": "para", "text": "一个自然段"}',
    "bullets": '{"type": "bullets", "items": ["要点一", "要点二"]}',
    "numbered": '{"type": "numbered", "items": ["第一步", "第二步"]}',
    "table": '{"type": "table", "caption": "表名", "columns": ["列一", "列二", "列三"], "rows": [["…", "…", "…"], ["…", "…", "…"]], "note": "口径 / 来源"}',
    "callout": '{"type": "callout", "kind": "key", "title": "要点", "text": "一两句话"}',
    "kpi": '{"type": "kpi", "items": [{"value": "6,000 万", "label": "全年签约目标", "text": "同比 +50%（测算）"}, {"value": "…", "label": "…", "text": "…"}]}',
}
_STYLE_TEXT = {"report": "商务报告：结论先行、分点陈述、用数据说话，语气客观", "gov": "公文：规范用语、庄重简洁，多用「要」「应」「由」",
               "plan": "方案书：目标—举措—保障，条理分明，措施可执行"}


def write_doc_messages(part: dict, *, doc_title: str, style: str = "report", indexes=None) -> list[dict]:
    """文档撰写提示词（简单模型）。part 是规划里的一部分（一个一级标题连同它的二、三级）：
    {"index", "total", "heading", "target", "sections": [标题规划 dict…], "outline": [(序号, 标题)…], "brief"}。
    输出：{"sections": [{"level", "heading", "blocks": […]}]}，顺序、数量与规划一致。"""
    sections = [s for s in (part.get("sections") or []) if isinstance(s, dict)]
    blocks = [f"【全书】《{doc_title}》"]
    if part.get("outline"):
        blocks.append("【全书各部分】\n" + "\n".join(f"{no}. {t}{'（现在写这一部分）' if no == part.get('index') else ''}"
                                                   for no, t in part["outline"]))
    if part.get("brief"):
        blocks.append(f"【用户需求】\n{_clip(part['brief'], 1500)}")
    blocks.append(f"【文体】{ _STYLE_TEXT.get(style, _STYLE_TEXT['report'])}")
    blocks.append(f"【这一部分】第 {part.get('index')} / {part.get('total')} 部分：{part.get('heading') or ''}"
                  f"——正文目标不少于 {int(part.get('target') or 0)} 字（±20%；含下面所有标题的内容块）")
    plans = []
    for s in sections:
        pts = [_clip(x, 200) for x in (s.get("points") or []) if str(x or "").strip()]
        todo = [str(x) for x in (s.get("todo") or []) if str(x or "").strip()]
        lines = [f"level {s.get('level')}｜标题：{s.get('heading') or ''}", "要写的事实："] + [f"- {x}" for x in pts]
        if todo:
            lines.append("需要用户补填的数据（正文里写「（待填）」，不要替用户编）：" + "；".join(todo))
        plans.append("\n".join(lines))
    blocks.append(f"【这一部分的标题规划】（共 {len(sections)} 个标题；按这个顺序输出，heading 照抄）\n" + "\n\n".join(plans))
    blocks.append(f"【内容块】\n{DOC_BLOCK_TABLE_MD}")
    blocks.append("【每种内容块的 JSON 形状】（只示意结构；条数与字数按硬规则写足；「…」处填内容）\n"
                  + "\n".join(f"{k}: {v}" for k, v in _DOC_BLOCK_SHAPES.items()))
    blocks.append(f"【输出】一个 JSON 对象：{{\"sections\": [ … ]}}，sections 里依次是上面 {len(sections)} 个标题，"
                  "每个形如 {\"level\": 1, \"heading\": \"标题\", \"blocks\": [ … ]}。")
    return [{"role": "system", "content": WRITE_DOC_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}]


def write_doc_fix_messages(part: dict, *, doc_title: str, style: str = "report", problems: list[str], draft) -> list[dict]:
    """文档撰写稿太薄 / 有标题没内容 / 结构不对：带着问题清单和上一稿让撰写模型重写这一部分（全量输出）。"""
    sections = [s for s in (part.get("sections") or []) if isinstance(s, dict)]
    try:
        draft_txt = json.dumps(draft, ensure_ascii=False)
    except (TypeError, ValueError):
        draft_txt = str(draft)
    plans = []
    for s in sections:
        pts = [_clip(x, 200) for x in (s.get("points") or []) if str(x or "").strip()]
        plans.append(f"level {s.get('level')}｜标题：{s.get('heading') or ''}\n" + "\n".join(f"- {x}" for x in pts))
    blocks = [f"【全书】《{doc_title}》",
              f"【文体】{_STYLE_TEXT.get(style, _STYLE_TEXT['report'])}",
              f"【这一部分】第 {part.get('index')} / {part.get('total')} 部分：{part.get('heading') or ''}"
              f"——正文目标不少于 {int(part.get('target') or 0)} 字（±20%）",
              "【问题】\n" + "\n".join(f"- {p}" for p in problems),
              f"【上一稿】\n{draft_txt[:12000]}",
              "【这一部分的标题规划】（共 " + str(len(sections)) + " 个标题；输出时数量、顺序、level、heading 都与它一致）\n"
              + "\n\n".join(plans),
              "【要求】输出修改后的完整这一部分（不是只输出改动处）：太薄的按规划把每个自然段写到 80–300 字、"
              "把事实扩写成有判断、有依据、有做法的正文，补到目标字数；没有内容的标题补上内容块；"
              "标题的数量、顺序、level、heading 与规划一致；数字、来源、（目标）（测算）（待填）标记照旧，不新增没有依据的数字。",
              f"【内容块】\n{DOC_BLOCK_TABLE_MD}",
              "【每种内容块的 JSON 形状】\n" + "\n".join(f"{k}: {v}" for k, v in _DOC_BLOCK_SHAPES.items()),
              "【输出】一个 JSON 对象：{\"sections\": [ … ]}。"]
    return [{"role": "system", "content": WRITE_DOC_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}]


# ============================ 表格 ============================

XLSX_TOP_FIELDS_MD = """| 字段 | 必填 | 上限 | 说明 |
|---|---|---|---|
| `title` | 是 | 60 字 | 工作簿标题（也是文件名） |
| `subtitle` | 否 | 80 字 | 副标题（口径一句话） |
| `meta.*` | 否 | 各 30 字 | author 编制人 / org 单位 / date 日期（YYYY 年 M 月） |
| `assumptions` | 否 | 12 条，每条 ≤100 字 | 测算假设（写在说明页） |
| `sheets` | 是 | 1–8 张 | 每张一个数据表，按「总览 / 汇总在前、明细在后」排序；平台在最后自动追加一张「说明」页 |
| `sheets[].name` | 是 | 31 字 | 工作表名（不含 [ ] : * ? / \\，不重复），如「目标分解」「按人分解」「季度占比」 |
| `sheets[].purpose` | 否 | 120 字 | 这张表是什么、怎么读 |
| `sheets[].columns` | 是 | 2–12 列 | 列定义：`{"key": "q1", "title": "Q1 目标（万元）", "type": "number", "fmt": "#,##0", "width": 12}`——key 用英文（字母开头，表内不重复），title 带单位，type 取 text / number，fmt 只给 number 列 |
| `sheets[].row_spec` | 是 | 300 字 | 这张表要有哪些行（几行、每行是谁；人员、产品线等按用户给的列全） |
| `sheets[].points` | 是 | 3–10 条，每条 ≤40 字 | 这张表要用的事实与数字（带来源记号） |
| `sheets[].formulas` | 否 | — | 行公式：{列键: 公式模板}，平台对每一条数据行套用（见占位符） |
| `sheets[].totals` | 否 | 0–2 行 | 合计行：`{"label": "合计", "sum": ["q1", "total"], "cells": {"growth": "=…"}}`——sum 里的列各写数据区的 SUM，cells 是其余列的公式 |
| `sheets[].chart` | 否 | — | `{"type": "bar", "title": "…", "categories": "列键", "series": ["列键"]}`（bar 柱状 / line 折线 / pie 饼图） |
| `sheets[].note` | 否 | 200 字 | 表下的口径说明 |
| `todo` / `sources` | 否 | 20 / 12 条，每条 ≤60 字 | 待填数据与依据来源 |"""

XLSX_PLACEHOLDER_MD = """公式以 = 开头。不要自己数行号列号（数据从第 3 行起），用占位符，平台成稿前换成真实地址：
- `{row}`：这一条数据行的行号；`{col:列键}`：某一列的列字母。例：全年合计 `=SUM({col:q1}{row}:{col:q4}{row})`；
  同比 `=({col:y2027}{row}-{col:y2026}{row})/{col:y2026}{row}`；占比 `={col:total}{row}/{totalrow}`
- `{first}` / `{last}`：本表数据区的首行 / 末行（合计行里用）；`{totalrow}`：本表合计行的行号。
- `{total:表名.列键}`：另一张表合计行里那一列的格子；`{sum:表名.列键}`：另一张表那一列数据区的 SUM（跨表引用不用数行号）。
- 百分数列：值写小数（12% 写 0.12），fmt 写 `0.0%`；除法的前后项都引用有数的格子，不要除以可能为 0 的基期。"""

XLSX_PLAN_SYSTEM = """你是资深数据分析师，负责把用户的一份需求设计成一个可以直接使用的 Excel 工作簿。你只做设计：定工作簿标题、每张表的名称与用途、列（列键、带单位的列名、类型、数字格式）、每张表要有哪些行、公式怎么设计（每行的计算列、合计行、跨表汇总）、图表。数据由撰写模型照你的设计逐表填写；公式由平台按你的设计逐行套用并换成真实单元格地址——所以公式一律用占位符写，不要自己数行号。

硬规则（违反任何一条，这份设计都会被平台打回重做）：
1. 只输出一个 JSON 对象（结构见用户消息），不要输出任何解释、前言或结语；不要用 Markdown 代码围栏以外的任何文字。字符串里不要出现英文双引号（引述用「」），不要换行，不要注释，不要尾逗号。
2. sheets 1–8 张，按「汇总 / 总览在前、明细在后」排；第一张通常是汇总表（引用后面各表的合计）；每张表 columns 2–12 列，第一列是名称列（产品线 / 人员 / 季度……，type = text）；列键 key 用简短英文（line / name / q1 / y2026 / total / growth），表内不重复；列名 title 写清指标与单位（如「Q1 目标（万元）」「同比」）。
3. 公式只放在 formulas（每行都算的计算列）和 totals（合计行）里；必须用占位符（见用户消息）；不要把算好的数值直接写成数字——凡是能由表内其它格算出来的都要写成公式。
4. 有数字列的表都要有合计行（totals）；合计行第一列写「合计」或「总计」。
5. 数字只用三种来源：用户给的、所选知识库检索到的、由前两者推算的（推算写进 points 并标（测算））。没有依据的数字写成目标并标「（目标）」或「（测算）」，同时登记到 todo；拿不到的数据在 row_spec 里说明「该行留空」并登记到 todo；不编造来源、不引用联网信息（平台离线）。
6. 至少 1 张图表（chart）：categories 指向名称列的列键，series 指向数值列的列键（1–4 列）。
7. 各表之间要能对得上：汇总表引用明细表的合计（用 {total:表名.列键}），不另写一套数；季度之和等于全年，人员之和等于全员，产品线之和等于总计（需要时在 points 里写明这个口径）。"""

XLSX_PLAN_SKELETON = """{"version": 1, "kind": "xlsx",
 "title": "工作簿标题（≤60 字）",
 "subtitle": "副标题（口径一句话，可留空）",
 "meta": {"author": "编制人（≤30 字；没说留空）", "org": "单位（≤30 字；没说留空）", "date": "YYYY 年 M 月"},
 "assumptions": ["测算假设一（≤100 字）", "测算假设二"],
 "sheets": [
   {"name": "汇总", "purpose": "这张表是什么", "columns": [
      {"key": "item", "title": "指标", "type": "text", "width": 24},
      {"key": "amount", "title": "金额（万元）", "type": "number", "fmt": "#,##0", "width": 16}],
    "row_spec": "要有哪些行：如「全年目标、其中一体机、其中存储……各一行」",
    "points": ["〔用户〕一条事实或数字", "〔算式〕单均 150 万 × 20 单 = 3000 万（测算）", "〔待填〕2026 年实际完成额"],
    "formulas": {"amount": "={total:目标分解.total}"},
    "totals": [], "chart": null, "note": "口径说明（可留空）"},
   {"name": "目标分解", "purpose": "按产品线拆到季度", "columns": [
      {"key": "line", "title": "产品线", "type": "text", "width": 20},
      {"key": "q1", "title": "Q1 目标（万元）", "type": "number", "fmt": "#,##0", "width": 12},
      {"key": "total", "title": "全年合计（万元）", "type": "number", "fmt": "#,##0", "width": 14},
      {"key": "growth", "title": "同比", "type": "number", "fmt": "0.0%", "width": 10}],
    "row_spec": "5 条产品线各一行",
    "points": ["〔用户〕……"],
    "formulas": {"total": "=SUM({col:q1}{row}:{col:q4}{row})", "growth": "=({col:total}{row}-{col:y2026}{row})/{col:y2026}{row}"},
    "totals": [{"label": "合计", "sum": ["q1", "total"], "cells": {}}],
    "chart": {"type": "bar", "title": "各产品线全年目标", "categories": "line", "series": ["total"]},
    "note": ""}],
 "todo": ["需要用户补填的数据（每条 ≤60 字）"],
 "sources": ["依据来源（每条 ≤60 字）"]}"""

XLSX_REPLAN_RULES = """【重出规则】（按用户意见在上一版基础上重出）
- 只改意见涉及的表，以及为满足意见必须跟着改的表；其余的表沿用上一版，不要顺手重写。
- 沿用的表：在规划里只写 {"name": "上一版这张表的名字", "row_spec": "沿用上一版", "points": ["沿用上一版"], "keep": "上一版这张表的名字"}，不要写 columns / formulas / totals / chart（平台整张表照搬）。
- 要改写的表、新增的表：照常写完整的设计。
- 上一版的 title / subtitle / meta / assumptions / todo / sources 没被意见提及时原样照抄。"""


def previous_xlsx_outline(previous) -> tuple[str, list[dict]]:
    d = previous if isinstance(previous, dict) else {}
    sheets = [s for s in (d.get("sheets") or []) if isinstance(s, dict)]
    if not sheets:
        return "", []
    lines = [f"题目：{d.get('title') or ''}", "待填：" + "；".join(d.get("todo") or [])]
    for sh in sheets:
        cols = "、".join(str(c.get("title") or "") for c in (sh.get("columns") or []))
        lines.append(f"表「{sh.get('name') or ''}」：{len(sh.get('rows') or [])} 行｜列：{cols}｜{sh.get('purpose') or ''}")
    return "\n".join(lines), sheets


def plan_xlsx_messages(brief: str, *, kb_extras=None, attach_text=None, previous=None, feedback=None,
                       today: str = "") -> list[dict]:
    blocks = ["【任务】把下面的需求设计成一个 Excel 工作簿，输出设计 JSON。", f"【用户需求】\n{_clip(brief, MAX_BRIEF_CHARS)}"]
    kb = _kb_block(kb_extras)
    if kb:
        blocks.append(kb.rstrip())
    if attach_text and str(attach_text).strip():
        blocks.append(f"【附件文字】（用户随需求给的文字材料）\n{str(attach_text).strip()[:MAX_ATTACH_CHARS]}")
    outline, _sheets = previous_xlsx_outline(previous)
    if outline and feedback:
        blocks.append(f"【上一版规格】\n{outline}\n\n【用户意见】\n{str(feedback).strip()}")
    blocks.append("【怎么拆表】先想清楚这张工作簿要回答什么问题，再决定分几张表：常见的拆法是「汇总」+「按某个维度拆分的明细」"
                  "（按产品线 / 按季度 / 按人员各一张，或一张表里行列交叉）；用户点名了维度（「按产品线、按季度拆到人」）"
                  "就每个维度都照顾到；行列不要重复计算同一笔数。")
    blocks.append(f"【字段与上限】\n{XLSX_TOP_FIELDS_MD}")
    blocks.append(f"【公式与占位符】\n{XLSX_PLACEHOLDER_MD}")
    blocks.append(f"【骨架】（只示意结构；「…」处填内容；列数、表数按需要定）\n{XLSX_PLAN_SKELETON}")
    if outline and feedback:
        blocks.append(XLSX_REPLAN_RULES)
    if today:
        blocks.append(f"【今天】{today}；meta.date 没有更合适的信息就写「{today}」。")
    return [{"role": "system", "content": XLSX_PLAN_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}]


def plan_xlsx_fix_messages(user_prompt: str, bad_plan, errors: list[str]) -> list[dict]:
    head = ("你上一稿工作簿设计没有通过平台校验。下面是错误清单和上一稿，请逐条修正后输出完整的设计 JSON"
            "（全量输出，不是只输出改动的部分）。仍然只输出 JSON。")
    try:
        bad = json.dumps(bad_plan, ensure_ascii=False)
    except (TypeError, ValueError):
        bad = str(bad_plan)
    errs = "\n".join(f"- {e}" for e in errors) or "- （平台没有给出具体条目）"
    user = f"{head}\n\n【错误清单】\n{errs}\n\n【上一稿】\n{bad[:16000]}\n\n【原始要求】\n{user_prompt}"
    return [{"role": "system", "content": XLSX_PLAN_SYSTEM}, {"role": "user", "content": user}]


WRITE_XLSX_SYSTEM = """你是数据录入员，负责按一张设计好的表格逐行填数据。平台已经定好了列（列键、含义、单位）、每张表要有哪些行、公式怎么算；你的工作只是把每一条数据行的数字和文字填准。

硬规则：
1. 只输出一个 JSON 对象：{"rows": [ {列键: 值, …}, … ], "todo": ["填不了的数据", …]}。rows 的每一行是一个对象，键只能用用户消息里给出的列键；行数与行名按【要有哪些行】来，顺序照它列的顺序。
2. 值的类型：文字列写字符串；数字列写数字（不带单位、不带千分位、不带「万」字——单位在列名里；百分数写小数，12% 写 0.12）。
3. 【公式列】不用填（由平台逐行计算）；行里不要出现公式列的键。
4. 数字只来自用户需求和【这张表要用的事实】：事实里给了的照填；由算式推出来的按算式算好再填（算式已在事实里写明）；没有依据又必须有的，按事实里的（测算）/（目标）估算填，不要留「—」「待填」这种文字在数字列里；实在没有依据的格子不要写这个键（留空），并把这个缺的数据写进输出顶层的 todo。
5. 各行要能加得拢：明细行之和就是总计（比如季度之和是全年、人员之和是全员、产品线之和是总目标）——用户或事实里给了总数的，各行按它来分；分不准的按合理比例分并在 todo 里说明是测算。
6. 不要输出任何解释文字；字符串里不要出现英文双引号（引述用「」），不要换行，不要用 Markdown 符号。"""


def write_xlsx_messages(sheet_plan: dict, *, book_title: str, brief: str = "", index: int = 0, total: int = 0) -> list[dict]:
    """表格撰写提示词（简单模型）。sheet_plan 是规划里的一张表（SheetPlan 的 dict）。输出：{"rows": […], "todo": […]}。"""
    cols = [c for c in (sheet_plan.get("columns") or []) if isinstance(c, dict)]
    formulas = sheet_plan.get("formulas") or {}
    lines = []
    for c in cols:
        tag = "【公式列，不用填】" if c.get("key") in formulas else ("数字" if c.get("type") == "number" else "文字")
        extra = f"，显示格式 {c.get('fmt')}" if c.get("fmt") and c.get("type") == "number" else ""
        lines.append(f"- {c.get('key')}：{c.get('title') or ''}（{tag}{extra}）")
    totals = sheet_plan.get("totals") or []
    blocks = [f"【工作簿】《{book_title}》" + (f"（第 {index} / {total} 张表）" if index else ""),
              f"【这张表】{sheet_plan.get('name') or ''}——{sheet_plan.get('purpose') or ''}",
              "【列】\n" + "\n".join(lines),
              f"【要有哪些行】\n{sheet_plan.get('row_spec') or '按用户需求确定数据行'}"]
    pts = [_clip(x, 200) for x in (sheet_plan.get("points") or []) if str(x or "").strip()]
    if pts:
        blocks.append("【这张表要用的事实】\n" + "\n".join(f"- {x}" for x in pts))
    if totals:
        blocks.append("【合计行】由平台生成，不要写进 rows：" + "；".join(
            f"{t.get('label') or '合计'}（对 {'、'.join(t.get('sum') or []) or '—'} 求和）" for t in totals if isinstance(t, dict)))
    if brief:
        blocks.append(f"【用户需求】\n{_clip(brief, 1500)}")
    todo = [str(x) for x in (sheet_plan.get("todo") or []) if str(x).strip()]
    if todo:
        blocks.append("【已知要用户补填的数据】（这些格子留空）：" + "；".join(todo))
    blocks.append("【输出】一个 JSON 对象：{\"rows\": [{\"列键\": 值, …}, …], \"todo\": [\"…\"]}；"
                  "rows 里只写数据行，键只用上面列出的非公式列的列键；todo 没有就给 []。")
    return [{"role": "system", "content": WRITE_XLSX_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}]


def write_xlsx_fix_messages(sheet_plan: dict, *, book_title: str, brief: str, problems: list[str], draft) -> list[dict]:
    try:
        draft_txt = json.dumps(draft, ensure_ascii=False)
    except (TypeError, ValueError):
        draft_txt = str(draft)
    base = write_xlsx_messages(sheet_plan, book_title=book_title, brief=brief)[-1]["content"]
    user = ("你上一稿没有通过平台校验，请按下面的问题清单修正后输出完整的这一张表（全量输出，不是只输出改动的部分）。\n\n"
            "【问题】\n" + "\n".join(f"- {p}" for p in problems) + f"\n\n【上一稿】\n{draft_txt[:8000]}\n\n---\n{base}")
    return [{"role": "system", "content": WRITE_XLSX_SYSTEM}, {"role": "user", "content": user}]
