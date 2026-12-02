"""D145 会话粘槽（C2，llm_client）。

改动说明 C2 验收口径：同一会话稳定同槽、续轮首 token 下降；无会话的小调用不碰会话槽。这里钉住：
- 请求体：只有钉到槽（id_slot ≥ 0）才带 id_slot + cache_prompt=true，否则与原来逐字节一致；
- pin_slot：会话已认领 → 钉回；换引擎 → 自动选、映射留着；槽号越界 → 作废映射后按首轮重挑；单槽 / 外联 → -1；
  首轮 → 钉「没被认领、空闲、KV 最长且 ≥ _FIRST_WARM_KV」的槽并立即认领（忙槽 / 冷槽不钉），没有 → -1；
  小调用 → 挑没被会话认领的槽里最靠后的（忙就在它那儿排队），全被认领 → 自动选；
- _adopt_slot：按流末帧 timings 算出该槽 KV 长度（cache_n+prompt_n+predicted_n−1，容忍 ±1），到 /slots 找
  n_prompt_tokens 相符的空闲槽，几个相符取 id_task 最大的（刚完成的）；对不上 / 缺字段 / 槽正忙 → 不记；
  别的会话占着该槽 → 改记给本会话；映射条数封顶（LRU）；
- stream_chat / complete：首轮就带 id_slot；没有可钉的暖无主槽 → 首轮不带 id_slot、流结束后认领；续轮带 id_slot；
  没出字就出错 → 撤映射；
- slots_of：/slots 条数按地址缓存，unpin 后重取。"""
import asyncio
import json
from collections import OrderedDict

import httpx
import pytest
from conftest import run_async

from hanhai_server import llm_client as L

REAL_CLIENT = httpx.AsyncClient
BASE = "http://127.0.0.1:9101/v1"
OTHER = "http://127.0.0.1:9102/v1"
EXT = "https://api.example.com/v1"
A = ("a", BASE, "", {"max_tokens": 512})
MSG = [{"role": "user", "content": "嗨"}]


def sse(*frames):
    out = "".join("data: " + json.dumps(f, ensure_ascii=False) + "\n\n" for f in frames)
    return out.encode() + b"data: [DONE]\n\n"


def chunk(text=None, finish=None):
    return {"choices": [{"index": 0, "delta": {"content": text} if text is not None else {},
                         "finish_reason": finish}]}


def slot(i, processing=False, kv=0, task=0):
    """/slots 的空闲槽：processed / cache 已清零，只剩 KV 长度 n_prompt_tokens 和任务号 id_task。"""
    return {"id": i, "id_task": task, "is_processing": processing, "n_ctx": 8192,
            "n_prompt_tokens": kv, "n_prompt_tokens_processed": 0, "n_prompt_tokens_cache": 0}


# 某会话首轮刚服务完：预填 336、命中 3115、生成 70 → 该槽 KV 长度 3115+336+70-1 = 3520、任务号最新
TM = {"cache_n": 3115, "prompt_n": 336, "predicted_n": 70, "prompt_ms": 1.0, "predicted_ms": 5.0}
KV = 3520
OLD_KV = [3821, 3639, 445, 12, 614, 2233, 4178, 15]      # 别的请求留下的旧 KV 长度（任务号都更早）


def hot(slot_id, n=8):
    infos = [slot(i, kv=OLD_KV[i], task=40000 + i) for i in range(n)]
    infos[slot_id] = slot(slot_id, kv=KV, task=54044)
    return infos


SLOTS8 = hot(0)
USAGE_ADOPT = {"choices": [], "usage": {"prompt_tokens": 3451, "completion_tokens": 70}, "timings": TM}


def fresh(monkeypatch):
    monkeypatch.setattr(L, "_CONV_SLOTS", OrderedDict())
    monkeypatch.setattr(L, "_slots_n", {})
    monkeypatch.setattr(L, "_engines", {})
    monkeypatch.setattr(L, "_calls", {"active": 0, "waiting": 0})
    monkeypatch.setattr(L, "_RETRY_PAUSE", 0)


def use(monkeypatch, handler, slots=8):
    """httpx.AsyncClient 走 MockTransport（GET /slots 也由 handler 答）；槽数固定。"""
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(L.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=transport, **kw))
    fresh(monkeypatch)

    async def fake_slots(base):
        return slots

    monkeypatch.setattr(L, "slots_of", fake_slots)


def fake_engine(monkeypatch, n, infos):
    async def _n(base):
        return n

    async def _i(base):
        return infos

    monkeypatch.setattr(L, "slots_of", _n)
    monkeypatch.setattr(L, "_slots_info", _i)
    fresh(monkeypatch)


async def collect(agen):
    return [x async for x in agen]


def stream(stats=None, chain=(A,), **kw):
    return L.stream_chat(MSG, list(chain), think=False, stats=stats if stats is not None else {}, **kw)


# ---------- 请求体 ----------

def test_payload_carries_slot_only_when_pinned():
    entry = {"max_tokens": 512}
    free = L._payload("a", entry, MSG, base=BASE, stream=True, temperature=0.2, think=False, max_tokens=None)
    pinned = L._payload("a", entry, MSG, base=BASE, stream=True, temperature=0.2, think=False, max_tokens=None,
                        id_slot=3)
    assert "id_slot" not in free and "cache_prompt" not in free
    assert pinned["id_slot"] == 3 and pinned["cache_prompt"] is True
    assert {k: v for k, v in pinned.items() if k not in ("id_slot", "cache_prompt")} == free


# ---------- pin_slot ----------

def test_session_pins_its_claimed_slot_and_stale_claims_are_dropped(monkeypatch):
    fake_engine(monkeypatch, 8, SLOTS8)
    L._CONV_SLOTS[1] = (BASE, 2)
    L._CONV_SLOTS[2] = (BASE, 5)
    assert run_async(L.pin_slot(1, BASE)) == 2
    assert list(L._CONV_SLOTS) == [2, 1]                       # 刚用的挪到末尾（最近使用）
    L._CONV_SLOTS[3] = (OTHER, 1)                               # 换了引擎：这边的槽没认领过 → 自动选，映射留着
    assert run_async(L.pin_slot(3, BASE)) == -1 and L._CONV_SLOTS[3] == (OTHER, 1)
    L._CONV_SLOTS[4] = (BASE, 9)                                # 引擎重启后槽数变了：旧映射作废，按首轮重新挑
    assert run_async(L.pin_slot(4, BASE)) == 6 and L._CONV_SLOTS[4] == (BASE, 6)   # 无主暖槽里 KV 最长的是 6
    assert run_async(L.pin_slot(None, BASE)) == -1              # 没给会话：自动选
    assert run_async(L.pin_slot(1, OTHER)) == -1                # 别的引擎上没认领过：自动选，原映射留着
    assert L._CONV_SLOTS[1] == (BASE, 2)


def test_first_turn_pins_the_warmest_unclaimed_idle_slot(monkeypatch):
    infos = [dict(s) for s in SLOTS8]                           # KV：0→3520 1→3639 2→614 3→445 4→12 5→2233 6→4178 7→15
    infos[6]["is_processing"] = True                            # 最暖的槽 6 正忙：不钉它（钉了就得排在它后面）
    fake_engine(monkeypatch, 8, infos)
    assert run_async(L.pin_slot(7, BASE)) == 1                  # 剩下最暖的无主空闲槽是 1
    assert L._CONV_SLOTS[7] == (BASE, 1)                        # 映射立即建立（流结束不再靠计数认领）
    L._CONV_SLOTS[8], L._CONV_SLOTS[9] = (BASE, 0), (BASE, 1)
    assert run_async(L.pin_slot(10, BASE)) == 5                 # 0 / 1 被认领、6 在忙 → 5（2233 ≥ 2000 也算暖）
    infos[6]["is_processing"] = False
    L._CONV_SLOTS[12] = (BASE, 6)
    assert run_async(L.pin_slot(11, BASE)) == -1 and 11 not in L._CONV_SLOTS   # 暖槽全被认领：交给自动选
    fake_engine(monkeypatch, 8, [slot(0, kv=1999), slot(1, kv=L._FIRST_WARM_KV)])
    assert run_async(L.pin_slot(20, BASE)) == 1                 # 门槛含等号：刚好 2000 算暖
    fake_engine(monkeypatch, 8, [slot(0, kv=1999)])
    assert run_async(L.pin_slot(21, BASE)) == -1                # 全是冷槽：不钉
    fake_engine(monkeypatch, 4, SLOTS8)
    assert run_async(L.pin_slot(22, BASE)) == 1                 # 槽数变少后 /slots 里多出来的条目（id ≥ n）不算
    fake_engine(monkeypatch, 8, None)                           # /slots 拿不到：不钉
    assert run_async(L.pin_slot(23, BASE)) == -1 and 23 not in L._CONV_SLOTS


def test_first_turn_pin_is_capped_by_lru(monkeypatch):
    monkeypatch.setattr(L, "_CONV_SLOTS_MAX", 2)
    fake_engine(monkeypatch, 8, SLOTS8)
    L._CONV_SLOTS[1], L._CONV_SLOTS[2] = (BASE, 0), (BASE, 1)
    assert run_async(L.pin_slot(3, BASE)) == 6
    assert list(L._CONV_SLOTS) == [2, 3]                        # 1 最久没来：被挤掉


def test_single_slot_and_external_engines_are_never_pinned(monkeypatch):
    fake_engine(monkeypatch, 1, [slot(0)])
    L._CONV_SLOTS[1] = (BASE, 0)
    assert run_async(L.pin_slot(1, BASE)) == -1 and run_async(L.pin_slot(1, BASE, utility=True)) == -1
    fake_engine(monkeypatch, 0, None)                           # 外联端点：slots_of 恒 0
    assert run_async(L.pin_slot(1, EXT)) == -1 and run_async(L.pin_slot(1, EXT, utility=True)) == -1


def test_utility_calls_take_the_highest_unclaimed_slot(monkeypatch):
    infos = [dict(s) for s in SLOTS8]
    infos[7]["is_processing"] = True
    fake_engine(monkeypatch, 8, infos)
    L._CONV_SLOTS[1] = (BASE, 6)
    assert run_async(L.pin_slot(None, BASE, utility=True)) == 7     # 7 在忙也去它那儿排队，不去冷槽 5
    L._CONV_SLOTS[2] = (BASE, 7)
    assert run_async(L.pin_slot(None, BASE, utility=True)) == 5     # 7 被会话认领了：退到最靠后的无主槽
    for cid in range(10, 16):
        L._CONV_SLOTS[cid] = (BASE, cid - 10)
    assert run_async(L.pin_slot(None, BASE, utility=True)) == -1    # 全被认领：交给引擎自动选


def test_utility_on_small_engines_or_unreachable_engine_goes_auto(monkeypatch):
    fake_engine(monkeypatch, 3, [slot(0), slot(1), slot(2)])
    assert run_async(L.pin_slot(None, BASE, utility=True)) == -1
    fake_engine(monkeypatch, 8, None)                                # /slots 拿不到
    assert run_async(L.pin_slot(None, BASE, utility=True)) == -1


# ---------- _adopt_slot ----------

def test_adopt_matches_kv_length_and_takes_over_the_slot(monkeypatch):
    fake_engine(monkeypatch, 8, SLOTS8)
    L._CONV_SLOTS[9] = (BASE, 0)                                     # 9 原来住槽 0（被引擎派去顶了）
    run_async(L._adopt_slot(7, BASE, TM))
    assert L._CONV_SLOTS[7] == (BASE, 0) and 9 not in L._CONV_SLOTS
    run_async(L._adopt_slot(8, BASE, {"cache_n": 3115, "prompt_n": 336, "predicted_n": 100}))   # 长度不对：不认
    run_async(L._adopt_slot(8, BASE, {"cache_n": 3115, "prompt_n": 336}))                      # 没报 predicted_n：不认
    run_async(L._adopt_slot(8, BASE, {}))
    assert 8 not in L._CONV_SLOTS
    run_async(L._adopt_slot(8, OTHER, TM))                                                     # 别的引擎：各认各的
    assert L._CONV_SLOTS[8] == (OTHER, 0) and L._CONV_SLOTS[7] == (BASE, 0)


def test_adopt_tolerates_off_by_one_and_breaks_ties_by_task_id(monkeypatch):
    infos = hot(0)
    infos[3] = slot(3, kv=KV + 1, task=54100)                   # 长度差 1 也算（ EOS 之类多一个 token）
    fake_engine(monkeypatch, 8, infos)
    run_async(L._adopt_slot(1, BASE, TM))
    assert L._CONV_SLOTS[1] == (BASE, 3)                        # 同长度取任务号最大的（刚完成的）
    infos[3] = slot(3, kv=KV + 2, task=54200)                   # 差 2 就不算了
    run_async(L._adopt_slot(2, BASE, TM))
    assert L._CONV_SLOTS[2] == (BASE, 0)
    infos[0] = slot(0, processing=True, kv=KV, task=54044)     # 正被别的请求用着：不认（下一轮再说）
    run_async(L._adopt_slot(5, BASE, TM))
    assert 5 not in L._CONV_SLOTS


def test_adopt_is_capped_by_lru(monkeypatch):
    monkeypatch.setattr(L, "_CONV_SLOTS_MAX", 2)
    fake_engine(monkeypatch, 8, hot(2))
    L._CONV_SLOTS[1], L._CONV_SLOTS[2] = (BASE, 0), (BASE, 1)
    run_async(L.pin_slot(1, BASE))                                   # 1 刚用过：2 是最久没来的
    run_async(L._adopt_slot(3, BASE, TM))                            # 认到槽 2
    assert L._CONV_SLOTS[3] == (BASE, 2) and list(L._CONV_SLOTS) == [1, 3]


def test_single_slot_engine_is_not_adopted(monkeypatch):
    calls = []

    async def _i(base):
        calls.append(base)
        return [slot(0)]

    async def _n(base):
        return 1

    monkeypatch.setattr(L, "slots_of", _n)
    monkeypatch.setattr(L, "_slots_info", _i)
    fresh(monkeypatch)
    run_async(L._adopt_slot(7, BASE, {"prompt_n": 336, "cache_n": 3115}))
    assert not calls and not L._CONV_SLOTS


def test_unpin_drops_claim_and_slot_cache_only_on_that_engine(monkeypatch):
    fresh(monkeypatch)
    L._CONV_SLOTS[5] = (BASE, 2)
    L._slots_n[BASE] = (0.0, 8)
    L.unpin_slot(5, OTHER)
    assert L._CONV_SLOTS[5] == (BASE, 2) and BASE in L._slots_n
    L.unpin_slot(5, BASE)
    assert 5 not in L._CONV_SLOTS and BASE not in L._slots_n
    L.unpin_slot(None, BASE)                                         # 没有会话：什么都不动


# ---------- slots_of：/slots 条数按地址缓存 ----------

def test_slots_of_caches_per_address_and_refetches_after_unpin(monkeypatch):
    n = [8]
    monkeypatch.setattr(L.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[slot(i) for i in range(n[0])])), **kw))
    fresh(monkeypatch)
    assert run_async(L.slots_of(BASE)) == 8
    n[0] = 4
    assert run_async(L.slots_of(BASE)) == 8                          # 还在缓存有效期内
    L._CONV_SLOTS[5] = (BASE, 0)
    L.unpin_slot(5, BASE)
    assert run_async(L.slots_of(BASE)) == 4                          # 引擎出错后重取
    assert run_async(L.slots_of(EXT)) == 0                           # 外联端点不查


# ---------- stream_chat / complete 全流程 ----------

def test_first_turn_pins_the_warmest_unclaimed_slot_and_next_turn_pins_it(monkeypatch):
    bodies = []

    def handler(request):
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json=SLOTS8)
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=sse(chunk("你"), chunk(finish="stop"), USAGE_ADOPT))

    use(monkeypatch, handler, slots=8)
    stats = {}
    assert run_async(collect(stream(stats, conv_id=7))) == [("delta", "你")]
    assert bodies[0]["id_slot"] == 6 and bodies[0]["cache_prompt"] is True   # 首轮：直接钉无主暖槽里 KV 最长的 6
    assert L._CONV_SLOTS[7] == (BASE, 6)                                   # 映射在发请求前就建好
    run_async(collect(stream({}, conv_id=7)))
    assert bodies[1]["id_slot"] == 6 and bodies[1]["cache_prompt"] is True
    run_async(collect(stream({}, conv_id=7, utility=True)))                # 小调用不碰已认领的槽 6
    assert bodies[2]["id_slot"] == 7
    run_async(collect(stream({}, conv_id=None)))                           # 没给会话 / 不是小调用：原行为
    assert "id_slot" not in bodies[3]


def test_complete_pins_from_first_turn(monkeypatch):
    bodies = []

    def handler(request):
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json=SLOTS8)
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=sse(chunk("你"), chunk(finish="stop"), USAGE_ADOPT))

    use(monkeypatch, handler, slots=8)
    assert run_async(L.complete(MSG, [A], conv_id=7)) == "你"
    assert L._CONV_SLOTS[7] == (BASE, 6) and bodies[0]["id_slot"] == 6
    run_async(L.complete(MSG, [A], conv_id=7))
    assert bodies[1]["id_slot"] == 6 and bodies[1]["cache_prompt"] is True


def test_first_turn_without_warm_unclaimed_slot_goes_auto_then_adopts(monkeypatch):
    """全是冷槽 / 暖槽全被认领：首轮不带 id_slot 交给引擎自动选，流结束后按 KV 长度认领（可顶掉原主）。"""
    bodies, seen = [], []
    cold = [slot(i) for i in range(8)]

    def handler(request):
        if request.url.path.endswith("/slots"):
            seen.append(1)
            return httpx.Response(200, json=cold if len(seen) == 1 else SLOTS8)  # 钉槽前全冷；流结束后槽 0 留着本次的 KV
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=sse(chunk("你"), chunk(finish="stop"), USAGE_ADOPT))

    use(monkeypatch, handler, slots=8)
    L._CONV_SLOTS[9] = (BASE, 0)                                           # 9 原来住槽 0（被引擎派去顶了）
    run_async(collect(stream({}, conv_id=7)))
    assert len(seen) == 2 and "id_slot" not in bodies[0]                   # 钉槽前查过一次（全冷 → 不钉）、认领时又查一次
    assert L._CONV_SLOTS[7] == (BASE, 0) and 9 not in L._CONV_SLOTS
    seen.clear()
    run_async(collect(stream({}, conv_id=11)))                             # 钉槽前仍全冷 → 又走自动；引擎把它派到了 7 刚认领的槽 0
    assert len(seen) == 2 and "id_slot" not in bodies[1]
    assert L._CONV_SLOTS[11] == (BASE, 0) and 7 not in L._CONV_SLOTS      # 认领到槽 0：原主 7 被顶掉（兜底路径的局限）


def test_adoption_gives_up_when_counts_do_not_match(monkeypatch):
    def handler(request):
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json=[slot(i) for i in range(8)])   # 紧接着有请求复用了槽
        return httpx.Response(200, content=sse(chunk("你"), chunk(finish="stop"), USAGE_ADOPT))

    use(monkeypatch, handler, slots=8)
    run_async(collect(stream({}, conv_id=7)))
    assert not L._CONV_SLOTS


def test_error_before_output_drops_the_claim(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("down")

    use(monkeypatch, handler, slots=8)
    L._CONV_SLOTS[7] = (BASE, 0)
    with pytest.raises(httpx.ConnectError):
        run_async(collect(stream({}, conv_id=7)))
    assert 7 not in L._CONV_SLOTS
    L._CONV_SLOTS[7] = (BASE, 0)
    with pytest.raises(httpx.ConnectError):
        run_async(L.complete(MSG, [A], conv_id=7))
    assert 7 not in L._CONV_SLOTS


# ---------- D147：在途计数不泄漏 / 逐个候选的失败原因 ----------

def test_cancel_during_slot_lookup_does_not_leak_inflight(monkeypatch):
    """D147：pin_slot 的 await（查 /slots）在 try/finally 之外——登记必须在它之后。此前先 _track_begin()
    再 await pin_slot()，取消恰好落在查槽上时 _track_end 不执行，在途数永久 +1（单槽引擎累计到排队上限
    即对新请求恒 429）。"""
    async def handler(request):
        if request.url.path.endswith("/slots"):
            await asyncio.sleep(5)               # 卡在查槽这一步
            return httpx.Response(200, json=hot(6), request=request)
        return httpx.Response(200, content=sse(chunk("好"), USAGE_ADOPT), request=request)

    async def scenario():
        use(monkeypatch, handler, slots=8)
        t = asyncio.ensure_future(collect(stream({}, conv_id=91)))
        await asyncio.sleep(0.3)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
        assert L._calls == {"active": 0, "waiting": 0} and L._engines == {}

    run_async(scenario())


def test_cancel_during_main_request_leaves_no_inflight(monkeypatch):
    """对照：取消落在主请求上（try 之内）本来就归零。"""
    async def handler(request):
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json=hot(6), request=request)
        await asyncio.sleep(5)
        return httpx.Response(200, content=sse(chunk("好"), USAGE_ADOPT), request=request)

    async def scenario():
        use(monkeypatch, handler, slots=8)
        t = asyncio.ensure_future(collect(stream({}, conv_id=92)))
        await asyncio.sleep(0.3)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
        assert L._calls == {"active": 0, "waiting": 0}

    run_async(scenario())


def test_errors_list_carries_every_candidate_failure(monkeypatch):
    """D147：最终异常上的 e.errors 要带上逐个候选的失败——此前 errs 每次尝试都重置、complete() 从未追加，
    chat._classify_err 看不到首选端点的「上下文超限」，把原因报成了「连接失败」。"""
    from hanhai_server.routers import chat as C

    def handler(request):
        if request.url.port == 9101:             # 首选：上下文超限 400
            return httpx.Response(400, json={"error": {"message": "the request exceeds the available context size"}},
                                  request=request)
        raise httpx.ConnectError("refused", request=request)      # 备用：连不上（快速失败类 → 同端点重试一次）

    use(monkeypatch, handler, slots=8)
    two = [("m1", BASE, "", {}), ("m2", OTHER, "", {})]
    kinds = ["HTTPStatusError", "ConnectError", "ConnectError"]
    with pytest.raises(httpx.ConnectError) as ei:
        run_async(collect(stream({}, chain=two)))
    assert [type(x).__name__ for x in ei.value.errors] == kinds
    assert C._classify_err(ei.value)[0] == "CONTEXT_OVERFLOW"
    with pytest.raises(httpx.ConnectError) as ei2:
        run_async(L.complete(MSG, two, think=False))
    assert [type(x).__name__ for x in ei2.value.errors] == kinds
    assert C._classify_err(ei2.value)[0] == "CONTEXT_OVERFLOW"
    assert L._calls == {"active": 0, "waiting": 0}
