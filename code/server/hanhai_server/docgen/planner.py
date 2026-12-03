# -*- coding: utf-8 -*-
"""规划阶段：复杂模型把需求规划成 DeckPlan——全书主张、分章、每一页的版式 / 结论式标题 / 要写的事实 /
待填 / 讲者提示。成稿页的字段（items 等）不在这里写，由撰写阶段（writer.py）照规划补全。

plan() 的输出是规划 dict（DeckPlan 的 dict 形态）。校验走 schema.coerce_plan：自动修的记 issue；还有
「需回炉」就带着错误清单让规划模型修一次；仍不行抛 DocgenError（调用方回退单次生成）。

按意见重出：规划里写 keep="P2.3" 的页沿用上一版那一页——_resolve_keep 把上一版页校修后挂到 keep_page，
撰写阶段原样带过去、不调模型。"""
from __future__ import annotations

import datetime as dt
import re

from . import prompts
from .errors import DocgenError
from .jsoncall import call_json, event
from .schema import FIXED_PREFIX, coerce_page, coerce_plan, is_rework, rework_issues, spec_dict

PLAN_MAX_TOKENS = 8000           # 规划 JSON 实测 3–5k token（见验收记录），留足余量；截断时 jsoncall 会翻倍重试

_PAGE_ID = re.compile(r"[Pp]?\s*(\d{1,2})\s*[.．]\s*(\d{1,2})")


def parse_page_id(ref) -> tuple[int, int] | None:
    """页编号（P2.3 / 2.3 / 第二章第 3 页里的数字）→ (章序号, 页序号)，都从 1 起；认不出返回 None。"""
    m = _PAGE_ID.search(str(ref or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def _unwrap_top(raw):
    """规划模型把对象多包了一层（{"plan": {…}} / [{…}]）时取出来。"""
    if isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    if isinstance(raw, dict) and "chapters" not in raw and "title" not in raw:
        inner = [v for v in raw.values() if isinstance(v, dict) and ("chapters" in v or "title" in v)]
        if len(inner) == 1:
            return inner[0]
    return raw


def _resolve_keep(plan: dict, previous) -> list[str]:
    """规划里写 keep 的页 → 从上一版规格取回那一页（校修后挂到 keep_page，版式 / 标题以取回的页为准）。
    引用对不上时依次退：同一位置的上一版页 → 有要点事实就照常重写 → 去掉这一页（都记 issue）。"""
    issues: list[str] = []
    prev_ch = previous.get("chapters") if isinstance(previous, dict) and isinstance(previous.get("chapters"), list) else []
    _, by_id = prompts.previous_outline(previous)
    for ci, ch in enumerate(plan.get("chapters") or [], 1):
        kept = []
        for pi, p in enumerate(ch.get("pages") or [], 1):
            ref = str(p.get("keep") or "").strip()
            if not ref:
                kept.append(p)
                continue
            pos = f"第{ci}章第{pi}页"
            pid = parse_page_id(ref)
            cands = [by_id.get(f"P{pid[0]}.{pid[1]}")] if pid else []
            if 1 <= ci <= len(prev_ch) and isinstance(prev_ch[ci - 1], dict):
                pp = prev_ch[ci - 1].get("pages") or []
                if 1 <= pi <= len(pp):
                    cands.append(pp[pi - 1])
            src = None
            for c in cands:
                if isinstance(c, dict):
                    page, _iss = coerce_page(c, pos)
                    if page is not None:
                        src = page.model_dump()
                        break
            if src is None:
                if p.get("points"):
                    kept.append({k: v for k, v in p.items() if k != "keep"})
                    issues.append(f"{FIXED_PREFIX}{pos}的 keep=「{ref}」对不上上一版，改为重写")
                else:
                    issues.append(f"{FIXED_PREFIX}{pos}的 keep=「{ref}」对不上上一版，已去掉")
                continue
            q = {**p, "layout": src["layout"], "title": src["title"], "keep_page": src}
            if not q.get("kicker"):
                q["kicker"] = src.get("kicker") or ""
            kept.append(q)
        ch["pages"] = kept
    return issues


async def plan(brief: str, *, chain_complex, kb_extras=None, attach_text=None, previous=None, feedback=None,
               pages_hint: int | None = None, stats: dict | None = None) -> tuple[dict, list[str]]:
    """需求 → (规划 dict, issues)。规划 dict：顶层同成稿规格，chapters[].pages[] 每页是 PagePlan 的 dict
    （layout / title / kicker / points / todo / notes，沿用页多一个 keep_page）。
    解析失败 / 校验后仍有「需回炉」且修一次仍不行 → DocgenError。"""
    stats = stats if stats is not None else {}
    stats.setdefault("events", [])
    stats.setdefault("calls", [])
    stats["budget"] = prompts.page_budget(pages_hint)
    today = dt.date.today()
    messages = prompts.plan_messages(brief, kb_extras=kb_extras, attach_text=attach_text, previous=previous,
                                     feedback=feedback, pages_hint=pages_hint,
                                     today=f"{today.year} 年 {today.month} 月")
    raw = _unwrap_top(await call_json(messages, chain_complex, max_tokens=PLAN_MAX_TOKENS,
                                      stats=stats, stage="规划", code="plan"))
    plan_obj, issues = coerce_plan(raw)
    if rework_issues(issues):
        n = len(rework_issues(issues))
        event(stats, f"规划第一稿有 {n} 条需回炉，带着错误清单让规划模型修一次")
        fix = prompts.plan_fix_messages(messages[-1]["content"], raw, rework_issues(issues))
        raw = _unwrap_top(await call_json(fix, chain_complex, max_tokens=PLAN_MAX_TOKENS,
                                          stats=stats, stage="规划修复", code="plan"))
        plan_obj, issues2 = coerce_plan(raw)
        if rework_issues(issues2):
            raise DocgenError("规划未通过校验：" + "；".join(s[len("需回炉："):] for s in rework_issues(issues2)[:4]),
                              stage="plan", stats=stats)
        issues = [f"{FIXED_PREFIX}第一稿规划有 {n} 条需回炉，已按错误清单重规划"] + issues2
    plan = spec_dict(plan_obj)
    if isinstance(previous, dict) and previous:
        issues = issues + _resolve_keep(plan, previous)
        short = [f"第{ci}章只有 {len(ch.get('pages') or [])} 页" for ci, ch in enumerate(plan["chapters"], 1)
                 if len(ch.get("pages") or []) < 2]
        if short:
            raise DocgenError("按意见重出时沿用的页对不上上一版（" + "；".join(short) + "）", stage="plan", stats=stats)
    return plan, issues


__all__ = ["plan", "parse_page_id", "is_rework", "PLAN_MAX_TOKENS"]
