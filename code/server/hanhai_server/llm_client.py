"""LLM 调用统一客户端（M8 债务收敛，2026-11-14）：流式/非流式、备用链降级、用量回执。

此前 chat/agents/sched 多处复制同一套 httpx 样板；本模块是唯一出口：
- stream_chat(): 按备用链逐个尝试（连接类失败自动降级），逐段产出 ('delta'|'think', text)；
  末尾 usage 帧收进 stats（D47a 计量，端点不回则字符估算由调用方兜底）；
- complete(): 非流式一次取全文（技能起草/定时任务用）；
- build_chain(): 由模型注册表解析有序候选 [(name, base, key, entry)]。
统一红线：max_tokens 缺省兜底 4096（压测 P0-2：不设上限的失控生成曾把
llama-server 拖死 10 分钟）；读超时 180s——30B 档 CPU 预填长引用时首字会慢，
60s 会误杀（压测 P0-2 同源）。
"""
import asyncio
import json
import re
import ssl
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator

import httpx

from . import config as cfg

DEFAULT_MAX_TOKENS = 4096
_TIMEOUT = httpx.Timeout(180, connect=8)
_ssl_ctx: ssl.SSLContext | None = None


def _build_ssl_ctx() -> ssl.SSLContext:
    # 与 httpx 默认 verify=True 同源（httpx._config.create_ssl_context）：certifi 整包
    import certifi
    return ssl.create_default_context(cafile=certifi.where())


async def _verify_ctx() -> ssl.SSLContext:
    """全模块共享的 TLS 校验上下文，AsyncClient(verify=...) 传入。

    D141：httpx 默认 verify=True 会在每次 AsyncClient() 构造时重新解析 certifi 整包 PEM，
    这台 Windows 上实测 0.4–1.3 s 且同步占住事件循环——此前每次模型调用都新建 client，
    对话 meta 帧后整个服务卡 ~1.2 s（healthz / cancel 全要排队）。上下文只建一次；
    首次也放线程池建，不卡循环。并发首调用各建一次、后者覆盖前者，无碍。"""
    global _ssl_ctx
    if _ssl_ctx is None:
        _ssl_ctx = await asyncio.to_thread(_build_ssl_ctx)
    return _ssl_ctx

# ---------- D137 引擎调用观测：平台侧的在途 / 排队计数与逐次调用计时 ----------
# 为什么在 llm_client 记：它是全平台模型调用的唯一出口（对话 / 智能体 / 定时任务 / 标书都走这里），
# 单槽引擎（30B -np 1）前排队的不只是对话——只数对话流会低估排队深度。
_engines: dict[str, dict] = {}       # base → {"active": 已发出未结束的调用数, "waiting": 其中还没拿到首字节的}
_calls = {"active": 0, "waiting": 0}
_slots_n: dict[str, tuple[float, int]] = {}     # 本地引擎槽数（按地址缓存，引擎重启才会变）
RETRY_FAST = True                    # 快速失败类错误（连不上 / 对端断开 / 5xx）同一端点先重试一次
_RETRY_PAUSE = 0.5
_SLOTS_TTL = 3600.0


def _track_begin(base: str) -> dict:
    st = _engines.setdefault(base, {"active": 0, "waiting": 0})
    st["active"] += 1
    st["waiting"] += 1
    _calls["active"] += 1
    _calls["waiting"] += 1
    return {"base": base, "t0": time.monotonic(), "byte": None, "first": None}


def _track_byte(tr: dict) -> None:
    if tr["byte"] is None:
        tr["byte"] = time.monotonic()
        _engines[tr["base"]]["waiting"] -= 1
        _calls["waiting"] -= 1


def _track_end(tr: dict) -> None:
    st = _engines.get(tr["base"])
    if st is None:
        return
    st["active"] = max(0, st["active"] - 1)
    _calls["active"] = max(0, _calls["active"] - 1)
    if tr["byte"] is None:
        st["waiting"] = max(0, st["waiting"] - 1)
        _calls["waiting"] = max(0, _calls["waiting"] - 1)
    if not st["active"] and not st["waiting"]:
        _engines.pop(tr["base"], None)


def _note_call(tr: dict, stats: dict, name: str, attempt: int) -> None:
    """一次端点调用结束：把这次调用的计时记进 stats['calls']（调用方汇总进轮次记录）。
    queue_ms＝调用发出到引擎回第一个字节，再减去引擎自报的预填耗时；引擎不报 timings 就记 None。"""
    ttfb = int((tr["byte"] - tr["t0"]) * 1000) if tr["byte"] else None
    pre = (stats.get("timings") or {}).get("prompt_ms")
    pre = int(pre) if isinstance(pre, (int, float)) else None
    stats.setdefault("calls", []).append({
        "model": name, "attempt": attempt, "ttfb_ms": ttfb, "prefill_ms": pre,
        "queue_ms": max(0, ttfb - pre) if ttfb is not None and pre is not None else None,
        "first_tok_ms": int((tr["first"] - tr["t0"]) * 1000) if tr["first"] else None,
    })


def _note_frame(js: dict, stats: dict) -> None:
    """端点在末帧里给的计时 / 结束原因记进 stats：llama.cpp 的 usage 帧带 timings
    （prompt_ms / predicted_ms / prompt_n / predicted_n）；finish_reason=length 表示被输出上限截断。"""
    if isinstance(js.get("timings"), dict):
        stats["timings"] = js["timings"]
        # 多轮（工具轮 / 收尾轮）各自一帧：生成耗时与生成 token 数按轮累加，预填取最后一轮的整段提示词
        if isinstance(js["timings"].get("predicted_ms"), (int, float)):
            stats["decode_ms"] = stats.get("decode_ms", 0) + int(js["timings"]["predicted_ms"])
            stats["decoded_n"] = stats.get("decoded_n", 0) + int(js["timings"].get("predicted_n") or 0)
    for ch in js.get("choices") or []:
        if isinstance(ch, dict) and ch.get("finish_reason"):
            stats["finish_reason"] = ch["finish_reason"]


def _fast_transient(e: Exception) -> bool:
    """值得在同一端点立刻重试一次的失败：连不上、对端断开、5xx / 429 / 408。读超时不算——
    那多半是「引擎忙」，同一端点再等一遍只是把等待时间翻倍（该走备用候选或如实报忙）。"""
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError)):
        return True
    return isinstance(e, httpx.HTTPStatusError) and (
        e.response.status_code >= 500 or e.response.status_code in (408, 429))


def _note_errors(e: Exception, errs: list) -> None:
    """最终抛出的异常带上「这一轮逐个候选的失败」：调用方据此判断原因——例如首选端点因
    「上下文超限」400 后切到备用，备用端点又连不上，最后抛出的是连接错误，但真正的原因是内容太长。"""
    try:
        e.errors = errs  # type: ignore[attr-defined]
    except Exception:
        pass


def _why(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}"
    return "响应超时" if isinstance(e, httpx.TimeoutException) else "连接中断"


def engine_load() -> dict:
    """全平台模型调用的在途数 / 等待首字节数，按端点分列（排队深度看 waiting）。"""
    return {"active": _calls["active"], "waiting": _calls["waiting"],
            "engines": {b: dict(v) for b, v in _engines.items()}}


def waiting_for(base: str) -> int:
    """这个端点前有几个调用还没拿到首字节（含预填中的）。"""
    st = _engines.get(base or "")
    return st["waiting"] if st else 0


async def queued(base: str) -> int:
    """这个端点真正在排队的调用数：在途调用数减去并发槽数——引擎一次最多同时处理槽数那么多个，
    多出来的在引擎里排队（预填中的占着槽，不算排队）。拿不到槽数的本地引擎按单槽算；
    外联端点没有「我们这边排队」一说，恒为 0；没人在用返回 0。"""
    if not base or not cfg._base_is_local(base):
        return 0
    st = _engines.get(base)
    if not st or st["active"] <= 0:
        return 0
    return max(0, st["active"] - (await slots_of(base) or 1))


async def _slots_info(base: str) -> list[dict] | None:
    """本地 llama.cpp 引擎 /slots 的条目（id / id_task / is_processing / n_prompt_tokens …）；外联或拿不到返回 None。
    b12283 实测：/slots 不暴露提示词、流末帧也不带槽号，空闲槽的 processed / cache 计数清零，只剩
    n_prompt_tokens（KV 长度）和 id_task——自动选槽后只能靠这两项把槽认回来（见 _adopt_slot）。"""
    if not base or not cfg._base_is_local(base):
        return None
    try:
        async with httpx.AsyncClient(timeout=3.0, verify=await _verify_ctx()) as cli:
            root = base.rstrip("/")
            r = await cli.get((root[:-3] if root.endswith("/v1") else root) + "/slots")
            if r.status_code == 200 and isinstance(r.json(), list):
                return r.json()
    except Exception:
        pass
    return None


async def slots_of(base: str) -> int:
    """本地 llama.cpp 引擎的并发槽数（/slots 条数）；外联或拿不到返回 0。结果按地址缓存。"""
    if not base or not cfg._base_is_local(base):
        return 0
    hit = _slots_n.get(base)
    now = time.monotonic()
    if hit and now - hit[0] < _SLOTS_TTL:
        return hit[1]
    val = len(await _slots_info(base) or [])
    _slots_n[base] = (now, val)
    return val


# ---------- D145 会话粘槽（C2）：conv_id → (引擎地址, 槽号) 的进程内 LRU 映射 ----------
# 背景：llama.cpp 按提示词公共前缀自动选槽。系统前缀（含工具表）约 3090 token、所有请求完全相同，
# 所以任何请求对「住过会话」的槽相似度都是 3090、对空槽是 0——没前缀的小调用（蒸馏 / 技能提炼 /
# 查询改写 / 追问建议 / 别的会话）必然被派到会话槽上，把原来的 KV 顶掉：会话下一轮要么整段冷预填，
# 要么被挤到别的槽。引擎不回槽号、/slots 也不给提示词，自动选完只能靠 KV 长度事后认领（_adopt_slot），
# 而认领是「谁后到归谁」——别的会话首轮被自动派到本会话的槽，就把本会话顶掉了。做法：
# - 会话首轮钉「没被认领、空闲、KV 最长（≥ _FIRST_WARM_KV）」的槽并立即认领（冷槽从头预填 3451 token
#   要 66 s，暖槽只差几百 token；引擎自动选也是派到最暖的槽，区别只在它不管那槽是不是别人的会话），
#   续轮带 id_slot 钉回自己的槽（槽忙就在引擎里排队等它空出：b12283 实测等 20 s 不报错）；
# - 没有可钉的暖无主槽（全冷 / 全被认领）→ 首轮仍交给引擎自动选，流结束后按该槽的 KV 长度到 /slots 认领；
# - 无会话的小调用固定走没人认领的槽（优先空闲），不再碰会话槽；
# - 映射只在进程内、引擎重启或端点出错即撤掉（unpin_slot），下一轮重新认领；越界 id_slot 引擎按自动处理。
_CONV_SLOTS: OrderedDict[int, tuple[str, int]] = OrderedDict()  # conv_id → (base, id_slot)，末尾＝最近使用
_CONV_SLOTS_MAX = 1024
_UTILITY_MIN_SLOTS = 4      # 引擎槽数达到这个数才给小调用挑无主槽；单槽 / 双槽 / 三槽引擎交给自动选
_FIRST_WARM_KV = 2000       # 首轮钉槽的「暖」门槛：KV 没到这个数的槽（冷槽 / 短提示词留下的）不钉，交给引擎自动选


async def pin_slot(conv_id: int | None, base: str, *, utility: bool = False) -> int:
    """这次请求该钉哪个槽（-1 ＝ 交给引擎自动选）。
    utility＝无会话的小调用：挑没被会话认领的槽里最靠后的那个（它忙就在引擎里排队——小调用之间自己串行，
    也别去冷槽从头预填 3000 token 的系统前缀）；全被认领就自动选。
    会话：已认领且仍是同一引擎、槽号仍在范围内 → 钉回自己的槽；换了引擎 → -1（旧映射留着，切回来还能用）；
    首轮 / 槽号越界作废后 → 钉「没被认领、空闲、KV 最长且 ≥ _FIRST_WARM_KV」的槽并立即认领，没有这样的槽
    （全冷 / 全被认领 / /slots 拿不到）→ -1，流正常结束后由 _adopt_slot 兜底认领。单槽 / 外联引擎恒为 -1。"""
    n = await slots_of(base)
    if n <= 1:
        return -1
    if utility:
        if n < _UTILITY_MIN_SLOTS:
            return -1
        taken = {s for b, s in _CONV_SLOTS.values() if b == base}
        free = [s["id"] for s in await _slots_info(base) or []
                if isinstance(s, dict) and isinstance(s.get("id"), int) and s["id"] not in taken]
        return max(free) if free else -1
    if not conv_id:
        return -1
    hit = _CONV_SLOTS.get(conv_id)
    if hit:
        if hit[0] != base:
            return -1                         # 换了引擎的旧映射留着：会话切回来还能用
        if hit[1] < n:
            _CONV_SLOTS.move_to_end(conv_id)
            return hit[1]
        _CONV_SLOTS.pop(conv_id, None)       # 同一引擎但槽号越界（重启后槽数变少）：旧映射作废，下面重新挑
    taken = {s for b, s in _CONV_SLOTS.values() if b == base}
    cands = [s for s in await _slots_info(base) or []
             if isinstance(s, dict) and isinstance(s.get("id"), int) and s["id"] < n
             and s["id"] not in taken and not s.get("is_processing")      # 正忙的槽不钉：钉了就得在它后面排队
             and isinstance(s.get("n_prompt_tokens"), int) and s["n_prompt_tokens"] >= _FIRST_WARM_KV]
    if not cands:
        return -1
    slot = max(cands, key=lambda s: s["n_prompt_tokens"])["id"]
    _CONV_SLOTS[conv_id] = (base, slot)
    _CONV_SLOTS.move_to_end(conv_id)
    while len(_CONV_SLOTS) > _CONV_SLOTS_MAX:
        _CONV_SLOTS.popitem(last=False)
    return slot


async def _adopt_slot(conv_id: int, base: str, tm: dict) -> None:
    """首轮自动选槽事后认领：tm＝本次调用流末帧的 timings。b12283 实测流一结束槽就回到空闲、
    n_prompt_tokens_processed / n_prompt_tokens_cache 清零，只剩 n_prompt_tokens＝该槽此刻的 KV 长度
    （＝cache_n + prompt_n + predicted_n − 1，三个请求验证过）和 id_task（全局递增的任务号）。
    就按这个长度到 /slots 里找槽，几个槽同长度（提示词完全一样的会话）取 id_task 最大的那个。
    对不上（紧接着又有请求复用了该槽、引擎重启、字段缺失）就放弃，下一轮仍是自动选、再认。
    别的会话已认领该槽（被引擎派去顶了它的 KV）则改记给本会话。"""
    n = await slots_of(base)
    if n <= 1:
        return
    try:
        expect = int(tm["cache_n"]) + int(tm["prompt_n"]) + int(tm["predicted_n"]) - 1
    except (KeyError, TypeError, ValueError):
        return
    cands = [s for s in await _slots_info(base) or []
             if isinstance(s, dict) and isinstance(s.get("id"), int) and s["id"] < n
             and not s.get("is_processing")            # 正在服务的槽：n_prompt_tokens 是新请求的提示词长度，不算
             and isinstance(s.get("n_prompt_tokens"), int) and abs(s["n_prompt_tokens"] - expect) <= 1]
    if not cands:
        return
    slot = max(cands, key=lambda s: s.get("id_task") or 0)["id"]
    for cid, (b, s) in list(_CONV_SLOTS.items()):
        if b == base and s == slot and cid != conv_id:
            del _CONV_SLOTS[cid]
    _CONV_SLOTS[conv_id] = (base, slot)
    _CONV_SLOTS.move_to_end(conv_id)
    while len(_CONV_SLOTS) > _CONV_SLOTS_MAX:
        _CONV_SLOTS.popitem(last=False)


def unpin_slot(conv_id: int | None, base: str) -> None:
    """端点出错（引擎重启 / 状态码错 / 超时）时撤掉这个会话在本引擎上的映射：缓存已不可信，下一轮重新认领。"""
    if conv_id and _CONV_SLOTS.get(conv_id, ("",))[0] == base:
        _CONV_SLOTS.pop(conv_id, None)
        _slots_n.pop(base, None)


async def busy(base: str) -> bool:
    """这个端点此刻还能不能塞进一个低优先级调用（追问建议）：有人在引擎里排队、或槽位已占满就叫忙。
    单槽引擎只要有一个人在用就叫忙——多排一个，后面来的人都要多等它一个；多槽引擎上一个人在用不算忙。"""
    if not base or not cfg._base_is_local(base):
        return False                       # 外联端点不限并发：别人在用不影响
    st = _engines.get(base)
    if not st or st["active"] <= 0:
        return False
    if await queued(base):
        return True
    n = await slots_of(base)
    return st["active"] >= (n or 1)


async def wait_idle(base: str, timeout: float) -> bool:
    """等这个端点空下来（最多 timeout 秒）；空了返回 True。"""
    end = time.monotonic() + timeout
    while await busy(base):
        if time.monotonic() >= end:
            return False
        await asyncio.sleep(0.5)
    return True


# D124 过度思考防线②：llama.cpp 本地思考模型（Qwen3-Thinking 类）会把
# <think>…</think> 混进 content（D105 实锤：思考 4000+ 字、简单题 8 分钟）。
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S)


def strip_think(content: str) -> tuple[str, int]:
    """净化思考混入：剥完整 <think> 块；未闭合 <think>（max_tokens 被思考耗尽、
    正文一字未出）按空答处理，交调用方重试/兜底接管。返回 (净化文本, 思考字数)。"""
    content = content or ""
    if "<think>" not in content:
        return content, 0
    n = sum(max(0, len(m) - len("<think></think>")) for m in _THINK_RE.findall(content))   # 只算思考正文，不含标签
    clean = _THINK_RE.sub("", content).strip()
    if "</think>" not in content:          # 只有开标签＝思考吞掉了全部预算
        return "", max(0, len(content) - len("<think>"))
    return clean, n


def build_chain(want: str = "", username: str = "") -> list[tuple]:
    """指定模型 → 条目 fallback → 账号默认；剔除未配置/离线阻断，返回可调用候选。"""
    chain, seen = [], set()
    for cand in (want or "", cfg.model_entry(want or "").get("fallback") or "",
                 cfg.user_default_model(username)):
        if cand and cand not in seen and cfg.llm_target(cand)[0]:
            chain.append((cand, *cfg.llm_target(cand), cfg.model_entry(cand)))
            seen.add(cand)
    return chain


def strong_chain(username: str = "") -> tuple[list[tuple], str, bool]:
    """自动强档（D71 用户拍板，D123 自 bid 转正共享）：注册表第一个 ≥strong 档
    （tier 标注优先，含 flagship）；无/离线被阻断 → 默认模型，降级事实随返回值
    全链路可见。返回 (chain, name, degraded)。"""
    strong = next((m["name"] for m in cfg.LLM_MODEL_ENTRIES
                   if m.get("type") == "chat" and m.get("enabled", True)
                   and cfg.tier_at_least(m["name"])
                   and cfg.llm_target(m["name"])[0]), None)
    want = strong or cfg.user_default_model(username) or cfg.LLM_MODEL
    chain = build_chain(want, username)
    if not chain:
        chain = build_chain("", username)          # 连默认都断时兜底全局链
    degraded = not (strong and chain and chain[0][0] == strong)
    return chain, (chain[0][0] if chain else want), degraded


def chain_for(username: str = "", model: str = "") -> tuple[list[tuple], str, bool]:
    """D125 指定模型优先（用户拍板：标书/科研工作台可选模型）：model 非空时校验
    该账号对话名单并构建链（指定即非降级）；空 = 自动强档（strong_chain 口径）。
    模型不可用/不可达抛 ValueError（调用方转 400/任务失败文案）。"""
    if model:
        if model not in cfg.user_model_names(username, "chat"):
            raise ValueError(f"模型 {model} 不可用（未开放或不属于对话类型）")
        chain = build_chain(model, username)
        if not chain:
            raise ValueError(f"模型 {model} 当前不可达")
        return chain, chain[0][0], False
    return strong_chain(username)


def _payload(name: str, entry: dict, messages: list, *, base: str = "", stream: bool,
             temperature: float, think: bool, max_tokens: int | None,
             tools: list | None = None, id_slot: int = -1) -> dict:
    body = {"model": name, "stream": stream, "temperature": temperature,
            # 推理模型思考段：GLM 等需要显式关；llama.cpp 忽略未知字段，安全
            "thinking": {"type": "enabled" if think else "disabled"},
            "max_tokens": int(max_tokens or entry.get("max_tokens") or DEFAULT_MAX_TOKENS),
            "messages": messages}
    if id_slot >= 0:
        # D145 会话粘槽：钉到平台分配的槽并显式复用该槽的前缀缓存（llama.cpp 两个字段都认，b12283 实测；
        # 只有本地 llama.cpp 引擎会分配到槽号，外联端点恒为 -1 不带）
        body["id_slot"] = id_slot
        body["cache_prompt"] = True
    if not think and base and cfg._base_is_local(base):
        # D124 过度思考防线①（预防）：think=False 的本地调用带 Qwen3 模板原生开关——
        # "thinking" 字段是 GLM 方言，llama.cpp 不认（本地恒不生效）；思考型变体
        # （30B-A3B-Thinking 类）接入后会把结构化管线的输出预算全部吃成思考。
        # chat_template_kwargs 由 llama.cpp --jinja 透传给模板（实测 8081 接受）。
        body["chat_template_kwargs"] = {"enable_thinking": False}
    if tools and base and (not cfg._base_is_local(base)
                           or (entry.get("tier") or "").strip().lower() in ("strong", "flagship")):
        # D66 工具编排：默认仅外联端点携带（OpenAI tools 兼容）；本地 llama-server
        # 未承诺忽略未知字段，tools/tool_choice 一律剥掉再发——D96 例外：管理员
        # 显式标注 strong/flagship 档的本地端点（如交付机 vLLM 旗舰）视同已背书
        # 工具兼容，携带（模型无关性口径 C：闸门跟档位走，不跟端点位置走）
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if stream:
        body["stream_options"] = {"include_usage": True}   # D47a：流末尾回 usage 帧
    return body


async def stream_chat(messages: list, chain: list[tuple], *, temperature: float = 0.2,
                      think: bool = True, stats: dict | None = None,
                      tools: list | None = None,
                      max_tokens: int | None = None,
                      conv_id: int | None = None, utility: bool = False) -> AsyncGenerator[tuple, None]:
    """流式对话：逐段 yield ('delta', text) / ('think', text)。

    stats（可选 dict）回填 {'model': 实际服务模型, 'usage': 端点回执}；
    连接失败在未出内容且还有候选时自动降级，否则抛出由调用方兜底。
    tools（可选 OpenAI 工具表）：模型决定调用时，流末尾额外 yield
    ('tool', [{id, name, arguments}])——片段按 index 归并，arguments 拼接。
    max_tokens（可选）：输出上限，不给用注册表里的（D137：本地小窗口引擎由调用方按剩余空间收紧）。
    D137 另回填：'calls'（每次端点调用的计时）、'timings'（引擎自报的预填 / 生成耗时）、
    'finish_reason'（length＝被输出上限截断）。
    conv_id（可选，D145）：会话请求续轮钉回自己认领的槽（首轮仍自动选、流结束后认领，见 pin_slot /
    _adopt_slot）；utility＝无会话的小调用，走没被会话认领的槽、不碰会话槽。两者都不给＝交给引擎自动选槽。
    """
    stats = stats if stats is not None else {}
    got = False
    plan = [(c, 1) for c in chain]           # (候选, 这个候选的第几次尝试)
    retried: set[str] = set()
    errs: list[Exception] = []     # 这一轮逐个候选的失败（随最终异常带给调用方判原因，见 _note_errors）
    pos = 0                        # D147：定义在循环外——此前每次尝试都重置，最后只剩末次失败
    while pos < len(plan):
        (name, base, key, entry), attempt = plan[pos]
        pos += 1
        last = pos == len(plan)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        _tc: dict[int, dict] = {}      # 工具调用片段归并（index → id/name/arguments）
        _tm: dict = {}                 # 本候选流末帧的 timings（D145 认领用；不从 stats 取，避免拿到上一轮的）
        # D147：先钉槽再登记在途。pin_slot 里的 await 不在 try/finally 保护内，取消（客户端断开 /
        # 上层超时）恰好落在查 /slots 上时 _track_end 不会执行——登记在它之前，计数永久 +1，
        # 单槽引擎累计到排队上限后对新请求恒 429
        _pin = await pin_slot(conv_id, base, utility=utility)
        _tr = _track_begin(base)
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, verify=await _verify_ctx()) as cli:
                async with cli.stream("POST", f"{base}/chat/completions",
                                      headers=headers,
                                      json=_payload(name, entry, messages, base=base,
                                                  stream=True,
                                                  temperature=temperature, think=think,
                                                  max_tokens=max_tokens, tools=tools,
                                                  id_slot=_pin)) as resp:
                    # D75：状态码先判——非 2xx（401 密钥失效/404 模型名错/5xx）时流里
                    # 读不到 data 行，此前会“成功但零内容”且不降级（complete 有
                    # raise_for_status，流式漏了；D69「连通≠可用」的流式盲区）
                    if resp.status_code != 200:
                        _err = httpx.HTTPStatusError(
                            f"HTTP {resp.status_code}", request=resp.request,
                            response=resp)
                        try:               # 带上端点回的错误正文开头：调用方据此区分「上下文超限」等原因
                            _err.hint = (await resp.aread()).decode("utf-8", "replace")[:200]  # type: ignore[attr-defined]
                        except Exception:
                            _err.hint = ""  # type: ignore[attr-defined]
                        raise _err from None
                    async for line in resp.aiter_lines():
                        _track_byte(_tr)
                        if not line.startswith("data: ") or line[6:] == "[DONE]":
                            continue
                        try:
                            js = json.loads(line[6:])
                        except json.JSONDecodeError:
                            continue
                        _note_frame(js, stats)
                        if isinstance(js.get("timings"), dict):
                            _tm = js["timings"]
                        ch = (js.get("choices") or [])
                        if not ch:                       # 末尾 usage 帧（空 choices）
                            if isinstance(js.get("usage"), dict):
                                stats["usage"] = js["usage"]
                            continue
                        delta = ch[0].get("delta") or {}
                        if delta.get("content"):
                            got = True
                            stats["model"] = name
                            if _tr["first"] is None:
                                _tr["first"] = time.monotonic()
                            yield ("delta", delta["content"])
                        elif delta.get("reasoning_content") or delta.get("reasoning"):
                            # 推理模型思考段：透传给前端做「思考中」动效，不并入答案
                            got = True
                            stats["model"] = name
                            if _tr["first"] is None:
                                _tr["first"] = time.monotonic()
                            yield ("think", delta.get("reasoning_content")
                                   or delta.get("reasoning"))
                        for tc in delta.get("tool_calls") or []:
                            got = True
                            stats["model"] = name
                            slot = _tc.setdefault(tc.get("index") or 0,
                                                  {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]
                    if _tc:      # 本轮流结束仍无正文而模型要调工具：交调用方执行后回填续流
                        yield ("tool", [{"id": t["id"] or f"call_{ix}",
                                         "name": t["name"], "arguments": t["arguments"]}
                                        for ix, t in sorted(_tc.items())])
            if conv_id and _pin < 0 and not utility:
                await _adopt_slot(conv_id, base, _tm)     # D145：自动选槽的首轮流正常结束 → 认领该槽
            return
        except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError,
                httpx.RemoteProtocolError) as e:
            errs.append(e)
            if not got:
                unpin_slot(conv_id, base)       # D145：没出字就失败，这个槽的缓存不可信，下一轮重新分配
            if got:
                _note_errors(e, errs)
                raise                          # 已出内容：交上层兜底
            # D137：快速失败类（连不上 / 对端断开 / 5xx）同一端点先重试一次——引擎重启的那几百毫秒、
            # 上游瞬断不该让整轮对话报错。读超时不重试：那是「忙」，再等一遍只是把等待翻倍
            if RETRY_FAST and _fast_transient(e) and name not in retried:
                retried.add(name)
                plan.insert(pos, ((name, base, key, entry), 2))     # 紧接着重试，排在换备用候选之前
                await asyncio.sleep(_RETRY_PAUSE)
                continue
            if last:
                _note_errors(e, errs)
                raise                          # 已是最后一个：交上层兜底
            # 降级提示：作为独立事件透传，不计入回答正文（与旧实现口径一致）。
            # D75：HTTPStatusError 一并降级——密钥失效/模型名错该换下一个候选，
            # 而不是静默空回答（状态检查在出内容之前，got 必为 False）
            # 生产补充：首个字节前的读超时（远端模型经隧道排队时常见）与连接中断同样降级
            yield ("switch", f"[端点 {name} {_why(e)}，自动切换备用模型]")
        finally:
            _track_end(_tr)
            _note_call(_tr, stats, name, attempt)


async def complete(messages: list, chain: list[tuple], *, temperature: float = 0.2,
                      think: bool = False, max_tokens: int | None = None,
                      stats: dict | None = None, tools: list | None = None,
                      conv_id: int | None = None, utility: bool = False) -> str:
    """一次调用返回回答全文（逐链尝试；连接失败降级，全败抛异常）。
    底层按流式接收（D133）：非流式一次请求要等整篇生成完才返回，慢引擎上的长文稿必超
    180 秒读超时——标书草案每章约 3000 字，CPU 推理 8–15 字/秒时需要 200–350 秒（隔离实例
    实测 4 次草案 4 次「失败：ReadTimeout」）。流式下超时只管两个数据块之间的空档，生成多久
    都不断；对调用方仍是「一次调用、拿全文」，参数与返回值不变，usage 照常回填。
    tools（可选）：与主对话同一工具表——只为让渲染出的提示词前缀逐 token 一致以
    命中推理端提示词缓存（D128 追问建议续写请求）；模型若转而调用工具，content
    为空由调用方兜底。
    D137：快速失败类错误（连不上 / 对端断开 / 5xx）同一端点先重试一次；读超时直接换下一候选。
    conv_id / utility（可选，D145）：与 stream_chat 同义——会话钉回自己的槽；无会话的小调用走工具槽。"""
    stats = stats if stats is not None else {}
    last_err: Exception | None = None
    plan = [(c, 1) for c in chain]
    retried: set[str] = set()
    errs: list[Exception] = []     # D147：逐个候选的失败（循环外，见 stream_chat）
    pos = 0
    while pos < len(plan):
        (name, base, key, entry), attempt = plan[pos]
        pos += 1
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        parts: list[str] = []
        reasoning = 0
        _tm: dict = {}             # 本候选流末帧的 timings（D145 认领用）
        _pin = await pin_slot(conv_id, base, utility=utility)   # D147：先钉槽再登记（同 stream_chat）
        _tr = _track_begin(base)
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, verify=await _verify_ctx()) as cli:
                async with cli.stream("POST", f"{base}/chat/completions", headers=headers,
                                      json=_payload(name, entry, messages, base=base,
                                                    stream=True,
                                                    temperature=temperature, think=think,
                                                    max_tokens=max_tokens, tools=tools,
                                                    id_slot=_pin)) as resp:
                    # D75：状态码先判——非 2xx 时流里读不到数据行（与 stream_chat 同口径）
                    if resp.status_code != 200:
                        _err = httpx.HTTPStatusError(
                            f"HTTP {resp.status_code}", request=resp.request,
                            response=resp)
                        try:               # 带上端点回的错误正文开头：调用方据此区分「上下文超限」等原因
                            _err.hint = (await resp.aread()).decode("utf-8", "replace")[:200]  # type: ignore[attr-defined]
                        except Exception:
                            _err.hint = ""  # type: ignore[attr-defined]
                        raise _err from None
                    async for line in resp.aiter_lines():
                        _track_byte(_tr)
                        if not line.startswith("data: ") or line[6:] == "[DONE]":
                            continue
                        try:
                            js = json.loads(line[6:])
                        except json.JSONDecodeError:
                            continue
                        _note_frame(js, stats)
                        if isinstance(js.get("timings"), dict):
                            _tm = js["timings"]
                        if isinstance(js.get("usage"), dict):      # 末尾 usage 帧（stream_options）
                            stats["usage"] = js["usage"]
                        for ch in js.get("choices") or []:
                            delta = ch.get("delta") or {}
                            if delta.get("content"):
                                parts.append(delta["content"])
                            elif delta.get("reasoning_content") or delta.get("reasoning"):
                                reasoning += len(delta.get("reasoning_content")
                                                 or delta.get("reasoning"))
            stats["model"] = name
            # D124 过度思考防线②+④（净化+观测）：思考混入 content 时剥块、思考量写 stats
            # （调用方可入审计/用量）；思考吞光预算 → 空答，走调用方重试/兜底
            # （research _llm_json 重试、jieti 正则兜底）。
            clean, think_chars = strip_think("".join(parts))
            if think_chars or reasoning:
                stats["think_chars"] = think_chars or reasoning
            if conv_id and _pin < 0 and not utility:
                await _adopt_slot(conv_id, base, _tm)     # D145：自动选槽的流正常结束 → 认领该槽
            return clean
        except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError,
                httpx.RemoteProtocolError) as e:
            # D125：读超时也入降级集（httpx.ReadTimeout 的 str() 常为空串——曾把
            # 科研任务失败原因吞成「失败：」；超时换下一候选而非整任务报废）
            # 补：HTTP 错误（401 密钥失效/404 模型名错/5xx）同样换下一候选——流式路径
            # 早已如此，非流式此前直接抛出，起草/蒸馏/定时任务/科研/标书这些结构化
            # 管线遇首选端点故障即整任务失败
            last_err = e
            errs.append(e)                     # D147：此前从未追加——complete 路径的 e.errors 恒为空
            unpin_slot(conv_id, base)           # D145：没出字就失败，这个槽的缓存不可信，下一轮重新分配
            if RETRY_FAST and _fast_transient(e) and name not in retried:
                retried.add(name)
                plan.insert(pos, ((name, base, key, entry), 2))     # 紧接着重试，排在换备用候选之前
                await asyncio.sleep(_RETRY_PAUSE)
            continue
        finally:
            _track_end(_tr)
            _note_call(_tr, stats, name, attempt)
    if last_err is not None:
        _note_errors(last_err, errs)
    raise last_err or RuntimeError("没有可用的模型端点")


# ---------- 生成/视觉类模型出口（D81 能力面板接真）：同为本模块唯一出口 ----------

def type_chain(kind: str, want: str = "", username: str = "") -> list[tuple]:
    """按模型类型（vision/image_gen/video_gen）构建调用候选链：指定模型 → 该类型
    账号可用的第一个；结构与 build_chain 一致 [(name, base, key, entry)]。空=未注册。"""
    names = cfg.user_model_names(username, kind)
    if not names:
        return []
    order = ([want] if want in names else []) + [n for n in names if n != want]
    out = []
    for n in order:
        base, key = cfg.llm_target(n)
        if base:
            out.append((n, base, key, cfg.model_entry(n)))
    return out


async def gen_image(model: str, prompt: str, username: str = "",
                    size: str = "512x512", timeout: float = 300.0) -> tuple[str, bytes]:
    """文生图：OpenAI 兼容 POST {base}/images/generations（b64_json 优先，url 回退）。
    返回 (实际服务模型, PNG 字节)；端点全不可用抛最后一个异常。"""
    chain = type_chain("image_gen", model, username)
    if not chain:
        raise RuntimeError("模型服务未注册可用的图像生成（image_gen）端点")
    last: Exception | None = None
    for name, base, key, entry in chain:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=8),
                                         verify=await _verify_ctx()) as cli:
                r = await cli.post(f"{base}/images/generations", headers=headers,
                                   json={"model": name, "prompt": prompt[:2000],
                                         "size": size, "n": 1,
                                         "response_format": "b64_json"})
                r.raise_for_status()
                item = ((r.json() or {}).get("data") or [{}])[0]
                if item.get("b64_json"):
                    import base64 as _b64
                    return name, _b64.b64decode(item["b64_json"])
                if item.get("url"):
                    r2 = await cli.get(item["url"])
                    r2.raise_for_status()
                    return name, r2.content
                raise RuntimeError("端点未返回图像数据（b64_json/url 均空）")
        except (httpx.ConnectError, httpx.ConnectTimeout,
                httpx.HTTPStatusError, RuntimeError) as e:
            last = e
            continue
    raise last or RuntimeError("image_gen 端点全部不可用")


async def gen_video(model: str, prompt: str, workflow: dict, username: str = "",
                    timeout: float = 1800.0, poll: float = 2.0) -> tuple[str, bytes]:
    """视频生成：ComfyUI 原生 API 协议子集（/prompt 提交 → /history/{id} 轮询 →
    /view 取产物）。workflow 由调用方组装（gen.py 的 Wan 模板）；适配其它
    渲染后端时改协议层只动本函数。返回 (实际服务模型, 视频字节)。"""
    import asyncio as _aio
    import time as _time
    chain = type_chain("video_gen", model, username)
    if not chain:
        raise RuntimeError("模型服务未注册可用的视频生成（video_gen）端点")
    last: Exception | None = None
    for name, base, key, entry in chain:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=8),
                                         verify=await _verify_ctx()) as cli:
                r = await cli.post(f"{base}/prompt", headers=headers,
                                   json={"prompt": workflow})
                r.raise_for_status()
                pid = (r.json() or {}).get("prompt_id")
                if not pid:
                    raise RuntimeError("端点未返回 prompt_id")
                t0 = _time.monotonic()
                while _time.monotonic() - t0 < timeout:
                    await _aio.sleep(poll)
                    h = await cli.get(f"{base}/history/{pid}", headers=headers)
                    h.raise_for_status()
                    his = (h.json() or {}).get(pid) or {}
                    st = his.get("status") or {}
                    if st.get("status_str") == "error":
                        raise RuntimeError("渲染节点报错（查看渲染服务端日志）")
                    if st.get("completed"):
                        for out in (his.get("outputs") or {}).values():
                            files = (out.get("images") or []) + (out.get("gifs") or []) \
                                    + (out.get("videos") or [])
                            for f in files:
                                if not f.get("filename"):
                                    continue
                                v = await cli.get(f"{base}/view", headers=headers,
                                                  params={"filename": f["filename"],
                                                          "subfolder": f.get("subfolder", ""),
                                                          "type": f.get("type", "output")})
                                v.raise_for_status()
                                return name, v.content
                        raise RuntimeError("渲染完成但未找到产物文件")
                raise RuntimeError(f"渲染超时（>{timeout:g}s）")
        except (httpx.ConnectError, httpx.ConnectTimeout,
                httpx.HTTPStatusError, RuntimeError) as e:
            last = e
            continue
    raise last or RuntimeError("video_gen 端点全部不可用")


async def vision_describe(model: str, image_path: str, instruction: str,
                          username: str = "", stats: dict | None = None) -> str:
    """图转文（D81）：本地图片 → 视觉模型富提取（OpenAI 兼容 image_url 消息）。
    返回空串 = 无可用 vision 端点或调用失败，调用方回落 rapidocr（D33 路径不动）。"""
    import asyncio as _aio
    import base64 as _b64
    import mimetypes as _mime
    chain = type_chain("vision", model, username)
    if not chain:
        return ""
    try:
        data = await _aio.to_thread(open, image_path, "rb")
        raw = await _aio.to_thread(data.read)
        await _aio.to_thread(data.close)
        # D134：送图前先整理成认得了的位图（透明底压成白底、EXIF 方向转正——与 OCR 用的是
        # 同一份整理）；认不出（超尺寸上限、损坏）就原图照送，交给引擎
        from .formats import images as _img
        blob = await _aio.to_thread(_img.ocr_ready, raw) or raw
        b64 = _b64.b64encode(blob).decode()
        mime = ("image/png" if blob[:4] == b"\x89PNG" else
                "image/jpeg" if blob[:3] == b"\xff\xd8\xff" else
                _mime.guess_type(image_path)[0] or "image/png")
        msgs = [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            {"type": "text", "text": instruction}]}]
        return await complete(msgs, chain, temperature=0.2, think=False,
                              max_tokens=600, stats=stats)
    except Exception:
        return ""
