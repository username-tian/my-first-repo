# -*- coding: utf-8 -*-
"""表格出稿流水线（xlsx）：规划工作簿设计（复杂模型）→ 按表并行填数据（快速模型）→ 套公式 → 校修 → 检算 → 成稿规格。

build(kind="xlsx") 的表格线，由 pipeline.build 分派进来（run() 是唯一入口）：
- 规划：一次调用输出工作簿设计（表 / 列 / 行要求 / 行公式模板 / 合计行 / 图表）；没通过校验带着错误清单修一次。
- 撰写：一张表一次调用，只填数据行 {"rows": […]}，并发上限 WRITE_CONCURRENCY；没填出行、或数字列里放了文字 →
  带着问题清单让它重填一次。
- 套公式：规划里的行公式模板由平台逐行套到数据上（不靠模型数行号），所有公式里的占位符换成真实地址
  （schema_xlsx.finalize_sheets），再 coerce_xlsx 做最后一道校验。
- 检算：review_xlsx 用小算式器核对每个公式；有问题的表让规划模型（复杂模型）只改公式设计一次，再套再算
  （修正后的设计没通过校验就改用修正前那份；修正调用失败带着原有问题照常出稿）。
- 按意见重出：规划里写 keep="表名" 的表整张沿用上一版（列 / 合计 / 图表 / 数据都不调模型）。
模型调用最终失败抛 DocgenError（调用方回退单次生成）；cancel 置位抛 asyncio.CancelledError。"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time

from . import prompts_doc as P
from . import runner
from .errors import DocgenError
from .jsoncall import call_json, event, stage_totals
from .pipeline import DeckResult
from .review import dedupe_todo
from .review_xlsx import XlsxReview, review_xlsx
from .schema import FIXED_PREFIX, REWORK_PREFIX, rework_issues
from .schema_doc import TODO_CAP_DOC
from .schema_xlsx import _Fx, coerce_rows, coerce_xlsx, coerce_xlsx_plan, finalize_sheets, xlsx_spec_dict, xlsx_stats

PLAN_MAX_TOKENS = 8000
WRITE_MAX_TOKENS = 6000             # 一张表最多 80 行 × 十来列 ≈ 3k token
WRITE_CONCURRENCY = 3


def _unwrap(data):
    """模型把规划包了一层（{"plan": {…}}）时取里面那份；修复轮的输出同样认。"""
    return data["plan"] if isinstance(data, dict) and isinstance(data.get("plan"), dict) else data


async def plan_xlsx(brief: str, *, chain_complex, kb_extras=None, attach_text=None, previous=None, feedback=None,
                    stats: dict) -> tuple[dict, list[str]]:
    """需求 → (规划 dict, issues)。规划 dict 是 XlsxPlan 的 dict 形态；没通过校验让规划模型修一次，仍不行抛 DocgenError。"""
    today = dt.date.today()
    messages = P.plan_xlsx_messages(brief, kb_extras=kb_extras, attach_text=attach_text, previous=previous, feedback=feedback,
                                    today=f"{today.year} 年 {today.month} 月")
    raw = _unwrap(await call_json(messages, chain_complex, max_tokens=PLAN_MAX_TOKENS, stats=stats, stage="规划", code="plan"))
    plan_obj, issues = coerce_xlsx_plan(raw if isinstance(raw, dict) else {})
    if rework_issues(issues):
        n = len(rework_issues(issues))
        event(stats, f"规划第一稿有 {n} 条需回炉，带着错误清单让规划模型修一次")
        fix = P.plan_xlsx_fix_messages(messages[-1]["content"], raw, rework_issues(issues))
        raw = _unwrap(await call_json(fix, chain_complex, max_tokens=PLAN_MAX_TOKENS, stats=stats, stage="规划修复", code="plan"))
        plan_obj, issues2 = coerce_xlsx_plan(raw if isinstance(raw, dict) else {})
        if rework_issues(issues2):
            raise DocgenError("规划未通过校验：" + "；".join(s[len(REWORK_PREFIX):] for s in rework_issues(issues2)[:4]),
                              stage="plan", stats=stats)
        issues = [f"{FIXED_PREFIX}第一稿规划有 {n} 条需回炉，已按错误清单重做"] + issues2
    plan = xlsx_spec_dict(plan_obj)
    return plan, issues + _resolve_keep(plan, previous)


def _resolve_keep(plan: dict, previous) -> list[str]:
    """按意见重出：规划里写 keep="表名" 的表 → 从上一版取回同名的那张表（挂在 keep_sheet 上），撰写阶段原样带过去。
    对不上的：规划里有这张表的列就照常重做；没有列（按重出规则只写了 keep）就没法做，这张表不出，如实记下来。"""
    issues: list[str] = []
    if not isinstance(previous, dict) or not previous:
        return issues
    by_name = {str(s.get("name") or ""): s for s in (previous.get("sheets") or []) if isinstance(s, dict)}
    kept_sheets = []
    for sh in plan.get("sheets") or []:
        ref = str(sh.get("keep") or "").strip()
        if not ref:
            kept_sheets.append(sh)
            continue
        src = by_name.get(ref) or next((v for k, v in by_name.items() if k.replace(" ", "") == ref.replace(" ", "")), None)
        if src is not None:
            sh["keep_sheet"] = dict(src)
            issues.append(f"{FIXED_PREFIX}「{ref}」按意见重出时沿用上一版整张表")
            kept_sheets.append(sh)
        else:
            sh.pop("keep", None)
            if sh.get("columns"):
                issues.append(f"{FIXED_PREFIX}规划里 keep=「{ref}」对不上上一版的表，改为重做")
                kept_sheets.append(sh)
            else:
                issues.append(f"{FIXED_PREFIX}规划里 keep=「{ref}」对不上上一版的表，规划里也没给这张表的列，这张表没有出")
    plan["sheets"] = kept_sheets
    return issues


def _rows_of(data) -> tuple[list, list]:
    """撰写模型的输出 → (行数据列表, 待填列表)：{"rows": […], "todo": […]}（也认 data / items 包一层、顶层直接是数组）。"""
    if isinstance(data, dict):
        for key in ("rows", "data", "items", "records", "result"):
            v = data.get(key)
            if isinstance(v, list):
                todo = [str(x) for x in (data.get("todo") or []) if str(x or "").strip()] if isinstance(data.get("todo"), list) else []
                return v, todo
        return [], []
    return (list(data), []) if isinstance(data, list) else ([], [])


def _judge(rows_raw, columns: list[dict], where: str) -> tuple[list[dict], list[str], list[str]]:
    """一稿行数据 → (规范行, issues, 必须修的问题)。问题：没有数据行、数字列里放了文字。"""
    fx = _Fx()
    rows = coerce_rows(rows_raw, columns, where, fx)
    problems: list[str] = []
    if not rows:
        problems.append("没有输出任何数据行：按【要有哪些行】逐行输出，每行一个对象")
    texts = [s[len(FIXED_PREFIX):] for s in fx.issues if "数字列里保留了文字" in s]
    if texts:
        problems.append("数字列里放了文字（数字列只能填数字；实在没有依据的格子不要写这个键，并写进 todo）：" + "；".join(texts[:5]))
    return rows, fx.issues, problems


async def write_sheet(sheet_plan: dict, *, book_title: str, brief: str, index: int, total: int, chain_fast,
                      stats: dict) -> tuple[list[dict], list[str], list[str]]:
    """一张表的规划 → (数据行, 待填, issues)；行级问题在这里消化（没填 / 混文字 → 重填一次）。"""
    if isinstance(sheet_plan.get("keep_sheet"), dict):
        src = sheet_plan["keep_sheet"]
        stats.setdefault("sheets", []).append({              # 沿用上一版整张表：原样带过去（不调模型，但也记一笔）
            "index": index, "name": sheet_plan.get("name") or "", "rows": len(src.get("rows") or []),
            "kept": True, "repair": False, "todo": len(src.get("_todo") or [])})
        return list(src.get("rows") or []), list(src.get("_todo") or []), []
    columns = [c for c in (sheet_plan.get("columns") or []) if isinstance(c, dict)]
    stage = f"撰写第{index}张表"
    kw = dict(book_title=book_title, brief=brief)
    data = await call_json(P.write_xlsx_messages(sheet_plan, book_title=book_title, brief=brief, index=index, total=total),
                           chain_fast, max_tokens=WRITE_MAX_TOKENS, stats=stats, stage=stage, code="write")
    rows_raw, todo = _rows_of(data)
    rows, issues, problems = _judge(rows_raw, columns, f"第{index}张表.rows")
    if problems:
        event(stats, f"{stage}：{'；'.join(p.split('：')[0] for p in problems)}，带着问题清单让撰写模型重填一次")
        data = await call_json(P.write_xlsx_fix_messages(sheet_plan, problems=problems, draft=data, **kw), chain_fast,
                               max_tokens=WRITE_MAX_TOKENS, stats=stats, stage=f"{stage}修复", code="write")
        rows_raw2, todo2 = _rows_of(data)
        rows2, issues2, problems2 = _judge(rows_raw2, columns, f"第{index}张表.rows")
        if len(problems2) < len(problems):
            issues = issues2 + [f"{FIXED_PREFIX}第{index}张表首轮{'；'.join(p.split('：')[0] for p in problems)}，重填后已解决"]
            rows, todo = rows2, todo2 or todo
    stats.setdefault("sheets", []).append({"index": index, "name": sheet_plan.get("name") or "", "rows": len(rows),
                                           "kept": False, "repair": bool(problems), "todo": len(todo)})
    return rows, todo, issues


def _formula_fix_messages(sheet: dict, plan_sheet: dict, problems: list[str]) -> list[dict]:
    """公式的检算问题清单 → 让规划模型只改这张表的公式设计。"""
    cols = [{"key": c.get("key"), "title": c.get("title"), "type": c.get("type")} for c in (sheet.get("columns") or [])]
    design = {"columns": cols, "rows": len(sheet.get("rows") or []), "formulas": plan_sheet.get("formulas") or {},
              "totals": sheet.get("totals") or []}
    user = ("平台按你的设计把公式套到了数据上，用小算式器核对时发现下面的问题。请只修正这张表的公式设计"
            "（行公式 formulas 与合计行 totals 里的公式），其它设计不要动，按下面的结构输出 JSON。\n\n"
            f"【这张表】{sheet.get('name') or ''}\n【当前设计】\n{json.dumps(design, ensure_ascii=False)}\n\n"
            "【问题】\n" + "\n".join(f"- {p}" for p in problems[:12])
            + "\n\n【要求】公式仍然用占位符写（{row} / {col:列键} / {first} / {last} / {total:表名.列键}）；"
              "除数为 0 的改成除数不为 0 时才相除（如 =IF({col:y2026}{row}=0,\"\",…)）或换口径；引用了空单元格 / 文字的改成引用有数的格子；"
              "越界的引用收回到表内。\n"
              "【输出】一个 JSON 对象：{\"formulas\": {列键: 公式模板}, \"totals\": [{\"label\": \"合计\", \"sum\": [列键…], \"cells\": {列键: 公式}}]}")
    return [{"role": "system", "content": P.XLSX_PLAN_SYSTEM}, {"role": "user", "content": user}]


def _review(spec: dict, issues: list[str], stats: dict) -> XlsxReview:
    """检算（确定性，不调模型）。它只是附加检查：自己出错不丢已经成稿的工作簿，换成只有规格统计的报告。"""
    try:
        return review_xlsx(spec, issues)
    except Exception as e:  # noqa: BLE001
        event(stats, f"检算没有跑完（成稿不受影响）：{type(e).__name__}: {str(e).strip()[:120]}")
        st = xlsx_stats(spec)
        rep = XlsxReview(sheets=st["sheets"], rows=st["rows"], columns=st["columns"], formulas=st["formulas"],
                         charts=st["charts"], totals_rows=st["totals_rows"], todo_count=len(spec.get("todo") or []))
        rep.score_hints = ["[提示] 检算没有跑完，下面只是规格统计",
                           f"工作表 {st['sheets']} 张 · 数据 {st['rows']} 行 · 公式 {st['formulas']} 个"]
        return rep


async def run(stats: dict, brief: str, *, username: str, pinned: str, kb_extras, attach_text, previous, feedback,
              progress, cancel, models_override) -> DeckResult:
    """表格线的主流程（pipeline.build 分派进来）。见模块说明。"""
    t_start = time.monotonic()
    prog = runner.Progress(progress, cancel)
    prog.check()
    picked = await runner.prepare(stats, username, pinned, models_override)
    chain_complex, chain_fast = picked["complex"], picked["fast"]
    prog.check()

    # ---------- 1. 规划 ----------
    await prog.say(f"设计工作簿（{picked['models']['complex']}）")
    t0 = time.monotonic()
    plan, issues = await plan_xlsx(brief, chain_complex=chain_complex, kb_extras=kb_extras, attach_text=attach_text,
                                   previous=previous, feedback=feedback, stats=stats)
    stats["stages"] = {"plan": {"seconds": round(time.monotonic() - t0, 2), **stage_totals(stats, "规划")}}
    prog.check()
    plan_sheets = [s for s in (plan.get("sheets") or []) if isinstance(s, dict)]
    await prog.say(f"工作簿设计：{len(plan_sheets)} 张表")
    event(stats, f"规划：{len(plan_sheets)} 张表")

    # ---------- 2. 按表并行填数据 ----------
    sem = asyncio.Semaphore(WRITE_CONCURRENCY)
    live = {"now": 0, "max": 0}
    n = len(plan_sheets)

    async def one(i: int, sp: dict):
        prog.check()
        async with sem:
            prog.check()
            live["now"] += 1
            live["max"] = max(live["max"], live["now"])
            try:
                if not isinstance(sp.get("keep_sheet"), dict):
                    await prog.say(f"填写第 {i}/{n} 张表：{sp.get('name') or ''}")
                return await write_sheet(sp, book_title=plan.get("title") or "", brief=brief, index=i, total=n,
                                         chain_fast=chain_fast, stats=stats)
            finally:
                live["now"] -= 1

    t1 = time.monotonic()
    tasks = [asyncio.create_task(one(i, sp)) for i, sp in enumerate(plan_sheets, 1)]
    results = await runner.gather_cancel(tasks, cancel)
    stats["stages"]["write"] = {"seconds": round(time.monotonic() - t1, 2), "sheets": n, "max_concurrency": live["max"],
                                **stage_totals(stats, "撰写")}
    stats["sheets"].sort(key=lambda s: s["index"])           # 各表是并行填的：逐表的记录按序号排好再给人看

    # ---------- 3. 组装：套公式 + 最后一道校验 ----------
    await prog.say("套公式与检算")
    sheets: list[dict] = []
    formulas_by: dict[str, dict[str, str]] = {}
    for sp, (rows, todo, iss) in zip(plan_sheets, results):
        issues += [s for s in iss if s.startswith(FIXED_PREFIX)]
        sh = {"name": sp.get("name") or "", "purpose": sp.get("purpose") or "", "columns": sp.get("columns") or [],
              "rows": rows, "totals": sp.get("totals") or [], "note": sp.get("note") or ""}
        if sp.get("chart"):
            sh["chart"] = sp["chart"]
        if isinstance(sp.get("keep_sheet"), dict):
            # 沿用上一版整张表：列 / 合计 / 图表 / 口径说明都取上一版的（规划里那张表按重出规则只写了 keep）；
            # 行里的公式上一版已经换好了地址，不再套规划里的行公式
            sh = {**sp["keep_sheet"], "rows": rows}
        elif sp.get("formulas"):
            formulas_by[sh["name"]] = dict(sp["formulas"])
        sheets.append(sh)
        for t in todo or []:
            if str(t).strip():
                plan.setdefault("todo", []).append(str(t))

    def _assemble() -> tuple[dict, list[str]]:
        fin, iss = finalize_sheets(sheets, formulas_by)
        todo = [str(t) for t in (plan.get("todo") or [])]
        kept, dup = dedupe_todo(todo)
        if dup:
            iss.append(f"{FIXED_PREFIX}待填清单有 {len(dup)} 条与别的条目是同一件事，已合并")
        if len(kept) > TODO_CAP_DOC:
            iss.append(f"{FIXED_PREFIX}待填清单去重后还有 {len(kept)} 条，封顶 {TODO_CAP_DOC} 条，已截掉 {len(kept) - TODO_CAP_DOC} 条")
            kept = kept[:TODO_CAP_DOC]
        meta = dict(plan.get("meta") or {})
        if not str(meta.get("date") or "").strip():
            meta["date"] = f"{dt.date.today().year} 年 {dt.date.today().month} 月"
        raw = {"version": 1, "kind": "xlsx", "title": plan.get("title") or "", "subtitle": plan.get("subtitle") or "",
               "meta": meta, "assumptions": list(plan.get("assumptions") or []), "sheets": fin, "todo": kept,
               "sources": list(plan.get("sources") or [])}
        obj, iss2 = coerce_xlsx(raw)
        return xlsx_spec_dict(obj), iss + iss2

    spec, iss2 = _assemble()
    if rework_issues(iss2):
        raise DocgenError("成稿规格未通过校验：" + "；".join(s[len(REWORK_PREFIX):] for s in rework_issues(iss2)[:4]),
                          stage="assemble", stats=stats)
    issues += iss2

    # ---------- 4. 检算；公式有问题 → 规划模型只改公式一次 ----------
    rep = _review(spec, issues, stats)
    if rep.formula_problems:
        by_sheet: dict[str, list[str]] = {}
        for p in rep.formula_problems:
            by_sheet.setdefault(p.split("!", 1)[0], []).append(p)
        event(stats, f"公式检算发现 {len(rep.formula_problems)} 处问题，让规划模型修正 {len(by_sheet)} 张表的公式设计")
        fixed_any = False
        for name, probs in by_sheet.items():
            sp = next((s for s in plan_sheets if (s.get("name") or "") == name), None)
            sh = next((s for s in sheets if s["name"] == name), None)
            if sp is None or sh is None:
                continue
            prog.check()
            await prog.say(f"修正「{name}」的公式")
            try:
                data = await call_json(_formula_fix_messages(sh, sp, probs), chain_complex, max_tokens=4000, stats=stats,
                                       stage="公式修正", code="plan")
            except DocgenError as e:                   # 修正调用失败：带着原有问题出稿（公式仍在，Excel 打开时自己算）
                event(stats, f"公式修正没有成功：{e.reason}")
                break
            new_f = data.get("formulas") if isinstance(data, dict) else None
            new_t = data.get("totals") if isinstance(data, dict) else None
            if isinstance(new_f, dict) and new_f:
                formulas_by[name] = {str(k): str(v) for k, v in new_f.items() if isinstance(v, str) and v.strip()}
                fixed_any = True
            if isinstance(new_t, list) and new_t:                        # 给了空数组 = 这张表的合计行不用改（不是「去掉合计行」）
                sh["totals"] = new_t
                fixed_any = True
        if fixed_any:
            spec2, iss3 = _assemble()
            if rework_issues(iss3):                    # 修正后的设计反而没通过校验：改用修正前那份（它是合法的）
                event(stats, "公式修正后的设计没通过校验，改用修正前的成稿："
                      + "；".join(s[len(REWORK_PREFIX):] for s in rework_issues(iss3)[:3]))
            else:
                spec = spec2
                issues += [s for s in iss3 if s not in issues]           # 重新组装时同一处自动修不再记第二遍
                rep = _review(spec, issues, stats)
                if rep.formula_problems:
                    event(stats, f"公式修正后仍有 {len(rep.formula_problems)} 处问题，照原样出稿")

    stats["stages"]["review"] = {"seconds": 0.0}
    stats["stages"]["plan+write"] = {"seconds": round(stats["stages"]["plan"]["seconds"] + stats["stages"]["write"]["seconds"], 2)}
    stats["total_seconds"] = round(time.monotonic() - t_start, 2)
    st = xlsx_stats(spec)
    # stats["sheets"] 是逐表的撰写记录（write_sheet 记的）；工作表张数看 review.sheets，别在这里盖掉它
    stats.update(rows=st["rows"], formulas=st["formulas"], charts=st["charts"])
    stats["passed"] = rep.passed
    return DeckResult(spec=spec, issues=issues, stats=stats, review=rep, plan=plan)


__all__ = ["run", "plan_xlsx", "write_sheet", "PLAN_MAX_TOKENS", "WRITE_MAX_TOKENS", "WRITE_CONCURRENCY"]
