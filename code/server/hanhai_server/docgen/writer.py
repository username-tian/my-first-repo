# -*- coding: utf-8 -*-
"""撰写阶段：简单模型按章把规划页写成成稿页（每页的完整字段，长度与条数照契约）。

write_chapter() 对每一页走三条路里的第一条走得通的：
  1. 一轮撰写 → 校修通过（且不「太薄」）→ 采用；
  2. 没通过（版式名不认识、条数不足、行列数对不上、版式 / 标题与规划不符）或太薄 → 带着错误清单让撰写
     模型只重写这些页，修一次；修好的采用（太薄的页只要更厚且合法就换）；
  3. 仍不行 → 这一页降级为 bullets：把手头文字（原稿里的条目、行，加上规划里的要点事实）平铺成整句。
模型调用本身失败（两次都解析不出 JSON、端点全不可达、限流没恢复）→ DocgenError。

规划里带 keep_page 的页（按意见重出时沿用的上一版页）原样带过去，不调模型。

chapter_plan 是规划里的一章：{"title", "tagline", "pages": [PagePlan 的 dict, …]}，可以带上下文键
index（第几章）/ outline（各章标题）/ brief（用户需求原文）/ deck_subtitle，见 prompts.write_messages。"""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

from . import prompts
from .jsoncall import call_json, event
from .schema import (FIXED_PREFIX, REWORK_PREFIX, clip_text, coerce_page, norm_text,
                     numeric_shortfall, page_chars, rework_issues)

WRITE_MAX_TOKENS = 6000           # 一章最多 5 页 × 约 500 字 JSON ≈ 2k token，留足余量
NUMERIC_FLAG = "是数字版式"        # _judge 记在问题清单里的标记：这一页是数字版式但没有数可画


def thin_limit(layout: str) -> int:
    """这一版式的「太薄」线：正文（标题 + kicker + 条目文字）低于它就让撰写模型补写一次（见 prompts.FULLNESS）。"""
    return prompts.thin_floor(layout)


def pages_of(data) -> list:
    """撰写模型的输出 → 页列表：{"pages": […]}（也认 data / items 包一层的、顶层直接是数组的、每页再包 page 的）。"""
    if isinstance(data, dict):
        for key in ("pages", "data", "items", "slides", "result"):
            v = data.get(key)
            if isinstance(v, list):
                data = v
                break
            if isinstance(v, dict) and isinstance(v.get("pages"), list):
                data = v["pages"]
                break
        else:
            return []
    if not isinstance(data, list):
        return []
    out = []
    for it in data:
        if isinstance(it, dict) and isinstance(it.get("page"), dict) and "layout" not in it:
            it = it["page"]
        out.append(it)
    return out


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a or "", b or "").ratio() if (a or b) else 0.0


def _layout_of(raw) -> str:
    return str(raw.get("layout") or raw.get("type") or "").strip().lower() if isinstance(raw, dict) else ""


def _match(want: list[int], pages: list, raws: list) -> list[tuple[int, int | None]]:
    """规划页（章内序号 want）↔ 模型输出的页（raws 的下标）。输出页数相同且逐一同版式时直接按位置；
    否则按「同版式 + 标题相似度」整体贪心配对（模型偶尔调换顺序）。对不上的规划页给 None。"""
    if len(raws) == len(want) and all(_layout_of(raws[k]) == str(pages[i - 1].get("layout")) for k, i in enumerate(want)):
        return list(zip(want, range(len(want))))
    pairs = []
    for k, i in enumerate(want):
        plan = pages[i - 1]
        pl, pt = str(plan.get("layout") or ""), str(plan.get("title") or "")
        for j, raw in enumerate(raws):
            s = _sim(pt, str(raw.get("title") or "") if isinstance(raw, dict) else "")
            if _layout_of(raw) == pl:
                s += 1.0
            pairs.append((s, k, j))
    pairs.sort(key=lambda x: -x[0])
    got: dict[int, int] = {}
    used: set[int] = set()
    for s, k, j in pairs:
        if k in got or j in used or s < 0.3:
            continue
        got[k] = j
        used.add(j)
    return [(i, got.get(k)) for k, i in enumerate(want)]


def _judge(plan: dict, raw, pos: str) -> tuple[dict | None, list[str], list[str], bool, int]:
    """一页的原稿 → (成稿页 dict | None, 这一页的 issues, 必须修的问题, 是否太薄, 字数)。
    标题与规划差得远的按规划恢复；kicker 没写就补规划里的。"""
    page, issues = coerce_page(raw, pos)
    if page is None:
        hard = rework_issues(issues) or [f"{pos}没有可用内容"]
        return None, issues, hard, False, 0
    d = page.model_dump()
    want_layout = str(plan.get("layout") or d["layout"])
    hard = []
    if d["layout"] != want_layout:
        hard.append(f"{REWORK_PREFIX}{pos}版式应为 {want_layout}，写成了 {d['layout']}")
    short = numeric_shortfall(d)
    if short:
        # 数字版式画面主体就是那些数：一大半不是数（「（待填）」「—」、0）这页等于没画，必须重写
        hard.append(f"{REWORK_PREFIX}{pos}是数字版式，{short}/{len(d.get('items') or [])} 个条目的 value 不是正数"
                    "（写成了「（待填）」「—」或 0）：没有实数就按规划给（测算）/（目标）估算并登记到 todo，不要留空")
    ptitle = norm_text(plan.get("title"), 30)
    if ptitle and _sim(ptitle, d["title"]) < 0.6:
        d["title"] = ptitle
        issues = issues + [f"{FIXED_PREFIX}{pos}.title 与规划不一致，已按规划恢复"]
    if not d.get("kicker") and plan.get("kicker"):
        d["kicker"] = norm_text(plan["kicker"], 24)
    if not d.get("notes") and str(plan.get("notes") or "").strip():
        d["notes"] = norm_text(plan["notes"], 200)           # 撰写模型偶尔留空 notes：先拿规划里的讲者提示垫上
        issues = issues + [f"{FIXED_PREFIX}{pos}.notes 没写，先用规划里的讲者提示补上"]
    chars = page_chars(d)
    return d, issues, hard, chars < thin_limit(want_layout), chars


def _sentence(it: dict) -> str:
    lead = " ".join(str(it[k]).strip() for k in ("time", "value", "head", "label")
                    if isinstance(it.get(k), str) and it[k].strip())
    body = [str(it[k]).strip() for k in ("text", "source") if isinstance(it.get(k), str) and it.get(k).strip()]
    if isinstance(it.get("points"), list):
        body += [p.strip() for p in it["points"] if isinstance(p, str) and p.strip()]
    s = (lead + "：") if lead else ""
    return (s + "；".join(body)).strip("：")


def _flatten(raw) -> list[str]:
    """一页原稿里能拿到的文字 → 一句一句（条目拼成「小标题：说明」，表格行拼成「维度：各方」，去重保序）。"""
    out: list[str] = []
    if not isinstance(raw, dict):
        return out

    def add(s) -> None:
        t = norm_text(s)
        if len(t) >= 4 and t not in out:
            out.append(t)

    items = raw.get("items")
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict):
            add(_sentence(it))
        elif isinstance(it, str):
            add(it)
    cols = [str(c).strip() for c in raw["columns"] if isinstance(c, str)] if isinstance(raw.get("columns"), list) else []
    rows = raw.get("rows")
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, list) and row:
            cells = [str(c).strip() for c in row]
            rest = "｜".join(f"{cols[k] if k < len(cols) else ''} {cells[k]}".strip() for k in range(1, len(cells)))
            add(f"{cells[0]}：{rest}" if rest else cells[0])
    for key in ("note", "text", "head"):
        if isinstance(raw.get(key), str):
            add(raw[key])
    return out


def downgrade(plan: dict, raw) -> tuple[dict, list[str]]:
    """一页降级为 bullets：原稿里的条目 / 行 + 规划里的要点事实，一句一条（head ≤60 当整句，points 留空）。"""
    texts = _flatten(raw)
    for x in plan.get("points") or []:
        t = norm_text(x)
        if t and t not in texts:
            texts.append(t)
    if len(texts) < 3:
        fallback = f"{norm_text(plan.get('kicker')) or '本页'}要点：{norm_text(plan.get('title'))}"
        texts += [fallback] * (3 - len(texts))
    pos = "降级页"
    page = {
        "layout": "bullets",
        "title": norm_text(plan.get("title"), 30) or "（未命名页）",
        "kicker": norm_text(plan.get("kicker") if plan.get("kicker") else raw.get("kicker") if isinstance(raw, dict) else "", 24),
        "notes": norm_text(plan.get("notes") if plan.get("notes") else raw.get("notes") if isinstance(raw, dict) else "", 200),
        "items": [{"head": clip_text(t, 60), "points": []} for t in texts[:6]],
    }
    fixed, issues = coerce_page(page, pos)
    if fixed is None:                          # 理论上到不了（上面的拼法必然合法）：兜一手，保证有页可交
        page["items"] = [{"head": clip_text(norm_text(x) or "（待补充）", 60), "points": []}
                         for x in ([*(plan.get("points") or [])] * 3)[:3]]
        fixed, issues = coerce_page(page, pos)
    return (fixed.model_dump() if fixed is not None else page), issues


async def write_chapter(chapter_plan, *, deck_title, chain_fast, stats: dict | None = None) -> tuple[list[dict], list[str]]:
    """一章的规划 → (这一章的成稿页 dict 列表，顺序与规划一致；issues)。
    页面级的问题都在这里消化掉（修一次 → 降级 bullets），不会因为某一页不好让整章失败；
    模型调用最终失败抛 DocgenError。"""
    stats = stats if stats is not None else {}
    stats.setdefault("events", [])
    stats.setdefault("calls", [])
    cp = chapter_plan if isinstance(chapter_plan, dict) else {}
    pages = [p for p in (cp.get("pages") or []) if isinstance(p, dict)]
    n = len(pages)
    index = int(cp.get("index") or 0)
    where = f"第{index}章" if index else "本章"
    stage = f"撰写第{index}章" if index else "撰写"
    issues: list[str] = []                      # 章级的问题（页数对不上之类）
    page_issues: dict[int, list[str]] = {}      # 每一页自己的问题；页被重写 / 降级后换成新一稿的，首轮的不再留
    result: dict[int, dict | None] = {}
    raw_of: dict[int, Any] = {}

    def pos_of(i: int) -> str:
        return f"{where}第{i}页"

    def floor_of(i: int) -> int:
        return thin_limit(pages[i - 1].get("layout"))

    want = []
    for i, p in enumerate(pages, 1):
        if isinstance(p.get("keep_page"), dict):
            result[i] = p["keep_page"]                 # 沿用上一版的页：原样带过去
        else:
            want.append(i)
    fails = []
    if want:
        data = await call_json(prompts.write_messages(cp, deck_title=deck_title), chain_fast,
                               max_tokens=WRITE_MAX_TOKENS, stats=stats, stage=stage, code="write")
        raws = pages_of(data)
        if len(raws) != len(want):
            issues.append(f"{FIXED_PREFIX}{where}规划 {len(want)} 页、模型输出 {len(raws)} 页")
        for i, j in _match(want, pages, raws):
            raw = raws[j] if j is not None else None
            raw_of[i] = raw
            d, iss, hard, thin, chars = _judge(pages[i - 1], raw, pos_of(i))
            page_issues[i] = list(iss)
            result[i] = d
            if hard or thin:
                fails.append({"index": i, "errors": (hard if hard else []) + (
                    [f"{pos_of(i)}页面太薄：正文只有 {chars} 字，这一版式的整页目标不少于 {floor_of(i)} 字"
                     "（条目取足建议条数、长字段写到上限的 80–95%）"]
                    if thin and not hard else []),
                    "raw": raw, "thin_only": bool(thin and not hard), "chars": chars, "valid": d is not None,
                    "numeric": any(NUMERIC_FLAG in h for h in hard)})
    still = []
    if fails:
        event(stats, f"{stage}：{len(fails)} 页没通过校验或太薄，带着错误清单让撰写模型重写一次")
        data = await call_json(prompts.write_fix_messages(cp, deck_title=deck_title, fails=fails), chain_fast,
                               max_tokens=WRITE_MAX_TOKENS, stats=stats, stage=f"{stage}修复", code="write")
        raws = pages_of(data)
        for f, (i, j) in zip(fails, _match([f["index"] for f in fails], pages, raws)):
            raw = raws[j] if j is not None else None
            d, iss, hard, thin, chars = _judge(pages[i - 1], raw, pos_of(i))
            # 重写稿：合法且版式对得上，并且（原来不合法，或数字版式补上了数，或）比原来厚 → 采用；
            # 只是偏薄的页没变厚就留原稿
            better = (d is not None and not hard
                      and (chars > f["chars"] or not f["valid"] or f.get("numeric")))
            if better:
                prev = result.get(i) or {}
                if len(str(prev.get("notes") or "")) > len(str(d.get("notes") or "")):
                    # 重写稿只补正文、把 notes 丢了（或只垫了规划的短提示）：这一页讲法没变，沿用首轮的讲者备注
                    d = {**d, "notes": prev["notes"]}
                    iss = iss + [f"{FIXED_PREFIX}{pos_of(i)}重写稿的讲者备注没写或更短，沿用首轮的讲者备注"]
                raw_of[i], result[i] = raw, d
                page_issues[i] = iss + [f"{FIXED_PREFIX}{pos_of(i)}首轮没通过（{_why(f['errors'], pos_of(i))}），重写后已解决"]
                if thin:
                    page_issues[i].append(f"{FIXED_PREFIX}{pos_of(i)}补写后正文 {chars} 字，仍偏薄（这一版式希望 "
                                          f"{floor_of(i)} 字以上），先采用")
            elif not f["thin_only"]:
                still.append(f)

    for f in still:
        i = f["index"]
        page, iss = downgrade(pages[i - 1], raw_of.get(i))
        result[i] = page
        page_issues[i] = iss + [f"{FIXED_PREFIX}{pos_of(i)}重写一次仍未通过（{_why(f['errors'], pos_of(i)) or '没通过校验'}），"
                                "已降级为要点页（手头文字平铺）"]
        event(stats, f"{stage}：{pos_of(i)}降级为要点页")

    out = [result[i] if result.get(i) is not None else downgrade(pages[i - 1], raw_of.get(i))[0]
           for i in range(1, n + 1)]
    issues += [s for i in sorted(page_issues) for s in page_issues[i]]
    stats.setdefault("chapters", []).append({
        "chapter": index, "title": str(cp.get("title") or ""), "pages": n, "written": len(want),
        "kept": n - len(want), "repair": bool(fails), "downgraded": len(still),
        "chars": [page_chars(p) for p in out]})
    return out, issues


def _body(issue: str) -> str:
    """issue 的正文（去掉「已自动修：」/「需回炉：」前缀；没有前缀的原样）。"""
    s = str(issue)
    for pre in (REWORK_PREFIX, FIXED_PREFIX):
        if s.startswith(pre):
            return s[len(pre):]
    return s


def _why(errors: list, pos: str, n: int = 2) -> str:
    """问题清单的前 n 条拼成一句原因（去掉前缀与页位置前缀，位置由外层的句子里给）。"""
    out = []
    for e in list(errors)[:n]:
        b = _body(e)
        out.append(b[len(pos):] if pos and b.startswith(pos) else b)
    return "；".join(out)


__all__ = ["write_chapter", "pages_of", "downgrade", "thin_limit", "WRITE_MAX_TOKENS"]
