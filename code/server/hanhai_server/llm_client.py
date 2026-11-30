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
import json
import re
from collections.abc import AsyncGenerator

import httpx

from . import config as cfg

DEFAULT_MAX_TOKENS = 4096
_TIMEOUT = httpx.Timeout(180, connect=8)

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
             tools: list | None = None) -> dict:
    body = {"model": name, "stream": stream, "temperature": temperature,
            # 推理模型思考段：GLM 等需要显式关；llama.cpp 忽略未知字段，安全
            "thinking": {"type": "enabled" if think else "disabled"},
            "max_tokens": int(max_tokens or entry.get("max_tokens") or DEFAULT_MAX_TOKENS),
            "messages": messages}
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
                      tools: list | None = None) -> AsyncGenerator[tuple, None]:
    """流式对话：逐段 yield ('delta', text) / ('think', text)。

    stats（可选 dict）回填 {'model': 实际服务模型, 'usage': 端点回执}；
    连接失败在未出内容且还有候选时自动降级，否则抛出由调用方兜底。
    tools（可选 OpenAI 工具表）：模型决定调用时，流末尾额外 yield
    ('tool', [{id, name, arguments}])——片段按 index 归并，arguments 拼接。
    """
    stats = stats if stats is not None else {}
    got = False
    for i, (name, base, key, entry) in enumerate(chain):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        _tc: dict[int, dict] = {}      # 工具调用片段归并（index → id/name/arguments）
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as cli:
                async with cli.stream("POST", f"{base}/chat/completions",
                                      headers=headers,
                    json=_payload(name, entry, messages, base=base,
                                                  stream=True,
                                                  temperature=temperature, think=think,
                                                  max_tokens=None, tools=tools)) as resp:
                    # D75：状态码先判——非 2xx（401 密钥失效/404 模型名错/5xx）时流里
                    # 读不到 data 行，此前会“成功但零内容”且不降级（complete 有
                    # raise_for_status，流式漏了；D69「连通≠可用」的流式盲区）
                    if resp.status_code != 200:
                        raise httpx.HTTPStatusError(
                            f"HTTP {resp.status_code}", request=resp.request,
                            response=resp)
                    async for line in resp.aiter_lines():
                        if not line.startswith("data: ") or line[6:] == "[DONE]":
                            continue
                        try:
                            js = json.loads(line[6:])
                        except json.JSONDecodeError:
                            continue
                        ch = (js.get("choices") or [])
                        if not ch:                       # 末尾 usage 帧（空 choices）
                            if isinstance(js.get("usage"), dict):
                                stats["usage"] = js["usage"]
                            continue
                        delta = ch[0].get("delta") or {}
                        if delta.get("content"):
                            got = True
                            stats["model"] = name
                            yield ("delta", delta["content"])
                        elif delta.get("reasoning_content") or delta.get("reasoning"):
                            # 推理模型思考段：透传给前端做「思考中」动效，不并入答案
                            got = True
                            stats["model"] = name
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
                return
        except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError,
                httpx.RemoteProtocolError) as e:
            if got or i == len(chain) - 1:
                raise                          # 已出内容/已是最后一个：交上层兜底
            # 降级提示：作为独立事件透传，不计入回答正文（与旧实现口径一致）。
            # D75：HTTPStatusError 一并降级——密钥失效/模型名错该换下一个候选，
            # 而不是静默空回答（状态检查在出内容之前，got 必为 False）
            # 生产补充：首个字节前的读超时（远端模型经隧道排队时常见）与连接中断同样降级
            why = (f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError)
                   else "响应超时" if isinstance(e, httpx.TimeoutException) else "连接中断")
            yield ("switch", f"[端点 {name} {why}，自动切换备用模型]")


async def complete(messages: list, chain: list[tuple], *, temperature: float = 0.2,
                    think: bool = False, max_tokens: int | None = None,
                    stats: dict | None = None, tools: list | None = None) -> str:
    """一次调用返回回答全文（逐链尝试；连接失败降级，全败抛异常）。
    底层按流式接收（D133）：非流式一次请求要等整篇生成完才返回，慢引擎上的长文稿必超
    180 秒读超时——标书草案每章约 3000 字，CPU 推理 8–15 字/秒时需要 200–350 秒（隔离实例
    实测 4 次草案 4 次「失败：ReadTimeout」）。流式下超时只管两个数据块之间的空档，生成多久
    都不断；对调用方仍是「一次调用、拿全文」，参数与返回值不变，usage 照常回填。
    tools（可选）：与主对话同一工具表——只为让渲染出的提示词前缀逐 token 一致以
    命中推理端提示词缓存（D128 追问建议续写请求）；模型若转而调用工具，content
    为空由调用方兜底。"""
    stats = stats if stats is not None else {}
    last_err: Exception | None = None
    for i, (name, base, key, entry) in enumerate(chain):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        parts: list[str] = []
        reasoning = 0
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as cli:
                async with cli.stream("POST", f"{base}/chat/completions", headers=headers,
                                      json=_payload(name, entry, messages, base=base,
                                                    stream=True,
                                                    temperature=temperature, think=think,
                                                    max_tokens=max_tokens, tools=tools)) as resp:
                    # D75：状态码先判——非 2xx 时流里读不到数据行（与 stream_chat 同口径）
                    if resp.status_code != 200:
                        raise httpx.HTTPStatusError(
                            f"HTTP {resp.status_code}", request=resp.request,
                            response=resp)
                    async for line in resp.aiter_lines():
                        if not line.startswith("data: ") or line[6:] == "[DONE]":
                            continue
                        try:
                            js = json.loads(line[6:])
                        except json.JSONDecodeError:
                            continue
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
            return clean
        except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError,
                httpx.RemoteProtocolError) as e:
            # D125：读超时也入降级集（httpx.ReadTimeout 的 str() 常为空串——曾把
            # 科研任务失败原因吞成「失败：」；超时换下一候选而非整任务报废）
            # 补：HTTP 错误（401 密钥失效/404 模型名错/5xx）同样换下一候选——流式路径
            # 早已如此，非流式此前直接抛出，起草/蒸馏/定时任务/科研/标书这些结构化
            # 管线遇首选端点故障即整任务失败
            last_err = e
            continue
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
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=8)) as cli:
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
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=8)) as cli:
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
