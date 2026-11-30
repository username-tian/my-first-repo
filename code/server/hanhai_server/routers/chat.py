"""对话：库范围/技能/专家选择 → 按库授权检索 → 流式生成（真模型或模拟）→ 可选沙箱转文档。

模型不直接操控文件：转文档 = 回答文本交给沙箱子进程渲染 docx（chatdoc 任务），
上传的原文档也只在沙箱临时目录内被追加批注，产物经白名单校验入库。
"""
import asyncio
import json
import logging
import re
import time
import types as _types

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select, text
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..auth import current_user, require_menu
from .. import config as cfg
from ..db import Agent, Conversation, Message, User, async_session, engine
from ..llm_client import DEFAULT_MAX_TOKENS, build_chain, stream_chat, complete
from ..skills import skill_prompt
from ..tools import ensure_ready, openai_schemas, run_tool
from .agents import agent_visible
from .kb import RetrQuery, retrieval, visible_kbs
from ..textproc import extract_text_detail as _extract_text_detail
from .. import imgtext
from ..docclean import document_body
from ..usage import est_tokens as _est_tokens

log = logging.getLogger(__name__)

# D135 一轮最多带几份附件；带进对话的附件文字总上限（字符，各份平分）——单份时与旧上限一致
MAX_ATTACH = 10
_ATTACH_TOTAL = 24000

# 附件读取的进度事件（D134）：提取超过这个时长还没完，先发一条带说明的进度，之后每隔
# _PROGRESS_EVERY 秒再发一次。前端据此显示「正在识别图片文字」；同时是流的心跳——前端空闲
# 看门狗 120 秒收不到字节就断开（api.js chatStream），而视觉理解一张整页图要 2 分钟上下。
_PROGRESS_FIRST = 1.5
_PROGRESS_EVERY = 5.0

# 上下文预算基线（token，4B 每槽 8192 的口径）：本地 4B 引擎 -np 8 后每槽仅 8192 token，超限端点直接
# 400（实测 8896 token → exceeds_context_size）。估算口径与用量计量一致（中文为主 ≈0.75
# token/字）；7000 给模板开销与估算误差留 ~1200 余量。注册表 context_len（两档本地
# 模型都写 32768）不反映分槽实况，不采用。
# D136 起这个数只管两处：工具轮里工具结果的预算基线（_ctx_budget_for 按槽位放大）与「长附件」
# 提示的门槛。对话历史的预算另按本轮主模型的实际窗口算（_hist_budget_for）——此前历史也按它
# 一刀切，选多大窗口的模型都只带 5～6 轮。
_CTX_BUDGET_TOKENS = 7000

# D133 写材料「留空不编造」约定（自由对话·强档）。对照实验（4B，现状 / 加约定各 3 次）：不加时
# 模型把要用户填的信息直接编出来——邀请函里的会议日期、邮箱、联系人姓名、落款日期 3/3 都是编的；
# 加上后邀请函 3/3 改为留空并文末列出待补项，通知 2/3 生效（日期仍会写死）。附件任务与依库起草
# 的指令里本来就有这条约定，这里是补齐。措辞即实验措辞，改动须重做对照（提示词在 4B 上多半改不动）。
_BLANK_RULE = ("必须由用户填写的具体信息（人名、单位名称、日期、时间、地点、电话、邮箱、账号、编号等）"
               "用户没有给出的，在原位留「____」，并在文末用一句话列出需要补填的项；"
               "不要替用户编造这些信息。")


def _tool_ctx(u: User, files=None):
    """工具插件的执行上下文：当前用户（可见性过滤/审计主体）+ 本轮附件
    （D118：attach_* 工具的源；无附件轮次为 None，工具自查并回提示）。
    D135 多附件：files 是本轮全部附件，file 是第一份（只认单个的旧用法照旧）。"""
    files = list(files or [])
    return _types.SimpleNamespace(user=u, file=files[0] if files else None, files=files)


async def _resolve_files(ids: list, username: str) -> list:
    """按编号取本轮附件（去重、保序）。只能用本人上传的：不是本人的一律 404（资源型越权，
    不泄露存在性）；超过上限 400。"""
    ids = list(dict.fromkeys(int(i) for i in ids if i))
    if len(ids) > MAX_ATTACH:
        raise HTTPException(400, f"一轮最多带 {MAX_ATTACH} 份附件")
    if not ids:
        return []
    from ..db import FileUpload
    async with async_session() as s:
        rows = [await s.get(FileUpload, i) for i in ids]
    if any(not f or f.owner != username for f in rows):
        raise HTTPException(404, "附件不存在")
    return rows


async def _text_round(msgs: list, chain: list, think: bool, temp: float, stats: dict, seen: dict):
    """免工具的收尾轮：只向外产正文 / 思考 / 降级提示。模型不带工具表也可能再回一个工具调用
    （4B 实测：检索结果送达后 3/3 如此）——那不是文字，记进 seen['tools'] 由调用方处理，
    不转发、不落库（D133：此前被当成正文事件发给前端，落库只剩「生成中断，无内容」）。"""
    async for kind, txt in stream_chat(msgs, chain, think=think, temperature=temp,
                                       stats=stats, tools=None):
        if kind == "tool":
            seen["tools"] = txt
            continue
        yield kind, txt


async def _read_one(file_row, use_vl: bool, username: str) -> dict:
    """读一份附件 → {name, text, src, why, img, vl}。图片走 imgtext（文字识别 + 视觉理解，按文件
    缓存，D134）；其他类型提取文本并带回读不出的原因。提取是 CPU 密集的同步调用，放线程池
    （async 纪律）。"""
    name = file_row.filename
    is_img = name.lower().endswith(imgtext.IMG_EXTS)
    if is_img:
        text, src = await imgtext.image_text(file_row.path, name, username, use_vl=use_vl)
        why = "" if text else ("文字识别没有读出内容" + ("，视觉理解也没有给出结果" if use_vl else ""))
    else:
        text, why = await asyncio.to_thread(_extract_text_detail, file_row.path, name)
        src = ""
    return {"name": name, "text": text or "", "src": src, "why": why or "", "img": is_img, "vl": use_vl}


_ATTACH_TAIL = ("（附件全文已如上提供：涉及附件的问题——内容、数字、表格——"
                "直接依据上述文本回答，不要检索知识库、不要调用其他工具。")
_TWO_ROUTE_NOTE = ("图片经视觉理解与文字识别两路独立读取，个别字符可能不一致；"
                   "金额、型号、账号等关键信息两路不一致时，请在回答中注明并提示以原图为准。")


def _attach_context(items: list) -> tuple[str, list[tuple[str, str]], list[str]]:
    """把各附件的读取结果（_read_one 的返回）拼成送给模型的附件说明，返回
    (说明, 读不出的 [(文件名, 原因)], 只放入了前一部分的文件名)。
    - 单份沿用旧格式（「附件《名》内容……」）；多份逐份分段、标序号，并要求注明出自哪一份；
    - 各份平分总篇幅（_ATTACH_TOTAL），超出的只放入开头并点名；
    - 读不出的那几份占一个序号、写明原因——由模型如实转告是哪一份读不出，而不是悄悄少一份。"""
    items = list(items or [])
    bad = [(it["name"], it.get("why") or "没有解析出文字")
           for it in items if not (it.get("text") or "").strip()]
    ok = [it for it in items if (it.get("text") or "").strip()]
    if not ok:
        return "", bad, []
    two_route = any("+" in (it.get("src") or "") for it in ok)
    if len(items) == 1:
        it = items[0]
        text = it["text"].strip()
        cut = [it["name"]] if len(text) > _ATTACH_TOTAL else []
        src = f"（图片：{it['src']}）" if it.get("img") else "（节选）"
        ctx = (f"附件《{it['name']}》内容{src}：\n{text[:_ATTACH_TOTAL]}\n\n"
               + _ATTACH_TAIL + (_TWO_ROUTE_NOTE if two_route else "") + "）\n\n")
        return ctx, [], cut
    per = max(_ATTACH_TOTAL // len(ok), 3000)
    blocks, cut = [], []
    for i, it in enumerate(items, 1):
        text = (it.get("text") or "").strip()
        if not text:
            blocks.append(f"【附件 {i}】《{it['name']}》：没有读出内容（{it.get('why') or '没有解析出文字'}）")
            continue
        if len(text) > per:
            text = text[:per]
            cut.append(it["name"])
        src = f"（图片：{it['src']}）" if it.get("img") else "（节选）"
        blocks.append(f"【附件 {i}】《{it['name']}》{src}：\n{text}")
    ctx = (f"本轮共有 {len(items)} 份附件，逐份内容如下。\n\n" + "\n\n".join(blocks)
           + "\n\n（以上附件内容已提供：涉及附件的问题——内容、数字、表格——直接依据上述文本回答，"
             "并注明出自哪一份附件，不要检索知识库、不要调用其他工具。"
           + ("标着「没有读出内容」的附件，请如实告诉用户是哪一份、原因是什么，不要猜测它的内容。" if bad else "")
           + (f"篇幅所限，{'、'.join('《' + n + '》' for n in cut)}只放入了前一部分，回答时如涉及请提醒用户。" if cut else "")
           + (_TWO_ROUTE_NOTE if two_route else "")
           + "）\n\n")
    return ctx, bad, cut


def _unreadable_answer(items: list) -> str:
    """所有附件都读不出时的平台回复（不调模型）：单份沿用 _unreadable_text，多份逐份列原因。"""
    items = list(items or [])
    if len(items) == 1:
        it = items[0]
        return _unreadable_text(it["name"], bool(it.get("img")), bool(it.get("vl")))
    lines = "\n".join(f"{i}. 《{it['name']}》：{it.get('why') or '没有解析出文字'}"
                      for i, it in enumerate(items, 1))
    return (f"这 {len(items)} 份附件都读不出内容：\n\n{lines}\n\n"
            "可以：① 换更清晰的图片，或文字版的 PDF / Word / 文本文件后重新提问；② 直接把里面的文字打出来发给我。")


async def _read_with_progress(coro, label: str, out: list, who: str = ""):
    """执行附件读取 coro，把进度作为 SSE 行产出（调用方直接 yield）。结果放进 out[0]；
    读取失败只记日志、out 留空——调用方按「读不出」处理，不让整轮对话报错。"""
    from ..bgtask import spawn as _spawn
    _job = _spawn(coro)          # 持引用（D75）：用户中途点「停止」，识别照常做完进缓存，重试不用再等
    _t0 = time.monotonic()
    try:
        _done, _ = await asyncio.wait({_job}, timeout=_PROGRESS_FIRST)
        while not _done:
            _ev = {"type": "progress",
                   "text": f"{label} · 已等待 {int(time.monotonic() - _t0)} 秒"}
            yield f"data: {json.dumps(_ev, ensure_ascii=False)}\n\n"
            _done, _ = await asyncio.wait({_job}, timeout=_PROGRESS_EVERY)
        out.append(_job.result())
    except Exception as _err:
        log.warning("chat 附件读取失败 %s: %s", who, f"{type(_err).__name__}: {str(_err).strip()}"[:120])


def _unreadable_text(filename: str, is_img: bool, tried_vl: bool) -> str:
    """附件一个字都读不出时的平台回复。图片与文档分开说：图片没有「文字版」可换，
    给的是针对图片的照做办法（D134；原话术只提扫描件 / 文字版 PDF）。"""
    if is_img:
        return (f"无法读取图片《{filename}》中的文字：文字识别没有读出内容"
                + ("，视觉理解也没有给出结果" if tried_vl else "")
                + "。\n\n常见原因：图片模糊、文字太小、画面倾斜或只拍到局部，或者图片本身没有文字。\n\n"
                  "可以：① 换一张更清晰的图片（文字端正、占满画面、光线均匀）后重新提问；"
                  "② 直接把图片里的文字打出来发给我。")
    return (f"无法读取附件《{filename}》的内容：该文件没有可提取的文字层"
            "（很可能是扫描件或图片型 PDF）。\n\n"
            "请改传文字版 PDF / Word / TXT，或先对扫描件做 OCR，再重新提问。")


def _no_answer_text(cites: dict, used_tools: list[str]) -> str:
    """工具轮之后模型仍无文字时的确定性收尾：如实说明 + 已检索到的内容摘录，不留空气泡。
    不是模型回答——调用方据此不出产物。"""
    n = sum(1 for t in used_tools if t == "kb_search")
    out = (f"已检索知识库 {n} 次，但模型本轮未能生成回答——请点「重新生成」或换个说法再试。")
    hits = list(cites.values())[:3]
    if hits:
        out += "\n\n检索到的相关内容：\n" + "\n".join(
            f"[{i}]《{h.get('doc_title', '')}》段{h.get('page_no')}：{(h.get('content') or '')[:160]}"
            for i, h in enumerate(hits, 1))
    return out


def _mixed_tokens(text: str) -> int:
    """中英混排文本的 token 估算：汉字约 0.6、其余约 0.35。8081 的 Qwen3-4B 实测分词（/tokenize）：
    16 个工具的 JSON 工具表 0.40/字、中文正文 0.52–0.66/字，四个样本上本式误差都在 ±15% 内。
    `usage.est_tokens` 按字符数 × 0.75 一刀切，对 JSON 为主的工具表高估近一倍——拿它定工具轮
    预算，工具结果会被截得过早。计量口径（usage）不动，这里只用于上下文预算。"""
    cjk = sum(1 for ch in text if "\u2e80" <= ch <= "\u9fff" or "\uff00" <= ch <= "\uffef")
    return round(cjk * 0.6 + (len(text) - cjk) * 0.35)


def _msgs_tokens(msgs: list) -> int:
    return _mixed_tokens(json.dumps(msgs, ensure_ascii=False))


# 「找不到名为“X”的文件」：模型在回答开头明说用户点名的那份东西库里没有（之后多半拿最接近的内容代写）
_NAMED_MISSING = re.compile(
    r"(?:无法|未能|没能|未|没有)[^。\n]{0,8}(?:找到|检索到|查到|发现)[^。\n]{0,12}名为"
    r"|(?:没有|不存在|未收录)[^。\n]{0,6}(?:名为|叫做)")


def _declares_named_missing(text: str) -> bool:
    """回答开头（前 400 字）是否明说「找不到名为“X”的……」。只认点名的对象找不到的说法——
    「库内未对 X 作专门规定，现参考相关条款起草如下」是正经起草的诚实开头，不在其列。"""
    return bool(text) and bool(_NAMED_MISSING.search(text[:400]))


_TOOL_KEEP_MIN = 300      # 单条工具结果截短后的下限（字）
_FIT_FINAL_MARGIN = 2000  # 免工具收尾轮再让出的 token：给正文生成留空间（4B 每槽 8192）
_CUT_NOTE = "\n…（较早的检索结果过长，已截断）"
_ADMIT_MIN = 250          # 剩余空间（token）低于这个数就不再放检索结果，直接提示「已满」
_ADMIT_NOTE = "\n…（检索结果过长，受本地模型单槽上下文上限所限，只放入了前一部分）"
_FULL_NOTICE = ("本轮上下文已满（本地模型单槽容量有限），放不下这次的工具结果；"
                "请直接根据已获得的检索结果用文字回答，不要再调用工具。")
_CTX_MARGIN_TOKENS = 8192 - 7000          # 每槽里给模板开销、估算误差与输出留的余量（4B 实测口径）
_CTX_BUDGET_CAP = 24000   # 大槽位引擎的预算封顶（30B 每槽 32768 → 24000，余下给长回答）
_SLOT_CTX_TTL = 3600.0    # 引擎每槽大小按地址缓存多久（引擎重启才会变）
_slot_ctx_cache: dict[str, tuple[float, int]] = {}


def _ctx_budget_for(slot_ctx: int) -> int:
    """上下文预算按引擎每槽实际大小定：槽位不大于 8192（或拿不到）就是原来的固定值 7000
    （本地 4B 的实测口径，数值与以前完全一致）；更大的槽位按同一余量放大，封顶 24000。
    线上默认档是单槽 30B（每槽 32768）——统一按 4B 的 7000 管，多步检索时第二、三个结果
    会被不必要地截短（2026-11-26 上线后发现，隔离实例只有 4B、事先没测到）。"""
    if slot_ctx > 8192:
        return min(slot_ctx - _CTX_MARGIN_TOKENS, _CTX_BUDGET_CAP)
    return _CTX_BUDGET_TOKENS


def _slots_url(base: str) -> str:
    """OpenAI 兼容地址（…/v1）→ 同一引擎的 /slots；只对回环地址的本地引擎发（外联端点不发）。"""
    root = (base or "").rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3].rstrip("/")
    return root + "/slots"


def _is_loopback(base: str) -> bool:
    from urllib.parse import urlsplit
    try:
        return (urlsplit(base or "").hostname or "") in ("127.0.0.1", "localhost", "::1")
    except ValueError:                  # 畸形地址
        return False


async def _slot_ctx(base: str) -> int:
    """本地 llama.cpp 引擎每槽上下文（/slots 里各槽 n_ctx 的最大值）；不是回环地址、拿不到或
    不是 llama.cpp 一律返回 0（调用方按固定预算处理）。失败不抛，结果按地址缓存。"""
    if not _is_loopback(base):
        return 0
    hit = _slot_ctx_cache.get(base)
    now = time.monotonic()
    if hit and now - hit[0] < _SLOT_CTX_TTL:
        return hit[1]
    val = 0
    try:
        async with httpx.AsyncClient(timeout=3.0) as cli:
            r = await cli.get(_slots_url(base))
            if r.status_code == 200:
                val = max((int(s.get("n_ctx") or 0) for s in r.json() if isinstance(s, dict)), default=0)
    except Exception:
        val = 0
    _slot_ctx_cache[base] = (now, val)
    return val


def _admit_tool_result(result: str, room: int) -> str:
    """工具结果的「入院检查」（D133，缓存友好）：本轮剩余空间放不下整份结果时，只放装得下的开头；
    一点都放不下就回一句明确的「已满」提示，让模型直接用已有结果作答。

    为什么不回头去截旧结果：本地 llama.cpp 按前缀复用缓存——实测（Qwen3-4B，CPU）同前缀再来一次
    0.2 秒，开头改 6 个字就整段失效、重填 23 秒（预填约 44 token/秒）。回头截旧消息等于每一轮
    都让前面的内容作废，一段 6000 token 的提示词每轮重填两分多钟（定向重放实测一轮 955 秒）。
    新结果在末尾，截它不动前缀。命中的全文不丢：已并入引用（_cites_seen，随消息持久化）。

    背景：4B 每槽 8192 token，16 个工具的工具表本身就占约 2840，一次 kb_search 约 1744——
    多检索几次必超限，此前引擎直接回 400、整轮回答「生成中断，无内容」（d42 F13）。"""
    if _mixed_tokens(result) <= room:
        return result
    if room <= _ADMIT_MIN:
        return json.dumps({"error": _FULL_NOTICE}, ensure_ascii=False)
    return result[:int(room / 0.6)] + _ADMIT_NOTE     # 0.6 token/字是上界：截完不会超出剩余空间


def _fit_tool_msgs(msgs: list, budget: int) -> bool:
    """工具轮上下文瘦身（D133，只作兜底）：把**较早**的工具结果截短到预算以内——最旧的先截、
    到下限后轮到下一个，最近一条最后才动。会动到已送出的消息、使引擎的前缀缓存失效，所以主路径
    不用它（主路径见 _admit_tool_result）；只在单轮请求失败后走免工具收尾、必须腾地方时用。
    命中的全文不丢——已并入引用（_cites_seen，随消息持久化）。就地修改，返回是否动过。"""
    idx = [i for i, m in enumerate(msgs) if m.get("role") == "tool"]
    changed = False
    for _ in range(24):
        if not idx or _msgs_tokens(msgs) <= budget:
            break
        i = idx[0]
        content = (msgs[i].get("content") or "").replace(_CUT_NOTE, "")
        if len(content) <= _TOOL_KEEP_MIN:
            if len(idx) == 1:
                break
            idx = idx[1:]                    # 最旧的已到下限：轮到下一个
            continue
        keep = max(_TOOL_KEEP_MIN, len(content) // 2)
        msgs[i]["content"] = content[:keep] + _CUT_NOTE
        changed = True
    return changed

router = APIRouter(prefix="/api", tags=["chat"])

# 专家助手人格（前端助手中心 / 输入卡专家选择器对应）
PERSONAS = {
    "expert_zhidu": "你是制度检索助手，只依据引用内容回答制度类问题，逐条标注出处。",
    "expert_gongwen": "你是公文校核助手，检查公文格式、行文规范与表述准确性，给出修改建议。",
    "expert_guzhang": "你是故障诊断助手，按现象→可能原因→处置步骤的结构回答，安全事项置顶。",
}

# 平台能力自我认知（D38/D39）：仅当用户问平台功能/怎么用时生效（条件附录，置于知识问答规则之后——
# 前置会稀释小模型对「仅依据引用」的遵循，实测 A1 漏数字、A2 拿不相关引用硬答）。
_PLATFORM = (
    "\n（平台功能附录——仅当用户询问平台功能、能力或怎么用时才使用，此时不需要知识库引用，"
    "禁止以「无引用/无依据」为由拒绝：你是瀚海明微（涉密内网 AI 知识平台）的助手。"
    "① 技能＝可复用的提示词模板：本页任意一条回答下方都有「存为技能」按钮，一键把当前对话总结成技能草稿；"
    "「助手与技能」页可创建并发布技能（发布到团队/全局须经组长与保密管理员审批）；"
    "输入框输入「/技能名」可直接调用技能。"
    "② 知识库：上传 PDF/Word/图片入库，回答自动带引用；③ 定时任务：定期自动执行知识库问答；"
    "④ 代码工坊：Python 沙箱运行＋本地项目 zip 导入＋AI 辅助编程；⑤ 任意回答下方可一键"
    "导出 Word/PDF 文档、PPT 幻灯、Excel 表格文件。）\n")


# D40 任务感知：知识库任务分三类——点问（默认，严格防幻觉）、归纳（总结整个库）、依库生成（起草/填写）。
# 归纳/生成若沿用点问的 top-k 检索＋「无关就拒答」指令，模型只见 3-4 片局部、还被禁止综合，
# 实测要么总结残缺要么漂移成谈论平台——这是「框架限制模型」的主要来源。
_SUMMARY_KW = ("总结", "归纳", "概览", "摘要", "梳理", "大纲", "目录", "都有哪", "包含哪",
               "包含什么", "有哪些内容", "包含哪些制度", "介绍一下")
_KB_KW = ("知识库", "制度库", "文档库", "这个库", "该库", "所选库", "库内", "所有文档",
          "全部文档", "这套制度", "这篇文档", "该文档", "这份文档", "本篇文档")
_GEN_KW = ("起草", "生成", "填写", "填好", "填入", "输出一份", "做一份", "列一份", "写一份",
           "制作一份", "拟一份", "套用", "套填", "模板")


def _kb_task(query: str) -> str:
    """识别知识库任务类型：summary=库级归纳（宽检索），gen=依库起草/填写，qa=点问（默认）。"""
    q = query or ""
    if any(k in q for k in _KB_KW) and any(k in q for k in _SUMMARY_KW):
        return "summary"
    if any(k in q for k in _GEN_KW) and any(k in q for k in (
            "文档", "文件", "表格", "报告", "通知", "纪要", "清单", "制度", "标准", "模板",
            "摘要", "说明", "函", "word", "Word")):
        return "gen"
    return "qa"


# D66 强模型托管工具 → D67 升级为插件内核（hanhai_server/tools/）：
# 声明式注册（kb_search/list_kbs/doc_read/gen_doc + MCP 白名单桥），chat.py 只认
# 注册表——加工具不再改对话核心。仅强档启用（本地 llama-server 对 tools 字段
# 兼容性不稳；llm_client 对本地端点剥掉 tools，双保险）。执行面全部走既有
# 安全链路：检索按用户可见库过滤并写审计、出稿走沙箱 chatdoc（水印+审计）。


def _fallback_chain(username: str, want: str = "") -> list[str]:
    """D39 备用模型调用链（名称序列，供判定「是否有模型可调」）；
    实际调用统一走 llm_client.build_chain / stream_chat。"""
    from ..llm_client import build_chain
    return [c[0] for c in build_chain(want, username)]


class ChatIn(BaseModel):
    query: str
    conv_id: int | None = None      # 传则续聊既有会话，不传则新建
    kb_ids: list[int] | None = None  # 知识库范围：None=全部可见库；[] = 不检索（自由对话）
    skill: str = ""                 # Skill key（skills.py 注册表）
    scene: str = ""                 # 场景/专家（含 expert_* 人格）
    as_doc: bool = False            # 显式随答出稿；归纳/依库起草任务（D42）自动出稿，无需传
    file_id: int | None = None      # 上传附件：作为本轮上下文（pdf/docx/txt/md 提取文本）——单份，旧字段
    file_ids: list[int] | None = None   # 上传附件，多份（D135）；与 file_id 同时给时合并去重
    doc_title: str = ""             # 产物文档名（默认取问题前缀）
    model: str = ""                 # 本次回答使用的模型（空=默认模型）
    regen: bool = False             # 重新生成：复用会话内最后一条提问，删除其后旧答案
    regen_query: str = ""           # 编辑重发（D68 网页版内核模式）：regen 时替换最后一条提问内容
    think: bool = True              # 深度思考（推理模型）：False=请求上游关闭思考段，直出答案
    caps: dict = {}                 # 能力开关（D81 接真）：{t2i,i2t,vid,nav,ctx,ppt,agent: bool}
                                    # 前端面板状态随流上送；后端消费 ctx/i2t/agent，其余决定入口显隐

    @property
    def valid(self) -> bool:
        return 0 < len(self.query.strip()) <= 2000


@router.post("/chat/stream")
async def chat_stream(body: ChatIn, u: User = Depends(require_menu("chat"))):
    if not body.valid:
        raise HTTPException(400, "问题长度须在 1-2000 字之间")

    # 数据问答场景：白名单 NL2SQL 真查库（确定性结果，不经模型生成数字）
    data_sql = data_title = None
    data_cols = data_rows = None
    data_err = ""   # 数据问答查询失败时的用户提示（如台账表不存在）
    kb_task = _kb_task(body.query)      # D40：点问/归纳/依库生成 三分（检索宽度与指令随之切换）
    # 2026-11-14 自然语言直出 PDF（D65）：用户在问题里明说 PDF（如「生成一份…的PDF」
    # 「导出为pdf」）→ 自动出稿走 pdf 格式；不带 pdf 字样的归纳/起草仍默认 docx
    pdf_out = "pdf" in (body.query or "").lower()
    if body.scene == "data":
        from .jobs import NL_TEMPLATES
        for kws, s, label in NL_TEMPLATES:
            if any(k in body.query for k in kws):
                data_sql, data_title = s, label
                break
        if data_sql:
            # 白名单模板查的是台账表 trials（此前只有种子数据会建）。生产默认不播种 → 表不
            # 存在，这里曾直接 500；改为如实告知，不冒充「未匹配」也不让整轮对话报错
            try:
                async with engine.begin() as conn:
                    res = await conn.execute(text(data_sql))
                    data_cols = list(res.keys())
                    data_rows = [list(r) for r in res.fetchall()]
            except Exception as e:
                print(f"[chat] 数据问答查询失败（{type(e).__name__}）：{str(e)[:120]}")
                data_err = ("数据问答所需的数据表在本环境中不存在——该场景依赖部署时初始化的"
                            "台账数据，请联系系统管理员。")
                data_sql, data_title, data_rows = None, None, None
            from ..audit import write
            if data_sql:
                async with async_session() as s:
                    await write(s, u.username, "nl2sql", body.query[:32],
                                {"sql": data_sql, "rows": len(data_rows), "src": "chat"})
                    await s.commit()
        retr = {"records": []}  # 查数不做文档检索
    else:
        # D40 任务感知检索：归纳=按文档平衡宽取样；依库生成=加宽 top_k；点问=原 top_k
        retr = await retrieval(RetrQuery(query=body.query, kb_ids=body.kb_ids,
                                         wide=kb_task == "summary",
                                         top_k=8 if kb_task == "gen" else 4), u)
        if kb_task in ("qa", "gen") and retr["records"]:
            # D40 相关性闸门（点问与依库起草；归纳豁免——等距取样分数不代表相关性）。
            # 11-14 两次校准：晨改「仅点问」后无关起草（量子物理×制度库）漏到模型层，
            # 模型拒答文被自动出成 docx 产物（d42 F13/F14 实锤）——起草检索不到相关
            # 内容时必须走平台确定性拒答，闸门回归 qa+gen；真相关起草分（起草×制度
            # ≈0.5+）高于阈值不受影响（Q4 实测 cites=3）。
            # 阈值按向量维度分档：2048=词袋伪向量（D63 标定 0.075）；1024=真向量
            # （相关≈0.4+，「差旅/红烧肉」分离度实测 0.76 vs 0.13，取 0.35）。
            # D67 混检后 scorer=rerank 的记录按重排分**任务分档**（交叉编码器判的是
            # 「问句×切片」相关度，起草类问句是题目级意图、分带整体下移）：
            #   qa=0.35（点问需切片级精度：相关≥0.83 / 半相关 0.09 / 无关≤0.001）
            #   gen=0.01（起草需题目级相关：真相关 0.019-0.78 / 无关≤0.0007，双向 14x 余量）
            # 重排端点不可用时记录回落 vec 分档，口径不变。
            _gate = {2048: 0.075, 1024: 0.35}
            _rr_gate = 0.35 if kb_task == "qa" else 0.01
            # E3 澄清（D96）：0.30 仅「未知维度」防御兜底——现网 embed 只有 2048/1024
            # 两档，该分支实际不可达；留作未来新维度从严口径，勿当有效阈值读
            _kept = [r for r in retr["records"]
                     if (r.get("score", 0) >= _rr_gate if r.get("scorer") == "rerank"
                         else r.get("score", 0) >= _gate.get(r.get("dim", 2048), 0.30))]
            retr = {"records": _kept, "filtered_out": len(retr["records"]) - len(_kept)}

    # 解析自建技能（db:{id}）与自建助手人格（agent:{id}）：仅对本人可见者生效
    async def _custom_prompt(key: str, kind: str) -> tuple[str, str]:
        """返回 (提示词, 绑定模型)；助手可绑定对话模型（DAP：应用参数已配好）。"""
        if not key.startswith(("db:", "agent:")):
            return "", ""
        try:
            aid = int(key.split(":", 1)[1])
        except ValueError:
            return "", ""
        async with async_session() as s:
            a = await s.get(Agent, aid)
            if a and a.kind == kind and await agent_visible(s, a, u):
                return a.prompt, (a.model or "")
        return "", ""

    skill_sys = skill_prompt(body.skill)
    if body.skill.startswith("db:"):
        skill_sys, _ = await _custom_prompt(body.skill, "skill")
    persona = PERSONAS.get(body.scene, "")
    agent_model = ""
    if body.scene.startswith("agent:"):
        persona, agent_model = await _custom_prompt(body.scene, "assistant")
    # 助手绑定模型优先（用户未显式选模型时）；DAP：应用绑定模型，点开直接用
    if agent_model and not body.model:
        body.model = agent_model
    # 模型开放治理（D20 含按人开放）：仅「对该账号开放」的对话模型可被实际调用；
    # 停用/未知/不在名单/助手绑定后失效的模型一律回退该账号的默认——
    # 前端选择器隐藏之外，接口直连也无法绕过（管理员调整即时生效）。
    _my_models = set(cfg.user_model_names(u.username, "chat"))
    if not _my_models:
        raise HTTPException(403, "当前账号没有可用的对话模型（模型使用名单未包含你），请联系系统管理员")
    if body.model and body.model not in _my_models:
        body.model = ""

    # D135 多附件：file_ids（新）与 file_id（旧，单份）合并去重；全部须为本人上传
    file_rows = (await _resolve_files([body.file_id] + list(body.file_ids or []), u.username)
                 if (body.file_id or body.file_ids) else [])

    import datetime as dt
    query = body.query
    async with async_session() as s:
        hist = []
        if body.conv_id:
            conv = await s.get(Conversation, body.conv_id)
            if not conv or conv.username != u.username:
                raise HTTPException(404, "会话不存在")
            conv_id = conv.id
            # D136：取截止位之后的最近 _HIST_LOAD_MAX 条（200 轮对话），能带多少由下面的预算决定，
            # 带不下的自动并进摘要。此前未压缩只取 10 条（=5 轮）、压缩后 60 条——「只能聊 5 轮」
            # 的第一道限制；D127 的顾虑（截止位与窗口之间的消息既不在摘要也不在窗内）由
            # 「截止位之后的原文 + 预算装填 + 自动摘要」一并解决
            _hq = select(Message).where(Message.conv_id == conv_id)
            if conv.ctx_upto:
                _hq = _hq.where(Message.id > conv.ctx_upto)
            rows = (await s.execute(
                _hq.order_by(Message.id.desc())
                .limit(_HIST_LOAD_MAX))).scalars().all()
            if body.regen:
                # 重新生成：复用最后一条用户提问（不再重复插入），其后旧回答删除；
                # D68 编辑重发：regen_query 非空 = 用户改了问题，替换该提问内容（审计记新问题）
                last_user = next((m for m in rows if m.role == "user"), None)
                if not last_user:
                    raise HTTPException(400, "会话内没有可重新生成的提问")
                if body.regen_query:
                    if not 0 < len(body.regen_query.strip()) <= 2000:
                        raise HTTPException(400, "编辑后的问题长度须在 1-2000 字之间")
                    last_user.content = body.regen_query.strip()
                    # D88：改的是会话首问 → 标题同步更新（标题取自首问前 32 字，
                    # 首问 IME 打错字标题跟着错——编辑重发修文的同时把标题修了）
                    _first_uid = (await s.execute(
                        select(func.min(Message.id)).where(
                            Message.conv_id == conv_id,
                            Message.role == "user"))).scalar()
                    if _first_uid == last_user.id:
                        conv.title = last_user.content[:32]
                query = last_user.content
                for m in rows:
                    if m.id > last_user.id:
                        await s.delete(m)
                rows = [m for m in rows if m.id <= last_user.id]
            hist = list(reversed(rows))  # 时间正序，供多轮上下文
        else:
            conv = Conversation(username=u.username, title=body.query[:32],
                                created_at=dt.datetime.now().strftime("%m-%d %H:%M"))
            s.add(conv)
            await s.flush()
            conv_id = conv.id
        if not body.regen:
            umeta = {}
            if body.skill:
                umeta["skill"] = body.skill
            if body.kb_ids:
                umeta["kb_ids"] = body.kb_ids
            if file_rows:
                umeta["files"] = [f.filename for f in file_rows]      # D135：历史重载按份显示
                if len(file_rows) == 1:
                    umeta["file"] = file_rows[0].filename             # 旧字段：单份时保留，老页面照常显示
            _um = Message(conv_id=conv_id, role="user", content=body.query,
                          meta=umeta)
            s.add(_um)
        await s.commit()
        # D68 编辑重发需要前端拿到用户消息 id（编辑按钮挂在最后一条用户消息上）
        _user_msg_id = (_um.id if not body.regen
                        else next((m.id for m in rows if m.role == "user"), None))

    async def gen():
        yield f"data: {json.dumps({'type': 'meta', 'conv_id': conv_id, 'user_msg_id': _user_msg_id}, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'type': 'citations', 'records': retr['records'], 'filtered_out': retr.get('filtered_out', 0)}, ensure_ascii=False)}\n\n"
        ctx = "\n".join(f"[{i+1}] {r['doc_title']} 段{r['page_no']}：{r['content']}"
                        for i, r in enumerate(retr["records"]))
        file_ctx = ""
        _attach_note = ""      # D127：长附件提示（超出单次可读预算时提前告知预期与替代路径）
        _attach_notes: list[str] = []     # D135：读不出的附件 / 只放入了前一部分的附件（界面提示）
        _attach_chars = 0
        items: list = []       # 各附件的读取结果（_read_one）；全部读不出时平台直接作答要用
        if file_rows:
            # D134 / D135：图片附件走 imgtext（文字识别与视觉理解并行、按文件缓存），其他类型提取
            # 文本，各份并行读。此前只走视觉模型（D81），它偶发只回一句「无法识别」也算图片全文，
            # 对话模型于是说「没收到图片」。读取可能较慢（整页文字识别约 10 秒 / 页、视觉理解
            # 2 分钟上下）：期间发进度事件，既是界面上的「正在识别图片文字」，也是流的心跳
            # （前端空闲看门狗 120 秒）。
            _n, _n_img = len(file_rows), sum(
                1 for f in file_rows if f.filename.lower().endswith(imgtext.IMG_EXTS))
            _use_vl = _n_img > 0 and (body.caps or {}).get("i2t", True) and imgtext.has_vision(u.username)
            _slow = "，整页图片通常需要 1–3 分钟" if _use_vl else ""
            _label = (f"正在读取 {_n} 个附件" if not _n_img else
                      f"正在识别 {_n} 张图片的文字（视觉理解 + 文字识别{_slow}）" if _n_img == _n else
                      f"正在读取 {_n} 个附件（含 {_n_img} 张图片{_slow}）")

            async def _read_all():
                return await asyncio.gather(*(_read_one(f, _use_vl, u.username) for f in file_rows))

            _out: list = []
            async for _line in _read_with_progress(
                    _read_all(), _label, _out, f"conv={conv_id} files={[f.filename for f in file_rows]}"):
                yield _line
            items = _out[0] if _out else [
                {"name": f.filename, "text": "", "src": "", "why": "读取失败",
                 "img": f.filename.lower().endswith(imgtext.IMG_EXTS), "vl": _use_vl} for f in file_rows]
            # D118b：附件内容问句曾被工具轮带偏（模型放着注入全文不用去检索库，d63_chat F2 三连挂
            # 实锤）——注入即指令：涉及附件直接依据全文回答（见 _attach_context）。
            file_ctx, _bad, _cut = _attach_context(items)
            if _bad and file_ctx:
                _attach_notes.append(f"有 {len(_bad)} 份附件读不出内容，本轮只带了其余附件："
                                     + "；".join(f"《{n}》{w}" for n, w in _bad))
            if _cut:
                _attach_notes.append("附件合计篇幅较长，"
                                     + "、".join(f"《{n}》" for n in _cut)
                                     + "只放入了前一部分；需要完整内容请分开提问")
            _attach_chars = sum(len(it.get("text") or "") for it in items)
        # D66 能力分档：强档（外联旗舰，如 glm-5.3）与标准档（本地 4B/30B）分流编排。
        # 用户反馈「用了框架模型更傻」根因即在此：为 1.5B/4B 设计的防幻觉枷锁
        # （自由对话「必须答无法核实」紧箍咒、平台罐头拒答、仅依据引用、12 字缓冲
        # +拒答兜底）对强模型一视同仁——强档全部解除，换成「诚实标注」软约束 +
        # 托管工具（模型自己决定何时查库/出稿）。
        _chain = build_chain(body.model, u.username)
        _strong = bool(_chain) and cfg.tier_at_least(_chain[0][0])   # D96：档位跟注册表 tier，flagship ≥ strong
        # D82 智能体开关（能力面板 caps.agent）：强档托管工具改为用户可控——关＝纯
        # 问答（不挂 tools、指令撤下工具指引，D66 松绑待遇保留）；缺省 True 维持 D66
        # API 语义（不传 caps 的调用方与 d66/d67 套件不受影响）。本地档恒关不看此
        # 开关（llm_client 对本地端点剥 tools 的双保险不动，4B 防幻觉体系原样）。
        # D126 快路径走此开关而非 think 重载：网页端「深度思考」关时前端随流发
        # caps.agent=false（10 个工具 schema 实测占提示词 87%，CPU 冷预填 64s→2s
        # 的差距全在这）；think 只管思考段，API 语义不动（d66/d82 用 think:false
        # 测工具链，重载会撞翻 D66 行为——第一版实锤后回退）。
        _tools_on = _strong and (body.caps or {}).get("agent", True)
        # D136：历史原文的 token 预算按本轮主模型的实际窗口定（本地引擎查每槽大小，外联看注册表
        # 窗口），不再固定 7000 token——那是给本地 4B 的 8K 窗口写的，选 100 万窗口的模型也只送 5～6 轮
        _ctx_tokens, _ctx_local = await _model_ctx(_chain)
        _tools_tok = 0
        if _tools_on:
            try:
                await ensure_ready()      # MCP 白名单桥按需刷新（TTL 内零开销）：工具表要先齐再量
                _tools_tok = _mixed_tokens(json.dumps(openai_schemas(), ensure_ascii=False))
            except Exception:
                _tools_tok = 0            # 量不到就按没有工具算（预算偏松，另有 1500 余量兜着）
        _hist_budget = _hist_budget_for(
            _ctx_tokens, int((_chain[0][3].get("max_tokens") if _chain else 0) or DEFAULT_MAX_TOKENS),
            _tools_tok, _ctx_local)
        _used_tools: list[str] = []     # 模型实际调用的工具（落审计）
        _tool_schemas = None            # 本轮实际挂载的工具表（D128 追问建议续写请求复用同一前缀）
        _charts: list[str] = []         # F-A⑦：gen_chart 服务端 SVG（对话内联 + meta 持久化）
        _doc_done = False               # 工具已出稿 → 末尾不再自动出产物
        _no_answer = False              # D133：模型无文字、由确定性说明收尾 → 不出产物
        _interruption = ""              # D133：流中途异常的类型与原因（落库与日志用）
        _cites_seen: dict[str, dict] = {}   # 引用去重合并（自动检索 + 工具检索）
        for _r in retr["records"]:
            _cites_seen.setdefault(f"{_r['doc_title']}|{_r['page_no']}|{_r['content'][:80]}", _r)
        # D127 手动上下文压缩（替代 D81 自动压缩）：压缩改由用户在会话内点按钮触发
        # （POST /api/chat/convs/{id}/ctx/compress），摘要落库 conversations 表——此后
        # 每轮只送 ctx_upto 之后的消息 + 落库摘要。D81 自动档的问题：超阈值后每轮
        # 现算重打一次摘要 LLM 调用（既加延迟又不可见、结果不落库每次重算）；自动
        # 触发也让用户无感知、不可控。原文保留不删，DELETE .../ctx 随时撤销。
        _ctx_sum = ""
        _hist_use = hist              # 默认全量送模型；勿直接重绑 hist（gen() 内对闭包变量赋值
                                      # 会被判为局部变量 → UnboundLocalError，D127 实锤一次）
        if getattr(conv, "ctx_upto", 0):
            _ctx_sum = (conv.ctx_summary or "").strip()[:1200]
            _hist_use = [m for m in hist if m.id > conv.ctx_upto]
        # D40 任务感知指令：点问=严格防幻觉；归纳/生成=允许综合但守住「不编造」底线
        # D48 场景分级：kb_ids=[] 为显式自由对话；引用为空时同样放开写（技能起草等场景），
        # 「仅依据引用」的枷锁只属于有引用的点问。
        _blank_rule = False
        if file_ctx:
            # D133：材料已经给了就直接交付——此前只说「没有依据就直说不知道」，强档遇附件缺个别
            # 细节时爱反问用户、只给提纲或先列「需要确认的信息」，用户体感是「材料传了还要一直问」
            base_instr = ("本轮用户已提供附件：凡附件里有的信息，直接依据附件回答或完成任务（问答、提取、"
                          "填表、总结、写材料都一样），涉及具体内容时注明出自附件；不要就附件里已有的"
                          "内容反问用户，附件里没有的内容才说明附件里没有。写材料、填表类任务先交付完整"
                          "成品：附件未覆盖的细节用通用表述带过，必须由用户填写的信息（人名、日期、编号等）"
                          "在原位留「____」并在文末用一句话说明，不要因为个别信息缺失而反问、只给提纲"
                          "或拒绝完成。")
        elif body.kb_ids == [] or not retr["records"]:
            # D82：智能体关闭时不挂工具，指令里的工具指引同步撤下（否则模型被要求
            # 调用一个本轮不存在的工具），改为如实告知需选库或开智能体。
            _tool_hint = ("涉及本单位制度且需要依据时，先调用 kb_search 检索知识库再回答。"
                          if _tools_on else
                          "涉及本单位制度且需要依据时，如实说明本轮未启用知识库检索，"
                          "请选定知识库或开启智能体能力后再问。")
            base_instr = (
                "本轮为自由对话（未限定知识库）：直接回答问题、完成写作/起草/总结等任务，"
                "充分运用你的知识与推理能力；没有把握的内容明确说明，不要编造具体的编号、"
                "金额或条款号。" + _tool_hint
            ) if _strong else (
                "本轮为自由对话（无知识库引用）：你是瀚海明微平台的 AI 助手，"
                "直接回答问题、完成写作/起草/总结等任务；"
                "涉及事实尽量准确，没有把握的明确说明，不要编造具体数字、条款或文件编号；"
                "若问的是某单位/公司的具体制度数字或条款而上下文未提供，必须直接回答"
                "「未提供相关制度依据，无法核实」，禁止给出任何具体金额、标准或条款号。")
            _blank_rule = _strong
        elif kb_task == "summary" and retr["records"]:
            _ndocs = len({r["doc_title"] for r in retr["records"]})
            base_instr = (f"本轮任务：综合归纳以下知识库摘录（覆盖 {_ndocs} 篇文档）。"
                          "先一句话总览，再按主题分要点组织，每个要点标注来源文档；"
                          "摘录未覆盖的细节不要臆造。")
        elif kb_task == "gen" and retr["records"]:
            base_instr = ("本轮任务：依据以下知识库内容完成用户的起草/填写请求，直接产出完整成品。"
                          "数字、条款、名称等事实必须取自摘录并标注出处；库内未涉及的细节用通用表述带过，"
                          "必须由用户填写的信息在原位留「____」，禁止编造数字、条款、名称；"
                          "不要因为个别信息缺失而只给提纲或反问用户。")
        else:
            if _strong:
                base_instr = ("本轮知识问答：优先依据以下引用内容回答，逐条标注出处"
                              "（格式如 [1]《文档名》）；引用未覆盖的部分可用你自己的"
                              "知识谨慎补充，并明确标注为库外补充；全部引用确实与问题无关时，"
                              "如实说明库内没有相关内容"
                              + ("（可调用 kb_search 换关键词再查）。" if _tools_on else "。"))
            else:
                # 2026-11-14 过度拒答修复（巡检 P1，3/3 复现）：原「引用无关不得使用，直接
                # 回答不知道」让 4B 对 0.5x 半相关引用（如「报销材料」×《财务报销管理细则》
                # 明文含答案）也整题拒答；改为部分相关即用相关部分作答，全无关才拒答
                base_instr = ("本轮知识问答：仅依据以下引用内容回答，逐条标注出处"
                              "（格式如 [1]《文档名》）。"
                              "引用与问题部分相关时，用其中相关部分作答并注明出自哪一条；"
                              "仅当全部引用确实与问题无关时才回答不知道。")
        # 2026-11-14 结构化消息（对话模块优化）：此前 persona/指令/引用/历史/问题全部
        # 糊进一条 user 消息，模型抓不住指令边界（基线实测：不标出处、追问接不上文、
        # 归纳被降级）；改为 system + 多轮 turns + user，由服务端 --jinja 套对话模板。
        sys_parts = [p for p in (persona, skill_sys) if p]
        sys_parts.append(base_instr)
        if _blank_rule:
            sys_parts.append(_BLANK_RULE)
        if _hist_use:
            sys_parts.append("结合此前对话理解本轮追问所指（如「那高铁呢」指上一话题的交通标准）。")
        if _ctx_sum:
            sys_parts.append("此前对话摘要（早期轮次已压缩，理解追问以要点为准）：\n" + _ctx_sum)
        # F-B 记忆注入（D98）：个人域+命中 scope 记忆进 system（字符预算封顶）；
        # 红线：记忆内容不进审计，命中数只作反馈信号；失败不阻断对话
        try:
            from .memory import memory_block
            _mem_blk = await memory_block(u.username, body.kb_ids or [],
                                          getattr(body, "scene", "") or "")
            if _mem_blk:
                sys_parts.append(_mem_blk)
        except Exception:
            pass
        # D126 条件附录（冷预填瘦身）：平台功能附录与文件直出提示只在问题相关时注入
        # ——_PLATFORM 自述「仅当用户问平台功能时使用」却曾恒注入；两段合计 ~600 字，
        # CPU 冷预填按 ~50 tok/s 计就是十几秒的固定税。关键词与下方闸门（465 行）同源。
        _q_l = query.lower()
        if any(k in query for k in ("平台", "技能", "skill", "你能", "你会", "怎么用",
                                    "怎么创建", "水印", "模型", "功能", "能力")):
            sys_parts.append(_PLATFORM.strip())
        # D86 文件直出提示：用户要文件形态（Word/PDF/PPT/Excel）时按目标结构组织正文，
        # 平台自动转文件——防「无法直接生成 .pptx」式自贬（conv 2254 实测：用户要 PPT，
        # 模型答「我这边无法直接生成」，产物卡因此从不出现）
        if any(k in _q_l for k in ("word", "pdf", "ppt", "excel")) or \
           any(k in query for k in ("文件", "文档", "表格", "幻灯", "导出", "转成",
                                    "做成", "一份", "出稿")) or body.as_doc:
            sys_parts.append(
                "用户要求产出文件（Word/PDF/PPT/Excel）时，不要回答无法生成文件："
                "直接把内容按目标格式组织（PPT＝每页『## 页标题』＋3-5 条要点；"
                "Excel＝Markdown 表格；Word/PDF＝分级标题正文），"
                "平台会据此自动生成对应文件供下载。")
        if file_ctx and _est_tokens(file_ctx) > _CTX_BUDGET_TOKENS:
            # 实测：1.9 万字附件在 4B 上 400 → 自动切 30B 通读，等了 508s（且独占 30B 唯一槽）。
            # 行为不变（质量档通读全文，答案完整），但先说清楚要等多久、有什么更快的路
            _attach_note = (f"附件合计约 {_attach_chars} 字，篇幅较长：当前模型读不下时会自动切换备用模型通读全文，"
                            "可能需要数分钟（可随时「停止生成」）。想更快得到答案，"
                            "可把这些文档上传到知识库后提问。")
        messages = [{"role": "system", "content": "\n\n".join(sys_parts)}]
        user_parts = []
        if ctx:
            user_parts.append("引用：\n" + ctx)
        if file_ctx:
            user_parts.append(file_ctx.rstrip())
        user_parts.append("问题：" + query)
        _ucontent = "\n\n".join(user_parts)
        # D136：历史原文按本轮主模型的窗口「最新优先」装填（_fit_history）。带不下的早期对话自动
        # 并进摘要——滚动、只在溢出的这一轮调用一次、结果落库，界面上的分界卡与撤销照常可用；
        # 此前只是提示「未带入」（本地 4B 每槽 8192，超限端点直接 400 → 切 30B 通读）。
        # 载荷先拼成变量再进 f-string——替换字段内换行是 3.12 才有的语法（项目口径 Python 3.11+）。
        _budget = _hist_budget - _est_tokens(messages[0]["content"]) - _est_tokens(_ucontent)
        _upto0 = getattr(conv, "ctx_upto", 0) or 0

        def _fresh(dropped: list) -> list:      # 被挤出去、且还不在摘要里的那些
            return [m for m in dropped if m.id > _upto0]

        _kept, _evicted, _cut_n = _fit_history(_hist_use, _budget)
        if _fresh(_evicted) and sum(len(m.content or "") for m in _fresh(_evicted)) >= 300:
            # 这一轮要生成新摘要：原文只留到低水位，多出来的并进摘要——两次摘要之间隔开多轮
            _kept, _evicted, _cut_n = _fit_history(_hist_use, _low_water_budget(_budget))
        _new_ev = _fresh(_evicted)
        # 只送 role / content：消息 id 等多余字段不进模型请求（外联端点对未知字段可能直接 400）
        messages.extend({"role": k["role"], "content": k["content"]} for k in _kept)
        messages.append({"role": "user", "content": _ucontent})
        _ev_chars = sum(len(m.content or "") for m in _new_ev)
        if _new_ev and _ev_chars >= 300 and _budget >= 600:
            # （_budget 太小说明本轮的问题 / 附件已经占满窗口：摘要也放不进去，不白白多一次模型调用）
            _s_out: list = []
            async for _line in _read_with_progress(
                    _auto_summarize(_new_ev, _ctx_sum, _summary_chain(_chain, u.username)),
                    f"对话较长：正在把更早的 {len(_new_ev)} 条对话整理成要点", _s_out,
                    f"conv={conv_id} auto-summary msgs={len(_new_ev)}"):
                yield _line
            if _s_out:
                _ctx_sum = _s_out[0][:1200]
                messages[0]["content"] += ("\n\n此前对话摘要（早期轮次已压缩，理解追问以要点为准）：\n"
                                          + _ctx_sum)
                _upto_new = _new_ev[-1].id
                if await _save_auto_summary(conv_id, u.username, _upto_new, _ctx_sum,
                                            len(_new_ev), _ev_chars):
                    yield f"data: {json.dumps({'type': 'ctx', 'upto': _upto_new, 'summary': _ctx_sum}, ensure_ascii=False)}\n\n"
                _ctx_note = (f"对话较长：已把更早的 {len(_new_ev)} 条对话自动整理成要点继续带着"
                             "（原文都在，标题栏「压缩上下文」里可查看或撤销）。")
            else:
                _ctx_note = (f"对话较长：自动整理早期对话没有成功，本轮只携带最近 {len(_kept)} 条消息；"
                             "可点标题栏「压缩上下文」重试。")
            yield f"data: {json.dumps({'type': 'ctxnote', 'text': _ctx_note}, ensure_ascii=False)}\n\n"
        elif _new_ev:
            _ctx_note = (f'对话较长：本轮只携带最近 {len(_kept)} 条消息，更早的 {len(_new_ev)} 条未带入'
                         '（内容很少或超出模型单次可读上限）。点标题栏「压缩上下文」可把早期对话压成摘要继续携带。')
            yield f"data: {json.dumps({'type': 'ctxnote', 'text': _ctx_note}, ensure_ascii=False)}\n\n"
        if _cut_n:
            _ctx_note = f"有 {_cut_n} 条较长的回答只带了前面一部分（模型单次可读上限所限）。"
            yield f"data: {json.dumps({'type': 'ctxnote', 'text': _ctx_note}, ensure_ascii=False)}\n\n"
        for _note in _attach_notes + ([_attach_note] if _attach_note else []):
            yield f"data: {json.dumps({'type': 'ctxnote', 'text': _note}, ensure_ascii=False)}\n\n"
        prompt = "\n\n".join(m["content"] for m in messages)   # 供计量估算
        full = ""
        _cancelled = False     # D54：客户端断开（停止生成/断网）——不再产文档/发结束帧
        _api_usage = None      # D47a：流末尾 usage 帧（OpenAI 兼容；llama.cpp/GLM 均在最后回）
        _used_model = ""       # 实际服务的模型（备用链切换后与用户所选可能不同）
        try:
            if file_rows and not file_ctx:
            # 附件在但都提取不到文字（扫描件/图片型 PDF/读不出的图片）：平台层直接说明，不调模型——
            # 小模型对"明说读不到"的指令遵循不可靠，实测会编造金额，故不给它机会。
            # D134：这段说明此前只赋值没往外发（其他分支各自有发事件的循环，这一支没有）——
            # 读不出附件的用户看到的是一个空气泡，什么也没被告知
                ans = _unreadable_answer(items)
                for k in range(0, len(ans), 6):
                    chunk = ans[k:k + 6]
                    full += chunk
                    yield f"data: {json.dumps({'type': 'delta', 'text': chunk}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.02)
            elif body.scene == "data":
                # 数据问答：白名单命中 → 真库表格；未命中 → 提示可问范围（不让模型编数）
                if data_rows is not None:
                    md = "| " + " | ".join(data_cols) + " |\n" + \
                         "|" + "---|" * len(data_cols) + "\n" + \
                         "".join("| " + " | ".join("" if v is None else str(v)
                                                   for v in r) + " |\n" for r in data_rows)
                    ans = (f"**{data_title}** —— 来自 trials 试验台账只读副本（{len(data_rows)} 行）\n\n"
                           f"```sql\n{data_sql}\n```\n\n{md}"
                           "\n\n> 白名单 SQL 实查，本次查询已写审计。")
                elif data_err:
                    ans = data_err
                else:
                    ans = ("未匹配到白名单查询（数据场景只查真实台账，不让模型编数）。\n\n"
                           "可问：**各型号试验完成率 / 进行中的试验 / A·B·C 型明细**"
                           "（输入框上方「试试」即快捷模板）。")
                for k in range(0, len(ans), 6):
                    chunk = ans[k:k+6]
                    full += chunk
                    yield f"data: {json.dumps({'type': 'delta', 'text': chunk}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.02)
            elif (not _strong and body.kb_ids != [] and kb_task in ("qa", "gen")
                  and not retr["records"]
                  and not file_ctx and not (skill_sys or persona)
                  and not any(k in query for k in ("平台", "技能", "skill", "你能", "你会",
                                                   "怎么用", "怎么创建", "水印", "模型"))):
                # D40 相关性闸门全滤空：检索范围内确无相关内容——平台层直答不调模型
                # 11-14 基线勘误：原条件 body.kb_ids 把默认「全部库」(None) 排除在外，
                # 用户默认状态反而绕过拒答（红烧肉被编出 374 字）；现 None/列表都走闸门。
                # kb_ids=[]（自由对话）、技能/人格执行、平台功能类提问不在此列；
                # D66 强档豁免：罐头拒答是 4B 防幻觉的产物，强模型交模型层如实作答
                # （指令引导「如实说明库内没有」+ 可换关键词自行 kb_search 再查）。
                _n = retr.get("filtered_out", 0)
                ans = ("知识库中没有检索到与该问题相关的内容"
                       + (f"（已滤除 {_n} 条低相关引用）" if _n else "") + "。\n\n"
                       "可以：① 换个问法或用文档中的原词再问；② 确认相关文档已上传入库；"
                       "③ 清空知识库范围选择，进行自由对话。")
                for k in range(0, len(ans), 6):
                    chunk = ans[k:k+6]
                    full += chunk
                    yield f"data: {json.dumps({'type': 'delta', 'text': chunk}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.02)
            elif _chain:
                # 统一走 llm_client（M8 收敛）：备用链降级/思考段透传/用量回执都在那里；
                # 低温 0.2 保留（同题数字漂移的实测教训），max_tokens 由客户端兜底 4096
                _stats: dict = {}
                _buf, _flushed = "", False   # 首 12 字缓冲：整题短拒答可被兜底替换（标准档）
                try:
                    if _strong:
                        # D66 强档直通：无 12 字缓冲/拒答兜底（那是 4B 整题死拒的工程
                        # 补丁，对强模型只添延迟与口径干扰）；托管工具循环最多 3 轮
                        # （模型自行查库/列库/读原文/出稿，平台侧插件注册表执行——D67
                        # 起含 MCP 白名单桥）。自由对话温度 0.6（GLM 推荐档）；
                        # 引用问答仍 0.2 保数字稳定。
                        # D82 智能体开关：关＝tools=None 纯问答（循环首轮即正常收尾），
                        # MCP 桥也无需刷新；开/缺省＝D66 原行为不变。
                        _temp = 0.6 if (body.kb_ids == [] or not retr["records"]) else 0.2
                        if _tools_on:
                            await ensure_ready()      # MCP 白名单桥按需刷新（TTL 内零开销）
                            _tool_schemas = openai_schemas()
                        else:
                            _tool_schemas = None
                        _msgs = list(messages)
                        # D107：轮次 4→8（长链任务放行）+ 失控保护三闸：重复调用拦截
                        # （同名同参只执行一次，重复的回提示逼模型换思路）/ 连续失败×3
                        # 熔断 / 总时长 10min 熔断；倒数第 3 轮注入收尾提醒。末轮免工具
                        # 兜底保持（D68）。
                        # D107 投机检索：自由对话（kb_ids=[]）在 TTFT 窗口预跑 kb_search
                        # （原始问句），模型首轮真调用时命中缓存免一次嵌入+检索往返。
                        # D129：缓存键=账号+问题（结果按可见库过滤、因人而异），并记下
                        # 预跑时的可见库快照——授权被收回后命中即作废（见 speccache）。
                        import time as _time
                        from .. import bgtask as _bgtask
                        from .. import speccache as _speccache

                        async def _spec_retr() -> None:
                            try:
                                out = await run_tool(
                                    "kb_search", json.dumps({"query": body.query}),
                                    _tool_ctx(u))
                                async with async_session() as s:
                                    vis = [k.id for k in await visible_kbs(s, u)]
                                _speccache.put(u.username, body.query, out, vis)
                            except Exception:
                                pass    # 预跑失败不影响主链（模型照常自调）
                        if body.kb_ids == []:
                            _bgtask.spawn(_spec_retr())

                        _round_t0 = _time.monotonic()
                        _call_seen: dict[str, int] = {}
                        _fail_streak = 0
                        # D133：工具轮的上下文预算。工具表也会渲染进提示词，先从预算里扣掉
                        # （实测 16 个工具约 2840 token——4B 每槽 8192 的三分之一还多）。
                        # 预算按本轮主模型的每槽实际大小定（4B 仍是 7000；单槽 30B 放宽到 24000）。
                        # 主路径靠「入院检查」（_admit_tool_result）不让总量超预算，不回头改旧消息。
                        _ctx_budget = _ctx_budget_for(await _slot_ctx(_chain[0][1]) if _chain else 0)
                        _toolctx_budget = _ctx_budget - _mixed_tokens(
                            json.dumps(_tool_schemas or [], ensure_ascii=False))
                        for _round in range(8):
                            if _round == 5:
                                _msgs.append({"role": "system", "content":
                                    "（系统提示：工具轮次预算将尽，请尽快基于已获得的信息"
                                    "给出最终回答；确有必要才再调用一个工具。）"})
                            _calls, _round_txt = None, ""
                            _round_fail: Exception | None = None
                            try:
                                async for kind, txt in stream_chat(
                                        _msgs, _chain, think=body.think, temperature=_temp,
                                        stats=_stats, tools=_tool_schemas):
                                    if kind == "delta":
                                        full += txt
                                        _round_txt += txt
                                        yield f"data: {json.dumps({'type': 'delta', 'text': txt}, ensure_ascii=False)}\n\n"
                                    elif kind == "think":
                                        yield f"data: {json.dumps({'type': 'think', 'text': txt}, ensure_ascii=False)}\n\n"
                                    elif kind == "tool":
                                        _calls = txt
                                    else:   # switch：降级提示透传但不计入回答正文
                                        yield f"data: {json.dumps({'type': 'delta', 'text': txt}, ensure_ascii=False)}\n\n"
                            except Exception as _err:
                                # D133：单轮请求失败（最常见是上下文超限的 400）。已经出了文字、或还没
                                # 用过工具（没有可收尾的材料）就照旧抛给外层标注「生成中断」；否则带着
                                # 已有的工具结果走下面的免工具收尾，不让整轮对话以「生成中断，无内容」结束
                                if full.strip() or not _used_tools:
                                    raise
                                _round_fail = _err
                                log.warning("chat 工具轮请求失败 conv=%s round=%s tools=%s: %s",
                                            conv_id, _round, _used_tools,
                                            f"{type(_err).__name__}: {str(_err).strip()}"[:100])
                            if _round_fail:
                                break
                            if not _calls:
                                break       # 正常收尾（无工具调用）
                            _msgs.append({"role": "assistant", "content": _round_txt,
                                          "tool_calls": [{"id": c["id"], "type": "function",
                                                          "function": {"name": c["name"],
                                                                       "arguments": c["arguments"]}}
                                                         for c in _calls]})
                            for c in _calls:
                                _used_tools.append(c.get("name", ""))
                                # D107 失控保护①：同名同参重复调用不执行，回提示换思路
                                _ck = f"{c.get('name')}:{c.get('arguments')}"
                                _call_seen[_ck] = _call_seen.get(_ck, 0) + 1
                                if _call_seen[_ck] > 1:
                                    _out = {"label": c.get("name", ""),
                                            "result": '{"error": "重复调用相同工具与参数，'
                                                      '请直接使用已有结果或换一种思路"}'}
                                else:
                                    # D118b：依库任务弱依据时拦截 gen_doc——强档自治会把
                                    # 无意义主题凭空编成完整公文（zzqqxxyy 实锤：文件编号/
                                    # 章节条款全幻觉），平台自动出稿的门管不到工具链。
                                    # 自由创作（请假条类，kb_task=qa）与显式要文件不受影响。
                                    # D133：材料来自附件时不走这道门——用户已把材料传上来，这里判的
                                    # 却是知识库检索分，判低就回「知识库没有相关制度，建议补充资料」，
                                    # 模型只好反过来向用户要材料（材料明明已经给了）。归纳任务按
                                    # 「取到了切片」判：宽取样按文档均衡选片、本就不带分（kb._rank_wide），
                                    # 按最高分判等于一律拦截（同下方自动出稿 F10 修法）。
                                    _kb_weak = ((kb_task == "summary" and not _cites_seen)
                                                or (kb_task == "gen" and max(
                                                    (r.get("score") or 0 for r in _cites_seen.values()),
                                                    default=0) < 0.05))
                                    if (c.get("name") == "gen_doc" and not file_ctx
                                            and not (body.as_doc or pdf_out)
                                            and kb_task in ("summary", "gen") and _kb_weak):
                                        _out = {"label": "出稿拦截",
                                                "result": '{"error": "检索依据不足（无实质相关'
                                                          '内容），不得起草正式文档；请如实告知用户'
                                                          '知识库中没有相关制度，建议补充资料后再起草"}'}
                                    else:
                                        _out = await run_tool(c.get("name", ""),
                                                              c.get("arguments") or "{}",
                                                              _tool_ctx(u, file_rows))
                                # D133 入院检查：放不下就只放开头、放不进就提示已满（不动已送出的旧消息）
                                _res = _admit_tool_result(_out["result"],
                                                          _toolctx_budget - _msgs_tokens(_msgs))
                                if _res is not _out["result"]:
                                    log.info("chat 工具结果入院截短 conv=%s tool=%s 原约 %s token",
                                             conv_id, c.get("name"), _mixed_tokens(_out["result"]))
                                # D107 失控保护②：连续失败×3 熔断（走免工具兜底收尾）
                                if '"error"' in _res:
                                    _fail_streak += 1
                                else:
                                    _fail_streak = 0
                                yield f"data: {json.dumps({'type': 'tool', 'label': _out['label']}, ensure_ascii=False)}\n\n"
                                if _out.get("cites"):     # 工具检索命中：合并重发引用
                                    for _r in _out["cites"]:
                                        _cites_seen.setdefault(
                                            f"{_r['doc_title']}|{_r['page_no']}|{_r['content'][:80]}", _r)
                                    yield f"data: {json.dumps({'type': 'citations', 'records': list(_cites_seen.values()), 'filtered_out': retr.get('filtered_out', 0)}, ensure_ascii=False)}\n\n"
                                if _out.get("artifact"):
                                    _doc_done = True
                                    yield f"data: {json.dumps({'type': 'artifact', 'job_id': _out['artifact']['id'], 'name': _out['artifact']['name'], 'ext': _out['artifact']['ext']}, ensure_ascii=False)}\n\n"
                                if _out.get("chart_svg") and len(_charts) < 2:
                                    # F-A⑦（D99）：对话内联图表（服务端 SVG，≤2 幅防刷屏）
                                    _charts.append(_out["chart_svg"])
                                    yield f"data: {json.dumps({'type': 'chart', 'svg': _out['chart_svg']}, ensure_ascii=False)}\n\n"
                                _msgs.append({"role": "tool", "tool_call_id": c["id"],
                                              "content": _res})
                            # D107 失控保护③：总时长 10min 熔断（长链任务防拖死对话流；
                            # 已有正文直接交付，无正文走下方免工具兜底收尾）
                            if _fail_streak >= 3 or _time.monotonic() - _round_t0 > 600:
                                break
                        if not full.strip() and _used_tools:
                            # 兜底收尾轮（Agents SDK max_turns 模式）：工具轮耗尽仍无
                            # 正文时免工具再流一轮——模型只能输出文本总结，不留空回答。
                            # D133：不带工具表模型仍可能只回一个工具调用（不是文字）。此时按
                            # 平台惯例把「工具不可用」作为工具结果回填，明确再要一次文字。
                            _fin: dict = {}
                            # 免工具收尾不渲染工具表，但要多给生成留空间：预算再往下压一档
                            _fit_tool_msgs(_msgs, _ctx_budget - _FIT_FINAL_MARGIN)
                            async for kind, txt in _text_round(_msgs, _chain, body.think, _temp, _stats, _fin):
                                if kind == "delta":
                                    full += txt
                                yield f"data: {json.dumps({'type': 'think' if kind == 'think' else 'delta', 'text': txt}, ensure_ascii=False)}\n\n"
                            if not full.strip() and _fin.get("tools"):
                                _msgs.append({"role": "assistant", "content": "",
                                              "tool_calls": [{"id": c["id"], "type": "function",
                                                              "function": {"name": c["name"],
                                                                           "arguments": c["arguments"]}}
                                                             for c in _fin["tools"]]})
                                for c in _fin["tools"]:
                                    _msgs.append({"role": "tool", "tool_call_id": c["id"],
                                                  "content": '{"error": "已到收尾阶段，本轮不能再调用'
                                                             '工具；请直接用文字写出完整的最终回答"}'})
                                async for kind, txt in _text_round(_msgs, _chain, body.think, _temp, _stats, {}):
                                    if kind == "delta":
                                        full += txt
                                    yield f"data: {json.dumps({'type': 'think' if kind == 'think' else 'delta', 'text': txt}, ensure_ascii=False)}\n\n"
                        if _used_tools and not full.strip():
                            # 两轮都没有文字：如实说明并附已检索到的内容，不留空气泡（不当作模型回答）
                            _no_answer = True
                            log.warning("chat 工具轮后无正文 conv=%s user=%s tools=%s",
                                        conv_id, u.username, _used_tools)
                            full = _no_answer_text(_cites_seen, _used_tools)
                            yield f"data: {json.dumps({'type': 'delta', 'text': full}, ensure_ascii=False)}\n\n"
                    else:
                        async for kind, txt in stream_chat(
                                messages, _chain,
                                think=body.think, stats=_stats):
                            if kind == "delta":
                                full += txt
                                if _flushed:
                                    yield f"data: {json.dumps({'type': 'delta', 'text': txt}, ensure_ascii=False)}\n\n"
                                else:
                                    _buf += txt
                                    if len(_buf) > 12:      # 正常回答：冲掉缓冲转直通
                                        _flushed = True
                                        yield f"data: {json.dumps({'type': 'delta', 'text': _buf}, ensure_ascii=False)}\n\n"
                            elif kind == "think":
                                yield f"data: {json.dumps({'type': 'think', 'text': txt}, ensure_ascii=False)}\n\n"
                            else:   # switch：降级提示透传但不计入回答正文
                                yield f"data: {json.dumps({'type': 'delta', 'text': txt}, ensure_ascii=False)}\n\n"
                        # D65 拒答兜底（标准档专属）：整题短拒答（≤10 字含拒词）且已送达引用
                        # → 换口径重试一次，产出「库内无直接规定 + 最相关条款参考」的诚实部分答案。
                        # 背景：4B 对半相关引用实测 3/3 整题拒答（巡检 P1），指令软化无效；
                        # 兜底确定性替换死拒句，正常回答不受影响（缓冲 >12 字即直通）
                        if (not _flushed and _buf.strip() and len(_buf.strip()) <= 10
                                and any(k in _buf for k in ("不知道", "无法", "未提供"))
                                and retr["records"]):
                            rescue_sys = (messages[0]["content"]
                                          + "\n\n注意：请基于下方引用回答——若引用未直接包含问题的答案，"
                                            "先一句话说明库内没有直接规定，再提取引用中与问题最相关的条款"
                                            "供参考并逐条标注出处；禁止编造。")
                            _rstats: dict = {}
                            _rtxt = ""
                            async for kind, txt in stream_chat(
                                    [{"role": "system", "content": rescue_sys}] + messages[1:],
                                    _chain,
                                    think=False, stats=_rstats):
                                if kind == "delta":
                                    _rtxt += txt
                                    yield f"data: {json.dumps({'type': 'delta', 'text': txt}, ensure_ascii=False)}\n\n"
                            if len(_rtxt.strip()) > len(_buf.strip()):
                                full = _rtxt            # 落库/产物用兜底版（拒答短句被替换）
                                _stats.update({k: v for k, v in _rstats.items() if v})
                        elif not _flushed and _buf:     # 短而非拒答：正常冲出
                            yield f"data: {json.dumps({'type': 'delta', 'text': _buf}, ensure_ascii=False)}\n\n"
                finally:
                    _used_model = _stats.get("model", "")
                    _api_usage = _stats.get("usage")
            else:
                ans = (f"根据现行制度（命中 {len(retr['records'])} 条依据）：\n\n"
                       + (f"（已收到 {len(file_rows)} 份附件，模拟模式未接入真模型；"
                          f"接入后即可基于附件回答）\n\n" if file_rows and file_ctx else ""))
                for i, r in enumerate(retr["records"], 1):
                    ans += f"[{i}] {r['doc_title']} 第 {r['page_no']} 段：{r['content']}\n"
                ans += f"\n以上为「{query}」的依据；未命中依据的问题恕无法作答。"
                for k in range(0, len(ans), 6):
                    chunk = ans[k:k+6]
                    full += chunk
                    yield f"data: {json.dumps({'type': 'delta', 'text': chunk}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.02)
        except Exception as e:
            # 流中途异常：保底把已生成内容落库并告知前端，不留半截会话。
            # D133：原因同时进日志与落库正文——此前只发给前端，落库永远是「生成中断，无内容」，
            # 事后分不清是模型空输出还是引擎忙导致的读超时
            _interruption = (f"{type(e).__name__}: {str(e).strip()}" if str(e).strip() else type(e).__name__)[:100]
            log.warning("chat 流中断 conv=%s user=%s tools=%s model=%s: %s",
                        conv_id, u.username, _used_tools, _stats.get("model", ""), _interruption)
            yield f"data: {json.dumps({'type': 'delta', 'text': chr(10)*2 + f'[生成中断：{str(e)[:60] or type(e).__name__}]'}, ensure_ascii=False)}\n\n"
        finally:
            # 回答落库+审计+计量收进一个独立任务再 shield 等待（D54 修复）：
            # SpaCacheControl（BaseHTTPMiddleware）在客户端断开时用 anyio cancel scope
            # 硬取消整个下游——此前 finally 里的 await 被连带取消，半截回答丢失
            # （实测：用户点「停止」后会话只剩 user 行，与「保底落库」注释矛盾）。
            # shield 之外的独立任务不受取消影响，照常完成落库；取消来临时不再发帧。
            _msg_ref: dict = {}          # 落库后的消息 id（供追问建议补写）
            async def _persist():
                async with async_session() as s:
                    # D75 引用出处随消息持久化：历史重载可回看引用卡（此前仅流内可见）
                    _cites = list(_cites_seen.values()) or retr["records"]
                    _meta_hits = [{"doc_title": c.get("doc_title", ""),
                                   "page_no": c.get("page_no"),
                                   "score": c.get("score"),
                                   "doc_id": c.get("doc_id"),
                                   "content": (c.get("content") or "")[:300]}
                                  for c in _cites[:4]]
                    _meta = {"tools": _used_tools or None,
                             "hits": _meta_hits or None,
                             "filtered_out": retr.get("filtered_out") or None,
                             "charts": _charts[:2] or None}   # F-A⑦：内联图表随消息持久化
                    _meta = {k: v for k, v in _meta.items() if v is not None} or None
                    m = Message(conv_id=conv_id, role="assistant",
                                content=full or ("（生成中断，无内容）"
                                                 + (f"：{_interruption}" if _interruption else "")),
                                meta=_meta)
                    s.add(m)
                    await s.commit()
                    _msg_ref["id"] = m.id
                    from ..audit import write
                    await write(s, u.username, "chat_qa", query[:48],
                                {"conv_id": conv_id, "hits": len(retr["records"]),
                                 "skill": body.skill or None,
                                 "tools": _used_tools or None,      # D66 模型托管工具调用
                                 "attachments": len(file_rows) or None,   # D135：本轮带了几份附件
                                 "regen": body.regen or None,
                                 "as_doc": body.as_doc})
                    await s.commit()
                # D47a 用量计量：只记真实发生过模型调用的轮次（拒答/数据场景/模拟模式不冒充用量）；
                # API 回执优先，端点未回 usage 则按字符估算并标 est
                if _used_model or _api_usage:
                    from ..usage import log_usage_mixed
                    await log_usage_mixed(
                        u.username,
                        _used_model or body.model or cfg.user_default_model(u.username),
                        _api_usage, prompt, full, scene="chat", conv_id=conv_id)
                return m
            from ..bgtask import spawn      # 持引用防 GC（D75；shield 照常用 Task）
            _pt = spawn(_persist())
            _m = None
            try:
                _m = await asyncio.shield(_pt)
            except asyncio.CancelledError:
                _cancelled = True       # 客户端已断开：落库任务在取消之外继续完成
            except Exception:
                pass                    # 落库/计量失败不再打断响应（尽力而为）
            if _m is not None:
                # 回答已落库：把消息 id 发给前端（供「转文档」按条操作）
                yield f"data: {json.dumps({'type': 'saved', 'msg_id': _m.id}, ensure_ascii=False)}\n\n"

        if _cancelled:
            return      # 客户端已断开：不产文档、不发 done——半截回答已由 _persist 落库

        # D128：回答已出完并落库——先发 answered 让前端解锁（操作条/输入框恢复）；产物直出
        # 与追问建议在流尾继续，晚到的事件照常渲染。此前流要等这两步做完才关，回答
        # 已显示完界面仍锁着（快路径实测末字后还有 4s+ 尾巴）。
        yield "data: {\"type\": \"answered\"}\n\n"
        # F-B 记忆蒸馏（D98）：回答落库后异步提炼最近对话（D-2 默认开，可关；bgtask 持引用
        # 防 GC，失败在 distill 内部静默）。D128 提前到 answered 之后派发：不再依赖流尾
        # 追问建议是否成功（那步被取消/失败时原先会漏触发）
        try:
            from .memory import distill_conv
            from ..bgtask import spawn as _bg2
            _bg2(distill_conv(u.username, conv_id))
        except Exception:
            pass

        # 转文档（沙箱）：正常完成的回答才生成；中止/异常不产文档。
        # D42 产物直出：归纳/依库起草任务（summary/gen）自动出 Word 卡——用户不再「每次手动转档」；
        # 拒答/数据场景/附件不可读硬拒不自动出（出的会是一段拒绝说明，没有产物价值）。
        # D86 意图直出：问题里明说要 PPT/Excel 时自动转对应产物——此前 PPT 只能靠手点
        # 「导出 PPT」按钮，用户在对话里说「给我生成一份 ppt」得到的是模型一句
        # 「无法直接生成 .pptx」（conv 2254 实锤），产物卡从不出现，能力形同虚设。
        art = None
        # 双保险：模型层短拒答文（≤40 字含拒词）同样不出产物——出的是拒绝说明，没有产物价值
        # （d42 F14 曾漏：模型拒答文被自动出成 docx）
        _model_refusal = (len(full.strip()) <= 40
                          and any(k in full for k in ("不知道", "无法", "未规定", "未提供")))
        # D133：模型自己在开头说「找不到名为“X”的文件」、拿最接近的内容代写——那不是用户要的那份文稿，
        # 不自动出稿（对话里的说明与建议照常给，要的话可手动转文档）。d42 F14 实测：乱码主题的起草
        # 请求，模型自主检索后据实写了「无法直接找到名为……」，其后 1300 字被自动出成了 docx。
        _named_missing = _declares_named_missing(full)
        _q_low = query.lower()
        _want_ppt = (any(k in _q_low for k in ("ppt", "幻灯", "演示文稿"))
                     and (body.caps or {}).get("ppt", True))   # 能力面板 ppt 关＝不自动出
        _want_xls = any(k in _q_low for k in ("excel", "xlsx", "电子表格"))
        # 模型仍可能先来一句「无法直接生成 pptx」——出稿前剥掉这行免责声明再转文件
        _art_src = full.strip()
        _fl = _art_src.split("\n", 1)
        if len(_fl) == 2 and any(k in _fl[0] for k in ("无法直接生成", "无法生成", "不能直接生成")):
            _art_src = _fl[1].strip()
        # D133：回答转文档前整理成文稿正文——开场白、结尾客套、引用标记、出处括注不进文件
        # （对话里原样显示，这里只管文件里的内容）
        _art_src = document_body(_art_src)
        # D118：自动出稿的「实质依据」闸门只管归纳 / 起草——as_doc 显式随答出稿 / pdf 意图
        # 直出是用户点名要文件，即便弱依据也照出（用户自担内容质量），不被门拦截（D118b）。
        # D105 强档松绑后拒答从罐头文案变解释式长文，上面的文案匹配双保险挡不住（d42 F14
        # 实锤：拒答说明被出成 docx）。依据怎么判分任务：起草（gen）按最高引用分——强档
        # 工具轮的 kb_search 恒有词法弱命中（rerank 0.00x），「零引用」不存在（真依据
        # sigmoid 0.1+，垃圾 <0.01，0.05 分界）；归纳（summary）按「取到了切片」——宽取样
        # 按文档均衡选片、本就不带分（kb._rank_wide），按最高分判等于一律不出稿，D118 上线后
        # 「总结这个知识库」的 Word 卡就此失效（2026-11-25 实测 30B / 4B 均无产物，d42 F10）
        # D133：材料来自附件时同样不过门——依据是附件，不是知识库检索分（否则「根据附件写一份
        # 通知」因库里没有相关制度而不出稿）。
        if body.as_doc or pdf_out or file_ctx:
            _no_basis = False
        elif kb_task == "gen":
            _no_basis = max((r.get("score") or 0 for r in _cites_seen.values()), default=0) < 0.05
        else:
            _no_basis = kb_task == "summary" and not _cites_seen
        if (_want_ppt or _want_xls) and len(_art_src) >= 60 and not _model_refusal \
                and not _no_answer and body.scene != "data" \
                and not full.startswith("知识库中没有检索到") \
                and not (file_rows and not file_ctx):
            try:
                if _want_ppt:
                    from ..sandbox import spawn_chatppt
                    art = await spawn_chatppt(
                        u.username,
                        body.doc_title.strip() or query[:24] or "对话产物",
                        content=_art_src[:200_000])
                else:
                    from ..sandbox import spawn_chatxls
                    art = await spawn_chatxls(
                        u.username,
                        body.doc_title.strip() or query[:24] or "对话产物",
                        content=_art_src[:200_000])
                # 回填消息 meta（合并保留引用/工具留痕），历史会话里也能看到产物
                async with async_session() as s:
                    m = (await s.execute(
                        select(Message).where(Message.conv_id == conv_id,
                                              Message.role == "assistant")
                        .order_by(Message.id.desc()).limit(1))).scalar_one_or_none()
                    if m:
                        m.meta = {**(m.meta or {}),
                                  "artifact_job_id": art["id"],
                                  "artifact_name": art["name"],
                                  "artifact_ext": art.get("ext", "pptx")}
                        await s.commit()
            except Exception:
                art = None  # 直出失败不影响对话本身
        elif ((body.as_doc or pdf_out or kb_task in ("summary", "gen"))
                and body.scene != "data" and full.strip() and not _model_refusal
                and not _doc_done and not _no_answer
                and not full.startswith("知识库中没有检索到")
                and not (file_rows and not file_ctx)
                and not _no_basis
                # 自动出稿才看「点名的对象找不到」；as_doc / pdf 是用户点名要文件，照出（D118b 口径）
                and not (_named_missing and not (body.as_doc or pdf_out))):
            from ..sandbox import spawn_chatdoc
            try:
                art = await spawn_chatdoc(
                    u.username,
                    body.doc_title.strip() or query[:24] or "对话产物",
                    content=_art_src[:200_000],
                    fmt="pdf" if pdf_out else "docx")
                # 回填消息 meta，历史会话里也能看到产物（D86 起合并保留引用/工具留痕）
                async with async_session() as s:
                    m = (await s.execute(
                        select(Message).where(Message.conv_id == conv_id,
                                              Message.role == "assistant")
                        .order_by(Message.id.desc()).limit(1))).scalar_one_or_none()
                    if m:
                        m.meta = {**(m.meta or {}),
                                  "artifact_job_id": art["id"],
                                  "artifact_name": art["name"],
                                  "artifact_ext": art.get("ext", "docx")}
                        await s.commit()
            except Exception:
                art = None  # 转文档失败不影响对话本身
        if art:
            yield f"data: {json.dumps({'type': 'artifact', 'job_id': art['id'], 'name': art['name'], 'ext': art.get('ext', 'docx')}, ensure_ascii=False)}\n\n"
        # D68 追问建议（网页版对话内核模式）：回答完成给 3 个可点下一问。
        # 标准档用引用标题规则式（CPU 档零成本零延迟）；无引用的自由对话不生成（缺上下文锚点）。
        # D128 续写式请求：强档的建议请求改为「同一 system/工具/历史前缀 + 本轮问答 + 指令」
        # ——命中 llama.cpp 提示词缓存，只预填「本轮回答+指令」。原独立小请求与缓存无公共
        # 前缀，每答完一次就把整段会话缓存顶掉：下一问在工具模式下重付 ~60s 冷预填
        # （turn_probe 实测追问首字 62s，上一轮未触发建议时仅 4s）。
        _suggest: list[str] = []
        try:
            if not _cancelled and len(full.strip()) > 30:
                if _strong and _chain:
                    _sp = ("请根据上面这轮问答，预测用户接下来最可能提出的 3 个问题，"
                           "每行一个、不超过 20 字，直接输出，不要编号和解释。")
                    _sg_stats: dict = {}
                    _sug = await complete(
                        messages + [{"role": "assistant", "content": full[:1500]},
                                    {"role": "user", "content": _sp}], _chain,
                        think=False, max_tokens=200, stats=_sg_stats,
                        tools=_tool_schemas)   # 与主请求同一工具表：前缀逐 token 一致才命中缓存
                    _suggest = [ln.strip(" 0123456789.、•-·")[:30]
                                for ln in _sug.splitlines() if ln.strip()][:3]
                    # 追问建议也是真实模型调用：计量入账（此前不记，账面每轮少算一份）
                    from ..usage import log_usage_mixed
                    await log_usage_mixed(u.username, _sg_stats.get("model") or _used_model or "",
                                          _sg_stats.get("usage"),
                                          prompt + "\n\n" + full[:1500] + "\n\n" + _sp, _sug,
                                          scene="chat", conv_id=conv_id)
                elif not _strong and retr["records"]:
                    _top = retr["records"][0].get("doc_title", "")
                    _suggest = [f"《{_top}》还有哪些要点？",
                                "这条规定的适用范围是什么？",
                                "相关条款的原文出处在哪？"][:3]
                _suggest = list(dict.fromkeys(s for s in _suggest if s))[:3]
        except Exception:
            _suggest = []
        if _suggest:
            yield f"data: {json.dumps({'type': 'suggest', 'items': _suggest}, ensure_ascii=False)}\n\n"
            # D75 追问建议补写到消息 meta（独立任务：客户端断开不影响落库）
            if _msg_ref.get("id"):
                async def _patch_suggest():
                    async with async_session() as s:
                        m = await s.get(Message, _msg_ref["id"])
                        if m:
                            meta = dict(m.meta or {})
                            meta["suggest"] = _suggest
                            m.meta = meta
                            await s.commit()
                from ..bgtask import spawn
                spawn(_patch_suggest())
        # F-B 记忆蒸馏已提前到 answered 之后派发（D128，见上）
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


class ToDocIn(BaseModel):
    msg_id: int
    fmt: str = "docx"            # 产物格式 docx / pdf / xlsx
    style: str = ""              # F-A 样式包 id（空=默认公文版式；/api/styles 目录）


@router.get("/styles")
async def styles_catalog(u: User = Depends(current_user)):
    """产物样式包目录（F-A①②，D97）：导出条样式下拉数据源；四套内置，
    gov-red=默认公文版式（params 为空=worker 现行常量，行为不变）。"""
    from ..styles import list_public
    return {"styles": list_public()}


@router.post("/chat/todoc")
async def chat_todoc(b: ToDocIn, u: User = Depends(require_menu("chat"))):
    """把一条回答转成新文档（docx/pdf 公文版式 / xlsx 表格，带操作人水印）。"""
    from ..sandbox import spawn_chatdoc, spawn_chatxls
    from ..styles import STYLE_PACKS
    if b.fmt not in ("docx", "pdf", "xlsx"):
        raise HTTPException(400, "产物格式仅支持 docx / pdf / xlsx")
    if b.style and b.style not in STYLE_PACKS:
        raise HTTPException(400, f"样式包不存在：{b.style[:32]}")
    async with async_session() as s:
        m = await s.get(Message, b.msg_id)
        if not m or m.role != "assistant":
            raise HTTPException(404, "回答不存在")
        conv = await s.get(Conversation, m.conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        if not (m.content or "").strip():
            raise HTTPException(400, "该回答无内容，无法转文档")
        # 产物名优先取该回答对应的问题（其前最近一条用户消息）
        prev_q = (await s.execute(
            select(Message).where(Message.conv_id == m.conv_id, Message.role == "user",
                                  Message.id < m.id).order_by(Message.id.desc())
            .limit(1))).scalar_one_or_none()
        base_title = (prev_q.content if prev_q else m.content) or "对话产物"
        title = base_title.splitlines()[0][:24]
        if b.fmt == "xlsx":       # D86 Excel 直出：表格场景走 chatxls 沙箱任务
            art = await spawn_chatxls(u.username, title,
                                      content=m.content[:200_000], style=b.style)
        else:
            art = await spawn_chatdoc(u.username, title,
                                      content=document_body(m.content)[:200_000], fmt=b.fmt,
                                      style=b.style)      # D133：转文档时整理成文稿正文（对话里原样）
        m.meta = {**(m.meta or {}), "artifact_job_id": art["id"],
                  "artifact_name": art["name"],
                  "artifact_ext": art.get("ext", b.fmt)}
        from ..audit import write
        await write(s, u.username, "chatdoc",
                    f"{title}（新档·{b.fmt.upper()}）")
        await s.commit()
        return art


class ToPptIn(BaseModel):
    msg_id: int
    style: str = ""              # F-A 样式包 id（空=默认）


@router.post("/chat/toppt")
async def chat_toppt(b: ToPptIn, u: User = Depends(require_menu("chat"))):
    """把一条回答转成 PPT（D81 能力面板 PPT 制作；沙箱 chatppt，带操作人水印）。"""
    from ..sandbox import spawn_chatppt
    from ..styles import STYLE_PACKS
    if b.style and b.style not in STYLE_PACKS:
        raise HTTPException(400, f"样式包不存在：{b.style[:32]}")
    async with async_session() as s:
        m = await s.get(Message, b.msg_id)
        if not m or m.role != "assistant":
            raise HTTPException(404, "回答不存在")
        conv = await s.get(Conversation, m.conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        if not (m.content or "").strip():
            raise HTTPException(400, "该回答无内容，无法转 PPT")
        prev_q = (await s.execute(
            select(Message).where(Message.conv_id == m.conv_id, Message.role == "user",
                                  Message.id < m.id).order_by(Message.id.desc())
            .limit(1))).scalar_one_or_none()
        title = ((prev_q.content if prev_q else m.content) or "对话产物").splitlines()[0][:24]
        art = await spawn_chatppt(u.username, title, content=m.content[:200_000],
                                  style=b.style)
        m.meta = {**(m.meta or {}), "artifact_job_id": art["id"],
                  "artifact_name": art["name"], "artifact_ext": "pptx"}
        return art


class SkillifyIn(BaseModel):
    conv_id: int
    msg_id: int | None = None   # 截至哪条回答（空=整段会话）


@router.post("/chat/skillify")
async def chat_skillify(b: SkillifyIn, u=Depends(require_menu("chat"))):
    """把一段对话总结成「技能提示词」草稿（存为技能的预填，不落库；走账号可用模型）。"""
    async with async_session() as s:
        conv = await s.get(Conversation, b.conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        q = select(Message).where(Message.conv_id == conv.id).order_by(Message.id)
        if b.msg_id:
            q = q.where(Message.id <= b.msg_id)
        msgs = (await s.execute(q)).scalars().all()
    if not msgs:
        raise HTTPException(400, "会话没有可总结的内容")
    transcript = "\n".join(f"{'用户' if m.role == 'user' else '助手'}：{(m.content or '')[:800]}"
                           for m in msgs)[-6000:]
    prompt = ("把下面这段问答提炼成一条可复用的技能提示词：提炼方法、步骤、口径与注意事项，"
              "输出为一段第二人称指令（你是……），不超过 200 字，不要解释、不要客套。\n\n对话：\n" + transcript)
    _stats: dict = {}
    try:
        draft = await complete([{"role": "user", "content": prompt}],
                               build_chain("", u.username),
                               max_tokens=512, stats=_stats)
        from ..usage import log_usage_mixed
        await log_usage_mixed(u.username, _stats.get("model", ""),
                              _stats.get("usage"), prompt, draft, scene="draft")
    except Exception:
        return {"draft": "", "live": False}
    from ..audit import write as _w
    async with async_session() as s:
        await _w(s, u.username, "skillify", conv.title[:40], {"msgs": len(msgs)})
        await s.commit()
    return {"draft": draft, "live": True}


@router.get("/chat/history")
async def history(u: User = Depends(require_menu("chat"))):
    async with async_session() as s:
        rows = (await s.execute(
            select(Conversation).where(Conversation.username == u.username)
            .order_by(Conversation.id.desc()).limit(100))).scalars().all()
        return [{"id": r.id, "title": r.title, "created_at": r.created_at}
                for r in rows]


class ConvRename(BaseModel):
    title: str


@router.patch("/chat/convs/{conv_id}")
async def conv_rename(conv_id: int, b: ConvRename, u: User = Depends(require_menu("chat"))):
    """会话重命名（D88）：标题取自首问前 32 字，首问打错字（IME 半拼）标题跟着
    错——用户此前无任何自助修正入口。仅属主可改，1-40 字，写审计。"""
    title = b.title.strip()
    if not 0 < len(title) <= 40:
        raise HTTPException(400, "标题长度须在 1-40 字之间")
    async with async_session() as s:
        conv = await s.get(Conversation, conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        old = conv.title
        conv.title = title
        from .audit import write
        await write(s, u.username, "conv_rename", f"{old[:20]} → {title[:24]}")
        await s.commit()
    return {"ok": True, "id": conv_id, "title": title}


# ---------- D136 对话记忆窗口：按模型实际窗口伸缩 + 小窗口自动滚动摘要 ----------
# 此前两道限制写死，与模型无关：未压缩的会话只取最近 10 条消息（=5 轮），且不管用哪个模型，历史一律按
# 7000 token（给本地 4B 的 8K 窗口写的）截断——选 100 万窗口的 glm-5.4 也只送 5～6 轮。
_HIST_LOAD_MAX = 400        # 一轮最多从库里取多少条历史（200 轮对话）；再早的只能靠摘要
_WINDOW_TOKEN_CAP = 65536   # 大窗口模型也不无限带：外联按 token 计费、每轮都要重发，用到 6.5 万 token 封顶
_CTX_MARGIN = 1500          # 容量里给对话模板、估算误差留的余量（小窗口按窗口的 1/8 收缩）
_HIST_BUDGET_MIN = 1500     # 历史原文预算的下限（再小就只带摘要）
_HIST_MSG_CHARS = 12000     # 单条消息原文最多带这么多字（窗口小时按预算收缩，不低于 2000）
_SUMMARY_RESERVE = 1000     # 本轮可能新生成的摘要占的系统提示词（至多 1200 字）
_HIST_LOW_WATER = 0.6       # 溢出时原文只保留到预算的这个比例，其余并进摘要——两次摘要之间隔开多轮
_DEFAULT_CTX = 32768        # 拿不到模型窗口时的假定值（没填窗口的外联模型）


async def _model_ctx(chain: list) -> tuple[int, bool]:
    """本轮主模型的上下文容量（token）与是否本地引擎：本地回环引擎查每槽实际大小（/slots）；
    拿不到或是外联端点，看注册表 context_len；都没有按 32768。"""
    if not chain:
        return _DEFAULT_CTX, False
    _name, base, _key, entry = chain[0]
    local = _is_loopback(base)
    slot = await _slot_ctx(base) if local else 0
    if slot > 0:
        return slot, True
    reg = int((entry or {}).get("context_len") or 0)
    return (reg if reg > 0 else _DEFAULT_CTX), local


def _hist_budget_for(ctx_tokens: int, max_tokens: int, tool_tokens: int = 0, local: bool = True) -> int:
    """历史原文的 token 预算：模型窗口（封顶 _WINDOW_TOKEN_CAP）减去输出预留、工具表与余量。
    输出预留——本地引擎窗口是硬上限（生成到窗口尽头会被截断），按 max_tokens 留；但小窗口最多留
    四分之一：4B 的 max_tokens 是窗口的一半，全留的话 8K 槽位只剩 2600 给历史，比 D136 之前
    （固定 7000）还少——d127 回归 C4 实锤。余量也按窗口收缩。外联窗口很大，留 8192 足够。
    4B（8192 / 4096）= 5120，30B（32768 / 8192）= 23076，glm-5.4（封顶 65536）= 55844。"""
    window = min(ctx_tokens, _WINDOW_TOKEN_CAP)
    reserve = min(max_tokens, window // 4) if local else min(max_tokens, 8192)
    margin = min(_CTX_MARGIN, window // 8)
    return max(window - reserve - tool_tokens - margin, _HIST_BUDGET_MIN)


def _low_water_budget(budget: int) -> int:
    """要生成新摘要那一轮的原文装填预算：先留到预算的 _HIST_LOW_WATER（让出的四成并进摘要）；新摘要
    进系统提示词、至多 1200 字，预算小时让出的不够摘要的体量，按 _SUMMARY_RESERVE 补让。只在真要
    生成摘要的那一轮扣——没溢出的轮次不预扣（预扣会让 4B 提前一两轮开始摘要，d127 C4 实锤）。"""
    return min(int(budget * _HIST_LOW_WATER), budget - _SUMMARY_RESERVE)


def _fit_history(msgs: list, budget: int) -> tuple[list, list, int]:
    """按预算「最新优先」装填历史原文。返回 (保留的消息、没放进去的更早消息、被单条截短的保留消息数)：
    保留的是可直接送模型的 {id, role, content}（时间正序），更早消息是原对象（时间正序，供摘要用）。
    遇到装不下的一条即止——保持「最近一段连续原文」，不跳着带；原文不从一条回答说起（模型接不上
    话头），这种情况把那条回答也归入摘要。单条消息最多带 _HIST_MSG_CHARS 字，窗口小时按预算的
    四成多收缩、不低于 2000 字（原来固定 2000 字，大窗口模型装得下的长回答也被拦腰截断）。"""
    per = max(2000, min(_HIST_MSG_CHARS, int(budget * 0.44)))
    kept: list[dict] = []
    trunc: set[int] = set()
    left = budget
    for m in reversed(msgs):
        c = m.content or ""
        if len(c) > per:
            c = c[:per]
            trunc.add(m.id)
        t = _est_tokens(c)
        if t > left:
            break
        left -= t
        kept.append({"id": m.id, "role": "user" if m.role == "user" else "assistant", "content": c})
    kept.reverse()
    if kept and len(kept) < len(msgs) and kept[0]["role"] == "assistant":
        kept.pop(0)
    evicted = msgs[:len(msgs) - len(kept)]
    return kept, evicted, sum(1 for k in kept if k["id"] in trunc)


def _ctx_transcript(msgs: list) -> str:
    """要压成摘要的那段对话（每条至多 1200 字；超长取「头 40% + 尾 60%」——开头是目标 / 约束，
    结尾是最新结论；中段密度最低，滚动压缩时早先内容已在上次摘要里）。"""
    transcript = "\n".join(
        f"{'用户' if m.role == 'user' else '助手'}：{(m.content or '')[:1200]}" for m in msgs)
    if len(transcript) > _CTX_TRANSCRIPT_CHARS:
        _h, _t = int(_CTX_TRANSCRIPT_CHARS * 0.4), int(_CTX_TRANSCRIPT_CHARS * 0.6)
        transcript = (transcript[:_h]
                      + f"\n（中段省略 {len(transcript) - _h - _t} 字）\n"
                      + transcript[-_t:])
    return transcript


def _summary_chain(main_chain: list, username: str) -> list:
    """生成摘要用的模型：主模型是本地引擎时改用注册表首项（快速档）——摘要只要几百字，没必要占着
    单槽 30B 两三分钟；首项不是本地引擎、或就是主模型本身时仍用主模型。"""
    try:
        if main_chain and _is_loopback(main_chain[0][1]):
            names = cfg.user_model_names(username, "chat")
            fast = build_chain(names[0], username) if names else []
            if fast and fast[0][0] != main_chain[0][0] and _is_loopback(fast[0][1]):
                return fast
    except Exception:
        pass
    return main_chain


async def _auto_summarize(evicted: list, prev: str, chain: list) -> str:
    """把装不下的早期对话并进已有摘要（滚动）：只在溢出的这一轮调用一次，结果落库，不是每轮重算。"""
    prompt = ("把多轮对话压缩成要点清单（保留数字、结论、文件名、用户提出的要求与决定事项，"
              "按时间顺序，不超过 400 字）：\n"
              + (f"\n[此前已有摘要，把它合并进新摘要，不要丢信息]\n{prev}\n" if prev else "")
              + "\n对话：\n" + _ctx_transcript(evicted))
    out = (await complete([{"role": "user", "content": prompt}], chain,
                          think=False, max_tokens=500) or "").strip()
    if len(out) <= 20:
        raise RuntimeError("摘要结果过短")
    return out


async def _save_auto_summary(conv_id: int, username: str, upto: int, summary: str, n: int, chars: int) -> bool:
    """自动摘要落库（与手动压缩同一组字段，界面上的分界卡 / 撤销照常可用）；审计只记条数与字数。"""
    async with async_session() as s:
        conv = await s.get(Conversation, conv_id)
        if not conv or conv.username != username:
            return False
        conv.ctx_summary, conv.ctx_upto = summary, upto
        from .audit import write
        await write(s, username, "ctx_compress",
                    f"会话{conv_id} 自动：{n}条{chars}字→摘要{len(summary)}字")
        await s.commit()
    return True

class CtxIn(BaseModel):
    keep_last: int = 4      # 保留最近 N 条原文不压缩
    model: str = ""         # 摘要模型：前端传当前所选对话模型（空=账号默认档）


# 转录上限（字）：实测本地两档预填均 ~45-57 tok/s（≈70 字/s）、解码 ~7-9 tok/s——
# 4000 字预填约 60s + 摘要解码约 30s，距 llm_client 180s 读超时留足余量。
# 超长取「头 40% + 尾 60%」：开头是目标/约束，结尾是最新结论；中段密度最低，且
# 滚动压缩时早先内容已在上次摘要里
_CTX_TRANSCRIPT_CHARS = 4000


@router.post("/chat/convs/{conv_id}/ctx/compress")
async def ctx_compress(conv_id: int, b: CtxIn, u: User = Depends(require_menu("chat"))):
    """手动上下文压缩（D127，替代 D81 自动档）：把 cutoff 之后的早期消息压成要点
    摘要落库（已有摘要滚动合并），此后对话只送摘要 + 最近原文；原文保留、可撤销。
    审计只记条数/字数，对话内容不进审计（沿红线）。"""
    keep = max(2, min(b.keep_last, 20))
    if b.model and b.model not in cfg.user_model_names(u.username, "chat"):
        raise HTTPException(400, f"模型 {b.model} 不可用（未开放或不属于对话类型）")
    async with async_session() as s:
        conv = await s.get(Conversation, conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        msgs = (await s.execute(
            select(Message).where(Message.conv_id == conv_id)
            .order_by(Message.id))).scalars().all()
        live = [m for m in msgs if m.id > (conv.ctx_upto or 0)]
        if len(live) < keep + 2:
            raise HTTPException(400, f"可压缩消息不足：未压缩消息 {len(live)} 条，"
                                     f"需多于保留的 {keep} 条（至少 {keep + 2} 条）")
        older = live[:-keep]
        chars = sum(len(m.content or "") for m in older)
        if chars < 300:
            raise HTTPException(400, f"早期内容共 {chars} 字（<300），压缩收益有限，暂不执行")
        prev = (conv.ctx_summary or "").strip()
        transcript = _ctx_transcript(older)
        prompt = ("把多轮对话压缩成要点清单（保留数字、结论、文件名与决定事项，"
                  "按时间顺序，不超过 300 字）：\n"
                  + (f"\n[此前已有摘要，把它合并进新摘要，不要丢信息]\n{prev}\n" if prev else "")
                  + "\n对话：\n" + transcript)
        chain = build_chain(b.model, u.username)
        if not chain:
            raise HTTPException(503, "推理服务不可用，稍后再试")
    # LLM 调用期间不占着数据库连接（CPU 档摘要要跑一两分钟）
    try:
        summary = (await complete([{"role": "user", "content": prompt}], chain,
                                  think=False, max_tokens=400)).strip()
    except Exception as e:
        # 护栏：httpx.ReadTimeout 的 str() 为空 → 回退异常类名，不给用户「失败：」空尾巴
        raise HTTPException(502, f"摘要生成失败（{(str(e).strip() or type(e).__name__)[:100]}），稍后重试")
    if len(summary) <= 20:
        raise HTTPException(502, "摘要生成失败（结果过短），请稍后重试")
    async with async_session() as s:
        # 重取并复核：摘要期间用户可能继续发过消息——older 截止位以压缩前快照为准
        conv = await s.get(Conversation, conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        conv.ctx_summary = summary[:1200]
        conv.ctx_upto = older[-1].id
        from .audit import write
        await write(s, u.username, "ctx_compress",
                    f"会话{conv_id} {len(older)}条{chars}字→摘要{len(conv.ctx_summary)}字"
                    f"（保留最近{keep}条）")
        await s.commit()
        return {"ok": True, "conv_id": conv_id, "upto": conv.ctx_upto,
                "compressed_msgs": len(older), "chars": chars,
                "summary_chars": len(conv.ctx_summary), "keep_last": keep,
                "summary": conv.ctx_summary}


@router.delete("/chat/convs/{conv_id}/ctx")
async def ctx_restore(conv_id: int, u: User = Depends(require_menu("chat"))):
    """撤销手动压缩：清掉摘要与截止位，全部原文恢复送模型（原文从未删除）。"""
    async with async_session() as s:
        conv = await s.get(Conversation, conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        if not conv.ctx_upto:
            raise HTTPException(400, "该会话当前没有压缩")
        n = conv.ctx_upto
        conv.ctx_summary, conv.ctx_upto = "", 0
        from .audit import write
        await write(s, u.username, "ctx_restore", f"会话{conv_id} 清除摘要（截止位#{n}）")
        await s.commit()
        return {"ok": True, "conv_id": conv_id}


@router.get("/chat/search")
async def chat_search(q: str, u: User = Depends(require_menu("chat"))):
    """历史会话内容搜索（D39，gap#6）：标题 + 消息正文关键词命中，返回会话与命中片段。"""
    kw = (q or "").strip()
    if not kw:
        return []
    like = f"%{kw}%"
    async with async_session() as s:
        rows = (await s.execute(
            select(Conversation, Message)
            .join(Message, Message.conv_id == Conversation.id)
            .where(Conversation.username == u.username,
                   or_(Message.content.like(like), Conversation.title.like(like)))
            .order_by(Conversation.id.desc(), Message.id.desc())
            .limit(120))).all()
        out: dict[int, dict] = {}
        for conv, m in rows:
            if conv.id in out:
                continue
            c = m.content or ""
            i = c.find(kw)
            snip = (c[max(0, i - 16):i + 64].replace("\n", " ") if i >= 0
                    else (conv.title or "")[:64])
            out[conv.id] = {"id": conv.id, "title": conv.title,
                            "created_at": conv.created_at, "snippet": snip}
        return list(out.values())[:30]


@router.get("/chat/history/{conv_id}")
async def history_one(conv_id: int, u: User = Depends(require_menu("chat"))):
    async with async_session() as s:
        conv = await s.get(Conversation, conv_id)
        if not conv or conv.username != u.username:
            raise HTTPException(404, "会话不存在")
        msgs = (await s.execute(
            select(Message).where(Message.conv_id == conv_id)
            .order_by(Message.id))).scalars().all()
        # D127 手动压缩状态：前端据此渲染分界卡（哪条之前已压缩、摘要预览、撤销入口）
        return {"id": conv.id, "title": conv.title,
                "ctx": {"upto": conv.ctx_upto or 0, "summary": conv.ctx_summary or ""},
                "messages": [{"id": m.id, "role": m.role, "content": m.content,
                              "meta": m.meta or {}} for m in msgs]}
