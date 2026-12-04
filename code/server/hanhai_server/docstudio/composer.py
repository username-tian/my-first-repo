# -*- coding: utf-8 -*-
"""内容生产（D164 设计稿 §3.4 / §3.8）：需求 → 规范 Markdown（源）；意见 + 源 → 新的源。模型只写内容，不写结构。

对外两个入口。模型调用一律经注入的 awaitable complete(chain, messages, *, max_tokens=None, stats=None, **kw) -> str；
不给 complete 就用 hanhai_server.llm_client.complete（think=False、utility=True，排队 / 降级 / 计量都在那里）。
- draft(...) -> DraftResult(markdown, warnings, stats)
    判断长短 → 短文一次写成；长文与演示先出大纲（Markdown，只有标题与每部分一句话要点）→ 分章撰写（并行 ≤ 3 路）→
    拼装 → 校验器（mdcheck.check：能自动修的直接修）→ 门槛判断 → 定点补写。
- revise(...) -> (新源, 提示)：只把意见点到的部分交给模型改写，其余部分按原文偏移逐字拼回（_Document.splice），拼接后再核对
    一遍（_untouched_ok）；唯一容许的差别是增删了章之后顺延的章序号（options["renumber"]=False 可关）。
    意见里点名的新页数 / 字数沿用为新的目标并写回调用方的 options。

重型路径（小模型对策，§3.8）：level="weak" 一开始就走；"auto" 校验不通过（有错误 / 骨架清单命中不足 / 篇幅明显不达标）才转入；
"strong" 不转入（只做格式修正与一次带着错误清单的补写）。重型 = 套该文种的内容骨架（缺的必备章节补成新章）→
带范例分节重写 → 定点补写（校验器指出哪一节不达标就只补那一节）→ 仍不达标的节出 2 份、按校验错误数与结构完整度选优。
weak 下规划与首章一开始就各出 2 份。调用总上限默认是首稿调用数的 2 倍（HEAVY_CALL_FACTOR；extras["call_budget"] 可改）。

红线：
- 日志、异常消息、stats 里都不带需求原文与文稿正文（只有字数、条数、阶段名、模型名）；
- 每次模型调用都有 max_tokens 上限，并按模型的上下文窗口先裁范例、再裁资料（_fit）；
- 模型输出不合规范按 §3.2 两级处理，绝不返回空稿——实在出不来就抛 ComposerError（中文一句话，service 层转给用户）；
- cancel 置位立刻停并抛 asyncio.CancelledError，并行的调用一并掐断、不留悬挂协程（gather_cancel，本模块自己的一份）。

draft 的 options 里认的键：pages_hint（演示页数）、words_hint / chars_hint（目标字数）、title；extras 里认的键：title、doc_kind（指定
文种）、kb / material（资料片段）、attach / attach_text（附件文字）、notes（补充要求）、outline（调用方已有的大纲，给了就不再规划）、
username（没给链时按谁的名单选模型）、call_budget（调用总上限）。
revise 的 options 里认的键：pages_hint、words_hint / chars_hint、kb / material、username、renumber（默认 True）。
本模块不连库（只有「没给链」时才读一次出稿分工设置来选默认链），不 import routers，不依赖 docgen 的流水线。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from ..docclean import document_body
from ..textproc import json_loose
from . import prompts
from .prompts import skeletons as sk

LEVELS = ("auto", "strong", "weak")
PARALLEL = 3                      # 分章撰写 / 修改的并行上限
HEAVY_CALL_FACTOR = 2.0           # 调用总上限 = 首稿调用数 × 它
LONG_CHARS = 1500                 # 目标正文超过这个字数走「大纲 → 分章」
DEFAULT_CHARS = {"docx": 3000, "pdf": 3000}     # 没点名篇幅、也认不出文种时的目标字数
DEFAULT_DECK_PAGES = 10           # 演示没点名页数时的内容页数（旧流水线默认 4 章 10 个内容页、合计 18–19 页的那一档）
LENGTH_MIN = 0.6                  # 正文低于目标字数的 60% 算「篇幅明显不达标」
PAGES_MIN = 0.8                   # 内容页低于目标页数的 80% 算篇幅不达标
SKELETON_MIN = {"docx": 0.6, "pdf": 0.6, "pptx": 0.5}       # 骨架必备章节命中率低于它转入重型路径
MAX_TOKENS = {"plan": 1500, "write": 2600, "rewrite": 2600, "short": 3200, "fix": 1600, "choose": 8, "select": 400}
MIN_TOKENS = 512                  # 输出上限被上下文挤占时的下限
LOCAL_CTX, EXT_CTX, CTX_MARGIN = 8192, 32768, 700            # 注册表没填 context_len 时的假定窗口与余量（4B 实测口径）
MATERIAL_ITEMS, MATERIAL_ITEM_CHARS, ATTACH_CHARS = 6, 500, 3000     # 进提示词的资料上限
# 版式标记清单：与 render/pptx.py 的 LAYOUTS / PLATFORM 同序（那边是真值；这里只用于判断一页的要点条数够不够）
LAYOUTS = ("bullets", "cards", "steps", "timeline", "compare", "table", "kpi", "composition", "funnel", "distribution",
           "roles", "pairs")
PLATFORM = ("summary", "todo", "closing")     # 平台页标记：不占章内位置，渲染时挪到固定位置
PAGE_MIN_ROWS = {"cards": 2, "table": 2, "roles": 2, "closing": 1, "todo": 1}     # 各版式至少几行；没列的按要点页算 3 行
DECK_MIN_PAGES, DECK_MAX_PAGES = 2, 5          # 演示每章的内容页数范围（渲染引擎的口径：超出只告警）
PLAN_RETRY = ("\n\n（上一次的输出里没有找到「## 」起头的章标题。这一次从「# 」标题行开始写，"
              "每一章占一行「## 章名」，下一行写「要点：…」，章下的节 / 页用「### 」另起一行。）")
PLACEHOLDER = "（这一部分的内容没能生成"      # 某一部分没写出来时留在稿里的占位说明的开头（评估时按「没有内容」处理，交给补写）

_CHECKER: Any = None              # mdcheck 模块（首次用到才导入；单测用替身换掉它）


# ============================ 对外类型 ============================

class ComposerError(Exception):
    """内容生产失败。message 是给用户看的一句话（不带需求原文与正文）；status 是建议的状态码
    （503 依赖不可用 / 模型失败；400 请求不成立；422 改不出合格的内容）；stage 是失败所在阶段；
    reason 只给日志看（阶段名 + 异常类型），同样不带内容；stats 是到失败为止的统计。"""

    def __init__(self, message: str, *, status: int = 503, stage: str = "", reason: str = "", stats: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.stage = stage
        self.reason = reason or message
        self.stats = stats or {}


class _OutOfBudget(Exception):
    """调用总上限用完（内部信号：各阶段接住后带着手头的结果收尾）。"""


@dataclass
class DraftResult:
    markdown: str
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)     # 各阶段调用次数 / token / 耗时、是否走了重型路径及原因，见 _stats


# ============================ 进度与取消 ============================

class Progress:
    """进度回调 + 取消位。check() 在每个阶段之间调（置位抛 asyncio.CancelledError）；say() 只是提示，出错不往外抛。"""

    def __init__(self, progress=None, cancel: asyncio.Event | None = None) -> None:
        self.progress = progress
        self.cancel = cancel

    def check(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise asyncio.CancelledError("出稿已取消")

    async def say(self, text: str) -> None:
        if self.progress is None:
            return
        try:
            r = self.progress(text)
            if asyncio.iscoroutine(r) or isinstance(r, asyncio.Future):
                await r
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— 进度回调只是提示，出错不影响出稿；取消要照常往外传
            pass


async def _drain(tasks: list) -> None:
    """等被取消的任务收尾：不响应取消的最多再等 3 秒，不无限等。"""
    pending = [t for t in tasks if not t.done()]
    if not pending:
        return
    try:
        await asyncio.wait(pending, timeout=3.0)
    except asyncio.CancelledError:
        for t in pending:
            t.cancel()


async def gather_cancel(tasks: list, cancel: asyncio.Event | None) -> list:
    """等一组并行任务全部结束并按原顺序返回结果。取消位置位时把它们全部掐断再抛 CancelledError；
    任何一个出错也把其余的掐断。监听取消的那个任务在 finally 里一并收掉——不留悬挂协程。"""
    if not tasks:
        return []
    ts = [asyncio.ensure_future(t) for t in tasks]
    watcher = None
    if cancel is not None:
        async def _watch() -> None:
            await cancel.wait()
            for t in ts:                       # 取消：连正在等模型的调用一起掐断，不等它返回
                t.cancel()
        watcher = asyncio.ensure_future(_watch())
    try:
        return await asyncio.gather(*ts)
    except BaseException:
        for t in ts:
            t.cancel()
        await _drain(ts)
        raise
    finally:
        if watcher is not None:
            watcher.cancel()
            await _drain([watcher])


# ============================ 文本工具 ============================

_H = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_LIST = re.compile(r"^(?:[-*+•·]|\d{1,2}[.、)])\s+")
_FENCE = re.compile(r"^```[a-zA-Z]*[ \t]*\n(.*)\n```[ \t]*$", re.S)
_LAYOUT_LINE = re.compile(r"^:::\s*([a-zA-Z-]+)")
_WS = re.compile(r"\s+")


def _heads_of(lines: list[str]) -> list[tuple[int, int]]:
    """各行里的标题：(行号, 层级)。"""
    return [(i, len(m.group(1))) for i, ln in enumerate(lines) if (m := _H.match(ln.strip()))]


def _merge_marker_pages(lines: list[str]) -> list[str]:
    """演示里「只有标题和平台页标记、没有内容」的一页（模型把「### 一句话结论 / ::: summary」当成了标签，
    内容另起了一页）：把标记挪到下一页的标题下面，去掉这个空页。"""
    out, i, n = [], 0, len(lines)
    while i < n:
        m = _H.match(lines[i].strip())
        if m and len(m.group(1)) == 3:
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            k = j + 1 if j < n else n
            while k < n and not lines[k].strip():
                k += 1
            mk = _LAYOUT_LINE.match(lines[j].strip()) if j < n else None
            nxt = _H.match(lines[k].strip()) if k < n else None
            if mk and mk.group(1).lower() in PLATFORM and nxt and len(nxt.group(1)) == 3:
                out += [lines[k].strip(), "", lines[j].strip(), ""]
                i = k + 1
                while i < n and not lines[i].strip():
                    i += 1
                continue
        out.append(lines[i])
        i += 1
    return out


_MARK_TITLE = re.compile(r"^:::\s*([a-zA-Z-]+)\s*(?:页)?\s*[:：、，,\s-]*(.*)$")     # 页标题里误写的版式标记：「### ::: todo 页：待补数据清单」


def _strip_mark_titles(lines: list[str]) -> list[str]:
    """标题文字以「::: xxx」开头的，把标记从标题里拿掉（标记行另写）：真模型会把「::: todo 页」当成页标题写。"""
    out = []
    for ln in lines:
        s = ln.strip()
        m = _H.match(s)
        if m and _MARK_TITLE.match(m.group(2).strip()):
            rest = _MARK_TITLE.match(m.group(2).strip()).group(2).strip()
            out.append("#" * len(m.group(1)) + " " + (rest or "待补充数据"))
        else:
            out.append(ln)
    return out


def _clean_output(text: str) -> str:
    """模型原文 → Markdown 正文：去代码围栏、去开场白与结尾客套（docclean.document_body）、统一换行与首尾空白；
    另外去掉模型自己补的闭合「:::」行（规范里没有它，渲染引擎会把它当成一个空标记）、把只有标记的平台页并进下一页、
    把误写进标题的版式标记拿出来。"""
    out = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip().lstrip("\ufeff")
    m = _FENCE.match(out)
    if m:
        out = m.group(1)
    try:
        out = document_body(out)
    except Exception:  # noqa: BLE001 —— 清理只是锦上添花，它出错就用原文
        pass
    return re.sub(r"\n{3,}", "\n\n", "\n".join(_strip_mark_titles(_merge_marker_pages(
        [ln for ln in out.split("\n") if ln.strip() != ":::"])))).strip()


def _headings(text: str) -> list[tuple[int, str]]:
    """文中的标题：(层级, 标题文字)，按出现顺序。"""
    out = []
    for raw in (text or "").splitlines():
        m = _H.match(raw.strip())
        if m:
            out.append((len(m.group(1)), m.group(2).strip()))
    return out


def _body_chars(text: str) -> int:
    """正文字数：标题行的记号与表格分隔行不算，其余按非空白字符计。"""
    n = 0
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s or _H.match(s) or (s.startswith("|") and set(s) <= set("|-: ")):
            continue
        n += len(_WS.sub("", s))
    return n


def _blocks(text: str) -> int:
    """正文块数：段落 / 列表 / 表格各算一块，标题行、版式标记行与空行不算。"""
    n, kind = 0, ""
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s or _H.match(s) or _LAYOUT_LINE.match(s):
            kind = ""
            continue
        k = "table" if s.startswith("|") else "list" if _LIST.match(s) else "quote" if s.startswith(">") else "para"
        if k != kind:
            n += 1
            kind = k
    return n


def est_tokens(text: str) -> int:
    """中英混排文本的 token 估算（汉字约 0.6、其余约 0.35；与 routers/chat.py 的 _mixed_tokens 同式，4B 实测 ±15%）。"""
    cjk = sum(1 for ch in text if "\u2e80" <= ch <= "\u9fff" or "\uff00" <= ch <= "\uffef")
    return round(cjk * 0.6 + (len(text) - cjk) * 0.35)


def _int(v: Any) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a or "", b or "").ratio()


# ---------- 需求与意见里的篇幅 ----------

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_NUM = r"(\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万]+)"
_WORDS_RX = re.compile(_NUM + r"\s*(千|万)?\s*个?字")
_PAGES_RX = re.compile(r"(?<![加补减多添增少差第\d零〇一二两三四五六七八九十百千万.])(?P<n>" + _NUM + r")页")   # 点名的页数
# （「扩写到 20 页」「14 页的 PPT」；「加一页 / 补两页」是增减、「第二页」是序号，都不算；数字中间不起匹配）
_MAX_BEFORE = re.compile(r"(?:不超过|不超|以内|最多|至多|以下|不要超过)[^，。；,]{0,8}$")
_MIN_BEFORE = re.compile(r"(?:不少于|不低于|至少|最少|起步|以上)[^，。；,]{0,8}$")
_LESS_KW = ("精简", "压缩", "缩短", "删减", "减页", "少写", "缩到", "控制在", "简短一些", "再短")
_MORE_KW = ("扩写", "写详细", "写详尽", "再长", "加长", "扩充", "多写", "增加篇幅", "写充分", "丰富一些", "加页", "再加一页", "补一页", "加一页",
            "加两页", "加三页")


def _cn_num(s: str) -> int:
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in _CN_DIGITS:
            cur = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            total += (cur or 1) * _CN_UNITS[ch]
            cur = 0
    return total + cur


def _scale(num: str, unit: str) -> int:
    try:
        v = float(num)
    except ValueError:
        v = _cn_num(num)
    if unit == "万":
        v *= 10000
    elif unit == "千":
        v *= 1000
    return int(round(v))


def _length_asks(text: str) -> tuple[str, int, int]:
    """一句话里的篇幅要求：(篇幅变化 keep / more / less, 点名的字数, 点名的页数)。点名的数字取最后一个。
    页数在去掉空白的文本上找：「加一页 / 补两页」是增减不是目标，不算点名；「不超过 N 页 / 至少 N 页」按口径收紧或放宽一页。"""
    text = text or ""
    compact = _WS.sub("", text)
    words = pages = 0
    found = list(_WORDS_RX.finditer(compact))
    if found:
        m = found[-1]
        words = _scale(m.group(1), m.group(2) or "")
        before = compact[max(0, m.start() - 12):m.start()]
        words = int(words * (0.85 if _MAX_BEFORE.search(before) else 1.1 if _MIN_BEFORE.search(before) else 1))
    found = list(_PAGES_RX.finditer(compact))
    if found:
        m = found[-1]
        pages = max(1, _scale(m.group("n"), ""))
        before = compact[max(0, m.start() - 12):m.start()]
        pages += 1 if _MIN_BEFORE.search(before) else -1 if _MAX_BEFORE.search(before) and pages > 1 else 0
    more = any(k in compact for k in _MORE_KW)
    less = any(k in compact for k in _LESS_KW)
    return "more" if more and not less else "less" if less and not more else "keep", words, pages


# ============================ 校验器与调用层 ============================

def _checker():
    """校验器（docstudio.mdcheck）。首次用到才导入；还没落盘时给出明确的「没就绪」，不自己另造一套口径。"""
    global _CHECKER
    if _CHECKER is None:
        try:
            from . import mdcheck
        except ImportError:
            raise ComposerError("文稿校验器还没就绪，暂时不能出稿", status=503, stage="check",
                                reason="check: mdcheck 模块不可导入") from None
        _CHECKER = mdcheck
    return _CHECKER


def _check(checker, markdown: str, fmt: str) -> tuple[str, list[str], list[str], dict]:
    """调校验器并把结果抹平成 (修正后的文本, 错误清单, 提示清单, 统计)。校验器自己抛错按「没就绪」处理。"""
    try:
        res = checker.check(markdown, format=fmt)
    except ComposerError:
        raise
    except Exception as e:  # noqa: BLE001 —— 校验器内部的异常统一收口，原因只留类型名
        raise ComposerError("文稿校验器没能完成校验，暂时不能出稿", status=503, stage="check",
                            reason=f"check: {type(e).__name__}") from None
    fixed = getattr(res, "markdown", None)
    errors = [str(x) for x in (getattr(res, "errors", None) or []) if str(x).strip()]
    warnings = [str(x) for x in (getattr(res, "warnings", None) or []) if str(x).strip()]
    stats = getattr(res, "stats", None)
    return (fixed if isinstance(fixed, str) and fixed.strip() else markdown), errors, warnings, (stats if isinstance(stats, dict) else {})


def _status(e: BaseException) -> int:
    code = getattr(getattr(e, "response", None), "status_code", None)
    try:
        return int(code) if code else 0
    except (TypeError, ValueError):
        return 0


def _rate_limited(e: BaseException) -> bool:
    """是不是限流：complete 最后抛的是末个候选的异常，逐候选的失败挂在 e.errors 上。"""
    return _status(e) == 429 or any(_status(x) == 429 for x in (getattr(e, "errors", None) or []))


def _emsg(e: BaseException) -> str:
    """失败原因：只留异常类型名与状态码（异常消息里可能带端点地址，不往外带）。"""
    code = _status(e)
    return type(e).__name__ + (f" {code}" if code else "")


def _chain_item(chain: Any, i: int) -> Any:
    try:
        return chain[0][i]
    except (TypeError, IndexError, KeyError):
        return None


def _ctx_limit(chain: Any) -> int:
    """这条链首个模型的上下文窗口（token）：注册表填了 context_len 用它；没填按端点在本机 / 内网 8192、其余 32768。"""
    entry = _chain_item(chain, 3)
    ctx = _int(entry.get("context_len")) if isinstance(entry, dict) else 0
    if ctx > 0:
        return ctx
    base = str(_chain_item(chain, 1) or "")
    return LOCAL_CTX if re.match(r"https?://(127\.|localhost|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", base) else EXT_CTX


def _block_span(text: str, label: str) -> tuple[int, int]:
    """用户消息里某个「【标签】」段的起止（段与段之间空一行、都以【起头）；找不到返回 (-1, -1)。"""
    start = text.find("\n\n" + label)
    if start < 0:
        return (0, -1) if text.startswith(label) else (-1, -1)
    start += 2
    end = text.find("\n\n【", start + len(label))
    return start, (end if end >= 0 else len(text))


def _cut_block(text: str, label: str, replacement: str = "") -> str:
    s, e = _block_span(text, label)
    if s < 0:
        return text
    if e < 0:
        e = text.find("\n\n【", len(label))
        e = e if e >= 0 else len(text)
    return (text[:s] + replacement + text[e:]).strip()


def _shrink_block(text: str, label: str, factor: float, note: str) -> str:
    s, e = _block_span(text, label)
    if s < 0:
        return text
    if e < 0:
        e = text.find("\n\n【", len(label))
        e = e if e >= 0 else len(text)
    block = text[s:e]
    target = int(len(block) * factor)
    cut = block.rfind("\n", 0, target)
    if cut < max(len(label), target // 2):
        cut = target                                    # 目标长度前没有合适的换行处（单行的长资料）：按字符截
    return text[:s] + block[:cut].rstrip() + "\n…（" + note + "）" + text[e:]


def _fit(messages: list, max_tokens: int, chain: Any) -> tuple[list, int]:
    """上下文预算：提示词估算 + 输出上限 + 余量不超过窗口。超了先去范例、再把资料截半、最后把输出上限收到下限。"""
    limit = _ctx_limit(chain)
    room = limit - CTX_MARGIN - max_tokens
    if est_tokens(json.dumps(messages, ensure_ascii=False)) <= room:
        return messages, max_tokens
    msgs = [dict(m) for m in messages]
    user = msgs[-1]
    user["content"] = _cut_block(user["content"], "【范例】")
    if est_tokens(json.dumps(msgs, ensure_ascii=False)) <= room:
        return msgs, max_tokens
    user["content"] = _shrink_block(user["content"], "【资料】", 0.5, "资料过长，已截断")
    used = est_tokens(json.dumps(msgs, ensure_ascii=False))
    if used <= room:
        return msgs, max_tokens
    return msgs, max(MIN_TOKENS, min(max_tokens, limit - CTX_MARGIN - used))


async def _default_complete(chain, messages, *, max_tokens=None, stats=None, **kw) -> str:
    """默认的模型调用：hanhai_server.llm_client.complete（参数顺序是 messages 在前）。"""
    from .. import llm_client
    kw.pop("think", None)
    return await llm_client.complete(messages, chain, think=False, max_tokens=max_tokens, stats=stats, utility=True, **kw)


class _Run:
    """一次出稿 / 修改的运行态：模型调用、调用总上限、统计、进度与取消。"""

    def __init__(self, *, fmt: str, complete=None, plan_chain=None, write_chain=None, progress=None, cancel=None,
                 budget: int | None = None) -> None:
        self.fmt = fmt
        self.complete_fn = complete or _default_complete
        self.plan_chain = plan_chain
        self.write_chain = write_chain
        self.prog = Progress(progress, cancel)
        self.budget = budget
        self.calls: list[dict] = []
        self.events: list[str] = []
        self.heavy: list[str] = []            # 转入重型路径的原因（转入那一刻记下的，之后补写通过也不抹掉）
        self.cap: int | None = None
        self.n = 0

    def event(self, text: str) -> None:
        self.events.append(text)

    def room(self, k: int = 1) -> bool:
        return self.cap is None or self.n + k <= self.cap

    def left(self) -> int:
        return 10 ** 6 if self.cap is None else max(0, self.cap - self.n)

    def set_cap(self, base_calls: int) -> None:
        """定调用总上限：首稿调用数 × HEAVY_CALL_FACTOR（调用方给了 call_budget 就用它）。"""
        if self.cap is None:
            self.cap = self.budget if self.budget else max(2, int(round(base_calls * HEAVY_CALL_FACTOR)))

    @staticmethod
    def model_of(chain: Any) -> str:
        name = _chain_item(chain, 0)
        return str(name) if name is not None else ""

    async def call(self, stage: str, messages: list, *, chain=None, max_tokens: int, temperature: float = 0.3) -> str:
        """一次模型调用。上限用完抛 _OutOfBudget；模型失败（限流重试两次仍失败）抛 ComposerError(503)。"""
        self.prog.check()
        if not self.room():
            raise _OutOfBudget(stage)
        chain = self.write_chain if chain is None else chain
        messages, max_tokens = _fit(messages, max(64, int(max_tokens)), chain)
        st: dict = {}
        t0 = time.monotonic()
        self.n += 1
        out: Any = ""
        err = ""
        attempt = 0
        while True:
            attempt += 1
            try:
                out = await self.complete_fn(chain, messages, max_tokens=max_tokens, stats=st, temperature=temperature)
                break
            except asyncio.CancelledError:
                raise
            except _OutOfBudget:
                raise
            except Exception as e:  # noqa: BLE001 —— 对外只给一句话；原因只留类型与状态码
                err = _emsg(e)
                if attempt <= 2 and _rate_limited(e):
                    self.event(f"{stage}：模型限流，稍后重试（第 {attempt} 次）")
                    await asyncio.sleep(1.5 * attempt)
                    continue
                break
        usage = st.get("usage") if isinstance(st.get("usage"), dict) else {}
        pt, ct = _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens"))
        text = out if isinstance(out, str) else (str(out) if out else "")
        self.calls.append({
            "stage": stage, "model": str(st.get("model") or ""), "seconds": round(time.monotonic() - t0, 2),
            "prompt_chars": sum(len(str(m.get("content") or "")) for m in messages if isinstance(m, dict)),
            "prompt_tokens": pt, "completion_tokens": ct,
            "completion_tokens_est": ct == 0 and bool(text),              # 端点不回 usage 时按字数估
            "estimated_tokens": 0 if ct else est_tokens(text),
            "finish": str(st.get("finish_reason") or ""), "attempts": attempt, "error": err,
        })
        if err:
            raise ComposerError("模型调用失败，请稍后重试", status=503, stage=stage, reason=f"{stage}: {err}")
        return text

    def totals(self) -> dict:
        stages: dict[str, dict] = {}
        for c in self.calls:
            s = stages.setdefault(c["stage"], {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0})
            s["calls"] += 1
            s["prompt_tokens"] += c["prompt_tokens"]
            s["completion_tokens"] += c["completion_tokens"] or c["estimated_tokens"]
            s["seconds"] += c["seconds"]
        for s in stages.values():
            s["seconds"] = round(s["seconds"], 2)
        return stages


async def default_chain(role: str = "fast", username: str = "") -> list:
    """没给链时 composer 自己选：出稿分工设置里的「复杂任务模型」（role=complex）或「快速任务模型」（role=fast）→
    账号默认模型。读不到设置按没配处理；拿不到可用模型返回空链。与 service 层查出稿能力（docgen_level）用的是同一份设置。"""
    from .. import llm_client
    want = ""
    try:
        from ..docgen.models import read_settings          # 出稿分工（docgen_models）：D159 起的设置键，D164 沿用
        want = str((await read_settings()).get("complex" if role == "complex" else "fast") or "").strip()
    except Exception:  # noqa: BLE001 —— 读不到分工设置：按没配处理
        want = ""
    try:
        return llm_client.build_chain(want, username) or llm_client.build_chain("", username)
    except Exception:  # noqa: BLE001
        return []


# ============================ 大纲 ============================

@dataclass
class _Node:
    level: int                                  # 2 = 章，3 = 节 / 页
    title: str
    points: list[str] = field(default_factory=list)
    children: list["_Node"] = field(default_factory=list)


def _parse_outline(text: str) -> tuple[str, list[_Node]]:
    """大纲原文 → (文档标题, 章)。每个标题下的非空行都算要点（去掉「要点：」与列表符号）；层级深于三级的并到三级；
    只有三级、没有二级时把三级当章。没有可用标题时返回空列表。"""
    title, chapters = "", []
    cur: _Node | None = None
    for raw in _clean_output(text).splitlines():
        m = _H.match(raw.strip())
        if m:
            lv, t = len(m.group(1)), m.group(2).strip()
            if lv == 1 and not chapters:
                title, cur = t, None
                continue
            if lv >= 2:
                node = _Node(2 if lv == 2 or not chapters else 3, t)
                (chapters if node.level == 2 else chapters[-1].children).append(node)
                cur = node
            continue
        s = _WS.sub(" ", raw).strip()
        if not s or cur is None:
            continue
        s = re.sub(r"^(?:[-*+•·]|\d{1,2}[.、)]|要点[:：]?)\s*", "", s).strip()
        if s:
            cur.points.append(s[:200])
    return title, chapters


def _outline_lines(chapters: list[_Node]) -> str:
    rows = []
    for ch in chapters:
        rows.append(f"- {ch.title}")
        rows += [f"  - {c.title}" for c in ch.children]
    return "\n".join(rows)


def _part_outline(node: _Node, pages: int = 0) -> str:
    """一个部分的大纲（给撰写模型）：标题 + 要点；演示每页的「版式：::: xxx」单独成行。"""
    out = [f"## {node.title}"]
    if pages:
        out.append(f"要点：本章共 {pages} 页" + (f"；下面只列了 {len(node.children)} 页，其余页的题目围绕本章要点自拟" if len(node.children) < pages else ""))
    out += [p if p.startswith("版式") else f"要点：{p}" for p in node.points]
    for c in node.children:
        out += [f"### {c.title}"] + [p if p.startswith("版式") else f"要点：{p}" for p in c.points]
    return "\n".join(out)


def _outline_score(chapters: list[_Node], skeleton: sk.Skeleton | None) -> tuple:
    """两份大纲选优的裁判：骨架命中率高者胜，其次章数合理（文稿 3–9、演示 3–5）、节数够。"""
    heads = [sk.norm_heading(ch.title) for ch in chapters] + [sk.norm_heading(c.title) for ch in chapters for c in ch.children]
    cov = sk.coverage(skeleton, heads)[0]
    n = len(chapters)
    lo, hi = (3, 5) if skeleton is sk.DECK else (3, 9)
    leaves = sum(1 + len(ch.children) for ch in chapters)
    return (cov, 1 if lo <= n <= hi else 0, -abs(n - (lo + hi) / 2) / 10, min(leaves, 12) / 12)


def _node_platform(node: _Node) -> str:
    """大纲里的某一页是不是平台页：是就返回标记名（summary / todo / closing），不是返回空串。"""
    low = " ".join(node.points).lower()
    return next((k for k in PLATFORM if k in low), "")


def _ensure_platform(chapters: list[_Node], summary: bool = True) -> list[_Node]:
    """演示大纲的最后补上平台页（收尾必加；结论摘要按页数预算加）：渲染时平台会挪到固定位置，这里只保证模型写到它们。"""
    if not chapters:
        return chapters
    marks = {_node_platform(c) for ch in chapters for c in ch.children}
    last = chapters[-1]
    if summary and "summary" not in marks:
        last.children.append(_Node(3, "一句话结论", ["版式：::: summary", "平台页：结论摘要。3 到 4 条「- 要点名：一句话说明」，概括全篇结论"]))
    if "closing" not in marks:
        last.children.append(_Node(3, "一句主张", ["版式：::: closing", "平台页：收尾。一行补充说明"]))
    return chapters


_CN_NUM = "零一二三四五六七八九"


def _cn(n: int) -> str:
    """1 → 一、10 → 十、12 → 十二、21 → 二十一（章序号用，到 99 够了）。"""
    if n < 10:
        return _CN_NUM[n]
    if n < 100:
        return ("十" if n < 20 else _CN_NUM[n // 10] + "十") + (_CN_NUM[n % 10] if n % 10 else "")
    return str(n)


_NUM_STYLES: tuple[tuple[re.Pattern, Any], ...] = (
    (re.compile(r"^第[一二三四五六七八九十百]+章\s*(.+)$"), lambda n: f"第{_cn(n)}章 "),
    (re.compile(r"^[一二三四五六七八九十]+、\s*(.+)$"), lambda n: f"{_cn(n)}、"),
    (re.compile(r"^[（(][一二三四五六七八九十]+[)）]\s*(.+)$"), lambda n: f"（{_cn(n)}）"),
    (re.compile(r"^\d+[.、]\s*(.+)$"), lambda n: f"{n}."),
)


def _strip_num(title: str) -> str:
    for rx, _fmt in _NUM_STYLES:
        title = rx.sub(r"\1", title.strip(), count=1)
    return title.strip()


def _renumber(text: str, style: int | None = None) -> str:
    """二级标题统一编序号：style 是 _NUM_STYLES 的下标；不给时按第一个二级标题原来带的「一、」「第一章」式样，
    都不带就原样。全部二级标题按同一式样从一重排（补了缺的章、增删了章之后序号会乱）。"""
    lines = text.split("\n")
    idx = [i for i, ln in enumerate(lines) if ln.startswith("## ")]
    if len(idx) < 1:
        return text
    if style is None:
        if len(idx) < 2:
            return text
        first = lines[idx[0]][3:].strip()
        style = next((k for k, (rx, _fmt) in enumerate(_NUM_STYLES) if rx.match(first)), None)
        if style is None:
            return text
    rx, fmt = _NUM_STYLES[style]
    for n, i in enumerate(idx, 1):
        lines[i] = ("## " + fmt(n) + _strip_num(lines[i][3:].strip())).rstrip()
    return "\n".join(lines)


def _chapter_style(titles: list[str]) -> int | None:
    """各章标题是不是同一种序号式样（如都是「一、」）：是就返回式样下标，否则 None（不替用户统一编号）。"""
    found = {k for t in titles for k, (rx, _fmt) in enumerate(_NUM_STYLES) if rx.match(t.strip())}
    return next(iter(found)) if titles and len(found) == 1 else None


def _split_head(text: str) -> tuple[str, str]:
    head, _, rest = (text or "").partition("\n")
    return head.strip(), rest


def _same_modulo_number(a: str, b: str) -> bool:
    """两段文本是否逐字相同，只允许第一行的章序号不同（增删章之后顺延序号）。"""
    if a == b:
        return True
    ha, ra = _split_head(a)
    hb, rb = _split_head(b)
    return (ra == rb and ha.startswith("#") and hb.startswith("#") and ha.split(" ", 1)[0] == hb.split(" ", 1)[0]
            and _strip_num(ha.lstrip("#").strip()) == _strip_num(hb.lstrip("#").strip()))


def _unify_numbering(chapters: list["_Node"]) -> list["_Node"]:
    """文稿大纲的序号式样统一：有的章带「一、」有的不带时，按带了的那种式样给所有的章补上序号；节同理（逐章从（一）起）。
    模型规划时常混着写，照着写出来的稿子章标题一会儿带序号一会儿不带。全都不带序号的大纲不动。"""
    style = next((k for ch in chapters for k, (rx, _fmt) in enumerate(_NUM_STYLES) if rx.match(ch.title)), None)
    if style is not None:
        rx, fmt = _NUM_STYLES[style]
        for n, ch in enumerate(chapters, 1):
            ch.title = (fmt(n) + _strip_num(ch.title)).strip()
    subs = [c for ch in chapters for c in ch.children]
    sub_style = next((k for c in subs for k, (rx, _fmt) in enumerate(_NUM_STYLES) if rx.match(c.title)), None)
    if sub_style is not None:
        rx, fmt = _NUM_STYLES[sub_style]
        for ch in chapters:                                            # 每一章的节各自从（一）起
            for n, c in enumerate(ch.children, 1):
                c.title = (fmt(n) + _strip_num(c.title)).strip()
    return chapters


def _dominant_style(titles: list[str]) -> int | None:
    """多数章带的那种序号式样（带序号的章过半、且不止一章才算）；用于把混着写的稿子统一成一种。"""
    found: list[int] = []
    for t in titles:
        found += [k for k, (rx, _fmt) in enumerate(_NUM_STYLES) if rx.match(t.strip())]
    if not titles or len(found) < 2 or len(found) * 2 < len(titles):
        return None
    return max(set(found), key=found.count)


def _unify_doc_numbering(text: str) -> str:
    """成稿里章、节的序号式样统一（与 _unify_numbering 同口径，用在写完之后：撰写时模型可能没照大纲写）。
    过半的章带序号时按多数的那种式样统一（有的「第一章」有的「六、」）；全不带序号的不动。节按出现过的那种式样逐章重排。"""
    lines = text.split("\n")
    ch_idx = [i for i, ln in enumerate(lines) if ln.startswith("## ")]
    style = _dominant_style([lines[i][3:] for i in ch_idx])
    if style is not None:
        rx, fmt = _NUM_STYLES[style]
        for n, i in enumerate(ch_idx, 1):
            lines[i] = ("## " + fmt(n) + _strip_num(lines[i][3:].strip())).rstrip()
    sub_style = next((k for ln in lines if ln.startswith("### ") for k, (rx, _f) in enumerate(_NUM_STYLES) if rx.match(ln[4:].strip())), None)
    if sub_style is not None:
        rx, fmt = _NUM_STYLES[sub_style]
        bounds = ch_idx + [len(lines)]
        for a, b in zip(bounds, bounds[1:]):                           # 每一章的节各自从（一）起
            n = 0
            for i in range(a + 1, b):
                if lines[i].startswith("### "):
                    n += 1
                    lines[i] = ("### " + fmt(n) + _strip_num(lines[i][4:].strip())).rstrip()
    return "\n".join(lines)


def _number_like(anchor: str, title: str) -> str:
    """新增的章跟着前一章的序号式样编号：「五、附则」之后新增的 → 「六、×××」；前一章没编号或新标题自带序号就原样。"""
    title = title.strip()
    if any(rx.match(title) for rx, _fmt in _NUM_STYLES):
        return title
    for rx, fmt in _NUM_STYLES:
        m = rx.match((anchor or "").strip())
        if m:
            digits = re.sub(r"[^\d一二三四五六七八九十]", "", m.group(0))
            n = int(digits) if digits.isdigit() else _cn_num(digits)
            return fmt(n + 1) + title
    return title


def deck_budget(pages_hint: int, chapters: int) -> tuple[int, int]:
    """演示的页数口径（与旧流水线 docgen.prompts.page_budget 一致，验收项「页数保持」按它算）：
    总页数 = 封面 1 + 目录 1 + 章节页（= 章数）+ 内容页 + 平台页（收尾 1 页；没点名页数或点名 13 页以上再加结论摘要 1 页），
    点名 13 页以上时还给待填页留 1 页（模型写了 ::: todo 才有）。
    返回 (内容页数, 平台页数)。没点名页数：内容页 10 页。每章内容页限制在 DECK_MIN_PAGES–DECK_MAX_PAGES 之间。"""
    chapters = max(1, chapters)
    big = pages_hint <= 0 or pages_hint >= 13
    platform = 2 if big else 1
    if pages_hint <= 0:
        return min(DECK_MAX_PAGES * chapters, max(DECK_MIN_PAGES * chapters, DEFAULT_DECK_PAGES)), 2
    content = pages_hint - 2 - chapters - platform - (1 if pages_hint >= 13 else 0)
    return max(DECK_MIN_PAGES * chapters, min(DECK_MAX_PAGES * chapters, content)), platform


def _allocate(chapters: list[_Node], target_chars: int, content_pages: int, ppt: bool) -> list[tuple[int, int]]:
    """把目标篇幅分到各章：(目标字数, 目标页数)。字数按「章 + 节」的个数分；页数按大纲里列的内容页数分、每章 2–5 页，
    再凑到目标内容页数。"""
    n = len(chapters)
    if not n:
        return []
    if not ppt:
        weights = [1 + len(ch.children) for ch in chapters]
        total = sum(weights)
        return [(max(250, round(target_chars * w / total)) if target_chars else 0, 0) for w in weights]
    planned = [max(1, sum(1 for c in ch.children if not _node_platform(c))) for ch in chapters]
    total = sum(planned)
    goal = [min(DECK_MAX_PAGES, max(DECK_MIN_PAGES, round(content_pages * p / total))) for p in planned] if content_pages else planned
    diff = content_pages - sum(goal) if content_pages else 0
    while diff:
        movable = [i for i in range(n) if (goal[i] < DECK_MAX_PAGES if diff > 0 else goal[i] > DECK_MIN_PAGES)]
        if not movable:
            break
        i = max(movable, key=lambda k: goal[k]) if diff > 0 else min(movable, key=lambda k: goal[k])
        goal[i] += 1 if diff > 0 else -1
        diff += -1 if diff > 0 else 1
    return [(0, g) for g in goal]


def _skeleton_inserts(titles: list[str], skeleton: sk.Skeleton | None, missing: list[str]) -> list[tuple[int, str, str]]:
    """套骨架：缺的必备章节该插在哪——(插在第几个现有章之前，章名，这一章写什么)。下标 == len(titles) 表示追加到末尾。
    按骨架里的章节顺序定：接在「骨架序号比它小的最后一个对得上骨架的现有章」之后；对不上骨架的现有章排在补进来的章之后。"""
    if skeleton is None or not missing:
        return []
    sections = skeleton.sections
    lost = list(missing)

    def idx_of(title: str) -> int:
        h = sk.norm_heading(title)
        return next((k for k, sec in enumerate(sections) if sk.covers(sec, [h])), -1)

    out: list[tuple[int, str, str]] = []
    last, at = -1, 0                                                   # at：上一个对得上骨架的现有章在原清单里的下标 + 1
    for i, t in enumerate(titles):
        k = idx_of(t)
        if k < 0:
            continue
        for j, sec in enumerate(sections):
            if last < j <= k and sec.title in lost:
                out.append((at, sec.title, sec.hint))                  # 同一位置的几个按骨架顺序排
                lost.remove(sec.title)
        last, at = max(last, k), i + 1
    for sec in sections:                                              # 排在所有对得上的章之后的，接在最后一个后面
        if sec.title in lost:
            out.append((at, sec.title, sec.hint))
    return out


def _patch_outline(chapters: list[_Node], skeleton: sk.Skeleton | None) -> list[_Node]:
    """规划之后、撰写之前把缺的必备章节补进大纲（weak 一开始就走；不花调用）。同一位置补几章时按骨架顺序落位。"""
    if skeleton is None:
        return chapters
    _, _, missing = sk.coverage(skeleton, [ch.title for ch in chapters] + [c.title for ch in chapters for c in ch.children])
    out = list(chapters)
    for at, name, hint in reversed(_skeleton_inserts([ch.title for ch in chapters], skeleton, missing)):
        out.insert(at, _Node(2, name, [hint]))
    return out


# ============================ 文稿结构 ============================

@dataclass
class _Part:
    """文稿里一个可替换单元：章（二级标题，连同它下面的节）或节 / 页（三级标题）。start / end 是在原文里的字符偏移。"""
    level: int
    title: str
    start: int
    end: int
    head_end: int = 0                 # 标题行结束（含换行）的位置
    lead_end: int = -1                # 章：第一个节开始之前的位置
    subs: list["_Part"] = field(default_factory=list)
    uid: str = ""
    synthetic: bool = False           # 没有二级标题的文稿：正文整体当一个单元（没有标题行）

    def text(self, src: str) -> str:
        return src[self.start:self.end]

    def lead(self, src: str) -> str:
        """章自己那段：标题 + 导语（不含各节）。"""
        return src[self.start:self.lead_end]


class _Document:
    """把一份规范 Markdown 切成可替换的部分。改内容只在「被点到的部分」上做，拼接时其余部分按原文的偏移逐字拷贝。"""

    def __init__(self, markdown: str, fmt: str = "docx") -> None:
        self.src = markdown or ""
        self.fmt = fmt
        self.title = ""
        self.title_line = ""
        self.parts: list[_Part] = []
        heads: list[tuple[int, str, int, int]] = []
        pos = 0
        for ln in self.src.splitlines(keepends=True):
            m = _H.match(ln.strip())
            if m:
                heads.append((len(m.group(1)), m.group(2).strip(), pos, pos + len(ln)))
            pos += len(ln)
        body_start = 0
        if heads and heads[0][0] == 1:
            self.title = heads[0][1]
            self.title_line = self.src[heads[0][2]:heads[0][3]].rstrip("\r\n")
            body_start = heads[0][3]
            heads = heads[1:]
        # 第一个一级标题之后还出现的一级标题当章看（模型偶尔用一级标题分章）
        heads = [(2 if lv == 1 else lv, t, s, e) for lv, t, s, e in heads]
        cur: _Part | None = None
        for lv, t, s, e in heads:
            if lv == 2:
                cur = _Part(2, t, s, 0, e, -1)
                self.parts.append(cur)
            elif lv == 3 and cur is not None:
                cur.subs.append(_Part(3, t, s, 0, e))
        for i, ch in enumerate(self.parts):
            ch.end = self.parts[i + 1].start if i + 1 < len(self.parts) else len(self.src)
            for j, sub in enumerate(ch.subs):
                sub.end = ch.subs[j + 1].start if j + 1 < len(ch.subs) else ch.end
            ch.lead_end = ch.subs[0].start if ch.subs else ch.end
        self.body_start = self.parts[0].start if self.parts else body_start
        if not self.parts and self.src[self.body_start:].strip():
            whole = _Part(2, "", self.body_start, len(self.src), self.body_start)
            whole.synthetic, whole.lead_end = True, len(self.src)
            self.parts = [whole]
        self._assign()
        self.title_line = self.title_line or "# 文稿"

    def _assign(self) -> None:
        """编号：Word / PDF 章 S1…、节 S1.1…；演示的页按全篇顺序编 P1…（用户说的「第二页」就是 P2）。"""
        page = 0
        for i, ch in enumerate(self.parts, 1):
            ch.uid = f"S{i}"
            for j, sub in enumerate(ch.subs, 1):
                page += 1
                sub.uid = f"P{page}" if self.fmt == "pptx" else f"S{i}.{j}"

    def find(self, uid: str) -> _Part | None:
        uid = (uid or "").strip().upper()
        for ch in self.parts:
            if ch.uid == uid:
                return ch
            for sub in ch.subs:
                if sub.uid == uid:
                    return sub
        return None

    def owner_of(self, part: _Part) -> _Part | None:
        return next((ch for ch in self.parts if part in ch.subs), None)

    def leaves(self) -> list[_Part]:
        """最小的可改单元：有节的章拆成节，没有节的章整章算一个。"""
        return [p for ch in self.parts for p in (ch.subs or [ch])]

    def page_count(self) -> int:
        """演示的总页数（三级标题数，含平台页）。"""
        return sum(len(ch.subs) for ch in self.parts)

    def marker_of(self, part: _Part) -> str:
        """演示一页的版式标记（小写；没写标记返回空串）：标题之后第一行非空行是「::: xxx」才算。"""
        if part.level != 3:
            return ""
        for ln in part.text(self.src).split("\n")[1:]:
            s = ln.strip()
            if not s:
                continue
            m = _LAYOUT_LINE.match(s)
            return m.group(1).lower() if m else ""
        return ""

    def is_platform(self, part: _Part) -> bool:
        return self.marker_of(part) in PLATFORM

    def content_pages(self, chapter: _Part | None = None) -> int:
        """演示的内容页数（不含平台页）；给了章只数这一章的。"""
        return sum(1 for ch in (self.parts if chapter is None else [chapter]) for s in ch.subs if not self.is_platform(s))

    def structure_lines(self) -> str:
        """给模型看的结构：编号 + 标题 + 字数。"""
        rows = []
        for ch in self.parts:
            own = _body_chars(self.src[ch.start:ch.lead_end])
            rows.append(f"{ch.uid} {ch.title}（{own} 字）" if ch.subs else f"{ch.uid} {ch.title}（{_body_chars(ch.text(self.src))} 字）")
            rows += [f"  {sub.uid} {sub.title}（{_body_chars(sub.text(self.src))} 字）" for sub in ch.subs]
        return "\n".join(rows)

    def neighbors(self, part: _Part) -> tuple[str, str]:
        """某一单元的上一部分、下一部分的标题（给改写模型当上下文）。"""
        seq = self.leaves() if part.level == 3 or not part.subs else self.parts
        for i, p in enumerate(seq):
            if p is part:
                return (seq[i - 1].title if i > 0 else ""), (seq[i + 1].title if i + 1 < len(seq) else "")
        return "", ""

    def heading_of(self, part: _Part) -> str:
        return "" if part.synthetic else self.src[part.start:part.head_end].rstrip("\r\n")

    def splice(self, replaced: dict[str, str], removed: set[str] = frozenset(), added: dict[str, list[str]] | None = None,
               before: dict[str, list[str]] | None = None) -> str:
        """按原文偏移拼接：被替换的单元换成新文本，被删的去掉，新增的插在锚点之后 / 之前；其余单元逐字拷贝。
        块与块之间统一空一行（各块只去掉首尾空白，内部一字不动）。"""
        added, before = added or {}, before or {}
        pieces = [self.src[:self.body_start].strip()]

        def put(x: str) -> None:
            if x and x.strip():
                pieces.append(x.strip())

        for ch in self.parts:
            if ch.uid in removed:
                continue
            for block in before.get(ch.uid, ()):
                put(block)
            if ch.uid in replaced:
                put(replaced[ch.uid])
                continue
            put(self.src[ch.start:ch.lead_end])
            for sub in ch.subs:
                if sub.uid in removed:
                    continue
                put(replaced[sub.uid] if sub.uid in replaced and replaced[sub.uid].strip() else self.src[sub.start:sub.end])
                for block in added.get(sub.uid, ()):
                    put(block)
            for block in added.get(ch.uid, ()):
                put(block)
        for block in added.get("", ()):
            put(block)
        return "\n\n".join(p for p in pieces if p) + "\n"


def _normalize_unit(text: str, part: _Part, doc: _Document) -> str:
    """模型改写 / 补写出来的一个单元 → 规范成可替换的文本：从这一单元自己的标题行起——模型先写了文稿标题或上级标题的跳过它们，
    没写标题的补上；标题文字照抄原来的（模型润色过也恢复）。只保留第一个单元（写串了别的单元就截掉）；没有标题的正文单元不带标题。"""
    text = _clean_output(text)
    if not text:
        return ""
    lines = text.split("\n")
    heading = doc.heading_of(part)
    if part.synthetic:
        heads = _heads_of(lines)
        if heads and heads[0][1] <= 3:
            lines = lines[heads[0][0] + 1:]
    else:
        want = _strip_num(sk.norm_heading(part.title or ""))
        same: list[int] = []
        for i, lv in _heads_of(lines):
            m = _H.match(lines[i].strip())
            if lv == part.level and m:
                same.append(i)
                if want and _sim(_strip_num(sk.norm_heading(m.group(2))), want) >= 0.6:
                    same = [i]
                    break
        if same:                                       # 写着这一单元标题的那一行（没对上文字时取同级的第一个）
            lines = lines[same[0]:]
            lines[0] = heading
        else:                                          # 一个同级标题都没有：去掉开头的文稿标题 / 上级标题行，再补上标题行
            while lines and (not lines[0].strip() or (_H.match(lines[0].strip()) and len(_H.match(lines[0].strip()).group(1)) < part.level)):
                lines = lines[1:]
            lines = [heading, ""] + lines
    heads = _heads_of(lines)
    first = heads[0][1] if heads else 99
    cut = next((i for i, lv in heads[1:] if lv <= min(part.level, first)), None)
    if cut is not None:
        lines = lines[:cut]
    return "\n".join(lines).strip()


def _normalize_added(text: str, level: int, title: str) -> str:
    """模型新增的一个部分 → 以规定的标题行起头、只含这一个部分的文本。"""
    text = _clean_output(text)
    if not text:
        return ""
    lines = text.split("\n")
    heads = _heads_of(lines)
    heading = ("### " if level == 3 else "## ") + title
    want = next((i for i, lv in heads if lv == level), None)
    if want is None and heads and len("\n".join(lines[:heads[0][0]]).strip()) <= 200:
        want = heads[0][0]
    if want is None:
        lines = [heading, ""] + lines
    else:
        lines = lines[want:]
        lines[0] = heading
    heads = _heads_of(lines)
    cut = next((i for i, lv in heads[1:] if lv <= level), None)
    if cut is not None:
        lines = lines[:cut]
    return "\n".join(lines).strip()


# ============================ 需求与目标 ============================

@dataclass
class _Spec:
    """一次出稿的输入（需求、格式、目标篇幅、资料、模型链）。"""
    fmt: str
    brief: str
    level: str
    skeleton: sk.Skeleton | None
    specific: bool
    title: str
    notes: str
    material: str
    target_chars: int                 # 正文目标字数（文稿）
    content_pages: int                # 内容页目标（演示；规划之后按章数算出来）
    outline: str
    plan_chain: Any
    write_chain: Any
    pages_hint: int = 0               # 用户点名的演示总页数（含封面 / 目录 / 章节页 / 平台页）
    platform_pages: int = 2           # 平台页数（结论摘要 + 收尾；点名 13 页以上时再加一页待填）

    @property
    def ppt(self) -> bool:
        return self.fmt == "pptx"

    @property
    def kind_name(self) -> str:
        return self.skeleton.name if self.skeleton else ""

    @property
    def tone(self) -> str:
        return self.skeleton.tone if self.skeleton else ""

    @property
    def long(self) -> bool:
        return self.ppt or self.target_chars > LONG_CHARS or bool(self.outline)

    def example(self) -> str:
        return prompts.example(self.fmt, self.skeleton.id if self.skeleton else "")


_TITLE_RX = re.compile(r"(?:标题|题目)\s*[:：为是]?\s*[\"「《]([^\"」》\n，。]{2,40})[\"」》]")
# 「写一份会议通知，800 字」「起草关于设备管理的制度」：动词后面的那个名词短语就是文稿题目
_TITLE_RX2 = re.compile(
    r"(?:写|起草|生成|做|来|出)(?:一|两|几)?[份个篇章](?:一份|关于)?(?P<t>[^，。,；;\n【]{2,30}?)(?:[，。,；;]|\d+|的?(?:word|ppt|pdf|excel|文档|文稿|材料|文件)|$)",
    re.I)


def _title_from_brief(brief: str) -> str:
    """需求里点明的题目：「标题：xxx」，或「写一份 xxx」里动词后面的名词短语。找不到返回空串。"""
    brief = (brief or "").strip()
    m = _TITLE_RX.search(brief)
    if m:
        return m.group(1).strip()
    m = _TITLE_RX2.search(brief)
    if not m:
        return ""
    t = m.group("t").strip().strip("《》「」").rstrip("的")
    return t if 2 <= len(t) <= 30 and not any(k in t for k in ("要求", "包括", "内容")) else ""


def _material_text(items: Any, attach: Any) -> str:
    """资料片段与附件文字 → 提示词里的资料段（条数与字数都封顶）。"""
    rows = []
    if isinstance(items, (list, tuple)):
        for i, it in enumerate(items[:MATERIAL_ITEMS], 1):
            if isinstance(it, dict):
                s = str(it.get("content") or it.get("text") or it.get("snippet") or "")
                name = str(it.get("doc_title") or it.get("title") or "")
            else:
                s, name = str(it), ""
            s = _WS.sub(" ", s).strip()
            if s:
                rows.append(f"[{i}] " + (f"《{name}》" if name else "") + s[:MATERIAL_ITEM_CHARS])
    attach = str(attach or "").strip()
    if attach:
        rows.append("附件内容（节选）：\n" + attach[:ATTACH_CHARS])
    return "\n".join(rows)


def _targets(brief: str, options: dict, skeleton: sk.Skeleton | None, fmt: str) -> tuple[int, int]:
    """(目标字数, 用户点名的演示总页数)：优先 options 里的 pages_hint / words_hint，其次需求原话里点名的，最后文种 / 格式的默认。
    演示没点名页数时按 DEFAULT_PAGES 定位（旧流水线默认 4 章 10 个内容页、合计 18–19 页的那一档）。"""
    _, words, pages = _length_asks(brief)
    if fmt == "pptx":
        return 0, _int(options.get("pages_hint")) or pages                # 0 = 没点名页数
    chars = _int(options.get("words_hint") or options.get("chars_hint")) or words or (skeleton.chars if skeleton else 0)
    return chars or DEFAULT_CHARS.get(fmt, 2500), 0


def _deck_chapters(pages_hint: int) -> int:
    """按用户要的总页数算该写几章（旧流水线同式：让「章数 + 内容页」最接近每章 3.5 页）。"""
    if pages_hint <= 0:
        return 4
    s = max(9, pages_hint - 5)
    return min((3, 4, 5), key=lambda c: (abs(s - 3.5 * c), c)) if s <= 18 else max(3, min(8, round(s / 3.5)))


# ============================ 校验与评估 ============================

@dataclass
class _Issue:
    part: _Part
    errors: list[str]
    chars: int
    target: int
    pages: int
    target_pages: int
    problems: list[str] = field(default_factory=list)
    fixed: int = 0                 # 被采纳的补写次数

    @property
    def bad(self) -> bool:
        return bool(self.problems)


@dataclass
class _Assessment:
    doc: _Document
    errors_total: int
    global_errors: list[str]
    warnings: list[str]
    issues: list[_Issue]
    by_uid: dict[str, _Issue]
    coverage: float
    missing: list[str]
    chars: int
    target_chars: int
    pages: int
    target_pages: int
    auto_fixed: bool

    def heavy_reasons(self, spec: _Spec) -> list[str]:
        out = []
        if self.errors_total:
            out.append("errors")
        if self.coverage < SKELETON_MIN.get(spec.fmt, 0.6):
            out.append("skeleton")
        if spec.ppt:
            if self.target_pages and self.pages < PAGES_MIN * self.target_pages:
                out.append("length")
            if any(i.problems for i in self.issues if i.bad and not i.errors):
                out.append("layout")                   # 版式标记不在清单里 / 要点条数不够 / 章的页数不对
        elif self.target_chars and self.chars < LENGTH_MIN * self.target_chars:
            out.append("length")
        return out

    def grade(self, spec: _Spec) -> tuple:
        """整份文稿的优劣（越小越好）：转入理由数 → 错误数 → 骨架命中率的负值 → 篇幅差距。"""
        reasons = self.heavy_reasons(spec)
        gap = (self.target_chars - self.chars) / self.target_chars if self.target_chars and not spec.ppt else \
            (self.target_pages - self.pages) / self.target_pages if spec.ppt and self.target_pages else 0.0
        return len(reasons), self.errors_total, -self.coverage, round(max(0.0, gap), 3)


def _frame(doc: _Document, part: _Part) -> str:
    """单独校验一个单元时补上的外框：文档标题行（节再加上所属章的标题行），免得报「没有标题」这类假错误。"""
    if part.synthetic:
        return doc.title_line + "\n\n"
    if part.level == 3:
        owner = doc.owner_of(part)
        if owner is not None and owner.title:
            return doc.title_line + "\n\n## " + owner.title + "\n\n"
    return doc.title_line + "\n\n"


_DOC_LEVEL = ("正文为空", "只有标题没有正文", "正文过短")     # mdcheck 的整篇门槛：单独校验一个单元时套不上（小节本来就短）


def _unit_errors(checker, doc: _Document, part: _Part, text: str, fmt: str) -> list[str]:
    has_body = bool(_body_chars(text))
    errors = [e for e in _check(checker, _frame(doc, part) + text.strip() + "\n", fmt)[1]
              if not has_body or not e.startswith(_DOC_LEVEL)]      # 有正文的单元不再套「正文过短 / 只有标题」这类整篇门槛
    if PLACEHOLDER in text:                                           # 没写出来的那一部分：占位说明不算内容
        errors = list(errors) + ["这一部分没有写出内容"]
    return errors


def _score(checker, doc: _Document, part: _Part, text: str, fmt: str, target: int) -> tuple:
    """候选稿的裁判分（越小越好）：校验错误数 + 版式 / 行数不达标项数 → 结构完整度 → 与目标篇幅的差距。"""
    ppt = fmt == "pptx"
    errors = _unit_errors(checker, doc, part, text, fmt)
    flaws = _part_problems(doc, part, [], _body_chars(text), 0, 0, 0, ppt) if ppt else []
    chars = _body_chars(text)
    return len(errors) + len(flaws), -_structure(doc, part, text, ppt), round(abs(chars - target) / target, 3) if target else 0.0


def _score_doc(checker, fmt: str, title: str, text: str, target: int) -> tuple:
    """单独给一份章稿打分：套上文档标题行当成一篇只有这一章的文稿。"""
    tmp = _Document(f"# {title}\n\n{text.strip()}\n", fmt)
    return _score(checker, tmp, tmp.parts[0], text, fmt, target) if tmp.parts else (99, 0, 0)


def _rows(text: str) -> int:
    """演示一页的行数：列表项条数，或表格的数据行数（表头与分隔行不算）。"""
    items = tables = 0
    has_table = False
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s or _H.match(s) or _LAYOUT_LINE.match(s):
            continue
        if s.startswith("|"):
            has_table = True
            if not set(s) <= set("|-: "):
                tables += 1
        elif _LIST.match(s):
            items += 1
    return max(tables - 1, 0) if has_table and tables > 1 else items


def _part_problems(doc: _Document, part: _Part, errors: list[str], chars: int, target: int, pages: int, target_pages: int,
                   ppt: bool) -> list[str]:
    """这一个单元不达标的地方（给补写提示的问题清单；全是确定性的判断）。"""
    out = list(errors)
    if ppt and part.level == 3:
        marker = doc.marker_of(part)
        if marker and marker not in LAYOUTS and marker not in PLATFORM:
            out.append(f"版式标记「{marker}」不在清单里，改成要点页（::: bullets）或清单里的版式")
        rows = _rows(part.text(doc.src))
        need = PAGE_MIN_ROWS.get(marker, 3)
        if rows < need:
            out.append(f"要点不足：现在 {rows} 行，「{marker or '要点页'}」至少 {need} 行（一行一条，用「- 」起头；表格页至少一行表头加 {need} 行数据）")
    if part.level == 2 and ppt and target_pages and (abs(pages - target_pages) > 1 or not DECK_MIN_PAGES <= pages <= DECK_MAX_PAGES):
        out.append(f"页数不对：现在 {pages} 页，应为 {target_pages} 页" + ("——补足缺少的页，页标题围绕这一章的要点自拟" if pages < target_pages
                                                                      else "——只保留最贴合要点的页"))
    if target and chars < LENGTH_MIN * target:
        out.append(f"篇幅不足：现在约 {chars} 字，目标约 {target} 字——把要点展开成完整的段落，必要时补表格或例子")
    if not chars and not (ppt and part.level == 2):                  # 演示的章只是容器（页都在它下面），自己没有正文是正常的
        out.append("只有标题、没有正文")
    return out


def _structure(doc: _Document, part: _Part, text: str, ppt: bool) -> float:
    """结构完整度 0–1：文稿看正文块数（段落 / 列表 / 表格，满 3 块为 1）；演示看行数（每页满 3 行为 1）。"""
    if not ppt:
        return min(1.0, _blocks(text) / 3)
    if part.level == 3:
        return min(1.0, _rows(text) / 3)
    return min(1.0, _rows(text) / (3 * max(1, doc.content_pages(part) or 1)))


def _assess(checker, spec: _Spec, markdown: str, targets: dict[str, tuple[int, int]] | None = None) -> _Assessment:
    """校验 + 评估：先过校验器（能自动修的直接修），再逐单元校验定位错误、量篇幅、算骨架命中率。
    单元单独校验时都带着合法的外框（标题行、所属章），所以单元里报出的错误都归这个单元；整篇校验里报出、
    却不在任何单元里出现的错误才是全文层面的。"""
    targets = dict(targets or {})
    ppt = spec.ppt
    doc_text, doc_errors, warnings, _ = _check(checker, markdown, spec.fmt)
    auto_fixed = doc_text != (markdown or "")
    doc = _Document(doc_text, spec.fmt)
    if not targets and spec.target_chars and not ppt:
        # 没按章分目标（短文、或补章之后）：全文达标就不按单元挑篇幅（小节本来就短，挑出来是误报）；
        # 全文不足时把目标在各单元间均分，篇幅不足才能落到具体单元上
        n = max(1, len(doc.leaves()))
        whole_ok = _body_chars(doc.src[doc.body_start:]) >= LENGTH_MIN * spec.target_chars
        targets = {p.uid: (0 if whole_ok else max(60, spec.target_chars // n), 0) for p in doc.leaves()}
    raw = {p.uid: _unit_errors(checker, doc, p, p.text(doc.src), spec.fmt) for p in doc.leaves()}
    issues, by_uid = [], {}
    for part in doc.leaves():
        t_chars, t_pages = targets.get(part.uid, (0, 0))
        if not t_chars and spec.target_chars and len(doc.parts) == 1:
            t_chars = spec.target_chars                                     # 只有一个单元：全文目标就是它的目标
        chars = _body_chars(part.text(doc.src))
        iss = _Issue(part, list(raw[part.uid]), chars, t_chars, len(part.subs), t_pages,
                     _part_problems(doc, part, raw[part.uid], chars, t_chars, 0, t_pages, ppt))
        by_uid[part.uid] = iss
        if iss.bad:
            issues.append(iss)
    for ch in doc.parts:                                                    # 演示的章：内容页数与分到的目标不符时整章改
        if not ch.subs or not ppt:
            continue
        _, t_pages = targets.get(ch.uid, (0, 0))
        pages = doc.content_pages(ch)
        probs = _part_problems(doc, ch, [], 0, 0, pages, t_pages, True)
        if probs:
            for sub in ch.subs:                                             # 整章改：各页不再单独补
                by_uid[sub.uid].problems = []
            issues = [i for i in issues if i.part not in ch.subs]
            iss = _Issue(ch, [], 0, 0, pages, t_pages, probs)
            by_uid[ch.uid] = iss
            issues.append(iss)
    skeleton = sk.DECK if ppt else (spec.skeleton if spec.specific else None)
    try:
        heads = [t for _, t in checker.outline(doc.src, max_level=3)]
    except Exception:  # noqa: BLE001 —— 校验器没有 outline 或出错：用自己的标题解析
        heads = [t for _, t in _headings(doc.src)]
    coverage, _, missing = sk.coverage(skeleton, heads)
    pages = (doc.content_pages() + sum(1 for ch in doc.parts for s in ch.subs if doc.is_platform(s))) if ppt else 0
    seen = {e for errs in raw.values() for e in errs}
    global_errors = [e for e in doc_errors if e not in seen]                # 只在整篇校验里出现的才是全文层面的
    return _Assessment(doc, len(global_errors) + sum(len(i.errors) for i in issues), global_errors,
                       warnings, issues, by_uid, coverage, missing, _body_chars(doc.src[doc.body_start:]),
                       spec.target_chars, pages, (spec.content_pages + spec.platform_pages) if ppt else 0, auto_fixed)


def _must_lines(spec: _Spec, part: _Part) -> str:
    """重型路径：这一部分要写到的骨架条目（标题命中的那些章节的写法提示）。"""
    skeleton = sk.DECK if spec.ppt else spec.skeleton
    if skeleton is None:
        return ""
    rows = [sk.hint_for(skeleton, t) for t in [part.title] + [s.title for s in part.subs]]
    return "；".join(dict.fromkeys(h for h in rows if h))


def _deck_layout_notes(ass: _Assessment) -> list[str]:
    """演示全篇的版式提示（写法说明里的三条全篇要求；只提示，不触发加强流程）：版式种类、连续同版式、没标版式的页。"""
    doc = ass.doc
    pages = [p for p in doc.leaves() if not doc.is_platform(p)]
    marks = [doc.marker_of(p) for p in pages]
    notes = []
    if len(pages) >= 6 and len({m for m in marks if m}) < 5:
        notes.append(f"演示只用了 {len({m for m in marks if m})} 种版式，建议至少 5 种")
    runs = sum(1 for a, b in zip(marks, marks[1:]) if a and a == b)
    if runs:
        notes.append(f"有 {runs} 处连续两页用同一种版式")
    plain = sum(1 for m in marks if not m)
    if len(pages) >= 3 and plain > len(pages) / 3:
        notes.append(f"有 {plain} 页没标版式（按普通页排），不宜超过内容页的三分之一")
    return notes


def _doc_problems(ass: _Assessment, spec: _Spec) -> list[str]:
    """整篇重写时给模型的问题清单（全文层面 + 各单元）。"""
    out = list(ass.global_errors)
    out += [p for i in ass.issues for p in i.problems]
    if ass.missing:
        out.append("结构不完整，缺这些必备章节：" + "、".join(ass.missing))
    if spec.ppt and ass.target_pages and ass.pages < PAGES_MIN * ass.target_pages:
        out.append(f"页数不足：现在 {ass.pages} 页，目标约 {ass.target_pages} 页")
    elif not spec.ppt and spec.target_chars and ass.chars < LENGTH_MIN * spec.target_chars:
        out.append(f"篇幅不足：全文现在约 {ass.chars} 字，目标约 {spec.target_chars} 字")
    return out[:10]


def _reason_text(reasons: list[str]) -> str:
    names = {"errors": "格式问题", "skeleton": "结构不完整", "length": "篇幅不达标", "layout": "版式或要点条数不合规范"}
    return "、".join(names.get(r, r) for r in reasons)


# ============================ 模型输出规整 ============================

def _trim_chapter(text: str, node: _Node) -> str:
    """分章撰写的一段输出 → 只留这一章：去开场白，恢复章标题，写串了别的章就截掉。"""
    text = _clean_output(text)
    if not text:
        return ""
    lines = text.split("\n")
    heads = _heads_of(lines)
    if not heads:
        return f"## {node.title}\n\n{text.strip()}"
    first, lv = heads[0]
    if lv == 1:                                                   # 把文档标题也写出来了：去掉，从第一个二级标题起
        nxt = next((i for i, level in heads if level == 2), None)
        if nxt is not None:
            lines = lines[nxt:]
        else:
            lines = ["## " + re.sub(r"^#+\s*", "", lines[first].strip())] + lines[first + 1:]
        heads = _heads_of(lines)
        first, lv = heads[0] if heads else (0, 2)
    if first > 0:
        if len("\n".join(lines[:first]).strip()) <= 200:
            lines = lines[first:]                                  # 开场白（「好的，以下是…」）
        else:
            lines = [f"## {node.title}", ""] + lines               # 正文在前、丢了章标题
        heads = _heads_of(lines)
        first, lv = heads[0]
    if lv != 2:                                                    # 直接从节写起：补章标题
        lines = [f"## {node.title}", ""] + lines
    heads = _heads_of(lines)
    cut = next((i for i, level in heads[1:] if level <= 2), None)   # 第二个二级标题起是别的章
    if cut is not None:
        lines = lines[:cut]
    return "\n".join(lines).strip()


def _whole_doc(text: str, spec: _Spec, warnings: list[str]) -> str:
    """短文一次写成的输出 → 整篇文稿：没有一级标题就补上（标题取需求里点名的，否则用占位并提示）。"""
    text = _clean_output(text)
    if not text:
        return ""
    if any(lv == 1 for lv, _ in _headings(text)):
        return text if spec.ppt else _unify_doc_numbering(text)
    title = spec.title or _title_from_brief(spec.brief)
    if not title:
        title = "未命名文稿"
        warnings.append("模型没有给出标题，已先用「未命名文稿」代替，可再让它补一个")
    whole = f"# {title}\n\n{text}"
    return whole if spec.ppt else _unify_doc_numbering(whole)


async def _guarded(run: _Run, coro, default: str = "") -> str:
    """并行撰写 / 补写里的一次调用：失败（上限用完 / 模型不可用）不让整份出稿失败，返回 default 由调用方记提示。"""
    try:
        out = await coro
        return out if isinstance(out, str) else ""
    except asyncio.CancelledError:
        raise
    except _OutOfBudget:
        run.event("调用总上限已到，有一步没能再调模型")
        return default
    except ComposerError as e:
        if e.status != 503:
            raise
        run.event(f"{e.stage or '撰写'}：模型调用失败，这一步沿用已有内容")
        return default


# ============================ 撰写与补写 ============================

async def _write_part(run: _Run, spec: _Spec, node: _Node, doc_title: str, chapters: list[_Node], alloc: tuple[int, int],
                      *, heavy: bool, temperature: float) -> str:
    """写一个章（按大纲）。heavy=True 带必备内容提示与同文种范例。"""
    msgs = prompts.part_messages(
        spec.fmt, spec.brief, title=doc_title, outline_lines=_outline_lines(chapters),
        part_outline=_part_outline(node, alloc[1] if spec.ppt else 0), target_chars=alloc[0], target_pages=alloc[1],
        kind_name=spec.kind_name, tone=spec.tone, must_lines=_must_lines_for_node(spec, node) if heavy else "",
        material=spec.material, notes=spec.notes, example=spec.example() if heavy else "", heavy=heavy)
    return _trim_chapter(await run.call("write", msgs, max_tokens=MAX_TOKENS["write"], temperature=temperature), node)


def _must_lines_for_node(spec: _Spec, node: _Node) -> str:
    skeleton = sk.DECK if spec.ppt else spec.skeleton
    if skeleton is None:
        return ""
    rows = [sk.hint_for(skeleton, t.title) for t in [node] + node.children]
    return "；".join(dict.fromkeys(h for h in rows if h))


async def _fix_round(run: _Run, spec: _Spec, ass: _Assessment, issues: list[_Issue], kind: str, heavy: bool = False) -> dict[str, str]:
    """对每个不达标的单元各调一次补写（kind=rewrite 带范例分节重写；fix 定点补写，heavy 时也带范例）。补写稿比原稿得分低才采纳。"""
    doc, checker = ass.doc, _checker()
    sem = asyncio.Semaphore(PARALLEL)
    hints = sk.DECK if spec.ppt else spec.skeleton

    async def one(iss: _Issue) -> tuple[_Issue, str]:
        part = iss.part
        before, after = doc.neighbors(part)
        msgs = prompts.fix_messages(
            spec.fmt, title=doc.title, part_title=part.title or "正文", part_text=part.text(doc.src), problems=iss.problems,
            target_chars=iss.target, target_pages=iss.target_pages, hints=_must_lines(spec, part) if hints else "",
            before=before, after=after, material=spec.material, example=spec.example() if (heavy or kind == "rewrite") else "")
        async with sem:
            out = await _guarded(run, run.call(kind, msgs, max_tokens=MAX_TOKENS[kind if kind in MAX_TOKENS else "fix"],
                                                temperature=0.3 if kind == "rewrite" else 0.2))
        return iss, out

    pairs = await gather_cancel([one(i) for i in issues], run.prog.cancel)
    replaced: dict[str, str] = {}
    for iss, out in pairs:
        if not out:
            continue
        cand = _normalize_unit(out, iss.part, doc)
        old = iss.part.text(doc.src)
        if not cand or cand == old.strip():
            continue
        if _score(checker, doc, iss.part, cand, spec.fmt, iss.target) < _score(checker, doc, iss.part, old, spec.fmt, iss.target):
            replaced[iss.part.uid] = cand
        else:
            run.event(f"{iss.part.uid}：{('重写' if kind == 'rewrite' else '补写')}稿没有更好，沿用原稿")
    return replaced


async def _best_of_two(run: _Run, spec: _Spec, ass: _Assessment, issues: list[_Issue]) -> dict[str, str]:
    """仍不达标的单元再出一份（温度高一些），与手头这份比：先看裁判分，打平才让模型在两份里选（只回 A / B）。"""
    doc, checker = ass.doc, _checker()
    sem = asyncio.Semaphore(PARALLEL)

    async def one(iss: _Issue) -> tuple[_Issue, str]:
        part = iss.part
        before, after = doc.neighbors(part)
        msgs = prompts.fix_messages(
            spec.fmt, title=doc.title, part_title=part.title or "正文", part_text=part.text(doc.src), problems=iss.problems,
            target_chars=iss.target, target_pages=iss.target_pages, before=before, after=after, material=spec.material)
        async with sem:
            out = await _guarded(run, run.call("choose", msgs, max_tokens=MAX_TOKENS["fix"], temperature=0.8))
        return iss, out

    replaced: dict[str, str] = {}
    for iss, out in await gather_cancel([one(i) for i in issues], run.prog.cancel):
        if not out:
            continue
        part = iss.part
        old = part.text(doc.src)
        cand = _normalize_unit(out, part, doc)
        if not cand or cand == old.strip():
            continue
        s_old, s_new = (_score(checker, doc, part, t, spec.fmt, iss.target) for t in (old, cand))
        take = s_new < s_old
        if s_new == s_old and run.room():
            pick = (await _guarded(run, run.call("select", prompts.choose_messages(
                spec.fmt, title=doc.title, part_title=part.title, requirements="；".join(iss.problems), text_a=old, text_b=cand),
                max_tokens=MAX_TOKENS["choose"], temperature=0.0), "")).strip().upper()[:1]
            take = pick == "B"
            if take:
                run.event(f"{part.uid}：两份打平，按模型的取舍采用了第二份")
        if take:
            replaced[part.uid] = cand
    return replaced


async def _fix_rounds(run: _Run, spec: _Spec, doc: str, ass: _Assessment, targets: dict[str, tuple[int, int]] | None,
                      kinds: list[str], heavy: bool) -> tuple[str, _Assessment]:
    """补写的若干轮（带范例重写 → 定点补写 → 出 2 份选优），每轮只动还不达标的单元，受调用总上限约束。"""
    checker = _checker()
    for kind in kinds:
        issues = [i for i in ass.issues if i.bad]
        if not issues or not run.room():
            break
        issues = sorted(issues, key=lambda i: (not i.errors, -(max(0, i.target - i.chars) if i.target else 0)))[:run.left()]
        await run.prog.say({"rewrite": "正在带着范例重写不达标的部分", "fix": "正在定点补写不达标的部分",
                            "choose": "正在对仍不达标的部分多出一份并选优"}[kind])
        run.event(f"{kind}：{len(issues)} 个单元不达标（校验错误 {sum(len(i.errors) for i in issues)} 条）")
        replaced = await _best_of_two(run, spec, ass, issues) if kind == "choose" else await _fix_round(run, spec, ass, issues, kind, heavy)
        if not replaced:
            continue
        for uid in replaced:
            ass.by_uid[uid].fixed += 1
        doc = ass.doc.splice(replaced)
        done = {uid: iss.fixed for uid, iss in ass.by_uid.items() if iss.fixed}
        ass = _assess(checker, spec, doc, targets)                  # 重新评估；补写次数接着记（这一步里单元编号不变）
        for uid, n in done.items():
            if uid in ass.by_uid:
                ass.by_uid[uid].fixed += n
    if ass.issues and not run.room():
        run.event("调用总上限已到，仍有单元不达标，按能出的部分出稿")
    return ass.doc.src, ass          # 返回的是最后一次校验器规整过的文本（评估结果与它一致）


# ============================ 出稿流程 ============================

async def _plan_call(run: _Run, msgs: list, temperature: float = 0.3) -> str:
    try:
        return await run.call("plan", msgs, chain=run.plan_chain, max_tokens=MAX_TOKENS["plan"], temperature=temperature)
    except _OutOfBudget:
        return ""


async def _draft_long(run: _Run, spec: _Spec, warnings: list[str]) -> tuple[str, _Assessment, bool, str]:
    """长文 / 演示：大纲 → 分章撰写（并行 ≤ 3 路）→ 拼装 → 校验 → 门槛 → 加强补写。"""
    checker = _checker()
    heavy0 = spec.level == "weak"
    await run.prog.say("正在规划大纲")
    title, chapters = _parse_outline(spec.outline) if spec.outline else ("", [])
    plan_calls = 0
    if not chapters:
        n_ch = _deck_chapters(spec.pages_hint) if spec.ppt else 0
        plan_pages = deck_budget(spec.pages_hint, n_ch)[0] if spec.ppt else 0
        msgs = prompts.plan_messages(
            spec.fmt, spec.brief, skeleton_lines=sk.checklist(spec.skeleton, required=heavy0), kind_name=spec.kind_name,
            tone=spec.tone, target_chars=spec.target_chars, content_pages=plan_pages, material=spec.material,
            notes=spec.notes, title=spec.title, heavy=heavy0, chapters=n_ch)
        title, chapters = _parse_outline(await _plan_call(run, msgs))
        plan_calls = 1
        if not chapters and run.room():                              # 输出不是大纲：带着具体要求重试一次
            run.event("规划：输出不是可用的大纲，重试一次")
            retry = msgs[:-1] + [{**msgs[-1], "content": msgs[-1]["content"] + PLAN_RETRY}]
            title, chapters = _parse_outline(await _plan_call(run, retry, 0.0))
            plan_calls = 2
        elif chapters and heavy0 and run.room():                     # 小模型：规划出 2 份，按骨架命中率与章数选优
            second = _parse_outline(await _plan_call(run, msgs, 0.7))
            plan_calls = 2
            if second[1] and _outline_score(second[1], spec.skeleton) > _outline_score(chapters, spec.skeleton):
                title, chapters = second
            run.event("规划：两份大纲已按骨架命中率选优")
    if not chapters:                                                 # 两次都没有可用大纲：退回一次写成（首稿调用数含规划用掉的）
        run.event("规划：没能给出可用大纲，改为一次写成")
        return await _draft_short(run, spec, warnings, plan_calls + 1)
    if heavy0:
        chapters = _patch_outline(chapters, spec.skeleton)
    if spec.ppt:                                                       # 页数口径：内容页 = 总页数 − 封面 / 目录 / 章节页 / 平台页
        chapters = _ensure_platform(chapters, spec.pages_hint == 0 or spec.pages_hint >= 13)
        spec.content_pages, spec.platform_pages = deck_budget(spec.pages_hint, len(chapters))
    else:
        chapters = _unify_numbering(chapters)                          # 文稿：章、节的序号式样统一（规划时常混着写）
    alloc = _allocate(chapters, spec.target_chars, spec.content_pages, spec.ppt)
    doc_title = title or spec.title or _title_from_brief(spec.brief)
    if not doc_title:
        doc_title = "未命名文稿"
        warnings.append("模型没有给出标题，已先用「未命名文稿」代替，可再让它补一个")
    run.set_cap(plan_calls + len(chapters))

    def targets() -> dict[str, tuple[int, int]]:
        return {f"S{i + 1}": a for i, a in enumerate(_allocate(chapters, spec.target_chars, spec.content_pages, spec.ppt))}

    sem = asyncio.Semaphore(PARALLEL)

    async def one(i: int, temperature: float) -> tuple[int, str]:
        async with sem:
            run.prog.check()
            return i, await _guarded(run, _write_part(run, spec, chapters[i], doc_title, chapters, alloc[i],
                                                      heavy=heavy0, temperature=temperature))

    await run.prog.say(f"正在撰写（共 {len(chapters)} 部分）")
    tasks = [one(0, 0.8)] if heavy0 else []                         # 小模型：首章出 2 份
    tasks += [one(i, 0.4) for i in range(len(chapters))]
    got: dict[int, list[str]] = {}
    for i, text in await gather_cancel(tasks, run.prog.cancel):
        if text.strip():
            got.setdefault(i, []).append(text)
    final = []
    for i, node in enumerate(chapters):
        cands = got.get(i, [])
        if not cands:                                                  # 没写出来的部分：留占位说明，不丢整份稿；加强流程会试着补写它
            final.append(f"## {node.title}\n\n" + PLACEHOLDER + "，请重试或补充要求。）")
            run.event(f"撰写：第 {i + 1} 部分没有拿到可用内容")
            continue
        final.append(min(cands, key=lambda t: _score_doc(checker, spec.fmt, doc_title, t, alloc[i][0])))
    doc = f"# {doc_title}\n\n" + "\n\n".join(final)
    if not spec.ppt:
        doc = _unify_doc_numbering(doc)                              # 撰写时模型可能没照大纲的序号写：成稿统一
    ass = _assess(checker, spec, doc, targets())
    reasons = ass.heavy_reasons(spec)
    heavy_used = heavy0
    if reasons and spec.level != "strong":
        heavy_used = True
        if heavy0:
            run.heavy = ["weak"]                                       # weak 一开始就走：原因只记 weak
        else:
            run.event("校验未通过（" + ", ".join(reasons) + "），转入加强流程")
            await run.prog.say("校验发现" + _reason_text(reasons) + "，正在加强补写")
            run.heavy = list(reasons)
    elif heavy0:
        run.heavy = ["weak"]
    if heavy_used:
        if "skeleton" in reasons and ass.missing and spec.skeleton:      # ① 套骨架：命中率不足时，缺的必备章节补成新章
            inserts = _skeleton_inserts([ch.title for ch in ass.doc.parts], spec.skeleton, list(ass.missing))
            if inserts:
                await run.prog.say(f"正在补写缺失的章节（{len(inserts)} 个）")
                added: dict[str, list[str]] = {}
                before: dict[str, list[str]] = {}
                avg = (spec.target_chars // (len(chapters) + len(inserts))) if spec.target_chars else 0
                for at, name, hint in inserts:
                    if not run.room():
                        run.event("调用总上限已到，缺的章节没能全部补上")
                        break
                    node = _Node(2, name, [hint])
                    uid = ass.doc.parts[at].uid if at < len(ass.doc.parts) else ""
                    text = await _guarded(run, _write_part(run, spec, node, doc_title, chapters, (avg, 1 if spec.ppt else 0),
                                                           heavy=True, temperature=0.4))
                    if text:
                        (before if uid else added).setdefault(uid, []).append(text)
                        chapters.insert(at, node)
                if added or before:
                    doc = _renumber(ass.doc.splice({}, set(), added, before))    # 新稿：章标题按原式样统一重排序号
                    ass = _assess(checker, spec, doc, targets())
                    run.event("套骨架：补了 " + str(sum(len(v) for v in added.values()) + sum(len(v) for v in before.values()))
                              + " 个缺失章节")
        doc, ass = await _fix_rounds(run, spec, doc, ass, targets(), ["fix", "choose"] if heavy0 else ["rewrite", "fix", "choose"], True)
    elif ass.issues and spec.level == "strong":                         # 强模型不设质量门槛：只做一次带着错误清单的补写
        doc, ass = await _fix_rounds(run, spec, doc, ass, targets(), ["fix"], False)
    for part in ass.doc.leaves():                                       # 到最后仍没写出来的部分：如实提示（补写成功的不再提）
        if PLACEHOLDER in part.text(ass.doc.src):
            warnings.append(f"「{part.title}」这一部分没能生成，文稿里留了说明")
    return ass.doc.src, ass, heavy_used, "long"


async def _draft_short(run: _Run, spec: _Spec, warnings: list[str], base_calls: int = 1) -> tuple[str, _Assessment, bool, str]:
    """短文：一次写成 → 校验 → 门槛 →（整篇带范例重写一次）→ 定点补写。base_calls：首稿用掉的调用数（含之前规划失败的尝试）。"""
    checker = _checker()
    heavy0 = spec.level == "weak"
    run.set_cap(base_calls)
    if spec.ppt:
        spec.content_pages, spec.platform_pages = deck_budget(spec.pages_hint, 3)
    await run.prog.say("正在撰写")
    msgs = prompts.short_messages(
        spec.fmt, spec.brief, skeleton_lines=sk.checklist(spec.skeleton, required=heavy0), kind_name=spec.kind_name,
        tone=spec.tone, target_chars=spec.target_chars, content_pages=spec.content_pages, material=spec.material,
        notes=spec.notes, title=spec.title, example=spec.example() if heavy0 else "", heavy=heavy0)
    try:
        doc = _whole_doc(await run.call("write", msgs, max_tokens=MAX_TOKENS["short"], temperature=0.4), spec, warnings)
        if not doc.strip() and run.room():                              # 空输出：温度 0 重试一次
            run.event("撰写：模型没有返回内容，重试一次")
            doc = _whole_doc(await run.call("write", msgs, max_tokens=MAX_TOKENS["short"], temperature=0.0), spec, warnings)
    except _OutOfBudget:
        raise ComposerError("这次出稿的模型调用额度已用完，没能写出文稿，请重试", status=503, stage="write") from None
    if not doc.strip():
        raise ComposerError("模型没有返回可用的内容，请重试或换个说法", status=503, stage="write")
    ass = _assess(checker, spec, doc)
    reasons = ass.heavy_reasons(spec)
    heavy_used = heavy0
    if reasons and spec.level != "strong":
        heavy_used = True
        if heavy0:
            run.heavy = ["weak"]                                       # weak 一开始就走：原因只记 weak
        else:
            run.event("校验未通过（" + ", ".join(reasons) + "），转入加强流程")
            await run.prog.say("校验发现" + _reason_text(reasons) + "，正在加强补写")
            run.heavy = list(reasons)
            bad_units = [i for i in ass.issues if i.bad]
            if run.room() and ("length" in reasons or len(bad_units) > max(2, len(ass.doc.leaves()) // 2)):
                # 篇幅不够、或问题出在很多节上：带着问题清单与范例整篇重写一次；只有个别节出错的不重写，留给下面的定点补写
                msgs = prompts.short_messages(
                    spec.fmt, spec.brief, skeleton_lines=sk.checklist(spec.skeleton, required=True), kind_name=spec.kind_name,
                    tone=spec.tone, target_chars=spec.target_chars, content_pages=spec.content_pages, material=spec.material,
                    notes=spec.notes, title=spec.title, example=spec.example(), heavy=True, previous=ass.doc.src,
                    problems=_doc_problems(ass, spec))
                cand = _whole_doc(await run.call("rewrite", msgs, max_tokens=MAX_TOKENS["short"], temperature=0.3), spec, warnings)
                if cand.strip():
                    cand_ass = _assess(checker, spec, cand)
                    if cand_ass.grade(spec) < ass.grade(spec):
                        doc, ass = cand, cand_ass
                    else:
                        run.event("重写：整篇重写稿没有更好，沿用首稿")
        doc, ass = await _fix_rounds(run, spec, doc, ass, None, ["fix"], True)
    elif heavy0:
        run.heavy = ["weak"]
    elif ass.issues and spec.level == "strong":
        doc, ass = await _fix_rounds(run, spec, doc, ass, None, ["fix"], False)
    return ass.doc.src, ass, heavy_used, "short"


def _stats(run: _Run, spec: _Spec, *, path: str, heavy_used: bool, reasons: list[str], ass: _Assessment, seconds: float) -> dict:
    """给调用方与日志看的统计：只有条数、字数、耗时、模型名——不带任何正文。"""
    calls = run.calls
    return {
        "format": spec.fmt, "level": spec.level, "path": path, "doc_kind": spec.skeleton.id if spec.skeleton else "",
        "heavy": {"used": heavy_used, "reasons": list(reasons)},
        "calls": len(calls), "max_calls": run.cap,
        "prompt_tokens": sum(c["prompt_tokens"] for c in calls),
        "completion_tokens": sum(c["completion_tokens"] or c["estimated_tokens"] for c in calls),
        "completion_tokens_est": any(c["completion_tokens_est"] for c in calls),
        "seconds": round(seconds, 2), "stages": run.totals(),
        "models": {"plan": run.model_of(run.plan_chain), "write": run.model_of(run.write_chain)},
        "check": {"errors": ass.errors_total, "warnings": len(ass.warnings), "auto_fixed": ass.auto_fixed,
                  "skeleton_hit": round(ass.coverage, 2), "skeleton_missing": list(ass.missing),
                  "chars": ass.chars, "target_chars": ass.target_chars, "pages": ass.pages, "target_pages": ass.target_pages},
        "parts": [{"id": p.uid, "level": p.level, "chars": _body_chars(p.text(ass.doc.src)),
                   "errors": len(ass.by_uid[p.uid].errors), "fixed": ass.by_uid[p.uid].fixed} for p in ass.doc.leaves()],
        "events": list(run.events),
    }


async def draft(brief: str, *, format: str, options: dict | None, plan_chain=None, write_chain=None, level: str = "auto",
                extras: dict | None = None, complete=None, progress=None, cancel: asyncio.Event | None = None) -> DraftResult:
    """需求 → 规范 Markdown。options / extras 认的键见模块说明。失败抛 ComposerError；取消抛 asyncio.CancelledError。"""
    fmt = (format or "").strip().lower()
    text = (brief or "").strip()
    if fmt not in ("docx", "pdf", "pptx"):
        raise ComposerError("这种格式不经过内容生产（Excel 走表格线），或者是不支持的格式", status=400, stage="input")
    if not text:
        raise ComposerError("请先说明要写什么", status=400, stage="input")
    options, extras = dict(options or {}), dict(extras or {})
    run = _Run(fmt=fmt, complete=complete, plan_chain=plan_chain, write_chain=write_chain, progress=progress, cancel=cancel,
               budget=_int(extras.get("call_budget")) or None)
    run.prog.check()
    if complete is None and (run.write_chain is None or run.plan_chain is None):
        username = str(extras.get("username") or "")
        if run.write_chain is None:
            run.write_chain = await default_chain("fast", username)
        if run.plan_chain is None:
            run.plan_chain = run.write_chain if write_chain is not None else await default_chain("complex", username)
        if not run.write_chain or not run.plan_chain:
            raise ComposerError("没有可用的模型，暂时不能出稿", status=503, stage="config")
    t0 = time.monotonic()
    kind_id = str(extras.get("doc_kind") or extras.get("kind") or "").strip().lower()
    skeleton = (sk.get(kind_id) if kind_id else None) or (sk.DECK if fmt == "pptx" else sk.match(text))
    spec = _Spec(
        fmt=fmt, brief=text, level=level if level in LEVELS else "auto", skeleton=skeleton,
        specific=bool(skeleton) and (fmt == "pptx" or kind_id != "" or sk.specific(text, skeleton)),
        title=str(extras.get("title") or options.get("title") or "").strip(), notes=str(extras.get("notes") or "").strip()[:1000],
        material=_material_text(extras.get("kb") or extras.get("material"), extras.get("attach") or extras.get("attach_text")),
        target_chars=0, content_pages=0, outline=str(extras.get("outline") or "").strip(),
        plan_chain=run.plan_chain, write_chain=run.write_chain)
    spec.target_chars, spec.pages_hint = _targets(text, options, skeleton, fmt)
    warnings: list[str] = []
    try:
        if spec.long:
            doc, ass, heavy_used, path = await _draft_long(run, spec, warnings)
        else:
            doc, ass, heavy_used, path = await _draft_short(run, spec, warnings)
    except ComposerError as e:
        e.stats = {"calls": len(run.calls), "max_calls": run.cap, "events": list(run.events), **e.stats}
        raise
    except _OutOfBudget:
        raise ComposerError("这次出稿的模型调用额度已用完，没能写出文稿，请重试", status=503, stage="budget") from None
    run.prog.check()
    if not _headings(doc) and not _body_chars(doc):
        raise ComposerError("模型没有返回可用的内容，请重试或换个说法", status=503, stage="write",
                            stats={"calls": len(run.calls), "events": list(run.events)})
    reasons = list(run.heavy) if heavy_used else []
    left = [i for i in ass.issues if i.bad]
    n_err = len(ass.global_errors) + sum(len(i.errors) for i in left)
    if n_err:
        warnings.append(f"仍有 {n_err} 处格式问题没能自动修正，已按能出的部分出稿，可再让它修改")
    short = [i for i in left if i.target and i.chars < LENGTH_MIN * i.target]
    if short:
        warnings.append(f"有 {len(short)} 个部分篇幅偏短（最短约 {min(i.chars for i in short)} 字）")
    if ass.missing and not spec.ppt:                                  # 演示的章节清单只是建议，缺了不提示
        warnings.append("结构上还缺这些部分：" + "、".join(ass.missing))
    if spec.ppt and ass.target_pages and ass.pages < PAGES_MIN * ass.target_pages:
        warnings.append(f"内容页 {ass.pages} 页，少于要求的约 {ass.target_pages} 页")
    elif not spec.ppt and spec.target_chars and ass.chars < LENGTH_MIN * spec.target_chars:
        warnings.append(f"全文约 {ass.chars} 字，少于要求的约 {spec.target_chars} 字")
    notes = _deck_layout_notes(ass) if spec.ppt and ass.doc.content_pages() >= 3 else []
    if notes:
        warnings.append("版式：" + "；".join(notes) + "，可以让它再改一版")
    await run.prog.say("已完成")
    seen: set[str] = set()
    return DraftResult(doc.strip() + "\n", [w for w in warnings if not (w in seen or seen.add(w))][:20],
                       _stats(run, spec, path=path, heavy_used=heavy_used, reasons=reasons if heavy_used else [],
                              ass=ass, seconds=time.monotonic() - t0))


# ============================ 修改 ============================

_POS_PAGE = re.compile(r"第\s*(\d+|[一二两三四五六七八九十]+)\s*(?:页|张幻灯片)")
_POS_CHAP = re.compile(r"第\s*(\d+|[一二两三四五六七八九十]+)\s*(?:章|部分|节)")
_TITLE_CHANGE = re.compile(r"(?:标题|题目)\s*(?:改成|改为|换成|改叫|叫|用|设为|定名为)\s*[\"「《]?([^\"」》\n，。！？]{2,40})")
_SELECT_RETRY = ("\n\n（上一次的输出不是一行 JSON。这次只输出一行 JSON，四个键 sections、add、remove、instructions 都写全，"
                 "length 填 keep、more、less 之一。）")


def _locate(doc: _Document, text: str) -> set[str]:
    """确定性定位：意见里点名的页码 / 章序号 / 标题原文 → 单元编号。"""
    hits: set[str] = set()
    if doc.fmt == "pptx":
        for m in _POS_PAGE.finditer(text):
            part = doc.find(f"P{_cn_num(m.group(1))}")
            if part is not None:
                hits.add(part.uid)
    for m in _POS_CHAP.finditer(text):
        n = _cn_num(m.group(1))
        if 1 <= n <= len(doc.parts):
            hits.add(doc.parts[n - 1].uid)
    low = sk.norm_heading(text)
    for part in doc.leaves():
        h = sk.norm_heading(part.title)
        if len(h) >= 2 and h in low:
            hits.add(part.uid)
    return hits


def _parse_plan(out: str, doc: _Document) -> dict | None:
    """模型的选节输出 → 修改计划。编号不认识的丢掉；形状不对、或一个操作都没有（不是模型明确说「没有要改的」）算解析失败（返回 None）。"""
    data = json_loose(out or "")
    if not isinstance(data, dict):
        return None

    def ids(v: Any) -> list[str]:
        items = list(v) if isinstance(v, (list, tuple)) else ([v] if v else [])
        return [str(x).strip().upper() for x in items if str(x).strip()]

    sections = [i for i in ids(data.get("sections")) if i == "ALL" or doc.find(i) is not None]
    remove = [i for i in ids(data.get("remove")) if doc.find(i) is not None]
    adds = []
    for a in data.get("add") if isinstance(data.get("add"), (list, tuple)) else []:
        if isinstance(a, str) and a.strip():
            a = {"title": a.strip()}
        if not isinstance(a, dict) or not str(a.get("title") or "").strip():
            continue
        after = str(a.get("after") or "").strip().upper()
        after = after if after in ("", "ALL", "END") or doc.find(after) is not None else ""
        try:
            lvl = int(a.get("level") or 0)
        except (TypeError, ValueError):
            lvl = 0
        adds.append({"after": "" if after in ("ALL", "END") else after, "title": str(a["title"]).strip()[:60],
                     "instruction": str(a.get("instruction") or "").strip()[:300], "level": lvl if lvl in (2, 3) else 0})
    raw_instr = data.get("instructions") if isinstance(data.get("instructions"), dict) else {}
    instr = {str(k).strip().upper(): str(v).strip()[:300] for k, v in raw_instr.items() if str(k).strip() and str(v).strip()}
    if not sections and not adds and not remove:
        explicit = data.get("sections") == [] and not data.get("add") and not data.get("remove")
        return {"sections": [], "remove": [], "add": [], "instructions": {}, "length": "keep"} if explicit else None
    length = str(data.get("length") or "keep").strip().lower()
    return {"sections": sections, "remove": remove, "add": adds, "instructions": instr, "length": length if length in _MODES else "keep"}


_MODES = ("keep", "more", "less")


def _targets_of(plan: dict, doc: _Document, feedback: str, located: set[str]) -> dict[str, str]:
    """修改计划里要改的已有单元 → 各自的改法。章与它的节同时被点到时按整章改；点名的页码 / 标题补进去。"""
    sections, instr = plan["sections"], plan["instructions"]
    out: dict[str, str] = {}
    if "ALL" in sections:
        return {ch.uid: instr.get("ALL") or instr.get(ch.uid, "") or feedback for ch in doc.parts}
    chapter_ids = {s for s in sections + list(located) if (p := doc.find(s)) is not None and p.level == 2}
    for cid in chapter_ids:
        out[cid] = instr.get(cid, "") or feedback
    for s in sections + list(located):
        p = doc.find(s)
        if p is not None and p.level == 3 and doc.owner_of(p) is not None and doc.owner_of(p).uid not in chapter_ids:
            out[s] = instr.get(s, "") or feedback
    return out


def _band_ok(old: int, new: int, mode: str) -> bool:
    """修改稿的篇幅是否可接受：不变时落在接受带里；要更长 / 更短时必须真的变长 / 变短。
    短单元（演示的一页只有几行）按行增减算，不套正文的 30 字门槛。"""
    if old < 60:
        if mode == "more":
            return new > old
        if mode == "less":
            return new < old
        return old * 0.5 <= new <= old * 2 + 40
    if mode == "more":
        return new >= max(old + 30, old * 1.1)
    if mode == "less":
        return new <= min(old - 30, old * 0.9)
    return old * KEEP_LO - 40 <= new <= old * KEEP_HI + 40


KEEP_LO, KEEP_HI = 0.6, 1.5


async def _revise_part(run: _Run, doc: _Document, part: _Part, instruction: str, mode: str, material: str) -> tuple[str | None, str]:
    """改一个已有单元：最多两次（第二次告诉它上一次为什么没被采用）。返回 (新文本 | None, 没采用的原因)。"""
    checker = _checker()
    old = part.text(doc.src)
    old_errors = _unit_errors(checker, doc, part, old, doc.fmt)
    before, after = doc.neighbors(part)
    why = ""
    for attempt in (1, 2):
        msgs = prompts.rewrite_messages(
            doc.fmt, title=doc.title, part_title=part.title or "正文", part_text=old, instruction=instruction, mode=mode,
            target_chars=0 if mode == "keep" else int(_body_chars(old) * (1.5 if mode == "more" else 0.6)), before=before,
            after=after, material=material)
        if why:
            msgs = msgs[:-1] + [{**msgs[-1], "content": msgs[-1]["content"] + "\n\n【上一次的修改稿没有被采用】" + why}]
        try:
            out = await run.call("revise", msgs, max_tokens=max(MIN_TOKENS, min(MAX_TOKENS["short"], int(len(old) * 1.3) + 600)),
                                 temperature=0.3 if attempt == 1 else 0.0)
        except _OutOfBudget:
            return None, why or "调用总上限已到"
        cand = _normalize_unit(out, part, doc)
        if not cand:
            why = "没有返回内容"
            continue
        if cand == old.strip():
            why = "修改稿与原文一字未改"
            continue
        if part.level == 3 and part.uid.startswith("P") and not _LAYOUT_OK(cand):
            why = "这一页的版式标记或要点条数不合规范"
            continue
        new_errors = _unit_errors(checker, doc, part, cand, doc.fmt)
        if len(new_errors) > len(old_errors):
            why = "引入了新的格式问题：" + "；".join(new_errors[:3])
            continue
        a, b = _body_chars(old), _body_chars(cand)
        if not _band_ok(a, b, mode):
            why = (f"篇幅变化太大：原来约 {a} 字，修改稿约 {b} 字"
                   + ("，应保持相当" if mode == "keep" else "，应当明显加长" if mode == "more" else "，应当明显缩短"))
            continue
        return cand, ""
    return None, why


_LAYOUT_OK_RE = re.compile(r"^:::\s*([a-zA-Z-]+)", re.M)


def _LAYOUT_OK(text: str) -> bool:
    """演示的一页：有版式标记且标记在清单里（内容版式或平台页），或没有标记但至少两条列表项（按要点页）。"""
    m = _LAYOUT_OK_RE.search(text)
    if m:
        return m.group(1).lower() in LAYOUTS or m.group(1).lower() in PLATFORM
    return sum(1 for ln in text.splitlines() if _LIST.match(ln.strip())) >= 2


async def _revise_add(run: _Run, doc: _Document, add: dict, level: int, mode: str, material: str) -> str | None:
    """新增一个部分：最多两次；第二次说明上一次为什么没采用。新增的章跟着前一章的序号式样编号（不动别的标题）。"""
    checker = _checker()
    anchor = doc.find(add["after"]) if add["after"] else None
    after_title = anchor.title if anchor is not None and anchor.title else ("文稿末尾" if not add["after"] else "")
    new_title = _number_like(after_title, add["title"]) if level == 2 else add["title"]
    why = ""
    for attempt in (1, 2):
        msgs = prompts.add_messages(
            doc.fmt, title=doc.title, new_title=new_title, instruction=add["instruction"], target_chars=0, target_pages=1,
            after=after_title, outline_lines=doc.structure_lines(), material=material)
        if why:
            msgs = msgs[:-1] + [{**msgs[-1], "content": msgs[-1]["content"] + "\n\n【上一次没有被采用】" + why}]
        try:
            out = await run.call("revise", msgs, max_tokens=MAX_TOKENS["fix"], temperature=0.3 if attempt == 1 else 0.0)
        except _OutOfBudget:
            return None
        cand = _normalize_added(out, level, new_title)
        if not _body_chars(cand):
            why = "只有标题、没有正文"
            continue
        probe = _Document(doc.title_line + "\n\n" + cand + "\n", doc.fmt)
        part = probe.parts[0]
        errors = _unit_errors(checker, probe, part, cand, doc.fmt)
        if errors:
            why = "格式问题：" + "；".join(errors[:3])
            continue
        if doc.fmt == "pptx" and level == 3 and not _LAYOUT_OK(cand):
            why = "这一页要有版式标记（如 ::: bullets）和合乎条数的要点"
            continue
        return cand
    return None


def _add_level(doc: _Document, add: dict, fmt: str, feedback: str) -> int:
    """新增的部分是哪一层：演示只有页（3）；文稿里模型明说了层级就用它，否则看锚点与说法——
    锚在一节里是加一节；锚在章上、说的是「加一章 / 加一部分」是新的一章（排在该章之后）；只有说「加一节」才是往章里加。"""
    lvl = add.get("level") or 0
    if fmt == "pptx":
        return 3
    if lvl in (2, 3):
        return lvl
    anchor = doc.find(add["after"]) if add["after"] else None
    if anchor is not None and anchor.level == 3:
        return 3
    if anchor is not None and anchor.subs and re.search(r"[一二三四五六七八九十\d]*[节条款项]|小节|一段|一点", feedback):
        return 3
    return 2


async def revise(markdown: str, feedback: str, *, format: str, options: dict | None, level: str = "auto", complete=None,
                 chain=None, progress=None, cancel: asyncio.Event | None = None) -> tuple[str, list[str]]:
    """改内容：源 + 意见 → 新的源，返回 (新源, 提示)。只把意见点到的部分交给模型；其余部分的字节按原文偏移原样拼回
    （_Document.splice），拼接后再核对一遍它们在成稿里逐字未变——这是「未提及的部分逐字不变」的保证手段。
    页数 / 字数要求沿用 options 里的；意见里明确要求增减（或点名了新的页数 / 字数）时按意见来，并把新值写回 options。
    没有一条修改被采用时抛 ComposerError(422)；没有可用模型抛 ComposerError(503)；取消抛 asyncio.CancelledError。"""
    src = (markdown or "").strip()
    text = (feedback or "").strip()
    fmt = (format or "").strip().lower()
    if not src:
        raise ComposerError("没有可修改的文稿", status=400, stage="input")
    if not text:
        raise ComposerError("修改意见为空", status=400, stage="input")
    if fmt not in ("docx", "pdf", "pptx"):
        raise ComposerError("这种格式暂不支持改内容", status=400, stage="input")
    caller_opts = options if isinstance(options, dict) else None   # 意见点名的页数 / 字数要写回调用方的 options
    options = dict(options or {})
    run = _Run(fmt=fmt, complete=complete, plan_chain=chain, write_chain=chain, progress=progress, cancel=cancel)
    run.prog.check()
    if complete is None and chain is None:
        run.write_chain = run.plan_chain = await default_chain("fast", str(options.get("username") or ""))
        if not run.write_chain:
            raise ComposerError("没有可用的模型，暂时不能改内容", status=503, stage="config")
    checker = _checker()
    warnings: list[str] = []
    doc = _Document(src, fmt)
    replaced: dict[str, str] = {}
    removed: set[str] = set()
    added: dict[str, list[str]] = {}
    added_pages = 0
    new_titles: set[str] = set()
    title_changed = False
    new_src = src

    # ① 意见里的确定性部分：标题改名、点名的页码 / 章节、篇幅增减
    mode, words, pages = _length_asks(text)
    located = _locate(doc, text)
    m = _TITLE_CHANGE.search(text)
    if m:
        title = m.group(1).strip()
        if doc.title_line and doc.title_line in new_src:
            new_src = new_src.replace(doc.title_line, "# " + title, 1)
            doc = _Document(new_src, fmt)
            title_changed = True
            warnings.append("标题已按要求修改")
    if words:
        options["words_hint"] = words
    if pages:
        options["pages_hint"] = pages
    if caller_opts is not None and (words or pages):
        caller_opts.update({k: v for k, v in (("words_hint", words), ("pages_hint", pages)) if v})

    # ② 选节：先让模型给修改计划（一行 JSON）；解析失败重试一次，仍失败退到确定性定位，再不行按全文改
    await run.prog.say("正在理解修改意见")
    plan = None
    msgs = prompts.select_messages(fmt, title=doc.title, structure_lines=doc.structure_lines(), feedback=text,
                                   pages_now=doc.page_count() if fmt == "pptx" else 0, pages_target=pages if fmt == "pptx" else 0)
    for attempt in (1, 2):
        try:
            out = await run.call("select", msgs if attempt == 1 else msgs[:-1] + [{**msgs[-1], "content": msgs[-1]["content"] + _SELECT_RETRY}],
                                 max_tokens=MAX_TOKENS["select"], temperature=0.0)
        except _OutOfBudget:
            break
        plan = _parse_plan(out, doc)
        if plan is not None:
            break
        run.event("选节：输出不是可用的修改计划" + ("，重试一次" if attempt == 1 else ""))
    if plan is None:
        targets = {uid: text for uid in located}
        plan = {"remove": [], "add": [], "length": mode}
        if not targets and not title_changed:                       # 标题改名已确定性落实的，不再扩大到全文
            targets = {ch.uid: text for ch in doc.parts}
            warnings.append("没能确定这条意见针对哪一部分，已按全文修改")
        run.event("选节：没有可用的修改计划，按" + ("点名的部分" if located else "标题改名" if title_changed else "全文") + "处理")
    else:
        plan["length"] = mode if (words or pages or mode != "keep") else plan["length"]
        targets = _targets_of(plan, doc, text, located)
        removed = set(plan["remove"])
    n_ops = len(targets) + len(plan.get("add") or [])
    run.set_cap(1 + max(1, n_ops))
    # 篇幅的增减由新增 / 删除来实现；只有不增不删时才要求被改的那些部分变长 / 变短
    # （否则「加一章」会让顺带改写的小节也被卡在「应当明显加长」上而被弃用）
    part_mode = plan["length"] if not (plan.get("add") or plan.get("remove")) else "keep"

    # ③ 执行：改写与新增走模型（并行 ≤ 3 路），删除是确定性的
    sem = asyncio.Semaphore(PARALLEL)
    material = _material_text(options.get("kb") or options.get("material"), None)

    async def do_replace(uid: str, instruction: str) -> tuple[str, str | None, str]:
        part = doc.find(uid)
        async with sem:
            new, why = await _revise_part(run, doc, part, instruction, part_mode, material)
        return uid, new, why

    async def do_add(add: dict) -> tuple[dict, str | None]:
        lvl = _add_level(doc, add, fmt, text)
        async with sem:
            block = await _revise_add(run, doc, add, lvl, plan["length"], material)
        return {**add, "level": lvl}, block

    add_ops = plan.get("add") or []
    await run.prog.say(f"正在修改（{len(targets)} 处" + (f"，新增 {len(add_ops)} 处" if add_ops else "") + "）")
    results = await gather_cancel([do_replace(u, i) for u, i in targets.items()] + [do_add(a) for a in add_ops], run.prog.cancel)
    for uid, new, why in results[:len(targets)]:
        if new:
            replaced[uid] = new
            new_titles.add(sk.norm_heading(doc.find(uid).title))
        elif why:
            warnings.append(f"第 {uid.lstrip('SP')} 部分的修改稿没有被采用（{why}）")
    added_chapters = 0
    for add, block in results[len(targets):]:
        if block:
            added.setdefault(add["after"], []).append(block)
            added_pages += 1 if add["level"] == 3 else 0
            added_chapters += 1 if add["level"] == 2 else 0
            new_titles.add(sk.norm_heading(add["title"]))
        else:
            warnings.append(f"新增的「{add['title']}」没有生成可用的内容，未加入")

    # ④ 拼接 →（增删了章且原稿各章编号式样一致时顺延章序号）→ 整篇校验 → 核对没点到的部分逐字未变 → 新改的部分定点补写
    run.prog.check()
    if not replaced and not removed and not added and not title_changed:
        raise ComposerError("这条修改意见没能落实到文稿上（修改稿没通过校验或与原文相同），请换个说法再试一次",
                            status=422, stage="revise", stats={"calls": len(run.calls)})
    spliced = doc.splice(replaced, removed, added)
    removed_chapters = sum(1 for r in removed if (p := doc.find(r)) is not None and p.level == 2)
    style = _chapter_style([ch.title for ch in doc.parts]) if (
        fmt != "pptx" and options.get("renumber", True) is not False and (added_chapters or removed_chapters)) else None
    if style is not None:
        renumbered = _renumber(spliced, style)
        if renumbered != spliced:
            spliced = renumbered
            warnings.append("增删章节后，后面各章的序号已顺延（标题文字没改，只改了序号）")
            run.event("修改：增删了章，章序号已顺延")
    fixed, errors, _, _ = _check(checker, spliced, fmt)
    after = _Document(fixed, fmt)
    kept = _untouched_ok(doc, after, set(replaced), removed)
    new_src = fixed if kept else spliced
    if not kept:
        warnings.append("校验器的自动修正碰到了没有要求修改的部分，已保留原文")
        run.event("修改：校验器的自动修正触及未修改部分，保留原拼接结果")
    if errors:
        warnings.append(f"修改后仍有 {len(errors)} 处格式问题没能自动修正")
    if kept and run.room() and (replaced or added):                # 定点补写只在没有「未改动部分被校验器触动」时做
        spec = _Spec(fmt=fmt, brief="", level=level if level in LEVELS else "auto", skeleton=None, specific=False, title=doc.title,
                     notes="", material=material, target_chars=0, content_pages=0, outline="", plan_chain=chain, write_chain=run.write_chain)
        ass = _assess(checker, spec, new_src)
        touched = [i for i in ass.issues if i.bad and sk.norm_heading(i.part.title) in new_titles]
        if touched:
            run.event(f"修改：{len(touched)} 个改动过的部分仍不达标，定点补写")
            fixed2, _ = await _fix_rounds(run, spec, new_src, ass, None, ["fix"], level == "weak")
            if _untouched_ok(doc, _Document(fixed2, fmt), set(replaced), removed):
                new_src = fixed2
            else:
                run.event("修改：定点补写触及了未修改部分，这一步没有采用")
    if fmt == "pptx":
        gone = sum(len(p.subs) if p.level == 2 else 1 for p in (doc.find(r) for r in removed) if p is not None)
        now, expect = _Document(new_src, fmt).page_count(), doc.page_count() + added_pages - gone
        if pages and now != pages:
            warnings.append(f"现在是 {now} 页，与要求的 {pages} 页还有差距")
        elif now != doc.page_count():
            warnings.append(f"页数由 {doc.page_count()} 页变为 {now} 页" + ("" if now == expect else "（与意见要求的增减不一致）"))
    if not new_src.strip():
        raise ComposerError("这次修改没能改出新的内容，请换个说法再试一次", status=422, stage="revise")
    await run.prog.say("修改完成")
    seen: set[str] = set()
    return new_src.strip() + "\n", [w for w in warnings if w.strip() and not (w in seen or seen.add(w))][:20]


def _untouched_ok(before: _Document, after: _Document, replaced: set[str], removed: set[str]) -> bool:
    """没点到的部分在新稿里是否逐字未变：节 / 整章按原文比对，带节的章再比对它的标题与导语。
    比较时去掉单元首尾的空白（单元边界上的空行随相邻单元增删而变，不是内容），并容许章标题里的序号不同（增删章之后顺延）。"""
    leaves = [p.text(after.src).strip() for p in after.leaves()]
    leads = {_strip_num(ch.title): ch.lead(after.src).strip() for ch in after.parts}
    for ch in before.parts:
        if ch.uid in replaced or ch.uid in removed:
            continue
        subs_touched = any(s.uid in replaced or s.uid in removed for s in ch.subs)
        if ch.subs:
            if not subs_touched and not _same_modulo_number(ch.lead(before.src).strip(), leads.get(_strip_num(ch.title), "")):
                return False
            for sub in ch.subs:
                if sub.uid not in replaced and sub.uid not in removed and sub.text(before.src).strip() not in leaves:
                    return False
        elif not any(_same_modulo_number(ch.text(before.src).strip(), t) for t in leaves):
            return False
    return True


__all__ = ["DraftResult", "ComposerError", "LEVELS", "LAYOUTS", "PLATFORM", "Progress", "deck_budget", "default_chain",
           "draft", "gather_cancel", "revise"]
