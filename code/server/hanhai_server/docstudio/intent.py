# -*- coding: utf-8 -*-
"""意图判定（D164 设计稿 §3.3）：用户这句话对「出稿」想要什么。判定顺序固定，绝不猜着做——定不下来就是反问。

① explicit   界面操作直接带来的参数（产物卡上的「换模板 / 导出为… / 重新生成 / 修改」）：原样返回，不经过任何文本解析。
② 规则       确定性预判，都是整句全匹配的明确命令，每一条都有回归表钉住（tests/unit/test_docstudio_intent.py）：
             固定说法（只要文字 / 继续输出 / 道谢 / 问做法）、没有实质内容的话、问模板、导出（含「这份 Word 给我来一份 PDF 版」）、
             换模板（含模板名命中）、另做一份、点名了格式或文种的新稿。
             模板名命中只填 template 槽，动作还要看句式；需要上一份产物的命令，没有上一份时不触发（交给下一步）。
③ 模型       一次很小的调用（prompts.intent_messages）：上一句 + 这一句 + 上一份产物的格式与模板 → 一行 JSON。
             动作要与上下文说得通才采信：没有上一份产物就不能改 / 换 / 导出；「换成 X」没有上一份时不能改口当成新做一份；
             导出必须点名了与上一份不同的格式；打听信息的话（「看看有什么问题」）不判成操作；格式只认规则层认出的。
             模型自己说 ask 就直接反问；其它不合法的输出重试一次并告诉它原因，仍失败或模型不可用 → ④。
④ 反问       回一句话让用户选，并给三个可点的选项；选项文案再送回 classify 时都能被 ② 认出来（单测钉住）。

对外只有 classify()。不连库、不打日志；本模块的词表只服务这几种整句命令，别往里加「哪种说法算修改意见」的词。"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ..textproc import json_loose
from . import prompts
from .prompts import match as _sk_match
from .render import templates as _template_list
from .source import FORMATS

BY_EXPLICIT, BY_RULE, BY_MODEL, BY_ASK = "explicit", "rule", "model", "ask"
MAX_TEXT = 2000                 # 参与判定的文本上限（再长的按前 2000 字判）
MAX_ATTEMPTS = 2                # 模型分类最多调两次


class Intent(str, Enum):
    NEW = "new"                 # 新稿
    REVISE = "revise"           # 改内容
    RESTYLE = "restyle"         # 换模板
    EXPORT = "export"           # 换格式导出
    TEXT_ONLY = "text_only"     # 只要文字
    CONTINUE = "continue"       # 续写
    NONE = "none"               # 与出稿无关


_ACTIONS = {i.value: i for i in Intent}
_NEEDS_DOC = (Intent.REVISE, Intent.RESTYLE, Intent.EXPORT)
_FORMAT_LABEL = {"docx": "Word", "pdf": "PDF", "pptx": "PPT", "xlsx": "Excel"}
_WORD_FMT = {"word": "docx", "docx": "docx", "ppt": "pptx", "pptx": "pptx", "pdf": "pdf", "excel": "xlsx", "xlsx": "xlsx",
             "幻灯片": "pptx", "演示文稿": "pptx"}


@dataclass
class IntentResult:
    action: Intent
    format: str = ""                    # docx / pdf / pptx / xlsx；没点名为空串（由调用方按默认定）
    template: str = ""                  # 模板 id；没点名为空串（换模板时由调用方轮换）
    feedback: str = ""                  # action == revise 时：用户的修改意见原文
    by: str = ""                        # explicit / rule / model / ask
    ask: str = ""                       # by == "ask" 时的反问文案
    options: list[str] = field(default_factory=list)   # 反问时给的可点选项（点进去等价于一次明确操作）
    meta: dict = field(default_factory=dict)           # 判定留痕：命中的规则名、模型名与原始动作（不带任何密钥）

    def to_dict(self) -> dict:
        return {"action": self.action.value, "format": self.format, "template": self.template, "feedback": self.feedback,
                "by": self.by, "ask": self.ask, "options": list(self.options), "meta": dict(self.meta)}


# ============================ 模板目录 ============================

# render.templates(format) 读不到（模板清单还没落盘）时的内置目录，与 docstudio/templates/*/templates.json 一致
_BUILTIN = {
    "pptx": (("business-clean", "商务简约"), ("tech-dark", "炫彩科技"), ("gov-red", "公文红头"),
             ("tech-blue", "科技蓝"), ("minimal-bw", "极简黑白"), ("business-navy", "商务深蓝")),
    "docx": (("gongwen", "公文"), ("zhidu", "制度"), ("baogao", "报告"), ("shouce", "手册")),
}
_BUILTIN["pdf"] = _BUILTIN["docx"]
_DIRS = {"docx": ("docx", "word"), "pdf": ("pdf", "word"), "pptx": ("pptx",), "xlsx": ("xlsx",)}      # Word 模板的目录叫 word
_ALIASES = {"tech-dark": ("炫彩", "炫酷", "赛博", "深色", "暗色", "黑底", "霓虹"), "gov-red": ("红头", "公文红"),
            "tech-blue": ("科技蓝", "科技风"), "minimal-bw": ("极简", "黑白"), "business-navy": ("商务深蓝", "深蓝"),
            "business-clean": ("商务简约",)}
_GENERIC = ("公文", "制度", "报告", "手册")          # Word 模板名本身是通用名词：旁边有「模板 / 样式 / 用 / 换成」才算点名
_GENERIC_CUE = re.compile(r"(?:用|换成|改成|改为|套|按|换个)(?:公文|制度|报告|手册)|(?:公文|制度|报告|手册)(?:的)?(?:模板|样式|格式|版式|风格)")


def catalog(format: str) -> list[tuple[str, str]]:
    """某格式的模板目录 [(id, 名称)]：读 render.templates（模板清单文件）；读不到用内置目录。"""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for d in _DIRS.get(format, (format,)):
        for t in _template_list(d):
            if isinstance(t, dict) and t.get("id") and t.get("name") and t["id"] not in seen:
                out.append((str(t["id"]), str(t["name"])))
                seen.add(str(t["id"]))
        if out:
            break
    return out or [(i, n) for i, n in _BUILTIN.get(format, ()) if i not in seen]


def _find_template(low: str, fmts: list[str]) -> tuple[str, str]:
    """这段文字点名的模板 (id, 名称)：名称或别名出现即命中，取最长的那个；没有返回 ("", "")。"""
    best, best_len = ("", ""), 0
    for fmt in (fmts or list(_BUILTIN)):
        for tid, name in catalog(fmt):
            for alias in sorted({name, *_ALIASES.get(tid, ())}, key=len, reverse=True):
                a = alias.lower()
                if a in low and len(a) > best_len and (name not in _GENERIC or _GENERIC_CUE.search(low)):
                    best, best_len = (tid, name), len(a)
    return best


def resolve_template(text: str, format: str = "") -> tuple[str, str]:
    """给调用方用的：一段文字（模板名或别名）→ (id, 名称)；认不出返回 ("", "")。"""
    return _find_template((text or "").strip().lower(), [format] if format else [])


# ============================ 规则层 ============================

_WS = re.compile(r"\s+")
_LEAD = re.compile(r"^(?:好的|好嘞|嗯+|那|那么|另外|对了|还有|麻烦你了?|麻烦|请你?|帮我|帮忙|给我)+")
_PUNCT = re.compile(r"[\s，,。.！!～~、:：;；\"'“”‘’「」『』《》〈〉（）()\[\]【】—–\-]+")
_TAIL = re.compile(r"(?:吧|呗|呢|啊|呀|嘛|哦)?(?:可以吗|行不行|能不能|行吗|能吗|好吗|可以不|嘛)?$")
_QUESTION = re.compile(r"[?？]|吗|呢|什么|哪些|怎么|怎样|如何|为什么|为啥|有没有|是不是|能否|多少|几种|是否")
_TARGET = (r"(?:(?:帮我|给我|替我)?把)?(?:第[一二两三四五六七八九十\d]+[页张]|这份|这个|那份|刚才(?:那份|那个)?|上面(?:那份|那个)?|它)?"
           r"(?:文件|文档|文稿|稿|ppt|word|pdf|演示)?(?:的)?")
_ONLY_TEXT = (r"(?:(?:不用|不需要|不要|不想|不必|别)(?:再)?(?:出|生成|做|导出|给|要|转成|存成)(?:word|ppt|pdf|excel|文件|文档|文稿|稿|表格|版)*"
              r"|(?:文件|文档|文稿|ppt|word)(?:就)?(?:不用|不要|不需要了)"
              r"|(?:只要|仅需|只发|只用|只给|要)(?:文字|文字版|文字说明|纯文字|文本)(?:回答|说明|答复)?"
              r"|(?:直接|口头)(?:回答|说|讲|告诉|答复)|(?:文字|文本)(?:回答|说明|版)?(?:就行|即可|就好|给我就行))")
_FIXED: tuple[tuple[str, str, re.Pattern], ...] = (
    ("text_only", "只要文字", re.compile(rf"(?:{_ONLY_TEXT})+")),
    ("continue", "继续输出", re.compile(r"(?:继续|接着|往下)(?:输出|写|说|讲|来|下去|下|刚才(?:的)?|上次(?:的)?|上次的内容)*"
                                       r"|没写完(?:接着|继续)(?:写|输出)?|还有呢")),
    ("revise", "修改内容", re.compile(r"(?:修改|改)(?:一下)?(?:内容|文字|正文)|提修改意见|我要改内容")),
    ("new", "另做一份", re.compile(r"(?:另|新|重新)(?:做|写|生成|来)(?:一)?(?:份|个|篇)|再来一份")),
    ("none", "道谢", re.compile(r"(?:谢谢|多谢|感谢|好的|好嘞|收到|知道了|明白了|辛苦了|不用了|只是问问|没事了|先不用)")),
    ("none", "问做法", re.compile(r"[^，。]{0,20}?(?:怎么|怎样|如何)(?:写|做|弄|搞|画|起草|制作|排版)(?:的|啊|呀|呢|才好|比较好|更好)?")),
)
_FLUFF = re.compile(r"^(?:这|那|这个|那个|这些|那些|它|他们|她们|它们|然后|接着|再|也|就|还|又|是|不|有|对|要|可以|行|能|吗|呢|吧|啊|呀|嘛|哦|哈|嗯|的|了|一点|些)+$")
_ACT = re.compile(r"换|改|调|套|用|来|做|出|要|给|写|生成|导出|转|存")     # 问模板的句子里出现这些动词就不算「只是问问」
_EXPORT_WORD = re.compile(r"导出|转成|转换|另存|存成|输出成")
_ASK_WORDS = ("ask", "unsure", "unknown", "ambiguous")
_CHANGE_VERB = re.compile(r"换成|改成|改为|改用|换个|换一种|换种|换一下|美化|修改|调整")   # 这些动词是在要求改上一份文件
_INFO_Q = re.compile(r"什么|哪些|哪种|有没有|怎么样|如何|多少|几页")                   # 打听信息的问法（「能…吗」是请求或确认，不算）
_DO = re.compile(r"换|改|删|补|加|增|减|精简|扩写|缩短|调整|重写|润色|挪|移|合并|拆|做成|生成|导出|转|另做|新做|写|做|出|来")
_CREATE = re.compile(r"(?:新|重新|再)?(?:写|起草|生成|做|来|出|弄)(?:(?:一|两|几)(?:份|个|篇|套|张)|[份个])")
_MAKE_FMT = re.compile(r"^(?:帮我|给我|替我|麻烦)?(?:做成|做|来|出一?|弄)(?:成|一份|一个|个|份|套)?(?:一)?(?:\d+页)?"
                       r"(word|docx|ppt|pptx|pdf|excel|xlsx)(?:格式|版|文件|文档|演示|课件)?(?:给我)?$")   # 没有上一份产物时「做成 PPT」= 新做一份
_EXPORT = re.compile(rf"{_TARGET}(?:导出|转|转换|另存|输出|存|做成|变为|改成)(?:成|为|到)?(?:\d+页)?"
                     r"(word|docx|ppt|pptx|pdf|excel|xlsx)(?:格式|版|文件|文档)?(?:给我)?")
_EXPORT2 = re.compile(r"(?:这份|这个|那份|刚才那份|上面那份|它)(?:文件|文档|文稿|稿|word|ppt|pdf)?(?:给我)?(?:来|要|出|做|弄|生成|给)(?:一)?份"
                      r"(?:\d+页)?(word|docx|ppt|pptx|pdf|excel|xlsx)(?:格式|版|文件|文档)?")   # 「这份 Word 给我来一份 PDF 版」也是导出
_STYLE_WORD = r"(?:模板|风格|样式|版式|配色|主题|色调)"
_RESTYLE = re.compile(
    rf"(?:换|变|改|调)(?:一)?(?:换|变|改|调)?(?:个|种|一下|一套|一回)?(?:成|为)?(?:另一种|别的|其他|新的?|新的)?{_STYLE_WORD}"
    rf"|{_STYLE_WORD}(?:能不能|可以)?(?:换|改|调)(?:一下|换掉|掉|个|一个)?|{_STYLE_WORD}调整"
    rf"|重新排版|换个排版|(?:排版|配色)(?:换|改|调)(?:一下|个)?"
    rf"|不够炫|太单调|单调了|不够酷|不够大气|太平淡|平淡了|炫一点|酷一点|花哨一点|炫酷一点")
_LOOKS = re.compile(
    rf"{_TARGET}(?:再|重新)?(?:美化|美观)(?:一下|一点|一些|点|些|下)?"
    rf"|{_TARGET}(?:做得?|排版的?|设计得?|弄的?|搞得?|看起来)?(?:更|再)?(?:好看|美观|漂亮|大气|精美)(?:一点|一些|点|些|下)?"
    rf"|{_TARGET}(?:太|有点|有些|比较)?(?:难看|丑|素|单调|花哨|乱|老气|土|不上档次)(?:了|点|一些|些)?"
    rf"|{_TARGET}(?:排版|样式|风格|版式|配色|格式)(?:有点|有些|太)?(?:乱|单调|老气|土|难看|不好看|不够好看|不美观)(?:了)?"
    rf"|{_TARGET}(?:不太|不怎么|不够|不)好看(?:了|一点|一点了)?"
    rf"|不够(?:好看|大气|美观|专业|精致)")
# 点名了模板之后的动词：「换成 X」「把这份换成 X」「用 X 重新出一版」都只是换模板
_SWITCH = re.compile(rf"{_TARGET}(?:换成?|改成?|改为|改用|换用)(?:那种?|这套|这种|的|那个)*"
                     rf"|用?(?:重新|再)(?:出|做|生成|排|来)(?:一版|一份|一个|一遍|一下)?")
_FLASHY = ("不够炫", "太单调", "单调了", "不够酷", "不够大气", "平淡了", "炫一点", "酷一点", "花哨一点", "炫酷一点")


def _core(text: str) -> str:
    """规则层的整句归一：去开头的客套、标点与空白、结尾的道谢、语气词与「可以吗 / 行吗」这类追问（它们不改变命令）。"""
    s = _LEAD.sub("", _WS.sub("", text))
    s = _PUNCT.sub("", s)
    s = re.sub(r"(?<=.)(?:谢谢|多谢|感谢了?)$", "", s)     # 结尾的道谢去掉；整句只有「谢谢」两个字时保留（那是道谢，不是命令）
    return _TAIL.sub("", s)


def _fmt_in(low: str) -> str:
    """句子里点名的格式（几种都出现时取最后提到的那个——通常是目标）。"""
    hits = [(low.rfind(w), f) for w, f in _WORD_FMT.items() if w in low]
    return max(hits)[1] if hits else ""


def _rules(text: str, prev: dict, has_doc: bool) -> tuple[IntentResult | None, dict]:
    """确定性预判。返回 (命中的结果 | None, 给下一步的提示 {fmt, tpl, tpl_name})。"""
    core = _core(text)
    low = core.lower()
    hints: dict[str, str] = {}
    if not core:                                                        # 客套、语气词、追问去掉之后什么都不剩：没有实质内容
        return IntentResult(Intent.NONE, by=BY_RULE, meta={"rule": "没有实质内容"}), hints
    fmt_hint = _fmt_in(low)
    tpl_hint, tpl_name = _find_template(low, [f for f in (prev.get("format") or "", fmt_hint) if f])
    hints.update(fmt=fmt_hint, tpl=tpl_hint, tpl_name=tpl_name)
    for name, label, rx in _FIXED:
        if rx.fullmatch(core):
            if name == "revise" and not has_doc:
                break
            # 「修改内容」只是选了动作：意见还没说，feedback 留空由调用方接着问用户要改什么
            return IntentResult(_ACTIONS[name], format=(prev.get("format") or "") if name == "revise" else "", by=BY_RULE,
                                meta={"rule": label}), hints
    rest = low.replace(tpl_name.lower(), "", 1) if tpl_name else low
    if _FLUFF.fullmatch(core):                                        # 只有「这个呢 / 可以吗 / 是不是」这类没有实质内容的话：不是操作，也不用问模型
        return IntentResult(Intent.NONE, by=BY_RULE, meta={"rule": "没有实质内容"}), hints
    info_q = _INFO_Q.search(core) or (tpl_name and _QUESTION.search(core))
    if (tpl_name or re.search(_STYLE_WORD, core)) and info_q and not _ACT.search(core):  # 问模板（好不好看、有没有更简洁的）：只是问问，不换
        return IntentResult(Intent.NONE, by=BY_RULE, meta={"rule": "问模板"}), hints
    if has_doc and _EXPORT_WORD.search(core):                         # 想导出却没说格式：留给模型 / 反问，反问时给导出的选项
        hints["export"] = "1"
    m = (_EXPORT.fullmatch(low) or _EXPORT2.fullmatch(low)) if has_doc else None
    if m and _WORD_FMT[m.group(1).lower()] == (prev.get("format") or ""):
        hints["export"], m = "1", None                                # 导出成上一份本身的格式：说不通，按没说清格式处理
    if m:
        return IntentResult(Intent.EXPORT, format=_WORD_FMT[m.group(1).lower()], by=BY_RULE, meta={"rule": "导出"}), hints
    if has_doc and ((tpl_hint and _SWITCH.fullmatch(rest)) or _RESTYLE.fullmatch(low) or _LOOKS.fullmatch(core)):
        flashy = tpl_hint or ("tech-dark" if prev.get("format") == "pptx" and any(k in core for k in _FLASHY) else "")
        name = tpl_name or next((n for i, n in catalog("pptx") if i == flashy), "")
        return IntentResult(Intent.RESTYLE, format=prev.get("format") or "", template=flashy, by=BY_RULE,
                            meta={"rule": "换成" + name if tpl_hint else "换模板"}), hints
    named_new = bool(tpl_hint) and bool(_CREATE.match(re.sub(r"^(?:用|使用|拿|要)", "", rest)))
    made = _MAKE_FMT.fullmatch(low)
    plain_new = bool(_CREATE.search(core)) and bool(fmt_hint or (_sk_match(core) and len(core) <= 20 and _CREATE.match(core))) \
        and not _QUESTION.search(core)
    if named_new or plain_new or (made and not has_doc):
        return IntentResult(Intent.NEW, format=_WORD_FMT[made.group(1).lower()] if made else fmt_hint, template=tpl_hint, by=BY_RULE,
                            meta={"rule": "新稿（点名了格式、文种或模板）"}), hints
    return None, hints


# ============================ 模型层 ============================

async def _model_call(complete, chain, messages: list, stats: dict) -> str:
    """调一次模型：complete 是注入的调用（同步或异步都行），不给就用 hanhai_server.llm_client.complete。"""
    if complete is not None:
        out = complete(chain, messages, max_tokens=200, stats=stats, temperature=0.0)
        return await out if asyncio.iscoroutine(out) or isinstance(out, asyncio.Future) else out
    from .. import llm_client
    return await llm_client.complete(messages, chain, think=False, max_tokens=200, stats=stats, utility=True, temperature=0.0)


def _from_model(data: dict, text: str, prev: dict, hints: dict, has_doc: bool) -> IntentResult | None:
    """模型的一行 JSON → 结果。动作不认识、定不下来（ask）、与上下文说不通的都返回 None（交给反问）。"""
    raw = str(data.get("action") or "").strip().lower()
    action = None if raw in _ASK_WORDS or raw == "" else _ACTIONS.get(raw)
    if action is None or (action in _NEEDS_DOC and not has_doc):
        return None
    if action is Intent.NEW and not has_doc and _CHANGE_VERB.search(text):
        return None                                      # 「换成炫彩科技」是在要求改上一份：没有上一份时不能改口当成新做一份
    core = _core(text)
    if (action not in (Intent.NONE, Intent.TEXT_ONLY, Intent.CONTINUE) and _INFO_Q.search(core)
            and not _DO.search(core)):
        return None                                      # 打听信息（「看看有什么问题」「有没有错别字」）：判成操作不采信，先问清楚
    got = str(data.get("format") or "").strip().lower()
    got = got if got in FORMATS else ""
    if action in (Intent.REVISE, Intent.RESTYLE):
        fmt = prev.get("format") or ""                   # 改 / 换的都是上一份产物：格式跟着它走
    elif action in (Intent.NEW, Intent.EXPORT):
        fmt = hints.get("fmt", "")                       # 只认规则层从这句话里认出的格式：用户没点名格式的不替他猜（留给调用方按默认定）
    else:
        fmt = ""                                         # 只要文字 / 续写 / 无关：没有格式
    if action == Intent.EXPORT and (not fmt or fmt == (prev.get("format") or "")):
        return None                                      # 要导出却没说导出成什么，或导出成上一份本身的格式：不猜
    tpl = (hints.get("tpl") or _find_template(str(data.get("template") or "").lower(), [fmt] if fmt else [])[0]) \
        if action in (Intent.NEW, Intent.RESTYLE) else ""
    return IntentResult(action, format=fmt, template=tpl, feedback=text if action == Intent.REVISE else "", by=BY_MODEL,
                        meta={"raw_action": raw})


async def _by_model(text: str, prev: dict, complete, chain, hints: dict, has_doc: bool) -> tuple[IntentResult | None, dict]:
    """模型分类。返回 (结果 | None, 留痕)：None 表示定不下来（输出 ask / 不合法 / 与上下文矛盾 / 模型不可用）。"""
    if complete is None and chain is None:                   # 模型不可用：不猜，交给反问
        return None, {"unavailable": True}
    msgs = prompts.intent_messages(
        text, prev_query=str(prev.get("query") or ""), prev_format=str(prev.get("format") or ""),
        prev_template=str(prev.get("template") or ""), prev_title=str(prev.get("title") or ""), has_doc=has_doc,
        fmt_hint=_FORMAT_LABEL.get(hints.get("fmt", ""), ""), tpl_hint=hints.get("tpl_name", ""))
    meta: dict[str, Any] = {"attempts": 0}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        st: dict = {}
        meta["attempts"] = attempt
        try:
            out = await _model_call(complete, chain, msgs, st)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 —— 模型不可用：按设计进入反问；原因只留异常类型
            meta["error"] = type(e).__name__
            return None, meta
        usage = st.get("usage") if isinstance(st.get("usage"), dict) else {}
        meta["model"] = str(st.get("model") or (chain[0][0] if chain else "") or "")
        meta["tokens"] = int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
        data = json_loose(out or "")
        if isinstance(data, dict) and str(data.get("action") or "").strip().lower() in _ASK_WORDS:
            meta["model_said_ask"] = True
            return None, meta                             # 模型自己说定不下来：不再追问它，直接反问
        res = _from_model(data, text, prev, hints, has_doc) if isinstance(data, dict) else None
        if res is not None:
            res.meta.update(meta)
            return res, meta
        meta["raw_out"] = (out or "").strip()[:80]
        if attempt < MAX_ATTEMPTS:
            msgs = msgs[:-1] + [{**msgs[-1], "content": msgs[-1]["content"] + (
                "\n\n（上一次的输出不能用：" + _why_not(data, prev, has_doc, text) + "这次只输出一行 JSON，"
                "形如 {\"action\":\"new\",\"format\":\"pptx\",\"template\":\"\",\"feedback\":\"\"}；拿不准就只输出 "
                "{\"action\":\"ask\",\"format\":\"\",\"template\":\"\",\"feedback\":\"\"}。）")}]
    return None, meta


def _why_not(data: Any, prev: dict, has_doc: bool, text: str = "") -> str:
    """模型的输出为什么没被采用（重试时告诉它原因）。"""
    if not isinstance(data, dict):
        return "不是一行 JSON。"
    raw = str(data.get("action") or "").strip().lower()
    act = _ACTIONS.get(raw)
    if act is None:
        return "动作不在给定的几种里。"
    if act in _NEEDS_DOC and not has_doc:
        return "现在没有上一份文件，换模板、改内容、导出都做不了。"
    if act is Intent.NEW and not has_doc and _CHANGE_VERB.search(text):
        return "这句话是在要求修改上一份文件，没有上一份时不能当成新做一份。"
    if act not in (Intent.NONE, Intent.TEXT_ONLY, Intent.CONTINUE):
        core = _core(text)
        if _INFO_Q.search(core) and not _DO.search(core):
            return "这句话是在打听信息，不是明确要求做操作。"
    if act is Intent.EXPORT:
        got = str(data.get("format") or "").strip().lower()
        got = got if got in FORMATS else ""
        if not got:
            return "没说要导出成哪种格式。"
        if got == (prev.get("format") or ""):
            return "导出的格式与上一份文件相同。"
    return "与上下文对不上。"


# ============================ 反问 ============================

def _ask(prev: dict, hints: dict, has_doc: bool) -> IntentResult:
    tpl, tpl_name = hints.get("tpl", ""), hints.get("tpl_name", "")
    label = _FORMAT_LABEL.get(hints.get("fmt", ""), hints.get("fmt", ""))
    prev_label = _FORMAT_LABEL.get(prev.get("format") or "", "文件")
    if tpl:
        if has_doc:
            ask, options = (f"你是想把上一份{prev_label}换成「{tpl_name}」模板，还是用这个模板另做一份？",
                            [f"换成{tpl_name}", f"用{tpl_name}新做一份", "只是问问"])
        else:
            ask, options = (f"你是想用「{tpl_name}」模板新做一份文件吗？", [f"用{tpl_name}新做一份", "写一份Word文档", "只是问问"])
    elif has_doc and hints.get("export"):                             # 想导出却没说格式：只给确定能做的那个，其余是退路
        ask, options = f"要把上一份{prev_label}导出成 PDF 吗？", ["导出成PDF", "修改内容", "只是问问"]
    elif label:
        if has_doc and label == prev_label:                             # 点名的格式与上一份相同：不是导出，是「再要一份」或「改一改」
            ask, options = f"你是想再新做一份{label}，还是修改上一份？", [f"写一份{label}", "修改内容", "只是问问"]
        elif has_doc:
            ask, options = (f"你是想新做一份{label}，还是把上一份{prev_label}导出成{label}？",
                            [f"写一份{label}", f"导出成{label}", "只是问问"])
        else:
            ask, options = (f"你是想让我做一份{label}，还是有别的需要？", [f"写一份{label}", "只用文字回答", "只是问问"])
    elif has_doc:
        ask, options = (f"你是想对上一份{prev_label}换模板、改内容，还是另做一份？", ["换个模板", "修改内容", "另做一份"])
    else:
        ask, options = ("你是想让我出一份文件，还是直接用文字回答？", ["写一份Word文档", "做一份PPT", "只用文字回答"])
    return IntentResult(Intent.NONE, by=BY_ASK, ask=ask, options=options,
                        meta={"asked": True, "fmt_hint": hints.get("fmt", ""), "tpl_hint": tpl})


# ============================ 对外入口 ============================

def _from_explicit(explicit: dict) -> IntentResult:
    """界面操作带来的参数原样返回。action 不认识是调用方的编程错误，直接抛。"""
    action = str(explicit.get("action") or "").strip().lower()
    if action not in _ACTIONS:
        raise ValueError(f"未知的出稿动作：{action or '（空）'}")
    fmt = str(explicit.get("format") or "").strip().lower()
    return IntentResult(_ACTIONS[action], format=fmt, template=str(explicit.get("template") or "").strip(),
                        feedback=str(explicit.get("feedback") or explicit.get("brief") or ""), by=BY_EXPLICIT)


async def classify(text: str, *, prev: dict | None = None, complete=None, chain=None, explicit: dict | None = None) -> IntentResult:
    """判定一句话的出稿意图（顺序见模块说明）。prev 是上一轮的上下文：{"query": 上一句, "format": 上一份产物的格式,
    "template": 上一份产物的模板, "title": 标题}；format 非空即视为「有上一份产物」。complete 是注入的模型调用
    （签名同 composer：complete(chain, messages, *, max_tokens, stats, **kw)，同步或异步都行），不给就用 llm_client.complete；
    chain 与 complete 都不给 = 模型不可用，定不下来的一律反问。"""
    if explicit:
        return _from_explicit(dict(explicit))
    text = (text or "").strip()[:MAX_TEXT]
    prev = dict(prev or {})
    has_doc = bool(prev.get("format"))
    if not text:
        return IntentResult(Intent.NONE, by=BY_RULE, meta={"rule": "空文本"})
    res, hints = _rules(text, prev, has_doc)
    if res is not None:
        return res
    res, meta = await _by_model(text, prev, complete, chain, hints, has_doc)
    if res is not None:
        return res
    asked = _ask(prev, hints, has_doc)
    asked.meta.update({k: v for k, v in meta.items() if k != "raw_out"})   # 定不下来的原因留在 meta 里（不含模型原文）
    return asked


__all__ = ["BY_ASK", "BY_EXPLICIT", "BY_MODEL", "BY_RULE", "Intent", "IntentResult", "catalog", "classify", "resolve_template"]
