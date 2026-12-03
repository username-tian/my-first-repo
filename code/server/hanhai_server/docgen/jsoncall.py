# -*- coding: utf-8 -*-
"""流水线里模型调用的公共部分：一次调用 → JSON（规划与撰写共用）。

- 都走 llm_client.complete（排队 / 降级 / 计量都在那里）：think=False，非流式拿全文；utility=True——
  无会话的小调用，本地多槽引擎上不碰会话槽。
- 解析走 textproc.json_loose；解析失败按 routers.research._llm_json 的做法追加「只输出 JSON」、
  temperature 0 重试，最多三次（第三次再加一句「括号写全」）；输出被 max_tokens 截断（finish_reason=length）
  时重试把上限翻倍。模型偶尔多写收尾符号、少写一个收尾括号、在 JSON 前后带解释的，extract_json 自己能救回，
  不花重试。
- 限流（HTTP 429）：complete 自己只对同一端点快速重试一次；这里再给最多两次带退避的重试——
  按章并行撰写时几个请求同时打到一把共用的密钥上，429 是最常见的外联失败。
- 每一次端点调用的模型 / 耗时 / token / 结束原因记进 stats["calls"]，值得知道的事记进 stats["events"]。
  stats 里只有模型名，没有任何密钥或地址。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

from .. import llm_client
from ..textproc import json_loose
from .errors import DocgenError

RETRY_SUFFIX = "\n\n（重试：只输出 JSON，不要任何解释文字，不要 Markdown 代码围栏以外的内容）"
RETRY_SUFFIX_LAST = RETRY_SUFFIX + "\n（这是最后一次机会：每个数组、每个对象都写全左右括号，写完从头检查一遍再输出）"
PAUSE_429 = (1.5, 3.5)        # 秒：限流后的两次退避
MAX_TOKENS_CAP = 16000        # 截断后翻倍的上限
# 排障开关（dryrun 自己会置上）：把模型每次返回的原文留在 stats["calls"][i]["text"]。
# 线上不置——stats 可能进日志，不该带正文。
KEEP_TEXT = os.environ.get("HANHAI_DOCGEN_KEEP_TEXT") == "1"


def new_stats() -> dict:
    return {"events": [], "calls": []}


def event(stats: dict | None, text: str) -> None:
    if stats is not None:
        stats.setdefault("events", []).append(text)


def _emsg(e: BaseException) -> str:
    """失败文案：httpx.ReadTimeout 等异常 str() 为空串——回退异常类型名（与 research._emsg 同口径）。"""
    return (str(e).strip() or type(e).__name__)[:120]


def _status(e: BaseException) -> int:
    code = getattr(getattr(e, "response", None), "status_code", None)
    try:
        return int(code) if code else 0
    except (TypeError, ValueError):
        return 0


def _rate_limited(e: BaseException) -> bool:
    """这一轮失败是不是限流：complete 最后抛的是末个候选的异常，逐候选的失败挂在 e.errors 上。"""
    if _status(e) == 429:
        return True
    return any(_status(x) == 429 for x in (getattr(e, "errors", None) or []))


def _record(stats: dict | None, stage: str, st: dict, seconds: float, text: str, prompt_chars: int = 0) -> None:
    if stats is None:
        return
    usage = st.get("usage") if isinstance(st.get("usage"), dict) else {}
    pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    rec = {
        "stage": stage, "model": st.get("model") or "", "seconds": round(seconds, 2),
        "prompt_tokens": pt, "completion_tokens": ct, "prompt_chars": int(prompt_chars),
        # 端点不回 usage 时按字数估（中文 JSON 约 0.7 token/字），标 estimated
        "completion_tokens_est": ct == 0 and len(text) > 0,
        "estimated_tokens": 0 if ct else int(len(text) * 0.7),
        "finish": st.get("finish_reason") or "",
        "attempts": len(st.get("calls") or []),       # complete 内部的端点尝试次数（含重试 / 降级）
        "error": st.get("error") or "",
    }
    if KEEP_TEXT and text:
        rec["text"] = text
    stats.setdefault("calls", []).append(rec)


async def _raw(messages: list, chain: list, *, temperature: float, max_tokens: int,
               stats: dict | None, stage: str) -> str:
    st: dict = {}
    t0 = time.monotonic()
    out = ""
    plen = sum(len(str(m.get("content") or "")) for m in messages if isinstance(m, dict))
    try:
        out = await llm_client.complete(messages, chain, temperature=temperature, think=False,
                                        max_tokens=max_tokens, stats=st, utility=True)
        return out
    except Exception as e:
        st["error"] = _emsg(e)
        raise
    finally:
        _record(stats, stage, st, time.monotonic() - t0, out or "", plen)


async def _call(messages: list, chain: list, *, temperature: float, max_tokens: int,
                stats: dict | None, stage: str) -> str:
    n = 0
    while True:
        n += 1
        try:
            return await _raw(messages, chain, temperature=temperature, max_tokens=max_tokens, stats=stats, stage=stage)
        except Exception as e:
            if n <= len(PAUSE_429) and _rate_limited(e):
                event(stats, f"{stage}：模型限流（HTTP 429），{PAUSE_429[n - 1]:g} 秒后重试")
                await asyncio.sleep(PAUSE_429[n - 1])
                continue
            raise


_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.S)


def _top_starts(text: str) -> list[int]:
    """不在字符串里、也不在别的括号里面的 `{` / `[` 的位置——顶层 JSON 值的起点。"""
    out: list[int] = []
    depth, in_str, esc = 0, False, False
    for k, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            if depth == 0:
                out.append(k)
            depth += 1
        elif ch in "]}":
            depth = max(0, depth - 1)
    return out


def _leading_json(text: str):
    """合法 JSON 前面带了解释、或后面多写了收尾符号（规划模型出过 `…}]}]}`）时取那个 JSON：
    只从第一个顶层值的起点解析一个完整对象，后面多出来的不管。
    第一个顶层值自己就坏了（字符串引号错位、被截断）→ None：不拿后面的碎片充数，照常走重试。"""
    starts = _top_starts(text)
    if not starts:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(text[starts[0]:])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


_CLOSE_FIXES = ("]", "}", "]]", "]}", "}}", "]]]", "]}}", "]}}}")
_KEY_BOUNDARY = re.compile(r',\s*"')


def _sane(obj) -> bool:
    """补括号之后结构得说得通：每个列表里的元素类型一致（行都是数组、条目都是对象）——
    类型混着说明括号补错了位置（真模型的一份坏稿能补出 3 种「合法」JSON，只有补对的那种结构是一致的）。"""
    if isinstance(obj, dict):
        return all(_sane(x) for x in obj.values())
    if isinstance(obj, list):
        return all(_sane(x) for x in obj) and len({type(x) for x in obj}) <= 1
    return True


def _close_fix(text: str):
    """模型漏写了收尾括号（真模型出过 `"rows":[[…],[…],"notes":"…"`，漏了 rows 的 `]`）：
    在解析报错前最近的几个「, "键名"」的逗号之前（由近及远）、以及报错位置本身，试着补 1–4 个收尾括号
    （可带一个逗号）；补完整份 JSON 能解析、是个对象、且列表里元素类型一致才算数。
    错在末尾的多半是被截断，不补（那是重试的事）。"""
    s = text.strip()
    if not s or s[0] not in "{[":
        return None
    try:
        json.loads(s)
    except json.JSONDecodeError as e:
        pos = e.pos
    except ValueError:
        return None
    else:
        return None
    if pos >= len(s) - 1:
        return None
    spots = sorted({m.start() for m in _KEY_BOUNDARY.finditer(s, 0, pos)} | {pos}, reverse=True)[:4]
    for at in spots:
        for cand in _CLOSE_FIXES:
            for sep in ("", ","):
                try:
                    obj = json.loads(s[:at] + cand + sep + s[at:])
                except ValueError:
                    continue
                if isinstance(obj, dict) and _sane(obj):
                    return obj
    return None


def extract_json(text: str):
    """模型全文 → JSON（dict / list），解析不出返回 None。先 json_loose；它没给出对象时，就从头解析出一个
    完整的对象（忽略 JSON 前后多出来的文字，也不拿内层的数组充数）；再试着补上少写的收尾括号；
    最后才取代码围栏里的内容。"""
    if not text or not text.strip():
        return None
    data = json_loose(text)
    if isinstance(data, dict):
        return data
    lead = _leading_json(text)
    if lead is not None:
        return lead
    fixed = _close_fix(text)
    if fixed is not None:
        return fixed
    if data is not None:
        return data
    m = _FENCE.search(text)
    if m and m.group(1).strip():
        return json_loose(m.group(1))
    return None


async def call_json(messages: list, chain: list, *, max_tokens: int, stats: dict | None = None,
                    stage: str = "", temperature: float = 0.3, code: str = ""):
    """一次「调用 → JSON」。返回解析出的 dict / list。stage 是给人看的阶段名（进 stats），
    code 是给调用方分类用的阶段代码（plan / write，落在 DocgenError.stage 上）。
    解析失败：temperature 0 重试，最多三次（截断则同时把上限翻倍；第三次再加一句「括号写全」）；
    仍失败 → DocgenError。模型调用失败（全链不可达、限流没恢复、超时）→ DocgenError。取消照常抛 asyncio.CancelledError。"""
    stats = stats if stats is not None else {}
    stats.setdefault("events", [])
    stats.setdefault("calls", [])
    where = {"stage": code or stage}
    if not chain:
        raise DocgenError("没有可用的模型端点（该账号的对话名单里没有可达的模型）", **where, stats=stats)
    msgs = [dict(m) for m in messages]
    limit = int(max_tokens)
    out, finish = "", ""
    for attempt in (1, 2, 3):
        temp = temperature if attempt == 1 else 0.0
        try:
            out = await _call(msgs, chain, temperature=temp, max_tokens=limit, stats=stats, stage=stage)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            raise DocgenError(f"模型调用失败：{_emsg(e)}", **where, stats=stats) from e
        data = extract_json(out)
        if data is not None:
            return data
        finish = stats["calls"][-1].get("finish", "") if stats.get("calls") else ""
        if attempt == 1:
            if finish == "length":
                event(stats, f"{stage}：输出被长度上限截断（{len(out)} 字），上限翻倍并按 temperature 0 重试一次")
                limit = min(limit * 2, MAX_TOKENS_CAP)
            else:
                event(stats, f"{stage}：输出不是可解析的 JSON（{len(out)} 字），已按 temperature 0 重试一次")
            msgs[-1] = {**msgs[-1], "content": msgs[-1]["content"] + RETRY_SUFFIX}
        elif attempt == 2:
            if finish == "length":
                limit = min(limit * 2, MAX_TOKENS_CAP)
                event(stats, f"{stage}：重试后输出仍被长度上限截断（{len(out)} 字），上限再翻倍并试最后一次")
            else:
                event(stats, f"{stage}：重试一次后仍不是可解析的 JSON（{len(out)} 字），再试最后一次")
            msgs[-1] = {**msgs[-1], "content": msgs[-1]["content"] + RETRY_SUFFIX_LAST}
    raise DocgenError(f"模型三次都没有返回可解析的 JSON（最后一次 {len(out)} 字，结束原因 {finish or '未知'}）",
                      **where, stats=stats)


def stage_totals(stats: dict | None, prefix: str = "") -> dict:
    """stats["calls"] 里阶段名以 prefix 开头的调用（「规划」含「规划修复」，「撰写」含各章及其修复）合计：
    {"calls", "prompt_tokens", "completion_tokens"}；端点没回 usage 的那次按字数估算计入输出 token。"""
    calls = [c for c in (stats or {}).get("calls", []) if str(c.get("stage", "")).startswith(prefix)]
    pt = sum(int(c.get("prompt_tokens") or 0) for c in calls)
    ct = sum(int(c.get("completion_tokens") or 0) or int(c.get("estimated_tokens") or 0) for c in calls)
    return {"calls": len(calls), "prompt_tokens": pt, "completion_tokens": ct}
