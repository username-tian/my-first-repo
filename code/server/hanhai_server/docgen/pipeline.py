# -*- coding: utf-8 -*-
"""出稿流水线：规划（复杂模型）→ 按章并行撰写（简单模型）→ 校验修复 → 审校 → 成稿规格（dict）。

build_deck() 是对话流（routers/chat.py）唯一的入口：
- 每次运行先精确读一次系统设置（出稿分工 + 流水线开关），按该账号的对话名单选链；
- 规划：planner.plan（glm-5.4 这类复杂模型定「写什么」）；
- 撰写：writer.write_chapter 按章并行（glm-5.3-flash 这类简单模型定「写多满」），并发上限 WRITE_CONCURRENCY，
  每章的页面级问题在 writer 里消化（修一次 → 降级要点页）；
- 组装：规划顶层 + 各章成稿页 → schema.coerce 做最后一道校验（这里再出现「需回炉」说明有 bug，直接报错）；
- 审校：review.review（确定性，不调模型）——它只是附加检查，自己出错不丢已经成稿的规格；
- 结果 DeckResult：spec（契约 §1 的 dict，可直接送渲染 / 存盘）、issues、stats、review、plan。
任何一步最终失败抛 DocgenError（调用方回退单次生成）；cancel 置位抛 asyncio.CancelledError。
流水线自己的 bug 也包成 DocgenError（stage=internal，原始异常串在 __cause__ 上，已花掉的调用在 stats 里）。

D159 三起 build() 按 kind 分派：pptx 走本文件的 _run（不动）；docx / pdf 走 docpipe.run；xlsx 走 xlsxpipe.run。
三条线共用 runner.prepare（读分工设置、选链）、Progress（进度 / 取消）、gather_cancel（并行撰写的收尾）。
build_deck() 保留为演示的入口（= build(kind="pptx")），调用方与单测不用改。"""
from __future__ import annotations

import asyncio
import datetime as dt
import time
from dataclasses import dataclass, field

from . import planner, prompts, runner, writer
from .errors import DocgenError
from .jsoncall import event, new_stats, stage_totals
from .review import TODO_CAP, ReviewReport, dedupe_todo, review
from .schema import FIXED_PREFIX, coerce, rework_issues, spec_dict, spec_stats

WRITE_CONCURRENCY = 3            # 按章并行撰写的并发上限（几个请求共用一把密钥，多了容易被限流）


@dataclass
class DeckResult:
    spec: dict                   # 成稿规格（契约 §1 的 dict，字段顺序照契约）
    issues: list[str]            # 全程的「已自动修」/「需回炉」（后者到这里应为空）
    stats: dict                  # models / stages / calls / events / chapters …
    review: ReviewReport         # 审校报告（score_hints 给验收用）
    plan: dict = field(default_factory=dict)   # 这一版的规划（按意见重出时可对照）


def _rework_text(issues: list[str], n: int = 4) -> str:
    return "；".join(s.split("：", 1)[-1] for s in rework_issues(issues)[:n])


def _merge_todo(plan: dict, issues: list | None = None) -> list[str]:
    """待填清单 = 规划顶层的 todo + 各页登记的 todo：近似去重（同一件事换个说法也算重复，留信息多的那条）保序，
    封顶 TODO_CAP 条；去掉了哪些、封顶截了哪些都记进 issues（给了 issues 时）。"""
    items = [str(t) for t in (plan.get("todo") or [])]
    for ch in plan.get("chapters") or []:
        for p in ch.get("pages") or []:
            items += [str(t) for t in (p.get("todo") or [])]
    kept, dup = dedupe_todo(items)
    if dup and issues is not None:
        more = "…" if len(dup) > 4 else ""
        issues.append(f"{FIXED_PREFIX}待填清单有 {len(dup)} 条与别的条目是同一件事，已合并（留写得全的）："
                      + "｜".join(str(t) for t in dup[:4]) + more)
    if len(kept) > TODO_CAP:
        if issues is not None:
            issues.append(f"{FIXED_PREFIX}待填清单去重后还有 {len(kept)} 条，封顶 {TODO_CAP} 条，已截掉 "
                          f"{len(kept) - TODO_CAP} 条")
        kept = kept[:TODO_CAP]
    return kept


def assemble(plan: dict, pages_by: dict, issues: list | None = None) -> dict:
    """规划顶层 + 各章成稿页 → 一份待最终校验的规格 dict。没给日期用出稿当天；theme 留给平台填。"""
    today = f"{dt.date.today().year} 年 {dt.date.today().month} 月"
    meta = dict(plan.get("meta") or {})
    if not str(meta.get("date") or "").strip():
        meta["date"] = today
    chapters = [{"title": ch.get("title") or "", "tagline": ch.get("tagline") or "",
                 "pages": list(pages_by.get(ci) or [])}
                for ci, ch in enumerate(plan.get("chapters") or [], 1)]
    return {"version": 1, "kind": "pptx", "title": plan.get("title") or "", "subtitle": plan.get("subtitle") or "",
            "meta": meta, "summary": plan.get("summary"), "closing": plan.get("closing"),
            "todo": _merge_todo(plan, issues), "sources": list(plan.get("sources") or []), "theme": "",
            "chapters": chapters}


KINDS = ("pptx", "docx", "pdf", "xlsx")
_KIND_ALIAS = {"ppt": "pptx", "doc": "docx", "word": "docx", "xls": "xlsx", "excel": "xlsx", "pptx": "pptx",
               "docx": "docx", "pdf": "pdf", "xlsx": "xlsx"}


def normalize_kind(kind) -> str:
    """产物类型别名归一（doc / word → docx，xls / excel → xlsx…）；不认识的抛 ValueError。"""
    k = str(kind or "pptx").strip().lower()
    if k not in _KIND_ALIAS:
        raise ValueError(f"不认识的产物类型「{kind}」")
    return _KIND_ALIAS[k]


async def build(brief: str, *, kind: str = "pptx", username: str, pinned: str = "", kb_extras=None, attach_text=None,
                previous=None, feedback=None, pages_hint: int | None = None, progress=None,
                cancel: asyncio.Event | None = None, models_override: dict | None = None) -> DeckResult:
    """需求 → 成稿规格，按 kind 分派（pptx / docx / pdf / xlsx；别名见 normalize_kind）。返回 DeckResult：
    spec 是契约里对应 kind 的 dict（可直接送渲染 / 存盘），review 是该 kind 的审校报告。
    参数含义同 build_deck；pages_hint 只对 pptx 有意义。任一条线最终失败都抛 DocgenError。"""
    kind = normalize_kind(kind)
    stats = new_stats()
    stats["models"] = {"complex": "", "fast": ""}
    try:
        if kind == "pptx":
            return await _run(stats, brief, username=username, pinned=pinned, kb_extras=kb_extras, attach_text=attach_text,
                              previous=previous, feedback=feedback, pages_hint=pages_hint, progress=progress,
                              cancel=cancel, models_override=models_override)
        ctx = dict(username=username, pinned=pinned, kb_extras=kb_extras, attach_text=attach_text, previous=previous,
                   feedback=feedback, progress=progress, cancel=cancel, models_override=models_override)
        if kind in ("docx", "pdf"):
            from . import docpipe                     # 惰性导入：docpipe 要用本文件的 DeckResult，避免循环导入
            return await docpipe.run(stats, brief, kind=kind, **ctx)
        from . import xlsxpipe
        return await xlsxpipe.run(stats, brief, **ctx)
    except (asyncio.CancelledError, DocgenError):
        raise
    except Exception as e:  # noqa: BLE001 —— 流水线自己的 bug：不让调用方拿到一半结果，带上已花掉的调用，原始异常串在栈上
        raise DocgenError(f"流水线异常：{type(e).__name__}: {str(e).strip()[:160]}", stage="internal", stats=stats) from e


async def build_deck(brief: str, *, username: str, pinned: str = "", kb_extras=None, attach_text=None,
                     previous=None, feedback=None, pages_hint: int | None = None, progress=None,
                     cancel: asyncio.Event | None = None, models_override: dict | None = None) -> DeckResult:
    """需求 → 演示规格（kind = "pptx"）。见 build() 与模块说明；保留这个入口给既有调用方。"""
    return await build(brief, username=username, pinned=pinned, kb_extras=kb_extras, attach_text=attach_text,
                       previous=previous, feedback=feedback, pages_hint=pages_hint, progress=progress,
                       cancel=cancel, models_override=models_override)


async def _run(stats: dict, brief: str, *, username: str, pinned: str, kb_extras, attach_text, previous, feedback,
               pages_hint, progress, cancel, models_override) -> DeckResult:
    t_start = time.monotonic()
    prog = runner.Progress(progress, cancel)             # D159 三：进度 / 取消 / 选链的共用件在 runner.py
    _check_cancel, _say = prog.check, prog.say
    _check_cancel()
    picked = await runner.prepare(stats, username, pinned, models_override)
    chain_complex, chain_fast = picked["complex"], picked["fast"]
    _check_cancel()

    # ---------- 1. 规划 ----------
    await _say(f"规划大纲（{picked['models']['complex']}）")
    t0 = time.monotonic()
    plan, issues = await planner.plan(brief, chain_complex=chain_complex, kb_extras=kb_extras,
                                       attach_text=attach_text, previous=previous, feedback=feedback,
                                       pages_hint=pages_hint, stats=stats)
    stats["stages"] = {"plan": {"seconds": round(time.monotonic() - t0, 2), **stage_totals(stats, "规划")}}
    _check_cancel()
    pst = spec_stats(plan)
    await _say(f"规划大纲：{pst['pages']} 页 / {pst['chapters']} 章")
    event(stats, f"规划：{pst['pages']} 页 / {pst['chapters']} 章 / {pst['layout_kinds']} 种版式")

    # ---------- 2. 按章并行撰写（并发上限 WRITE_CONCURRENCY） ----------
    chapters = [ch for ch in (plan.get("chapters") or []) if isinstance(ch, dict)]
    n = len(chapters)
    sem = asyncio.Semaphore(WRITE_CONCURRENCY)
    live = {"now": 0, "max": 0}

    async def one(ci: int, ch: dict) -> tuple[list, list]:
        _check_cancel()
        to_write = any(not p.get("keep_page") for p in ch.get("pages") or [])
        cp = {**ch, "index": ci, "total": n, "deck_subtitle": plan.get("subtitle") or "",
              "brief": str(brief or "")[:prompts.MAX_BRIEF_CHARS_WRITE],
              "outline": [(k, c.get("title") or "") for k, c in enumerate(chapters, 1)]}
        async with sem:
            _check_cancel()
            live["now"] += 1
            live["max"] = max(live["max"], live["now"])
            try:
                if to_write:
                    await _say(f"撰写第 {ci}/{n} 章：{ch.get('title') or ''}")
                return await writer.write_chapter(cp, deck_title=plan.get("title") or "",
                                                  chain_fast=chain_fast, stats=stats)
            finally:
                live["now"] -= 1

    t1 = time.monotonic()
    tasks = [asyncio.create_task(one(ci, ch)) for ci, ch in enumerate(chapters, 1)]
    results = await runner.gather_cancel(tasks, cancel)
    stats["stages"]["write"] = {"seconds": round(time.monotonic() - t1, 2), "chapters": n,
                                "max_concurrency": live["max"], **stage_totals(stats, "撰写")}
    _check_cancel()
    pages_by: dict[int, list] = {}
    for ci, (pages, iss) in enumerate(results, 1):
        pages_by[ci] = pages
        issues += iss

    # ---------- 3. 组装 + 最后一道校验 ----------
    deck = assemble(plan, pages_by, issues)
    spec_obj, issues2 = coerce(deck)
    if rework_issues(issues2) or spec_obj is None:
        raise DocgenError("成稿规格未通过校验：" + _rework_text(issues2), stage="assemble", stats=stats)
    issues += issues2

    # ---------- 4. 审校（附加检查：自己出错不丢成稿） ----------
    await _say("审校")
    clean = spec_dict(spec_obj)                 # 审校动笔之前的快照（审校只会改 todo / notes）
    t2 = time.monotonic()
    try:
        rep = review(spec_obj, pages_hint=pages_hint)
    except Exception as e:  # noqa: BLE001
        event(stats, f"审校没有跑完（成稿不受影响）：{type(e).__name__}: {str(e).strip()[:120]}")
        s0 = spec_stats(deck)
        rep = ReviewReport(pages=s0["pages"], content_pages=s0["content_pages"], layouts=s0["layouts"],
                           layout_kinds=s0["layout_kinds"], avg_chars=s0["avg_chars"], min_chars=s0["min_chars"])
        rep.score_hints = [f"[提示] 审校没有跑完（{type(e).__name__}），下面只是规格统计",
                           f"页数 {s0['pages']}（内容页 {s0['content_pages']}）· 版式 {s0['layout_kinds']} 种 · "
                           f"内容页均字数 {s0['avg_chars']:g}"]
    stats["stages"]["review"] = {"seconds": round(time.monotonic() - t2, 3)}
    spec = spec_dict(spec_obj)
    again, issues3 = coerce(spec)                 # 审校写了 notes / todo 之后再核一遍（应当原样通过）
    if rework_issues(issues3):
        event(stats, "审校后复核未通过，改交审校动笔前的规格：" + _rework_text(issues3))
        spec = clean
    else:
        issues += [s for s in issues3 if s.startswith(FIXED_PREFIX)]

    st = spec_stats(spec)
    stats["stages"]["plan+write"] = {"seconds": round(stats["stages"]["plan"]["seconds"]
                                                      + stats["stages"]["write"]["seconds"], 2)}
    stats["total_seconds"] = round(time.monotonic() - t_start, 2)
    stats["pages"], stats["layout_kinds"], stats["avg_chars"] = st["pages"], st["layout_kinds"], st["avg_chars"]
    stats["passed"] = rep.passed
    return DeckResult(spec=spec, issues=issues, stats=stats, review=rep, plan=plan)


__all__ = ["build", "build_deck", "normalize_kind", "KINDS", "DeckResult", "assemble", "WRITE_CONCURRENCY"]
