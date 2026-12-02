# -*- coding: utf-8 -*-
"""对话强档工具轮的收尾兜底（D133）：免工具收尾轮不是文字就不外发；两轮无文字用确定性说明收尾。

背景（隔离实例 4B，d42 F13 两次复现）：检索结果送达后模型不再写正文，免工具的收尾轮里又回了
一个工具调用——此前被当成正文事件发给前端，落库只剩「（生成中断，无内容）」。"""
import asyncio
import json

import pytest

from hanhai_server.routers import chat


def _stub_stream(events):
    async def fake(msgs, chain, **kw):
        assert kw.get("tools") is None, "收尾轮不得带工具表"
        for kind, txt in events:
            yield kind, txt
    return fake


def test_final_round_keeps_text_and_holds_back_tool_calls(monkeypatch):
    monkeypatch.setattr(chat, "stream_chat", _stub_stream([
        ("think", "思考"), ("delta", "已有"), ("tool", [{"id": "c9", "name": "gen_doc", "arguments": "{}"}]),
        ("delta", "结论"), ("switch", "已切换备用模型")]))
    seen: dict = {}
    out = asyncio.run(_collect(chat._text_round([], [], False, 0.2, {}, seen)))
    assert [k for k, _t in out] == ["think", "delta", "delta", "switch"]     # 工具调用不在外发之列
    assert seen["tools"][0]["name"] == "gen_doc"                              # 但交给了调用方


async def _collect(agen):
    return [item async for item in agen]


def test_no_answer_text_is_honest_and_shows_what_was_found():
    text = chat._no_answer_text(
        {"k": {"doc_title": "量子物理实验安全与操作规程", "page_no": 1, "content": "所有实验人员必须接受安全培训"}},
        ["list_kbs", "kb_search", "kb_search", "kb_search"])
    assert "已检索知识库 3 次" in text and "未能生成回答" in text and "重新生成" in text
    assert "《量子物理实验安全与操作规程》段1" in text                              # 命中的内容如实带出
    assert chat._no_answer_text({}, ["list_kbs"]).count("\n") == 0                  # 没命中就只有一句说明


@pytest.mark.parametrize("exc, expected", [(TimeoutError(""), "TimeoutError"), (RuntimeError("x "), "RuntimeError: x")])
def test_interruption_reason_never_blank(exc, expected):
    """流中断原因的类型与描述拼法：描述为空串时只留类型名（落库与日志用）。"""
    reason = (f"{type(exc).__name__}: {str(exc).strip()}" if str(exc).strip() else type(exc).__name__)[:100]
    assert reason == expected


def _tool_round(msgs_sizes):
    base = [{"role": "system", "content": "系" * 1000}, {"role": "user", "content": "问" * 200}]
    msgs = list(base)
    for n in msgs_sizes:
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{n}"}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{n}", "content": "条" * n})
    return base, msgs


def test_fit_tool_msgs_trims_oldest_results_first_and_never_below_floor():
    """工具轮上下文瘦身——只作单轮请求失败后的兜底（主路径见下一个用例的入院检查）。"""
    _, msgs = _tool_round([2400, 2400, 2400])
    before = [m.get("content") for m in msgs]
    assert chat._fit_tool_msgs(msgs, chat._msgs_tokens(msgs)) is False        # 没超预算：原样
    assert [m.get("content") for m in msgs] == before
    budget = chat._msgs_tokens(msgs) - 1                                       # 只超 1 个 token：只动最旧的一条
    assert chat._fit_tool_msgs(msgs, budget) is True
    assert chat._msgs_tokens(msgs) <= budget
    assert len(msgs[3]["content"]) < 2400 and msgs[3]["content"].endswith(chat._CUT_NOTE)
    assert msgs[5]["content"] == before[5] and msgs[7]["content"] == before[7]  # 较新的两条原样
    assert msgs[0]["content"] == before[0] and len(msgs) == 8                    # 非工具消息不动、条数不变
    tight = chat._CTX_BUDGET_TOKENS - 4500                                     # 预算很紧
    assert chat._fit_tool_msgs(msgs, tight) is True
    sizes = [len(m["content"]) for m in msgs if m["role"] == "tool"]
    assert all(chat._TOOL_KEEP_MIN <= s <= chat._TOOL_KEEP_MIN + len(chat._CUT_NOTE) for s in sizes[:2])
    assert sizes[2] > sizes[1]                                                  # 最近一条最后才动
    assert chat._msgs_tokens(msgs) <= tight
    assert msgs[3]["content"].count(chat._CUT_NOTE) == 1                        # 重复截短不留多份标注
    assert chat._fit_tool_msgs([{"role": "user", "content": "问"}], 1) is False  # 没有工具结果：无事可做


def test_admit_tool_result_trims_only_the_new_result_and_never_touches_old_messages():
    """工具结果入院检查（d42 F13：4B 每槽 8192，3 次 kb_search 后超限 400）。
    新结果放不下就只截它自己的开头——不回头改旧消息（改了引擎的前缀缓存就整段失效，
    实测每轮要重填两分多钟）；一点都放不下就回「已满」提示，且算一次失败。"""
    record = json.dumps([{"doc_title": "量子物理实验安全与操作规程", "page_no": 1, "score": 0.19,
                          "text": "所有实验人员必须接受量子物理实验安全培训，并通过考核后方可进入实验区。" * 90}],
                       ensure_ascii=False)
    n = chat._mixed_tokens(record)
    assert n > 1500                                                           # 样本要够大：一次 kb_search 约 1744 token
    assert chat._admit_tool_result(record, n) is record                      # 放得下：原样（同一个对象）
    admitted = chat._admit_tool_result(record, 1200)
    assert admitted is not record and admitted.endswith(chat._ADMIT_NOTE)
    assert admitted.startswith(record[:200]) and len(admitted) < len(record)  # 只留开头
    assert chat._mixed_tokens(admitted) <= 1200 + chat._mixed_tokens(chat._ADMIT_NOTE)   # 不超出剩余空间（标注除外）
    full = chat._admit_tool_result(record, chat._ADMIT_MIN)
    assert '"error"' in full and "不要再调用工具" in full and len(full) < 200          # 已满：明确提示、很短
    assert chat._admit_tool_result("ok", chat._ADMIT_MIN) == "ok"                       # 很短的结果照常放行
    # 入院检查不改任何已有消息（它根本不接收消息列表）；兜底用的瘦身才改，且只改工具消息
    base, msgs = _tool_round([2400])
    snapshot = [dict(m) for m in msgs]
    assert chat._admit_tool_result(record, 10) == full
    assert msgs == snapshot


def test_declares_named_missing_only_for_the_named_thing():
    """自动出稿的闸（d42 F14 实测原文）：模型开头明说「找不到名为“X”的……」→ 不自动出稿。
    只认点名的对象找不到；正经起草的诚实开头、正文中段提到、没有「找不到」的说法，都不算。"""
    hit = "根据现有知识库内容，无法直接找到名为“zzqqxxvv规程文件”的具体制度或规程。但通过检索发现，与之最相关的文件是……"
    assert chat._declares_named_missing(hit) is True
    assert chat._declares_named_missing("知识库中没有名为《差旅费管理办法》的文件。" * 3) is True
    for miss in ("库内未对设备维护作专门规定，现参考相关条款起草如下：\n\n一、总则",     # 诚实开头，不是找不到点名对象
                 "以下内容依据名为《量子物理实验安全与操作规程》的文件起草：",              # 提到「名为」但没说找不到
                 "一、总则\n" + "正文。" * 200 + "\n无法直接找到名为“X”的文件。"):          # 只看开头 400 字
        assert chat._declares_named_missing(miss) is False, miss[:20]
    assert chat._declares_named_missing("") is False


def test_context_budget_follows_the_engine_slot_size():
    """上下文预算按引擎每槽实际大小定：4B（每槽 8192）与拿不到槽位大小时仍是 7000——与改之前
    完全一致；单槽 30B（32768）放宽并封顶 24000。只对回环地址的本地引擎查 /slots。"""
    f = chat._ctx_budget_for
    assert f(0) == 7000 and f(8192) == 7000 and f(4096) == 7000
    assert f(16384) == 16384 - 1192
    assert f(32768) == 24000 and f(131072) == 24000
    assert chat._slots_url("http://127.0.0.1:8081/v1") == "http://127.0.0.1:8081/slots"
    assert chat._slots_url("http://127.0.0.1:8081/v1/") == "http://127.0.0.1:8081/slots"
    assert chat._slots_url("http://localhost:18091") == "http://localhost:18091/slots"
    assert chat._is_loopback("http://127.0.0.1:8081/v1") and chat._is_loopback("http://[::1]:8081")
    for ext in ("https://open.bigmodel.cn/api/coding/paas/v4", "http://10.101.1.15:18091/v1", "", None):
        assert chat._is_loopback(ext) is False, ext          # 外联 / 内网其它机器：不去查，按固定预算


def test_context_budget_for_external_models():
    """D149：外联模型不按本地 4B 的 7000 管——按注册表 context_len 减同一余量、封顶 32000；
    本地引擎的口径不变。提示文案不再写「本地模型单槽容量有限」，并要求模型不把容量限制转述给用户。"""
    f = chat._ctx_budget_for
    assert f(0, local=False, ctx_tokens=32768) == 32768 - 1192
    assert f(0, local=False, ctx_tokens=131072) == chat._CTX_BUDGET_EXT == 32000
    assert f(0, local=False, ctx_tokens=16000) == 16000 - 1192
    assert f(0, local=False, ctx_tokens=0) == chat._CTX_BUDGET_TOKENS      # 窗口没填也不比本地基线小
    assert f(32768, local=True, ctx_tokens=32768) == 24000                 # 本地大槽位照旧
    assert "本地模型单槽" not in chat._FULL_NOTICE and "不要向用户提及" in chat._FULL_NOTICE
    assert "本地模型单槽" not in chat._ADMIT_NOTE and "不要再调用工具" in chat._FULL_NOTICE


def test_model_ctx_uses_registry_window_for_external_models():
    """外联模型不查 /slots：窗口取注册表 context_len，没填按 32768；local 标 False。"""
    async def go(entry):
        return await chat._model_ctx([("m", "https://api.example.com/v4", "", entry)])
    assert asyncio.run(go({})) == (chat._DEFAULT_CTX, False)
    assert asyncio.run(go({"context_len": 200000})) == (200000, False)
    assert asyncio.run(chat._model_ctx([])) == (chat._DEFAULT_CTX, False)


def test_slot_ctx_lookup_is_cached_and_never_raises():
    """对本地引擎查 /slots：取各槽最大值并缓存；拿不到（非 llama.cpp、超时）返回 0，不抛。"""
    import httpx

    def run(responses):
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return responses.pop(0)

        transport = httpx.MockTransport(handler)
        real = httpx.AsyncClient
        httpx.AsyncClient = lambda **kw: real(transport=transport, **kw)
        chat._slot_ctx_cache.clear()
        try:
            a = asyncio.run(chat._slot_ctx("http://127.0.0.1:8081/v1"))
            b = asyncio.run(chat._slot_ctx("http://127.0.0.1:8081/v1"))      # 第二次走缓存
            ext = asyncio.run(chat._slot_ctx("https://example.com/v1"))     # 外联：不发请求
        finally:
            httpx.AsyncClient = real
            chat._slot_ctx_cache.clear()
        return a, b, ext, calls

    ok = httpx.Response(200, json=[{"id": 0, "n_ctx": 8192}, {"id": 1, "n_ctx": 8192}, {"id": 2, "n_ctx": 8192}])
    a, b, ext, calls = run([ok])
    assert (a, b, ext) == (8192, 8192, 0) and calls == ["http://127.0.0.1:8081/slots"]
    a, b, ext, calls = run([httpx.Response(404, json={"error": "no"})])
    assert (a, b, ext) == (0, 0, 0) and len(calls) == 1


def test_mixed_tokens_estimate_matches_measured_tokenization():
    """估算口径对照实测（8081 的 Qwen3-4B 用 /tokenize 量的，2026-11-26）：JSON 为主的工具表样本
    0.425 token/字、中文正文样本 0.52 token/字。允许 ±20%：只要不再像「字符数 × 0.75」那样把
    工具表高估近一倍。"""
    schema = ('{"type": "function", "function": {"name": "kb_search", "description": "'
              + "检索知识库，返回最相关的段落" * 8 + '", "parameters": {"type": "object", "properties": '
              '{"query": {"type": "string", "description": "检索词"}}}}}') * 4
    prose = "所有实验人员必须接受量子物理实验安全培训，并通过考核后方可进入实验区。培训内容包括但不限于：" * 12
    for text, measured in ((schema, 0.425), (prose, 0.52)):      # measured = 实测 token / 字
        est = chat._mixed_tokens(text) / len(text)
        assert measured * 0.8 <= est <= measured * 1.2, (round(est, 3), measured)
    assert chat._mixed_tokens("") == 0
    # 「字符数 × 0.75」在工具表样本上高估 76%——这就是不能拿计量口径定工具轮预算的原因
    assert chat._mixed_tokens(schema) < len(schema) * 0.75 * 0.8
