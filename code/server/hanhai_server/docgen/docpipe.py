# -*- coding: utf-8 -*-
"""文档出稿流水线（docx / pdf）：规划（复杂模型）→ 按一级标题分部分并行撰写（快速模型）→ 校修 → 审校 → 成稿规格。

build(kind="docx" | "pdf") 的文档线，由 pipeline.build 分派进来（run() 是唯一入口）：
- 规划：planner 式的一次调用，输出平铺的标题列表（level / heading / points / target_chars）；没通过校验带着错误清单修一次。
- 撰写：一个一级标题连同它的二、三级是一次调用（write_part），并发上限 WRITE_CONCURRENCY。撰写稿按规划对齐
  （标题、层级以规划为准；多写出来的标题内容并进前一个规划标题，不丢）；某一部分正文不到目标字数的七成、
  有的标题没写内容、或有不能用的内容块（类型不认识、指标卡不足 2 张…）→ 带着问题清单让撰写模型重写一次；
  仍空的标题用规划里的要点事实平铺成要点块兜底（记「已自动修」），仍不能用的块如实记「没有进成稿」。
- 组装：规划顶层 + 各部分标题 → 待填去重封顶 → schema_doc.coerce_doc 最后一道校验 → review_doc.review。
- 按意见重出：规划里写 keep="S3" 的一级标题整节沿用上一版（不调模型）。
模型调用最终失败抛 DocgenError（调用方回退单次生成）；cancel 置位抛 asyncio.CancelledError。"""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
from difflib import SequenceMatcher

from . import prompts_doc as P
from . import runner
from .errors import DocgenError
from .jsoncall import call_json, event, stage_totals
from .pipeline import DeckResult
from .review import dedupe_todo
from .review_doc import review_doc
from .schema import FIXED_PREFIX, REWORK_PREFIX, norm_text, rework_issues
from .schema_doc import (TODO_CAP_DOC, coerce_doc, coerce_doc_plan, coerce_sections, doc_spec_dict, doc_stats,
                         section_chars, top_groups)

PLAN_MAX_TOKENS = 9000             # 规划 JSON（十几个标题 × 几条要点）实测 3–6k token；截断时 jsoncall 会翻倍重试
WRITE_MAX_TOKENS = 9000            # 一部分正文约 850 字 + JSON 开销 ≈ 2.5k token，留足余量
WRITE_CONCURRENCY = 3
THIN_RATIO = 0.7                   # 正文不到目标字数的七成 → 补写一次
_KEEP = re.compile(r"[Ss]?\s*(\d{1,2})")


def parts_of(plan: dict, brief: str = "", budget: dict | None = None) -> list[dict]:
    """规划（平铺标题）→ 按一级标题分的部分：[{"index", "total", "heading", "target", "sections": [标题规划…], "outline", "brief"}]。
    规划没给字数目标的按篇幅预算补。"""
    sections = [s for s in (plan.get("sections") or []) if isinstance(s, dict)]
    parts: list[dict] = []
    for s in sections:
        if s.get("level") == 1 or not parts:
            tgt = int(s.get("target_chars") or 0)
            if not tgt and budget:
                tgt = budget["per"][min(len(parts), len(budget["per"]) - 1)]
            parts.append({"index": len(parts) + 1, "total": 0, "heading": str(s.get("heading") or ""), "target": tgt, "sections": []})
        parts[-1]["sections"].append(s)
    n = len(parts)
    for p in parts:
        p["total"] = n
        p["outline"] = [(q["index"], q["heading"]) for q in parts]
        p["brief"] = str(brief or "")[:1500]
    return parts


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a or "", b or "").ratio() if (a or b) else 0.0


def sections_of(data) -> list:
    """撰写模型的输出 → 标题列表：{"sections": […]}（也认 data / 顶层直接是数组 / 单个标题对象 / {"section": {…}}）。"""
    if isinstance(data, dict):
        for key in ("sections", "data", "items", "result", "content"):
            v = data.get(key)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
        if isinstance(data.get("section"), dict):
            return [data["section"]]
        if "blocks" in data or "heading" in data:
            return [data]
        return []
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def align_sections(planned: list[dict], written: list[dict], issues: list[str], where: str = "") -> list[dict]:
    """按规划整理撰写的标题：数量相同按位置对齐（标题、层级以规划为准）；数量不同按标题相似度配对；
    多出来的标题的内容并进前一个规划标题；没写到的标题留空（记 issue）。返回与规划同序同数的标题 dict。"""
    out = [{"level": p.get("level"), "heading": p.get("heading"), "target_chars": p.get("target_chars") or 0, "blocks": []}
           for p in planned]
    if not written:
        return out
    if len(written) == len(planned):
        pairs = list(zip(range(len(planned)), range(len(written))))
    else:
        issues.append(f"{FIXED_PREFIX}{where}规划 {len(planned)} 个标题、模型写了 {len(written)} 个，已按标题对齐")
        cands = sorted(((_sim(str(p.get("heading") or ""), str(w.get("heading") or "")), i, j)
                        for i, p in enumerate(planned) for j, w in enumerate(written)), reverse=True)
        got: dict[int, int] = {}
        used: set[int] = set()
        for sc, i, j in cands:
            if sc < 0.3 or i in got or j in used:
                continue
            got[i] = j
            used.add(j)
        pairs = []
        for i in range(len(planned)):
            if i in got:
                pairs.append((i, got[i]))
            else:                                   # 没配上的：按位置就近取没用过的
                j = next((j for j in range(len(written)) if j not in used), None)
                if j is not None:
                    used.add(j)
                    pairs.append((i, j))
        by_pos = sorted(pairs, key=lambda p: p[1])
        for j, w in enumerate(written):             # 多写出来的标题（没配上任何规划标题）：内容并进它前面最近的规划标题，不丢
            if j in used:
                continue
            blocks = [b for b in (w.get("blocks") or []) if isinstance(b, dict)]
            i = next((i for i, jj in by_pos if jj < j), by_pos[0][0] if by_pos else -1)
            if blocks and 0 <= i < len(out):
                out[i]["blocks"] = out[i]["blocks"] + blocks
                issues.append(f"{FIXED_PREFIX}{where}模型多写了标题「{str(w.get('heading') or '').strip()}」，"
                              f"内容已并进「{out[i]['heading'] or ''}」")
    for i, j in pairs:
        w = written[j]
        blocks = [b for b in (w.get("blocks") or []) if isinstance(b, dict)]
        if str(w.get("heading") or "").strip() and _sim(str(planned[i].get("heading") or ""), str(w.get("heading") or "")) < 0.6:
            issues.append(f"{FIXED_PREFIX}{where}第{i + 1}个标题与规划不一致，已按规划恢复")
        if out[i]["blocks"] and blocks:
            out[i]["blocks"] = out[i]["blocks"] + blocks       # 多个撰写标题并进同一个规划标题
        else:
            out[i]["blocks"] = out[i]["blocks"] or blocks
    return out


def _empty_sections(sections: list[dict]) -> list[str]:
    """下面没有任何内容的标题（空块且后面不是更小的标题）→ ["（一）人员"]。"""
    out = []
    for i, s in enumerate(sections):
        nxt = sections[i + 1].get("level") if i + 1 < len(sections) else 0
        if not s.get("blocks") and (nxt or 0) <= (s.get("level") or 1):
            out.append(str(s.get("heading") or ""))
    return out


def _unusable(issues: list[str]) -> list[str]:
    """撰写稿里「这个内容块不能用」的回炉条目（块这一级的：类型不认识、指标卡不足 2 张、表格没有行…）。
    「标题下面没有任何内容」那种由空标题兜底消化，不在此列。"""
    return [s[len(REWORK_PREFIX):] for s in issues if s.startswith(REWORK_PREFIX) and "内容块第" in s]


_PLAN_MARK = re.compile(r"〔[^〕]{0,8}〕|【(?:表|提示框|指标卡)】")   # 规划里的来源记号与内容块标记：不进正文


def _unwrap_plan(data):
    """模型把规划包了一层（{"plan": {…}}）时取里面那份；修复轮的输出同样认。"""
    return data["plan"] if isinstance(data, dict) and isinstance(data.get("plan"), dict) else data


async def plan_doc(brief: str, *, kind: str, chain_complex, kb_extras=None, attach_text=None, previous=None, feedback=None,
                   stats: dict) -> tuple[dict, list[str]]:
    """需求 → (规划 dict, issues)。规划 dict 是 DocPlan 的 dict 形态；没通过校验让规划模型修一次，仍不行抛 DocgenError。"""
    budget = P.doc_budget(brief)
    stats["budget"] = {**budget, "kind": kind}
    today = dt.date.today()
    messages = P.plan_doc_messages(brief, kind=kind, kb_extras=kb_extras, attach_text=attach_text, previous=previous,
                                   feedback=feedback, today=f"{today.year} 年 {today.month} 月")
    raw = await call_json(messages, chain_complex, max_tokens=PLAN_MAX_TOKENS, stats=stats, stage="规划", code="plan")
    if isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    raw = _unwrap_plan(raw)
    plan_obj, issues = coerce_doc_plan(raw if isinstance(raw, dict) else {})
    if rework_issues(issues):
        n = len(rework_issues(issues))
        event(stats, f"规划第一稿有 {n} 条需回炉，带着错误清单让规划模型修一次")
        fix = P.plan_doc_fix_messages(messages[-1]["content"], raw, rework_issues(issues))
        raw = _unwrap_plan(await call_json(fix, chain_complex, max_tokens=PLAN_MAX_TOKENS, stats=stats, stage="规划修复", code="plan"))
        plan_obj, issues2 = coerce_doc_plan(raw if isinstance(raw, dict) else {})
        if rework_issues(issues2):
            raise DocgenError("规划未通过校验：" + "；".join(s[len(REWORK_PREFIX):] for s in rework_issues(issues2)[:4]),
                              stage="plan", stats=stats)
        issues = [f"{FIXED_PREFIX}第一稿规划有 {n} 条需回炉，已按错误清单重规划"] + issues2
    plan = doc_spec_dict(plan_obj)
    plan["kind"], plan["pdf"] = kind, kind == "pdf"
    return plan, issues + _resolve_keep(plan, previous)


def _resolve_keep(plan: dict, previous) -> list[str]:
    """按意见重出：规划里写 keep="S3" 的一级标题 → 从上一版取回第 3 个一级标题整节（挂到 keep_sections），
    撰写阶段原样带过去、不调模型。对不上的改为照常重写（记 issue）。"""
    issues: list[str] = []
    if not isinstance(previous, dict) or not previous:
        return issues
    groups = top_groups(previous)
    for part in parts_of(plan):
        first = part["sections"][0]
        ref = str(first.get("keep") or "").strip()
        if not ref:
            continue
        m = _KEEP.match(ref)
        idx = int(m.group(1)) if m else 0
        if 1 <= idx <= len(groups) and groups[idx - 1]["sections"]:
            kept = [dict(s) for s in groups[idx - 1]["sections"]]
            first["keep_sections"] = kept
            issues.append(f"{FIXED_PREFIX}第{part['index']}部分「{first.get('heading') or ''}」按意见重出时沿用上一版第 {idx} 部分「{groups[idx - 1]['heading']}」整节")
        else:
            first.pop("keep", None)
            issues.append(f"{FIXED_PREFIX}规划里 keep=「{ref}」对不上上一版，第{part['index']}部分改为重写")
    return issues + _drop_kept_subsections(plan)


def _drop_kept_subsections(plan: dict) -> list[str]:
    """沿用整节的部分：规划里多写出来的二、三级标题删掉（撰写 / 组装时用上一版的），模型写了也不算。"""
    out: list[str] = []
    drop, dropped, heading = False, 0, ""
    for s in list(plan.get("sections") or []):
        if s.get("level") == 1:
            if drop and dropped:
                out.append(f"{FIXED_PREFIX}「{heading}」整节沿用上一版，规划里多写的 {dropped} 个下级标题已去掉")
            drop = bool(s.get("keep_sections"))
            heading, dropped = str(s.get("heading") or ""), 0
        elif drop:                                   # 沿用部分下面多写的二、三级：删掉（组装时用上一版的）
            plan["sections"].remove(s)
            dropped += 1
    if drop and dropped:
        out.append(f"{FIXED_PREFIX}「{heading}」整节沿用上一版，规划里多写的 {dropped} 个下级标题已去掉")
    return out


async def write_part(part: dict, *, doc_title: str, style: str, chain_fast, stats: dict) -> tuple[list[dict], list[str]]:
    """一个部分（一级标题 + 它的二、三级）的规划 → (标题 dict 列表, issues)。页面级问题在这里消化
    （太薄 / 空标题 / 不能用的内容块 → 重写一次 → 仍空的用规划要点平铺）；模型调用最终失败抛 DocgenError。"""
    issues: list[str] = []
    planned = [s for s in (part.get("sections") or []) if isinstance(s, dict)]
    if planned and isinstance(planned[0].get("keep_sections"), list):
        kept = planned[0]["keep_sections"]
        stats.setdefault("parts", []).append({                  # 沿用上一版整节：原样带过去（不调模型，但也记一笔）
            "index": part.get("index"), "heading": part.get("heading") or "", "target": int(part.get("target") or 0),
            "chars": sum(section_chars(s) for s in kept), "sections": len(kept), "kept": True, "repair": False,
            "blocks": sum(len(s.get("blocks") or []) for s in kept)})
        return kept, issues
    stage = f"撰写第{part.get('index')}部分"
    data = await call_json(P.write_doc_messages(part, doc_title=doc_title, style=style), chain_fast,
                           max_tokens=WRITE_MAX_TOKENS, stats=stats, stage=stage, code="write")
    secs, iss = coerce_sections(sections_of(data), plan=False)
    # 撰写稿上的「需回炉」是过程问题（空标题之类），由下面的重写 / 兜底消化，不进成稿的问题清单
    issues += [s for s in iss if s.startswith(FIXED_PREFIX)]
    bad = _unusable(iss)
    out = align_sections(planned, secs, issues, f"第{part.get('index')}部分")
    chars = sum(section_chars(s) for s in out)
    target = int(part.get("target") or 0)
    problems: list[str] = []
    thin = bool(target) and chars < THIN_RATIO * target
    if thin:
        problems.append(f"这一部分正文只有 {chars} 字，目标不少于 {target} 字（±20%）：把每个自然段写到 80–300 字，"
                        "按规划把事实扩写成有判断、有依据、有做法的正文")
    empty = _empty_sections(out)
    if empty:
        problems.append("下面没有任何内容块的标题：" + "、".join(empty[:6]) + "——每个标题至少要有 1–2 段正文或一个内容块")
    if bad:
        problems.append(f"有 {len(bad)} 个内容块不能用、已被去掉：" + "；".join(bad[:4]) + ("…" if len(bad) > 4 else "")
                        + "——按【内容块】表把它们写成能用的块（type 只能是那 6 种；指标卡 2–4 张；表格要有列和行，"
                          "每行格数等于列数）")
    why = [x for x, on in (("太薄", thin), ("有标题没内容", bool(empty)), ("有内容块不能用", bool(bad))) if on]
    if problems:
        event(stats, f"{stage}：{'、'.join(why)}，带着问题清单让撰写模型重写一次")
        data = await call_json(P.write_doc_fix_messages(part, doc_title=doc_title, style=style, problems=problems, draft=data),
                               chain_fast, max_tokens=WRITE_MAX_TOKENS, stats=stats, stage=f"{stage}修复", code="write")
        secs2, iss2 = coerce_sections(sections_of(data), plan=False)
        bad2 = _unusable(iss2)
        out2 = align_sections(planned, secs2, [], f"第{part.get('index')}部分")
        chars2 = sum(section_chars(s) for s in out2)
        if chars2 > chars or len(_empty_sections(out2)) < len(empty) or len(bad2) < len(bad):   # 更厚 / 空标题更少 / 能用的块更多
            first = [x for x, on in ((f"正文偏薄（{chars} 字）", thin), ("有标题没内容", bool(empty)),
                                     (f"{len(bad)} 个内容块不能用", bool(bad))) if on]
            issues.append(f"{FIXED_PREFIX}第{part.get('index')}部分首轮{'、'.join(first)}，重写后已解决（{chars2} 字）")
            out, chars, bad = out2, chars2, bad2
    for s in out:                                   # 仍空的标题：规划里的要点事实平铺成要点块（来源记号与内容块标记不进正文）
        if not s.get("blocks"):
            pts = [x for x in (norm_text(_PLAN_MARK.sub("", p))
                               for p in (next((p.get("points") for p in planned if p.get("heading") == s["heading"]), None) or []))
                   if len(x) >= 4]
            if pts:
                s["blocks"] = [{"type": "bullets", "items": pts[:8]}]
                issues.append(f"{FIXED_PREFIX}「{s['heading']}」撰写模型没写内容，已用规划里的要点事实平铺成要点块")
    if bad:                                         # 重写后仍有不能用的块：如实记下来（这些块没有进成稿）
        issues.append(f"{FIXED_PREFIX}第{part.get('index')}部分有 {len(bad)} 个内容块不能用、没有进成稿："
                      + "；".join(bad[:4]) + ("…" if len(bad) > 4 else ""))
    stats.setdefault("parts", []).append({
        "index": part.get("index"), "heading": part.get("heading") or "", "target": target, "chars": chars,
        "sections": len(out), "kept": False, "repair": bool(problems), "blocks": sum(len(s.get("blocks") or []) for s in out)})
    return out, issues


def assemble_doc(plan: dict, sections: list[dict], issues: list[str], kind: str) -> dict:
    """规划顶层 + 各部分的标题 → 一份待最终校验的规格 dict。没给日期用出稿当天；待填去重封顶（去掉 / 截掉的记 issue）。"""
    meta = dict(plan.get("meta") or {})
    if not str(meta.get("date") or "").strip():
        meta["date"] = f"{dt.date.today().year} 年 {dt.date.today().month} 月"
    todo = [str(t) for t in (plan.get("todo") or [])] + [str(t) for s in (plan.get("sections") or []) for t in (s.get("todo") or [])]
    kept, dup = dedupe_todo(todo)
    if dup:
        issues.append(f"{FIXED_PREFIX}待填清单有 {len(dup)} 条与别的条目是同一件事，已合并（留写得全的）："
                      + "｜".join(str(t) for t in dup[:4]) + ("…" if len(dup) > 4 else ""))
    if len(kept) > TODO_CAP_DOC:
        issues.append(f"{FIXED_PREFIX}待填清单去重后还有 {len(kept)} 条，封顶 {TODO_CAP_DOC} 条，已截掉 {len(kept) - TODO_CAP_DOC} 条")
        kept = kept[:TODO_CAP_DOC]
    return {"version": 1, "kind": kind, "pdf": kind == "pdf", "title": plan.get("title") or "", "subtitle": plan.get("subtitle") or "",
            "meta": meta, "style": plan.get("style") or "report", "toc": plan.get("toc", True) is not False,
            "summary": plan.get("summary"), "sections": [{"level": s.get("level"), "heading": s.get("heading"),
                                                          "target_chars": s.get("target_chars") or 0, "blocks": s.get("blocks") or []}
                                                         for s in sections],
            "todo": kept, "sources": list(plan.get("sources") or [])}


_BLOCK_ERR = re.compile(r"^sections\.(\d+)\.blocks\.(\d+)(?:$|[.：])")


def _drop_bad_blocks(doc: dict, errors: list[str]) -> list[str]:
    """最后一道校验没过、错在具体内容块上（sections.N.blocks.M…）：从成稿里去掉这些块，其余照留。
    返回去掉的说明（空 = 错误不在内容块这一级，没法这样救）。"""
    hit: dict[int, set[int]] = {}
    notes: list[str] = []
    secs = doc.get("sections") or []
    for e in errors:
        m = _BLOCK_ERR.match(e)
        if not m:
            continue
        si, bi = int(m.group(1)), int(m.group(2))
        if si < len(secs) and bi < len(secs[si].get("blocks") or []):
            hit.setdefault(si, set()).add(bi)
            notes.append(f"第{si + 1}个标题「{secs[si].get('heading') or ''}」第{bi + 1}块（{e.split('：', 1)[-1][:60]}）")
    for si, idx in hit.items():
        secs[si]["blocks"] = [b for k, b in enumerate(secs[si]["blocks"]) if k not in idx]
    return notes


async def run(stats: dict, brief: str, *, kind: str, username: str, pinned: str, kb_extras, attach_text, previous, feedback,
              progress, cancel, models_override) -> DeckResult:
    """文档线的主流程（pipeline.build 分派进来）。见模块说明。"""
    t_start = time.monotonic()
    prog = runner.Progress(progress, cancel)
    prog.check()
    picked = await runner.prepare(stats, username, pinned, models_override)
    chain_complex, chain_fast = picked["complex"], picked["fast"]
    prog.check()

    # ---------- 1. 规划 ----------
    await prog.say(f"规划大纲（{picked['models']['complex']}）")
    t0 = time.monotonic()
    plan, issues = await plan_doc(brief, kind=kind, chain_complex=chain_complex, kb_extras=kb_extras, attach_text=attach_text,
                                  previous=previous, feedback=feedback, stats=stats)
    stats["stages"] = {"plan": {"seconds": round(time.monotonic() - t0, 2), **stage_totals(stats, "规划")}}
    prog.check()
    parts = parts_of(plan, brief, stats.get("budget"))
    await prog.say(f"规划大纲：{len(parts)} 个一级标题 / {len(plan['sections'])} 个标题")
    event(stats, f"规划：{len(parts)} 个一级标题 / {len(plan['sections'])} 个标题 / 目标 {stats['budget']['total']} 字")

    # ---------- 2. 按部分并行撰写 ----------
    sem = asyncio.Semaphore(WRITE_CONCURRENCY)
    live = {"now": 0, "max": 0}

    async def one(part: dict) -> tuple[list[dict], list[str]]:
        prog.check()
        to_write = not (part.get("sections") and isinstance(part["sections"][0].get("keep_sections"), list))
        async with sem:
            prog.check()
            live["now"] += 1
            live["max"] = max(live["max"], live["now"])
            try:
                if to_write:
                    await prog.say(f"撰写第 {part['index']}/{part['total']} 部分：{part.get('heading') or ''}")
                return await write_part(part, doc_title=plan.get("title") or "", style=plan.get("style") or "report",
                                        chain_fast=chain_fast, stats=stats)
            finally:
                live["now"] -= 1

    t1 = time.monotonic()
    tasks = [asyncio.create_task(one(p)) for p in parts]
    results = await runner.gather_cancel(tasks, cancel)
    stats["stages"]["write"] = {"seconds": round(time.monotonic() - t1, 2), "parts": len(parts),
                                "max_concurrency": live["max"], **stage_totals(stats, "撰写")}
    stats["parts"].sort(key=lambda p: p["index"])            # 各部分是并行写的：逐部分的记录按序号排好再给人看
    prog.check()
    sections: list[dict] = []
    for secs, iss in results:
        sections += secs
        issues += iss

    # ---------- 3. 组装 + 最后一道校验 + 审校 ----------
    await prog.say("审校")
    doc = assemble_doc(plan, sections, issues, kind)
    obj, iss2 = coerce_doc(doc)
    if rework_issues(iss2):
        # 校修器放过了、严格模型却不收的块（按契约不该有）：去掉这些块再校一次，别为一个块丢掉整份成稿
        gone = _drop_bad_blocks(doc, [s[len(REWORK_PREFIX):] for s in rework_issues(iss2)])
        if gone:
            event(stats, f"最后一道校验没过：去掉 {len(gone)} 个内容块后再校一次")
            issues.append(f"{FIXED_PREFIX}最后一道校验没过的 {len(gone)} 个内容块没有进成稿：" + "；".join(gone[:4])
                          + ("…" if len(gone) > 4 else ""))
            obj, iss2 = coerce_doc(doc)
    if rework_issues(iss2) or obj is None:
        raise DocgenError("成稿规格未通过校验：" + "；".join(s[len(REWORK_PREFIX):] for s in rework_issues(iss2)[:4]),
                          stage="assemble", stats=stats)
    issues += iss2
    t2 = time.monotonic()
    try:
        rep = review_doc(doc, issues)
    except Exception as e:  # noqa: BLE001 —— 审校只是附加检查，自己出错不丢成稿
        event(stats, f"审校没有跑完（成稿不受影响）：{type(e).__name__}: {str(e).strip()[:120]}")
        rep = None
    stats["stages"]["review"] = {"seconds": round(time.monotonic() - t2, 3)}
    spec = doc_spec_dict(obj)
    st = doc_stats(spec)
    stats["stages"]["plan+write"] = {"seconds": round(stats["stages"]["plan"]["seconds"] + stats["stages"]["write"]["seconds"], 2)}
    stats["total_seconds"] = round(time.monotonic() - t_start, 2)
    stats.update(words=st["words"], sections=st["sections"], headings=st["headings"], tables=st["tables"])
    if rep is not None:
        stats["passed"] = rep.passed
        return DeckResult(spec=spec, issues=issues, stats=stats, review=rep, plan=plan)
    from .review_doc import DocReview
    fallback = DocReview(sections=st["sections"], headings=st["headings"], levels=dict(st["levels"]), words=st["words"],
                         tables=st["tables"], callouts=st["callouts"], kpis=st["kpis"], todo_count=len(spec.get("todo") or []))
    fallback.score_hints = ["[提示] 审校没有跑完，下面只是规格统计", f"正文 {st['words']} 字 · 一级标题 {st['sections']} 个 · 表格 {st['tables']} 张"]
    stats["passed"] = False
    return DeckResult(spec=spec, issues=issues, stats=stats, review=fallback, plan=plan)


__all__ = ["run", "plan_doc", "write_part", "assemble_doc", "parts_of", "align_sections", "PLAN_MAX_TOKENS",
           "WRITE_MAX_TOKENS", "WRITE_CONCURRENCY", "THIN_RATIO"]
