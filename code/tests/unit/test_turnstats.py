# -*- coding: utf-8 -*-
"""D137 引擎调用观测（llm_client）与轮次观测（turnstats）。

评测报告 2.1：此前服务端没有任何记录能回答「时间花在哪」——这里钉住：
- 每次端点调用回填计时（首字节 / 引擎自报预填 / 排队＝首字节−预填）、timings、finish_reason；
- 在途 / 等待首字节计数在调用开始、首字节、结束时各加减一次（异常与取消路径也归零）；
- 快速失败（连不上 / 5xx）同一端点先重试一次；读超时不重试；全败后照旧切换备用候选；
- turnstats 的在途数、结束原因计数、空答率、首字分位数与记录字段。"""
import asyncio
import collections
import json

import httpx
import pytest
from conftest import run_async

from hanhai_server import llm_client as L
from hanhai_server import turnstats as ts

REAL_CLIENT = httpx.AsyncClient
A = ("a", "http://127.0.0.1:9101/v1", "", {"max_tokens": 512})
B = ("b", "http://127.0.0.1:9102/v1", "", {"max_tokens": 512})
MSG = [{"role": "user", "content": "嗨"}]


def sse(*frames):
    out = "".join("data: " + json.dumps(f, ensure_ascii=False) + "\n\n" for f in frames)
    return out.encode() + b"data: [DONE]\n\n"


def chunk(text=None, finish=None):
    return {"choices": [{"index": 0, "delta": {"content": text} if text is not None else {},
                         "finish_reason": finish}]}


USAGE = {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 3},
         "timings": {"prompt_n": 120, "prompt_ms": 900.0, "predicted_n": 3, "predicted_ms": 600.0}}
OK_STREAM = sse(chunk("你"), chunk("好"), chunk(finish="length"), USAGE)


def use(monkeypatch, handler, slots=1):
    """把 llm_client 里 new 出来的 httpx.AsyncClient 换成走 MockTransport 的；计数清零；引擎按单槽算。"""
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(L.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=transport, **kw))
    monkeypatch.setattr(L, "_RETRY_PAUSE", 0)
    monkeypatch.setattr(L, "_engines", {})
    monkeypatch.setattr(L, "_calls", {"active": 0, "waiting": 0})

    async def fake_slots(base):
        return slots

    monkeypatch.setattr(L, "slots_of", fake_slots)


async def collect(agen):
    return [x async for x in agen]


def stream(stats=None, chain=(A,), **kw):
    return L.stream_chat(MSG, list(chain), think=False, stats=stats if stats is not None else {}, **kw)


# ---------- 单次调用的计时回填 ----------

def test_stream_call_reports_timing_and_truncation(monkeypatch):
    def handler(request):
        assert json.loads(request.content)["max_tokens"] == 77      # 调用方收紧的输出上限原样送到端点
        return httpx.Response(200, content=OK_STREAM)

    use(monkeypatch, handler)
    stats = {}
    assert run_async(collect(stream(stats, max_tokens=77))) == [("delta", "你"), ("delta", "好")]
    call = stats["calls"][0]
    assert call["model"] == "a" and call["attempt"] == 1 and call["prefill_ms"] == 900
    assert call["ttfb_ms"] >= 0 and call["queue_ms"] == 0            # 预填 900ms 远大于首字节：没有排队
    assert stats["finish_reason"] == "length" and stats["timings"]["prompt_n"] == 120
    assert stats["decode_ms"] == 600 and stats["decoded_n"] == 3 and stats["usage"]["prompt_tokens"] == 120
    assert L.engine_load() == {"active": 0, "waiting": 0, "engines": {}}   # 调用结束计数归零


def test_queue_is_time_to_first_byte_minus_prefill(monkeypatch):
    def handler(request):
        return httpx.Response(200, content=sse(
            chunk("好"), {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                         "timings": {"prompt_n": 5, "prompt_ms": 1, "predicted_n": 1, "predicted_ms": 5}}))

    use(monkeypatch, handler)
    stats = {}
    run_async(collect(stream(stats)))
    call = stats["calls"][0]
    # 预填只占 1ms：首字节等待里扣掉它就是「排队」，不会为负（本机往返不到 1ms 时两数都是 0）
    assert call["queue_ms"] == max(0, call["ttfb_ms"] - 1) and call["prefill_ms"] == 1


def test_engine_without_timings_leaves_queue_unknown(monkeypatch):
    use(monkeypatch, lambda r: httpx.Response(200, content=sse(
        chunk("好"), chunk(finish="stop"), {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})))
    stats = {}
    run_async(collect(stream(stats)))
    assert stats["calls"][0]["queue_ms"] is None and stats["calls"][0]["prefill_ms"] is None
    assert stats["finish_reason"] == "stop" and "timings" not in stats


# ---------- 在途 / 排队计数 ----------

def test_waiting_counts_calls_without_first_byte(monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        started.set()                      # 请求已发出、引擎还没回首字节
        await release.wait()
        return httpx.Response(200, content=OK_STREAM)

    use(monkeypatch, handler)

    async def scenario():
        agen = stream()
        first = asyncio.ensure_future(agen.__anext__())
        await started.wait()
        assert L.engine_load() == {"active": 1, "waiting": 1, "engines": {A[1]: {"active": 1, "waiting": 1}}}
        assert L.waiting_for(A[1]) == 1 and await L.busy(A[1]) is True
        release.set()
        assert [await first] + [x async for x in agen] == [("delta", "你"), ("delta", "好")]
        assert L.waiting_for(A[1]) == 0 and await L.busy(A[1]) is False

    run_async(scenario())


def test_counts_return_to_zero_on_error_and_on_cancel(monkeypatch):
    def refused(request):
        raise httpx.ConnectError("refused")

    use(monkeypatch, refused)
    with pytest.raises(httpx.ConnectError):
        run_async(collect(stream()))
    assert L.engine_load() == {"active": 0, "waiting": 0, "engines": {}}

    started = asyncio.Event()

    async def never(request):
        started.set()
        await asyncio.sleep(3600)

    use(monkeypatch, never)

    async def scenario():
        agen = stream()
        step = asyncio.ensure_future(agen.__anext__())
        await started.wait()
        assert L.engine_load()["waiting"] == 1
        step.cancel()                                  # 客户端断开：外层把正在等的这一步取消
        with pytest.raises(asyncio.CancelledError):
            await step
        await agen.aclose()
        await asyncio.sleep(0)
        assert L.engine_load() == {"active": 0, "waiting": 0, "engines": {}}

    run_async(scenario())


def test_busy_is_about_other_calls_and_ignores_external_endpoints(monkeypatch):
    use(monkeypatch, lambda r: httpx.Response(200))
    assert run_async(L.busy(A[1])) is False                 # 没人在用
    tr = L._track_begin(A[1])
    L._track_byte(tr)
    assert run_async(L.busy(A[1])) is True                  # 单槽引擎：已有一个在生成
    assert run_async(L.wait_idle(A[1], 0.05)) is False
    L._track_end(tr)
    assert run_async(L.wait_idle(A[1], 0.05)) is True
    ext = L._track_begin("https://example.com/v4")
    assert run_async(L.busy("https://example.com/v4")) is False   # 外联不限并发
    L._track_end(ext)
    assert L.engine_load()["engines"] == {}


def test_queue_depth_is_calls_beyond_the_slots(monkeypatch):
    """排队数 = 在途调用数 − 槽数：单槽引擎上第一个占着槽不算排队；八槽引擎要第九个才算。"""
    use(monkeypatch, lambda r: httpx.Response(200))
    ids = []
    for _ in range(3):
        tr = L._track_begin(A[1])
        L._track_byte(tr)                                      # 都已拿到首字节（在出字）
        ids.append(tr)
    assert run_async(L.queued(A[1])) == 2 and run_async(L.busy(A[1])) is True      # 单槽：3 个在途，2 个排队
    for tr in ids:
        L._track_end(tr)

    async def eight(base):
        return 8

    monkeypatch.setattr(L, "slots_of", eight)
    ids = [L._track_begin(A[1]) for _ in range(8)]
    assert run_async(L.queued(A[1])) == 0 and run_async(L.busy(A[1])) is True      # 八个刚好占满：不排队，但已满
    for tr in ids:
        L._track_byte(tr)
    assert run_async(L.busy(A[1])) is True                                       # 八个都在出字：槽满，追问建议不让进
    ids.append(L._track_begin(A[1]))
    assert run_async(L.queued(A[1])) == 1                                       # 第九个在引擎里排队
    for tr in ids[:7]:
        L._track_end(tr)
    assert run_async(L.queued(A[1])) == 0 and run_async(L.busy(A[1])) is False    # 只剩两个在出字：不忙
    for tr in ids[7:]:
        L._track_end(tr)
    ext = L._track_begin("https://example.com/v4")
    assert run_async(L.queued("https://example.com/v4")) == 0                   # 外联：没有「我们这边排队」
    L._track_end(ext)


# ---------- 快速失败重试一次；超时不重试；全败切换 ----------

def test_fast_failure_is_retried_once_on_the_same_endpoint(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, content=OK_STREAM)

    use(monkeypatch, handler)
    stats = {}
    assert run_async(collect(stream(stats))) == [("delta", "你"), ("delta", "好")]
    assert len(calls) == 2 and [c["attempt"] for c in stats["calls"]] == [1, 2] and stats["model"] == "a"


def test_read_timeout_is_not_retried_on_a_busy_endpoint(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("slow")

    use(monkeypatch, handler)
    with pytest.raises(httpx.ReadTimeout):
        run_async(collect(stream()))
    assert len(calls) == 1                       # 再等一遍只是把等待翻倍


def test_all_candidates_fail_fast_then_last_raises_after_one_retry(monkeypatch):
    hits = []

    def handler(request):
        hits.append(request.url.port)
        raise httpx.ConnectError("refused")

    use(monkeypatch, handler)
    with pytest.raises(httpx.ConnectError):
        run_async(collect(stream(chain=(A, B))))
    assert hits == [9101, 9101, 9102, 9102]      # 各重试一次


def test_dead_endpoint_switches_to_fallback_with_notice(monkeypatch):
    def handler(request):
        if request.url.port == 9101:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, content=OK_STREAM)

    use(monkeypatch, handler)
    stats = {}
    out = run_async(collect(stream(stats, chain=(A, B))))
    assert out[0] == ("switch", "[端点 a 连接中断，自动切换备用模型]")
    assert [k for k, _ in out[1:]] == ["delta", "delta"] and stats["model"] == "b"


def test_context_overflow_is_reported_with_the_endpoint_hint(monkeypatch):
    use(monkeypatch, lambda r: httpx.Response(
        400, content='{"error":{"message":"the request exceeds the available context size"}}'))
    with pytest.raises(httpx.HTTPStatusError) as ei:
        run_async(collect(stream()))
    assert "context size" in ei.value.hint


def test_complete_reports_timing_and_retries_fast_failure(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, content=OK_STREAM)

    use(monkeypatch, handler)
    stats = {}
    assert run_async(L.complete(MSG, [A], max_tokens=9, stats=stats)) == "你好"
    assert len(calls) == 2 and [c["attempt"] for c in stats["calls"]] == [1, 2]
    assert stats["decode_ms"] == 600 and L.engine_load()["active"] == 0


# ---------- turnstats ----------

@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(ts, "_inflight", 0)
    monkeypatch.setattr(ts, "_finish", collections.Counter())
    monkeypatch.setattr(ts, "_recent", collections.deque(maxlen=500))
    monkeypatch.setattr(ts, "_ttft", collections.deque(maxlen=300))
    monkeypatch.setattr(ts, "_tps", collections.deque(maxlen=300))


def test_turnstats_counts_finishes_and_empty_rate(fresh):
    assert ts.inflight_now() == 0
    t1 = ts.begin("zhang", 7, False)
    t2 = ts.begin("lisi", 8, True)
    assert ts.inflight_now() == 2
    t1.t_retr, t1.t_first = t1.t0 + 0.2, t1.t0 + 1.5
    t1.queue_ms, t1.prefill_ms, t1.decode_ms, t1.prompt_n, t1.predicted_n = 300, 700, 2000, 800, 40
    rec = ts.end(t1)
    assert rec["finish"] == "completed" and rec["retrieval_ms"] == 200 and rec["ttft_ms"] == 1500
    assert rec["queue_ms"] == 300 and rec["other_ms"] == 0 and "text" not in rec and rec["user"] == "zhang"
    t2.finish = "empty"
    ts.end(t2)
    t3 = ts.begin("wang")
    t3.finish = "cancelled"
    ts.end(t3)
    assert ts.inflight_now() == 0
    snap = ts.snapshot(recent=10)
    assert snap["finished"] == {"completed": 1, "empty": 1, "cancelled": 1}
    assert snap["empty_rate"] == 0.5                       # 调过模型的 2 轮里 1 轮空输出
    assert snap["ttft_ms"] == {"n": 1, "p50": 1500, "p95": 1500, "max": 1500}
    assert snap["decode_tps"] == {"n": 1, "p50": 20.0} and len(snap["recent"]) == 3
    assert ts.snapshot(recent=0)["recent"] == []           # 摘要不要明细
    ts.end(ts.begin("x"), keep=False)                      # 流没开始的请求：只减在途数，不落记录
    assert ts.snapshot()["finished"] == {"completed": 1, "empty": 1, "cancelled": 1}


def test_turnstats_percentiles():
    assert ts._pct(list(range(1, 101)), 50) == 50 and ts._pct(list(range(1, 101)), 95) == 95
    assert ts._pct([], 50) is None and ts._pct([7], 95) == 7 and ts._pct([5, 1, 9, 3], 50) == 3
