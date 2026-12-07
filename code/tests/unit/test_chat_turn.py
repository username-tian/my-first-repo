# -*- coding: utf-8 -*-
"""对话轮次的结束状态机、等待期心跳、有界排队与系统时间（D137，评测报告 2.1 / 2.2 / 4.1 / 4.2）。

进程内走完整的接口链路（鉴权 → 对话流 → 落库 / 审计），只把「模型」换成脚本：此前这些分支只能靠
真引擎偶发复现（线上 2270 条回答里 52 条是「（生成中断…」占位，事后分不清原因）。钉住：
- 正常轮：meta（在途 / 排队）→ … → saved → answered → stats（分段计时）→ done；审计带结束原因与计时；
- 空输出：同一模型先重试一次（不带工具、关思考）；仍为空 → error(EMPTY_OUTPUT)，不落占位消息；
- 中途出错：已出正文照常落库并挂 interrupted 标记，error 带原因码，界面文案不含技术细节；
- 上下文超限：原因码 CONTEXT_OVERFLOW；被输出上限截断：truncated 事件 + 消息 meta.truncated；
- 等待期心跳：上游不出字时先出 wait 事件，再出正文；
- 排队已满：429 + Retry-After，不落任何记录；API 不传 think 默认关；系统提示词带今天的日期。"""
import asyncio
import inspect
import json
import secrets
import time

import httpx
import jwt
import pytest
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import db
from hanhai_server import turnstats as ts
from hanhai_server.auth import JWT_SECRET, _thash
from hanhai_server.routers import chat, memory

CHAIN = [("fake", "http://127.0.0.1:9/v1", "", {"max_tokens": 512})]


WIPE = ("login_sessions", "messages", "conversations", "usage_logs", "doc_jobs")


async def wipe_chat_rows():
    """clean_db 只清固定几张表；本文件会写这几张，开头与结尾各清一次（别的用例按固定主键播种，
    留下行会撞主键；令牌同一秒内相同会撞唯一索引）。"""
    async with db.async_session() as s:
        for tbl in WIPE:
            await s.execute(sa.text(f"DELETE FROM {tbl}"))
        await s.commit()


def sse_events(raw):
    evs = []
    for part in raw.split("\n\n"):
        line = next((ln for ln in part.split("\n") if ln.startswith("data: ")), None)
        if line and line[6:] != "[DONE]":
            evs.append(json.loads(line[6:]))
    return evs


def types(evs):
    return [e.get("type") for e in evs]


def hang_for(secs):
    """脚本项：让这次「模型调用」先闷 secs 秒再出字（模拟单槽引擎排队 / 长预填）。"""
    async def _h():
        await asyncio.sleep(secs)
    return _h


def set_finish(reason):
    """模拟 llm_client 的回填：逐次调用计时、引擎自报耗时、结束原因。"""
    def _do(stats):
        stats["finish_reason"] = reason
        stats["timings"] = {"prompt_n": 300, "prompt_ms": 1200.0, "predicted_n": 12, "predicted_ms": 2400.0}
        stats["calls"] = [{"model": "fake", "attempt": 1, "ttfb_ms": 6, "prefill_ms": 1200, "queue_ms": 0,
                           "first_tok_ms": 7}]
        stats["decode_ms"], stats["decoded_n"] = 2400, 12
    return _do


@pytest.fixture
def env(monkeypatch, clean_db):
    from hanhai_server.main import app
    now = int(time.time())

    async def seed():
        async with db.async_session() as s:
            toks = {}
            await wipe_chat_rows()
            for name, role in (("u1", "user"), ("s1", "sys")):
                s.add(db.User(username=name, display_name=name, role=role, pwd="x", status="active"))
                tok = jwt.encode({"sub": name, "role": role, "iat": now * 1000, "exp": now + 3600,
                                  "jti": secrets.token_hex(4)},
                                 JWT_SECRET, algorithm="HS256")
                s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now * 1000,
                                      exp=(now + 3600) * 1000, ts=time.strftime("%Y-%m-%d %H:%M:%S")))
                toks[name] = tok
            await s.commit()
            return toks

    toks = run_async(seed())

    async def no_distill(*a, **k):
        return None

    async def no_retr(*a, **k):
        return {"records": []}

    async def ctx_of(chain):
        return 32768, True

    monkeypatch.setattr(memory, "distill_conv", no_distill)          # 记忆蒸馏不调模型
    monkeypatch.setattr(chat, "retrieve", no_retr)                    # 不查库（A7：统一入口 retrieve）
    monkeypatch.setattr(chat.cfg, "user_model_names", lambda *a, **k: ["fake"])
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: False)
    monkeypatch.setattr(chat, "build_chain", lambda want="", username="": [CHAIN[0]])
    monkeypatch.setattr(chat, "_model_ctx", ctx_of)
    monkeypatch.setattr(chat, "_WAIT_FIRST", 0.01)
    monkeypatch.setattr(chat, "_WAIT_EVERY", 0.01)
    monkeypatch.setattr(chat, "_QUEUE_MAX", 4)
    async def no_queue(base):
        return 0

    monkeypatch.setattr(chat._llm, "queued", no_queue)
    monkeypatch.setattr(chat._llm, "engine_load", lambda: {"active": 0, "waiting": 0, "engines": {}})
    monkeypatch.setattr(ts, "_inflight", 0)
    monkeypatch.setattr(ts, "_finish", ts.collections.Counter())
    monkeypatch.setattr(ts, "_recent", ts.collections.deque(maxlen=500))
    monkeypatch.setattr(ts, "_ttft", ts.collections.deque(maxlen=300))
    monkeypatch.setattr(ts, "_tps", ts.collections.deque(maxlen=300))
    monkeypatch.setattr(ts, "_per_user", ts.collections.Counter())

    box = {"app": app, "toks": toks, "calls": [], "scripts": []}

    async def fake_stream(msgs, chain, **kw):
        box["calls"].append({"msgs": msgs, "kw": kw})
        act = box["scripts"].pop(0) if box["scripts"] else [set_finish("stop"), ("delta", "默认回答")]
        if isinstance(act, Exception):
            raise act
        for item in act:
            if isinstance(item, Exception):
                raise item
            if inspect.iscoroutinefunction(item):
                await item()                                   # 模拟「上游迟迟不出字」
                continue
            if callable(item):
                item(kw.get("stats") if kw.get("stats") is not None else {})
                continue
            if item[0] == "delta" and kw.get("stats") is not None:
                kw["stats"]["model"] = "fake"              # 与 llm_client 一致：出内容即记实际服务的模型
            yield item

    monkeypatch.setattr(chat, "stream_chat", fake_stream)
    yield box
    run_async(wipe_chat_rows())


def post(env, tok, body):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
            async with c.stream("POST", "/api/chat/stream", json=body,
                                headers={"Authorization": "Bearer " + tok}) as r:
                raw = (await r.aread()).decode("utf-8", "replace")
                await asyncio.sleep(0.05)          # 让落库 / 补写的后台任务跑完
                return r.status_code, dict(r.headers), raw

    return run_async(go())


def get(env, tok, path):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
            r = await c.get(path, headers={"Authorization": "Bearer " + tok})
            return r.status_code, r.json()

    return run_async(go())


def rows(sql):
    async def go():
        async with db.async_session() as s:
            return (await s.execute(sa.text(sql))).fetchall()

    return run_async(go())


def ask(env, extra=None):
    tok = env["toks"]["u1"]
    body = {"query": "帮我写一句话", "kb_ids": [], "caps": {"agent": False, "i2t": False}}
    body.update(extra or {})
    st, headers, raw = post(env, tok, body)
    return st, headers, sse_events(raw) if st == 200 else raw


def conv_of(evs):
    return next((e.get("conv_id") for e in evs if e.get("type") == "meta"), None)


# ---------- 正常轮 ----------

def test_normal_turn_events_audit_and_today_line(env):
    st, _h, evs = ask(env)
    assert st == 200
    t = types(evs)
    assert t[0] == "meta" and t[-1] == "done"
    for need in ("citations", "delta", "saved", "answered", "stats"):
        assert need in t, t
    assert t.index("saved") < t.index("answered") < t.index("stats") < t.index("done")
    meta = evs[0]
    assert meta["inflight"] >= 1 and isinstance(meta["queue_depth"], int)
    stats = next(e for e in evs if e["type"] == "stats")
    assert stats["model"] == "fake" and stats["timing"]["prefill_ms"] == 1200 and stats["timing"]["decode_ms"] == 2400
    assert set(stats["timing"]) >= {"retrieval_ms", "attach_ms", "queue_ms", "prefill_ms", "ttft_ms", "decode_ms", "total_ms"}
    assert stats["completion_tokens"] == 12 and not stats.get("truncated")
    # 系统提示词带今天的日期与能力边界（评测 4.2）；不传 think 默认关
    first = env["calls"][0]
    sys_text = first["msgs"][0]["content"]
    assert f"今天是 {time.strftime('%Y年%m月%d日')}" in sys_text and "没有联网能力" in sys_text
    assert first["kw"]["think"] is False and first["kw"].get("tools") is None
    assert chat.ChatIn(query="x").think is False
    conv = conv_of(evs)
    m = rows(f"SELECT role, content, meta FROM messages WHERE conv_id = {conv} ORDER BY id")
    assert [r[0] for r in m] == ["user", "assistant"] and m[1][1] == "默认回答"
    assert (json.loads(m[1][2]) if isinstance(m[1][2], str) else m[1][2])["model"] == "fake"
    a = rows("SELECT detail FROM audit_logs WHERE action = 'chat_qa' ORDER BY id DESC LIMIT 1")[0][0]
    a = json.loads(a) if isinstance(a, str) else a
    assert a["finish"] == "completed" and a["model"] == "fake" and a["timing"]["ttft_ms"] >= 0
    assert "text" not in a and "query" not in a["timing"]
    assert ts.inflight_now() == 0


# ---------- 首问重试：conv_id 为空 + regen ----------

def test_regen_without_conv_id_is_treated_as_new_question(env):
    """前端「重试 / 重新生成」在首问没撑到 meta 帧时也带 regen 发来（此时 conv_id 为空）：
    新会话分支此前仍按 regen 去读未赋值的 rows → UnboundLocalError 500，用户点重试永远失败
    （线上外网用户实锤）。钉住：200、新建会话、提问与回答各落一条、只调一次模型。"""
    st, _h, evs = ask(env, {"regen": True})
    assert st == 200, evs
    t = types(evs)
    assert t[0] == "meta" and "answered" in t and t[-1] == "done" and "error" not in t
    conv = conv_of(evs)
    assert conv
    m = rows(f"SELECT role FROM messages WHERE conv_id = {conv} ORDER BY id")
    assert [r[0] for r in m] == ["user", "assistant"]
    # C1（D144）：问题仍是 user 消息正文最后一段，其后只接固定的「本轮要求」尾部指令
    assert len(env["calls"]) == 1 and env["calls"][0]["msgs"][-1]["content"].split(chat._TAIL_MARK)[0].endswith("帮我写一句话")


# ---------- 空输出 ----------

def test_empty_output_is_retried_once_then_reported_without_placeholder(env):
    env["scripts"] = [[], []]
    st, _h, evs = ask(env)
    t = types(evs)
    assert st == 200 and "delta" not in t and "answered" not in t and "saved" not in t
    err = next(e for e in evs if e["type"] == "error")
    assert err["code"] == "EMPTY_OUTPUT" and err["partial"] is False and "重试" in err["message"]
    assert t[-2:] == ["error", "done"] and t.index("meta") == 0
    assert len(env["calls"]) == 2                               # 先重试一次
    assert env["calls"][1]["kw"]["think"] is False and env["calls"][1]["kw"]["tools"] is None
    conv = conv_of(evs)
    m = rows(f"SELECT role, content FROM messages WHERE conv_id = {conv}")
    assert [r[0] for r in m] == ["user"]                        # 一个字没出：不落占位消息
    a = rows("SELECT detail FROM audit_logs WHERE action = 'chat_qa' ORDER BY id DESC LIMIT 1")[0][0]
    a = json.loads(a) if isinstance(a, str) else a
    assert a["finish"] == "empty" and a["error"] == "EMPTY_OUTPUT"
    assert ts.snapshot()["finished"] == {"empty": 1} and ts.snapshot()["empty_rate"] == 1.0


def test_empty_then_retry_succeeds(env):
    env["scripts"] = [[], [("delta", "好的")]]
    st, _h, evs = ask(env)
    t = types(evs)
    assert st == 200 and t.count("delta") == 1 and "error" not in t and "answered" in t
    conv = conv_of(evs)
    m = rows(f"SELECT role, content FROM messages WHERE conv_id = {conv} ORDER BY id")
    assert [r[1] for r in m if r[0] == "assistant"] == ["好的"]


# ---------- 中途出错 ----------

def test_error_midstream_keeps_partial_text_and_reports_a_code(env):
    env["scripts"] = [[("delta", "前半段"), httpx.ReadTimeout("slow")]]
    st, _h, evs = ask(env)
    t = types(evs)
    assert st == 200 and "answered" not in t
    err = next(e for e in evs if e["type"] == "error")
    assert err["code"] == "UPSTREAM_TIMEOUT" and err["partial"] is True
    assert "ReadTimeout" not in err["message"] and "重试" in err["message"]
    assert not [e for e in evs if e["type"] == "delta" and "生成中断" in e.get("text", "")]
    conv = conv_of(evs)
    m = rows(f"SELECT content, meta FROM messages WHERE conv_id = {conv} AND role = 'assistant'")
    meta = json.loads(m[0][1]) if isinstance(m[0][1], str) else m[0][1]
    assert m[0][0] == "前半段" and meta["interrupted"]["code"] == "UPSTREAM_TIMEOUT"
    assert ts.snapshot()["finished"] == {"error": 1}


def test_context_overflow_has_its_own_code(env):
    resp = httpx.Response(400)
    err = httpx.HTTPStatusError("HTTP 400", request=httpx.Request("POST", "http://x"), response=resp)
    err.hint = '{"error":{"message":"the request exceeds the available context size"}}'
    env["scripts"] = [err]
    st, _h, evs = ask(env)
    e = next(x for x in evs if x["type"] == "error")
    assert e["code"] == "CONTEXT_OVERFLOW" and "可读上限" in e["message"]


def test_unknown_error_does_not_leak_details(env):
    env["scripts"] = [RuntimeError("secret internal path C:/keys")]
    st, _h, evs = ask(env)
    e = next(x for x in evs if x["type"] == "error")
    assert e["code"] == "ERROR" and "secret" not in e["message"]


# ---------- 截断 ----------

def test_truncated_answer_is_flagged(env):
    env["scripts"] = [[set_finish("length"), ("delta", "长文…")]]
    st, _h, evs = ask(env)
    t = types(evs)
    assert st == 200 and "truncated" in t and "answered" in t
    assert t.index("answered") < t.index("truncated") < t.index("done")
    stats = next(e for e in evs if e["type"] == "stats")
    assert stats["truncated"] is True
    conv = conv_of(evs)
    meta = rows(f"SELECT meta FROM messages WHERE conv_id = {conv} AND role = 'assistant'")[0][0]
    assert (json.loads(meta) if isinstance(meta, str) else meta)["truncated"] is True
    a = rows("SELECT detail FROM audit_logs WHERE action = 'chat_qa' ORDER BY id DESC LIMIT 1")[0][0]
    assert (json.loads(a) if isinstance(a, str) else a)["truncated"] is True


# ---------- 等待期心跳 ----------

def test_wait_heartbeat_precedes_the_first_token(env):
    env["scripts"] = [[hang_for(0.12), ("delta", "来了")]]
    st, _h, evs = ask(env)
    t = types(evs)
    assert st == 200 and "wait" in t and t.index("wait") < t.index("delta") < t.index("answered")
    waits = [e for e in evs if e["type"] == "wait"]
    assert len(waits) >= 2 and all(isinstance(e["secs"], int) and isinstance(e["ahead"], int) for e in waits)
    assert "answered" in t and "error" not in t


# ---------- 有界排队 ----------

def test_queue_full_returns_429_without_persisting_anything(env, monkeypatch):
    async def nine(base):
        return 9

    monkeypatch.setattr(chat._llm, "queued", nine)
    n0 = rows("SELECT COUNT(*) FROM conversations")[0][0]
    st, headers, raw = ask(env)
    assert st == 429 and "排队" in raw
    assert headers["retry-after"].isdigit() and env["calls"] == []
    assert rows("SELECT COUNT(*) FROM conversations")[0][0] == n0
    assert ts.inflight_now() == 0 and ts.snapshot()["finished"] == {}     # 被拒的请求不算一轮


# ---------- 运维观测 ----------

def test_ops_endpoints_report_turns_for_sys_only(env):
    ask(env)
    st, r = get(env, env["toks"]["s1"], "/api/sys/chatstats")
    assert st == 200 and r["inflight"] == 0 and r["finished"] == {"completed": 1}
    assert r["ttft_ms"]["n"] == 1 and r["decode_tps"]["p50"] == 5.0 and r["recent"][0]["finish"] == "completed"
    assert "engines" in r and not any(k in r["recent"][0] for k in ("query", "text", "content"))
    st, r = get(env, env["toks"]["s1"], "/api/sys/status")
    assert st == 200 and r["chat"]["inflight"] == 0 and r["chat"]["queue"] == 0 and "p95" in r["chat"]["ttft_ms"]
    st, _r = get(env, env["toks"]["u1"], "/api/sys/chatstats")
    assert st == 403                                              # 业务账号看不到运维观测


# ---------- 留空不编造：只在写材料任务上 ----------

def test_blank_rule_only_for_writing_tasks(env, monkeypatch):
    w = chat._wants_writing
    assert w("帮我写一份会议通知") and w("起草一份邀请函") and w("把这个表填写完整") and w("拟一个请假条")
    assert not w("用两句话概括这份材料") and not w("今天是几号") and not w("写周报的要点是什么") and not w("怎么写一份通知")
    assert not w("") and not w(None)
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)      # 强档（线上 4B / 30B 都标了 strong）
    ask(env, {"query": "用两句话概括档案管理的基本要求。"})
    assert "在原位留「____」" not in env["calls"][0]["msgs"][-1]["content"]   # 概括类：不带约定
    env["calls"].clear()
    ask(env, {"query": "帮我写一份设备采购的请示。"})
    assert "在原位留「____」" in env["calls"][0]["msgs"][-1]["content"]       # 写材料：照旧带


# ---------- C1 每轮指令移出 system（D144） ----------

def test_c1_system_fixed_per_session_and_turn_instructions_in_user_tail(env, monkeypatch):
    """C1（D144）：system 只放会话固定内容（persona / 技能 / 日期 / 压缩摘要），按轮变化的指令
    （base_instr、留空规则、追问提示、改稿说明…）追加在最后一条 user 消息末尾（_TAIL_MARK 之后）。
    钉住：同会话第二轮多了历史、任务从「概括」切到「写材料」（留空规则出现），system 逐字不变
    ——引擎前缀缓存才接得上；每轮指令只出现在 user 尾部，分隔标记之前仍以「问题：…」收尾。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    st, _h, evs = ask(env, {"query": "用两句话概括档案管理的基本要求。"})
    assert st == 200, evs
    conv = conv_of(evs)
    msgs1 = env["calls"][0]["msgs"]
    sys1 = msgs1[0]["content"]
    head1, tail1 = msgs1[-1]["content"].split(chat._TAIL_MARK)
    assert head1.endswith("问题：用两句话概括档案管理的基本要求。")
    assert "本轮为自由对话" in tail1 and "在原位留「____」" not in tail1
    assert "本轮为自由对话" not in sys1 and chat._today_line() in sys1
    env["calls"].clear()
    st, _h, evs = ask(env, {"query": "帮我写一份设备采购的请示。", "conv_id": conv})
    assert st == 200, evs
    msgs2 = env["calls"][0]["msgs"]
    assert [m["role"] for m in msgs2] == ["system", "user", "assistant", "user"]
    assert msgs2[0]["content"] == sys1                         # system 逐字不变——前缀缓存接得上
    head2, tail2 = msgs2[-1]["content"].split(chat._TAIL_MARK)
    assert head2.endswith("问题：帮我写一份设备采购的请示。")
    assert "本轮为自由对话" in tail2 and "在原位留「____」" in tail2
    assert "结合此前对话理解本轮追问" in tail2                  # 有历史才带——按轮变化，所以也不进 system
    assert "结合此前对话" not in sys1


def test_inherit_turn_on_strong_tier_feeds_prev_doc_and_limits_tools(env, monkeypatch, tmp_path):
    """D139 强档工具链：修改类追问「美化一下」——上一稿正文从产物文件抽出来塞进用户消息（工具路径的 assistant
    落库只有「文件已生成」一句，模型此前拿不到原文就去 doc_read / file_edit 打转），工具表只剩 gen_doc，
    系统提示明说直接出稿；本轮 wm=false 在 optional 策略下生效，格式 / 文件名 / 样式沿用上一份。"""
    import docx as _docx
    from hanhai_server import sandbox
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)      # 强档带工具
    calls = []

    async def fake_doc(owner, title, content=None, fmt="docx", style="", wm=True):
        calls.append({"title": title, "fmt": fmt, "style": style, "wm": wm})
        return {"id": 501, "name": title, "ext": fmt}

    async def optional():
        return "optional"

    monkeypatch.setattr(sandbox, "spawn_chatdoc", fake_doc)
    monkeypatch.setattr(chat, "doc_wm_mode", optional)      # chat 按名导入了它，打 sandbox 上的无效
    env["scripts"].append([set_finish("stop"), ("delta", "# 会议通知\n第一稿正文。")])
    st, _, evs = ask(env, {"query": "写一份会议通知，出pdf", "caps": {"agent": True, "i2t": False}})
    assert st == 200
    art1 = next(e for e in evs if e.get("type") == "artifact")
    assert art1["ext"] == "pdf" and art1["wm"] is True and calls[-1]["fmt"] == "pdf"
    p = tmp_path / "旧稿.docx"
    d = _docx.Document()
    d.add_paragraph("上一稿正文内容XYZ")
    d.save(str(p))

    async def point_artifact():
        async with db.async_session() as s:
            s.add(db.DocJob(id=501, job_type="chatdoc", input_name="旧稿.md", status="done",
                            owner="u1", artifact=str(p), created_at="2026-11-30 18:00:00"))
            await s.commit()

    run_async(point_artifact())
    env["calls"].clear()
    env["scripts"].append([set_finish("stop"), ("delta", "# 会议通知\n第二稿正文。")])
    st, _, evs2 = ask(env, {"query": "美化一下", "conv_id": conv_of(evs), "wm": False,
                            "caps": {"agent": True, "i2t": False}})
    assert st == 200
    msgs, kw = env["calls"][0]["msgs"], env["calls"][0]["kw"]
    assert "直接调用 gen_doc" in msgs[-1]["content"] and "上一稿全文见用户消息" in msgs[-1]["content"]   # C1：改稿说明随尾部指令进 user
    assert "上一稿正文内容XYZ" in msgs[-1]["content"]
    assert [t["function"]["name"] for t in kw["tools"]] == ["gen_doc"]
    art2 = next(e for e in evs2 if e.get("type") == "artifact")
    assert art2["ext"] == "pdf" and art2["wm"] is False and art2["name"] == art1["name"]
    assert calls[-1]["fmt"] == "pdf" and calls[-1]["wm"] is False and calls[-1]["title"] == art1["name"]


# ---------- D144 收尾：工具收尾轮的等待心跳不得外发成 delta 文本 ----------

def test_tool_final_round_wait_frames_are_not_emitted_as_delta_text(env, monkeypatch):
    """跑 d42 时复现：强档工具链进到免工具收尾轮，_text_round 产出的 ("wait", 秒数) 在 yield 心跳后没
    有 continue，落到同一循环末尾的 delta 外发 → SSE 里出现 {'type': 'delta', 'text': <int>}，严格消费者
    直接 TypeError。钉住：delta/think 的 text 一律是字符串，且首个正文前先有 wait 心跳。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)      # 强档带工具
    env["scripts"].append([("tool", [{"id": "c1", "name": "list_kbs", "arguments": "{}"}]),
                           set_finish("tool_calls")])
    env["scripts"].append([set_finish("stop")])                               # 第二轮无正文无工具 → 进免工具收尾轮
    env["scripts"].append([hang_for(0.05), ("delta", "最终正文。")])          # 收尾轮上游慢 → _beating 产 wait
    st, _, evs = ask(env, {"query": "看看有哪些知识库", "caps": {"agent": True, "i2t": False}})
    assert st == 200
    texts = [e for e in evs if e.get("type") in ("delta", "think")]
    assert texts and all(isinstance(e.get("text"), str) for e in texts)
    assert any(e.get("type") == "wait" for e in evs)
    assert "最终正文" in "".join(e["text"] for e in texts)
    assert not any(str(e["text"]).strip().isdigit() for e in texts)      # 秒数不得混进正文


# ---------- D155：深度模式开关去掉——think 不换模型；网页端工具改为「模型先判断」 ----------

def test_think_flag_never_switches_model(env, monkeypatch):
    """D141 的自动升档已删除（用户要求去掉深度模式开关：它绑死一个模型）：think=true 且链首不在强档 →
    仍是用户选的模型，不挂工具，deep_from 为空；强档链首 + think=true → 链不变、按 caps.agent 挂工具。"""
    fast = [("q-fast", "http://127.0.0.1:9/v1", "", {"max_tokens": 512})]
    strong = [("q-strong", "http://127.0.0.1:9/v1", "", {"max_tokens": 512})]
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: name == "q-strong")
    monkeypatch.setattr(chat.cfg, "user_model_names", lambda *a, **k: ["q-fast", "q-strong"])
    monkeypatch.setattr(chat, "build_chain", lambda want="", username="": strong if want == "q-strong" else fast)
    assert not hasattr(chat, "strong_chain"), "D155 起深度模式不再升档换模型"
    seen = []

    async def fake_stream(msgs, chain, **kw):                                   # 记下真正交给模型的链
        seen.append({"chain": chain, "kw": kw})
        st_ = kw.get("stats")
        if st_ is not None:
            st_["model"] = "fake"
            set_finish("stop")(st_)
        yield ("delta", "回答")
    monkeypatch.setattr(chat, "stream_chat", fake_stream)
    st, _, evs = ask(env, {"query": "帮我分析一下这份材料的要点", "model": "q-fast", "think": True,
                           "caps": {"agent": True, "i2t": False}})
    assert st == 200 and seen[0]["chain"][0][0] == "q-fast"                      # 不升档：还是选的那个模型
    assert not seen[0]["kw"].get("tools")                                         # 非强档照旧不挂工具
    stats = next(e for e in evs if e.get("type") == "stats")
    assert stats.get("deep_from") is None
    seen.clear()
    st, _, evs = ask(env, {"query": "帮我分析一下这份材料的要点", "model": "q-strong", "think": True,
                           "caps": {"agent": True, "i2t": False}})
    assert st == 200 and seen[0]["chain"][0][0] == "q-strong" and seen[0]["kw"].get("tools")
    assert next(e for e in evs if e.get("type") == "stats").get("deep_from") is None


def deltas(evs):
    return "".join(e["text"] for e in evs if e.get("type") == "delta")


def last_user(msgs):
    return next(m["content"] for m in reversed(msgs) if m["role"] == "user")


def test_web_auto_tools_probes_before_attaching(env, monkeypatch):
    """网页端 caps.agent="auto"：第一轮不挂工具、末尾带探测说明；模型回「需要工具」→ 正式轮挂上工具、
    提示词回到带工具的说法；「需要工具」四个字不进回答正文、不落库。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)      # 强档带工具
    env["scripts"].append([set_finish("stop"), ("delta", "需要"), ("delta", "工具")])   # 探测轮（标签被分片也要认得）
    env["scripts"].append([("tool", [{"id": "c1", "name": "list_kbs", "arguments": "{}"}]), set_finish("tool_calls")])
    env["scripts"].append([set_finish("stop"), ("delta", "最终正文。")])
    st, _, evs = ask(env, {"query": "看看有哪些知识库", "kb_ids": [], "caps": {"agent": "auto", "i2t": False}})
    assert st == 200
    probe, work = env["calls"][0], env["calls"][1]
    assert probe["kw"].get("tools") is None                                   # 探测轮不挂工具
    pu = last_user(probe["msgs"])
    assert chat._PROBE_NOTE in pu and chat._TOOL_HINT_PROBE in pu
    assert chat._TOOL_HINT_ON not in pu                                       # 「先调用 kb_search」不出现在没挂工具的那轮
    assert work["kw"].get("tools")                                            # 模型要了工具 → 正式轮挂上
    wu = last_user(work["msgs"])
    assert chat._PROBE_NOTE not in wu and chat._TOOL_HINT_ON in wu
    assert "需要工具" not in deltas(evs) and "最终正文" in deltas(evs)
    assert any(e.get("type") == "tool" for e in evs)
    st, hist = get(env, env["toks"]["u1"], f"/api/chat/history/{conv_of(evs)}")
    assert st == 200 and "需要工具" not in hist["messages"][-1]["content"]
    assert hist["messages"][-1]["meta"]["tools"] == ["list_kbs"]


def test_web_auto_tools_direct_answer_streams_once(env, monkeypatch):
    """探测轮模型直接作答（没提工具）→ 这就是正式回答：只调一次模型、全程不挂工具；扣留的开头在判定后
    原样放出（长答过扣留线即直通，短答整句放出），正文一字不差。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    ans = "这是一段直接给出的完整回答，按平台要求没有调用任何工具就把事情说清楚了。"
    env["scripts"].append([set_finish("stop"), ("delta", ans[:6]), ("delta", ans[6:20]), ("delta", ans[20:])])
    st, _, evs = ask(env, {"query": "写一句话介绍自己", "kb_ids": [], "caps": {"agent": "auto", "i2t": False}})
    assert st == 200 and len(env["calls"]) == 1 and env["calls"][0]["kw"].get("tools") is None
    assert deltas(evs) == ans
    st, _, evs = ask(env, {"query": "1+1 等于几？只回答数字", "kb_ids": [], "caps": {"agent": "auto", "i2t": False}})
    assert st == 200 and deltas(evs) == "默认回答" and env["calls"][-1]["kw"].get("tools") is None


def test_web_auto_tools_skips_probe_when_tools_are_expected(env, monkeypatch):
    """明确的出稿轮（as_doc）和会话里上一条回答用过工具 → 不探测、直接挂工具（工具版前缀已经暖了，
    插一轮无工具的探测反而要重算两分钟）。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    env["scripts"].append([("tool", [{"id": "c1", "name": "list_kbs", "arguments": "{}"}]), set_finish("tool_calls")])
    env["scripts"].append([set_finish("stop"), ("delta", "上一轮用过工具的回答。")])
    st, _, evs = ask(env, {"query": "看看有哪些知识库", "kb_ids": [], "caps": {"agent": True, "i2t": False}})
    conv = conv_of(evs)
    assert st == 200 and len(env["calls"]) == 2
    env["scripts"].append([set_finish("stop"), ("delta", "这一轮直接带工具回答。")])
    st, _, evs = ask(env, {"query": "那第二个库里有什么", "kb_ids": [], "conv_id": conv,
                           "caps": {"agent": "auto", "i2t": False}})
    assert st == 200
    sticky = env["calls"][2]                                                  # 第二轮的第一次调用
    assert sticky["kw"].get("tools") and chat._PROBE_NOTE not in last_user(sticky["msgs"])
    assert "直接带工具" in deltas(evs)
    n = len(env["calls"])
    env["scripts"].append([set_finish("stop"), ("delta", "按你的要求出的稿。")])
    st, _, evs = ask(env, {"query": "把上面的内容整理成一份说明", "kb_ids": [], "as_doc": True,
                           "caps": {"agent": "auto", "i2t": False}})
    assert st == 200 and len(env["calls"]) == n + 1, (st, str(evs)[:300])
    explicit = env["calls"][n]                                                # 第三轮（新会话）的第一次调用
    assert st == 200 and explicit["kw"].get("tools") and chat._PROBE_NOTE not in last_user(explicit["msgs"])


def test_tool_request_and_probe_wording():
    """判定「需要工具」：开头就是、或整句很短且提到工具；「不需要工具」是直答的回执（4B 实测会先写这一句），
    不算请求、也不进正文；正常回答（哪怕提到工具二字）不算。探测轮提示词把「先调用某工具」的说法换掉，并附探测说明。"""
    assert chat._tool_request("需要工具") and chat._tool_request("「需要工具」。")
    assert chat._tool_request("**需要工具**") and chat._tool_request("好的，我需要调用工具。")
    assert chat._tool_request("我需要使用工具来检索知识库。")
    assert not chat._tool_request("不需要工具") and not chat._tool_request("不需要工具。\n\n关于做好年终安全检查工作的通知")
    assert not chat._tool_request("无需使用任何工具，直接回答：\n\n正文")
    assert not chat._tool_request("根据制度规定，差旅住宿标准按职级分为三档。")
    assert not chat._tool_request("") and not chat._tool_request("42")
    assert chat._strip_tool_receipt("不需要工具。\n\n正文第一句。") == "正文第一句。"
    assert chat._strip_tool_receipt("无需使用任何工具，直接回答：\n\n正文") == "正文"
    assert chat._strip_tool_receipt("需要工具的用法说明") == "需要工具的用法说明"   # 只剥「不…工具」回执
    assert chat._strip_tool_receipt("正文里提到工具") == "正文里提到工具"
    src = f"问题：我们单位请假要提前几天？{chat._TAIL_MARK}本轮为自由对话。{chat._TOOL_HINT_ON}"
    out = chat._probe_content(src)
    assert chat._TOOL_HINT_ON not in out and chat._TOOL_HINT_PROBE in out and out.endswith(chat._PROBE_NOTE)
    assert chat._PROBE_NOTE not in src                                        # 原提示词不被改动


def test_web_auto_tools_direct_answer_drops_tool_receipt(env, monkeypatch):
    """4B 实测：直答开头先写「不需要工具。」——回执不进正文、不落库。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    monkeypatch.setattr(chat, "_SUGGEST_ON", False)                          # 追问建议见下一个用例
    env["scripts"].append([("delta", "不需要工具。\n\n这是"), ("delta", "正式回答的内容，一句话说完。")])
    st, _, evs = ask(env, {"query": "我们单位请假要提前几天？", "kb_ids": [], "caps": {"agent": "auto", "i2t": False}})
    assert st == 200 and len(env["calls"]) == 1 and env["calls"][0]["kw"].get("tools") is None
    assert deltas(evs) == "这是正式回答的内容，一句话说完。"
    st, hist = get(env, env["toks"]["u1"], f"/api/chat/history/{conv_of(evs)}")
    assert st == 200 and "工具" not in hist["messages"][-1]["content"]


def test_followup_suggestion_follows_the_answer_prefix(env, monkeypatch):
    """探测轮直接作答后，追问建议的续写请求不带工具表、续的是探测轮那套消息（D128：与主请求同一前缀才命中
    引擎缓存；隔离实例实测带上工具表就是另一套前缀，4B 上白等 2 分钟）。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)

    async def idle(*a, **k):
        return True
    monkeypatch.setattr(chat._llm, "wait_idle", idle)
    monkeypatch.setattr(chat, "_summary_chain", lambda chain, username: list(chain))
    sug = {}

    async def fake_complete(msgs, chain, **kw):
        sug["tools"] = kw.get("tools")
        sug["prefix_user"] = [m["content"] for m in msgs if m["role"] == "user"][-2]
        return "还需要提前多久？\n过期怎么办？\n要附证明吗？"
    monkeypatch.setattr(chat, "complete", fake_complete)
    ans = "不需要工具。\n\n" + "这是正式回答的内容，" * 4
    env["scripts"].append([set_finish("stop"), ("delta", ans[:10]), ("delta", ans[10:])])
    st, _, evs = ask(env, {"query": "我们单位请假要提前几天？", "kb_ids": [], "caps": {"agent": "auto", "i2t": False}})
    assert st == 200 and sug["tools"] is None and chat._PROBE_NOTE in sug["prefix_user"]
    assert next(e for e in evs if e.get("type") == "suggest")["items"][0] == "还需要提前多久？"


def test_file_turn_detection():
    """点名了格式 + 要我做出来 / 转过去 → 文件轮，直接挂工具不探测；只是提到格式不算。"""
    assert chat._file_turn("帮我写一份关于做好年终安全检查工作的通知，生成 Word 文档给我。")
    assert chat._file_turn("做一个关于安全生产的PPT，5页") and chat._file_turn("帮我做个 PPT")
    assert chat._file_turn("把这份材料导出成 Excel") and chat._file_turn("把这个转成 PDF")
    assert chat._file_turn("把 PPT 要点写成 Word 总结")
    assert not chat._file_turn("PPT 和 Word 有什么区别") and not chat._file_turn("Word 是什么格式")
    assert not chat._file_turn("用一句话介绍一下你自己") and not chat._file_turn("")
    assert not chat._file_turn("写一份 Word 文档就行，不用出文件")            # 明说不要文件


def test_web_auto_tools_skips_probe_for_file_turn(env, monkeypatch):
    """自由对话里点名要 Word：第一轮就挂工具（隔离实例实测：探测轮里模型爱直接把全文贴出来，用户拿不到文件）。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    env["scripts"].append([set_finish("stop"), ("delta", "文件已经生成。")])
    st, _, evs = ask(env, {"query": "帮我写一份关于做好年终安全检查工作的通知，生成 Word 文档给我", "kb_ids": [],
                           "caps": {"agent": "auto", "i2t": False}})
    assert st == 200 and len(env["calls"]) == 1 and env["calls"][0]["kw"].get("tools")
    assert chat._PROBE_NOTE not in last_user(env["calls"][0]["msgs"])


def test_free_chat_writing_is_not_blocked_by_kb_basis_gate(env, monkeypatch):
    """D155：「依库弱依据」的出稿拦截只管选了库的起草。没选库的自由对话里用户点名要写的东西——模型调出稿工具
    照执行（隔离实例实测此前被拦成「出稿拦截」，最后回「抱歉没能生成文档」）；选了库、库里没依据时照拦。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    calls = []

    async def fake_run_tool(name, args, ctx, **kw):
        calls.append(name)
        return {"label": "出稿", "result": json.dumps({"job": {"id": 77, "name": "通知.docx", "ext": "docx"}})}
    monkeypatch.setattr(chat, "run_tool", fake_run_tool)
    args = json.dumps({"title": "关于做好年终安全检查工作的通知", "content": "# 关于做好年终安全检查工作的通知\n\n正文", "fmt": "docx"})
    for kb_ids, intercepted in (([], False), ([1], True)):
        calls.clear()
        env["scripts"].append([("tool", [{"id": "c1", "name": "gen_doc", "arguments": args}]), set_finish("tool_calls")])
        env["scripts"].append([set_finish("stop"), ("delta", "最终回答。")])
        st, _, evs = ask(env, {"query": "帮我写一份关于做好年终安全检查工作的通知", "kb_ids": kb_ids,
                               "caps": {"agent": True, "i2t": False}})
        labels = [e.get("label") for e in evs if e.get("type") == "tool"]
        assert st == 200
        assert ("出稿拦截" in labels) is intercepted, (kb_ids, labels)
        # 自由对话会在后台预跑一次 kb_search（D107 投机检索），这里只看出稿工具有没有真的执行
        assert ("gen_doc" in calls) is (not intercepted), (kb_ids, calls)


def test_free_chat_writing_answer_becomes_a_document(env, monkeypatch):
    """没选库、模型直接把通知写成文字（没调工具）：平台照出 Word；讲解类问句（「通知怎么写」）不出。"""
    from hanhai_server import sandbox
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    spawned = []

    async def fake_doc(user, title, content, fmt="docx", **kw):
        spawned.append((title, len(content), fmt))
        return {"id": 5, "name": "通知.docx", "ext": "docx"}
    monkeypatch.setattr(sandbox, "spawn_chatdoc", fake_doc)
    doc = "# 关于做好年终安全检查工作的通知\n\n各单位、各部门：\n\n" + "为切实做好年终安全检查工作，现就有关事项通知如下。\n" * 6
    env["scripts"].append([set_finish("stop"), ("delta", doc)])
    st, _, evs = ask(env, {"query": "帮我写一份关于做好年终安全检查工作的通知", "kb_ids": [],
                           "caps": {"agent": False, "i2t": False}})
    assert st == 200 and len(spawned) == 1 and spawned[0][2] == "docx"
    assert any(e.get("type") == "artifact" and e.get("job_id") == 5 for e in evs)
    spawned.clear()
    env["scripts"].append([set_finish("stop"), ("delta", "通知一般由标题、主送机关、正文、落款四部分组成，" * 6)])
    st, _, evs = ask(env, {"query": "帮我写一份通知的格式说明，讲讲通知怎么写", "kb_ids": [],
                           "caps": {"agent": False, "i2t": False}})
    assert st == 200 and not spawned and not any(e.get("type") == "artifact" for e in evs)


def test_stream_accepts_null_style(env):
    """D141 回归：前端未选版式时上送 style=null（api.js `opts.style || null`），ChatIn 原为 `str = ""`，
    Pydantic v2 对 None 回 422 → 网页端所有普通对话发不出去。现在 None 归一为空串，走自动判定。"""
    assert chat.ChatIn(query="x", style=None).style == ""
    assert chat.ChatIn(query="x").style == ""
    assert chat.ChatIn(query="x", style="tech-blue").style == "tech-blue"
    st, _, evs = ask(env, {"query": "帮我写一句话", "style": None, "wm": None})
    assert st == 200, evs
    assert any(e.get("type") == "answered" for e in evs)
    art = [e for e in evs if e.get("type") == "artifact"]
    assert not art or art[-1].get("style", "") != "None"                        # 不会把 None 当版式 id 落到产物


# ---------- D146 内置提示词 / D147 重新生成恢复附件 ----------

def call(env, tok, method, path, body=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
            r = await c.request(method, path, json=body, headers={"Authorization": "Bearer " + tok})
            return r.status_code, r.json()

    return run_async(go())


def _set_builtin(text):
    """直接写 Setting（clean_db 不清 settings 表，用完必须清掉）。"""
    async def go():
        async with db.async_session() as s:
            row = await s.get(db.Setting, "builtin_prompt")
            if text:
                if not row:
                    row = db.Setting(key="builtin_prompt", value=text)
                    s.add(row)
                row.value = text
            elif row:
                await s.delete(row)
            await s.commit()

    run_async(go())


def _audit_count(action):
    """某个动作的审计条数（ORM 查询，不拼 SQL）。"""
    async def go():
        async with db.async_session() as s:
            return (await s.execute(
                sa.select(sa.func.count()).select_from(db.AuditLog)
                .where(db.AuditLog.action == action))).scalar()

    return run_async(go())


def _conv_messages(conv_id):
    async def go():
        async with db.async_session() as s:
            return (await s.execute(
                sa.select(db.Message.role, db.Message.content)
                .where(db.Message.conv_id == conv_id).order_by(db.Message.id))).fetchall()

    return run_async(go())


def test_builtin_prompt_leads_system_for_both_tiers_and_is_fixed(env, monkeypatch):
    """D146：内置提示词在 system 最前面，标准档与强档都带；每会话固定（续轮前缀缓存接得上）。"""
    from hanhai_server import builtin_prompt as bp
    st, _h, evs = ask(env, {"query": "你是谁"})
    assert st == 200, evs
    sys1 = env["calls"][0]["msgs"][0]["content"]
    assert sys1.startswith(bp.DEFAULT_TEXT) and chat._today_line() in sys1
    conv = conv_of(evs)
    env["calls"].clear()
    st, _h, evs = ask(env, {"query": "你能做什么", "conv_id": conv})
    assert env["calls"][0]["msgs"][0]["content"] == sys1
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)      # 强档同样带
    env["calls"].clear()
    st, _h, evs = ask(env, {"query": "你是什么模型"})
    assert env["calls"][0]["msgs"][0]["content"].startswith(bp.DEFAULT_TEXT)


def test_builtin_prompt_custom_text_and_reset(env):
    from hanhai_server import builtin_prompt as bp
    try:
        _set_builtin("你是青鸟助手，只回答档案相关问题。")
        st, _h, evs = ask(env, {"query": "你是谁"})
        assert st == 200, evs
        assert env["calls"][0]["msgs"][0]["content"].startswith("你是青鸟助手")
        assert bp.DEFAULT_TEXT not in env["calls"][0]["msgs"][0]["content"]
    finally:
        _set_builtin("")
    env["calls"].clear()
    st, _h, evs = ask(env, {"query": "你是谁"})
    assert env["calls"][0]["msgs"][0]["content"].startswith(bp.DEFAULT_TEXT)


def test_builtin_prompt_endpoints_are_sys_only(env):
    from hanhai_server import builtin_prompt as bp
    t = env["toks"]
    assert call(env, t["u1"], "GET", "/api/admin/builtin-prompt")[0] == 403        # 治理面：越权 403
    assert call(env, t["u1"], "POST", "/api/admin/builtin-prompt", {"text": "x"})[0] == 403
    try:
        st, r = call(env, t["s1"], "GET", "/api/admin/builtin-prompt")
        assert st == 200 and r["text"] == bp.DEFAULT_TEXT and r["custom"] == ""
        assert r["max_chars"] == bp.MAX_CHARS and r["default"] == bp.DEFAULT_TEXT
        too_long = call(env, t["s1"], "POST", "/api/admin/builtin-prompt",
                        {"text": "字" * (bp.MAX_CHARS + 1)})
        assert too_long[0] == 400
        st, r = call(env, t["s1"], "POST", "/api/admin/builtin-prompt", {"text": "  你是青鸟助手。 "})
        assert st == 200 and r["custom"] == "你是青鸟助手。" and r["text"] == "你是青鸟助手。"
        st, r = call(env, t["s1"], "GET", "/api/admin/builtin-prompt")
        assert r["custom"] == "你是青鸟助手。"
        st, r = call(env, t["s1"], "POST", "/api/admin/builtin-prompt", {"text": "   "})   # 空白 = 恢复默认
        assert st == 200 and r["custom"] == "" and r["text"] == bp.DEFAULT_TEXT
        assert _audit_count("builtin_prompt_set") == 2
    finally:
        _set_builtin("")


def _set_scope(mode):
    """直接写 / 清 Setting kb_scope_mode（clean_db 不清 settings 表，用完必须清掉）。"""
    async def go():
        async with db.async_session() as s:
            row = await s.get(db.Setting, "kb_scope_mode")
            if mode:
                if not row:
                    row = db.Setting(key="kb_scope_mode", value=mode)
                    s.add(row)
                row.value = mode
            elif row:
                await s.delete(row)
            await s.commit()

    run_async(go())


def test_kb_scope_mode_setting_and_endpoints(env):
    """D149：选库口径设置——默认 answer；接口仅 sys；非法值 400；空白 = 恢复默认；审计两条；库里的脏值回落默认。"""
    from hanhai_server import chat_policy as cp
    t = env["toks"]
    assert run_async(cp.kb_scope_mode()) == "answer" == cp.DEFAULT
    assert call(env, t["u1"], "GET", "/api/admin/kb-scope-mode")[0] == 403
    assert call(env, t["u1"], "POST", "/api/admin/kb-scope-mode", {"mode": "strict"})[0] == 403
    try:
        st, r = call(env, t["s1"], "GET", "/api/admin/kb-scope-mode")
        assert st == 200 and r["mode"] == "answer" and r["default"] == "answer"
        assert [o["value"] for o in r["options"]] == ["answer", "strict"] and all(o["label"] for o in r["options"])
        assert call(env, t["s1"], "POST", "/api/admin/kb-scope-mode", {"mode": "whatever"})[0] == 400
        st, r = call(env, t["s1"], "POST", "/api/admin/kb-scope-mode", {"mode": " Strict "})   # 归一：去空白、转小写
        assert st == 200 and r["mode"] == "strict" and r["custom"] == "strict"
        assert run_async(cp.kb_scope_mode()) == "strict"
        assert call(env, t["s1"], "GET", "/api/admin/kb-scope-mode")[1]["mode"] == "strict"
        st, r = call(env, t["s1"], "POST", "/api/admin/kb-scope-mode", {"mode": "  "})          # 空白 = 恢复默认
        assert st == 200 and r["mode"] == "answer" and r["custom"] == ""
        assert run_async(cp.kb_scope_mode()) == "answer"
        assert _audit_count("kb_scope_mode_set") == 2
        _set_scope("bogus")                                       # 库里是脏值：回落默认，不让对话挂掉
        assert run_async(cp.kb_scope_mode()) == "answer"
    finally:
        _set_scope("")


def test_kb_scope_setting_drives_turn_instruction(env, monkeypatch):
    """D149：对话流按设置取指令（不是写死的）：设成 strict 后选库无命中的轮次带 strict 指令，清掉后回 answer。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    try:
        _set_scope("strict")
        ask(env, {"query": "明天天气怎么样", "kb_ids": [1]})
        assert chat._KB_NO_BASIS_INSTR["strict"] in _tail(env)
    finally:
        _set_scope("")
    env["calls"].clear()
    ask(env, {"query": "明天天气怎么样", "kb_ids": [1]})
    assert chat._KB_NO_BASIS_INSTR["answer"] in _tail(env)


def test_per_user_turn_admission(env):
    """D150：同一账号同时最多 _PER_USER_TURNS 轮在途——第 3 轮当场 429 + Retry-After，不调模型、不建任务；
    别人在途多少不影响这个账号。计数在 turnstats（请求一进门就算上自己），读数与登记之间没有 await。"""
    ts._per_user.clear()
    body = {"query": "帮我写一句话", "kb_ids": [], "caps": {"agent": False, "i2t": False}}
    ts._per_user.update({"u1": chat._PER_USER_TURNS, "someone-else": 1})
    env["calls"].clear()
    n_active = len(chat._ACTIVE)
    st, h, raw = post(env, env["toks"]["u1"], body)
    assert st == 429 and "个任务正在生成" in raw and h.get("retry-after") == "20", (st, raw[:200])
    assert not env["calls"] and len(chat._ACTIVE) == n_active
    assert ts.user_inflight("u1") == chat._PER_USER_TURNS            # 被拒的那一轮算完就减回去，不留账
    st, _h, _raw = post(env, env["toks"]["u1"], {**body, "client_pending_id": "p-admit"})
    assert st == 429                                                    # 回放判断在准入之前：没有已答的同键提问 → 照样被拒
    ts._per_user["u1"] = 0                                              # 别人的在途不算
    st, _h, evs = ask(env, {"query": "帮我写一句话"})
    assert st == 200, evs
    assert ts.user_inflight("u1") == 0


def test_per_user_admission_holds_when_requests_arrive_together(env):
    """三个请求同时到：前两轮还在途（模型闷着不出字）时第三个必须被拒——此前数的是 _ACTIVE，登记在检查之后
    几十个 await，三个会一起通过（12-02 隔离实例实测 inflight=3）。"""
    body = {"query": "帮我写一句话", "kb_ids": [], "caps": {"agent": False, "i2t": False}}
    env["scripts"] = [[hang_for(0.6), set_finish("stop"), ("delta", "甲")],
                      [hang_for(0.6), set_finish("stop"), ("delta", "乙")]]

    async def one():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
            async with c.stream("POST", "/api/chat/stream", json=body,
                                headers={"Authorization": "Bearer " + env["toks"]["u1"]}) as r:
                raw = (await r.aread()).decode("utf-8", "replace")
                return r.status_code, dict(r.headers), raw

    async def go():
        return await asyncio.gather(one(), one(), one())
    res = run_async(go())
    assert sorted(r[0] for r in res) == [200, 200, 429], [(r[0], r[2][:80]) for r in res]
    denied = [r for r in res if r[0] == 429]
    assert denied[0][1].get("retry-after") == "20" and len(env["calls"]) == 2      # 被拒的那轮没调模型
    run_async(asyncio.sleep(0.1))
    assert ts.user_inflight("u1") == 0 and ts.inflight_now() == 0 and not chat._ACTIVE   # 账目归零，没有泄漏


def test_identity_question_is_not_swallowed_by_canned_refusal(env):
    """D146：标准档 + 选了知识库 + 检索为空——此前「你是谁」直接落进罐头拒答、模型根本不被调用；
    现在身份类问题交模型按内置提示词答。普通提问的罐头拒答不变。"""
    st, _h, evs = ask(env, {"query": "你是谁", "kb_ids": [1]})
    text = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
    assert st == 200 and len(env["calls"]) == 1 and not text.startswith("知识库中没有检索到")
    env["calls"].clear()
    st, _h, evs = ask(env, {"query": "差旅住宿标准是多少", "kb_ids": [1]})
    text = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
    assert text.startswith("知识库中没有检索到") and not env["calls"]


def _tail(env):
    return env["calls"][0]["msgs"][-1]["content"].split(chat._TAIL_MARK)[1]


def test_kb_selected_without_hits_strong_tier_gets_no_basis_instruction(env, monkeypatch):
    """D149：强档 + 选了知识库 + 检索为空——按轮指令是「库内没有检索到」的专门指令，不再借用
    「本轮为自由对话…充分运用你的知识」。口径可配：默认 answer（先说明库内无依据，常识问题可按库外知识简答
    并标注——D66 的口径），strict 只说明库内没有。两种口径的说明句都带「没有检索到」（回归用例认的表述），
    且都不含「知识库中没有检索到」这个连续子串（d66 A3 用它区分「平台代答文案」）。身份类问题仍走自由对话
    指令（D146）；未选库的自由对话照旧。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)

    async def mode(m):
        return m
    for m in ("answer", "strict"):
        monkeypatch.setattr(chat, "kb_scope_mode", lambda m=m: mode(m))
        env["calls"].clear()
        ask(env, {"query": "光速是多少", "kb_ids": [1]})
        assert chat._KB_NO_BASIS_INSTR[m] in _tail(env) and "本轮为自由对话" not in _tail(env), m
        assert "没有检索到" in chat._KB_NO_BASIS_INSTR[m] and "知识库中没有检索到" not in chat._KB_NO_BASIS_INSTR[m]
    assert "可以接着用库外知识简要回答" in chat._KB_NO_BASIS_INSTR["answer"]
    assert "不要凭常识或库外知识作答" in chat._KB_NO_BASIS_INSTR["strict"]
    monkeypatch.setattr(chat, "kb_scope_mode", lambda: mode("answer"))
    env["calls"].clear()
    ask(env, {"query": "你是谁", "kb_ids": [1]})
    assert "本轮为自由对话" in _tail(env) and all(v not in _tail(env) for v in chat._KB_NO_BASIS_INSTR.values())
    env["calls"].clear()
    ask(env, {"query": "光速是多少", "kb_ids": []})
    assert "本轮为自由对话" in _tail(env)


def test_kb_qa_strong_tier_declares_when_citations_are_irrelevant(env, monkeypatch):
    """D149：选了库且有命中——强档先依据引用作答；引用与问题无关时先说明库内没有（此前不要求声明，
    d40 Q2：半相关引用下模型直接按常识给了年会节目单）。answer 口径允许标注「库外参考」补充一般性常识，
    但本单位的具体制度 / 数字 / 条款不得凭库外作答；strict 只依据库内。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)

    async def with_hits(q, u):
        return {"records": [{"doc_title": "会议费管理办法", "page_no": 1, "doc_id": 2,
                             "content": "一类会议人均综合定额 550 元/天", "score": 0.9, "dim": 1024,
                             "scorer": "rerank"}]}
    monkeypatch.setattr(chat, "retrieve", with_hits)

    async def mode(m):
        return m
    for m in ("answer", "strict"):
        monkeypatch.setattr(chat, "kb_scope_mode", lambda m=m: mode(m))
        env["calls"].clear()
        ask(env, {"query": "会议费标准是多少", "kb_ids": [1]})
        assert chat._KB_QA_INSTR[m] in _tail(env), m
        assert "没有检索到" in chat._KB_QA_INSTR[m] and "作答" in chat._KB_QA_INSTR[m]
    assert "库外参考" in chat._KB_QA_INSTR["answer"] and "不得凭库外知识作答" in chat._KB_QA_INSTR["answer"]
    assert "只依据上方引用内容回答" in chat._KB_QA_INSTR["strict"] and "不要凭常识或库外知识作答" in chat._KB_QA_INSTR["strict"]


def test_regen_restores_the_original_attachments(env, tmp_path):
    """D147：网页端重试 / 重新生成发的是 regen（不带 file_ids）——此前模型在没看到文件的情况下重答。"""
    doc = tmp_path / "说明.txt"
    doc.write_text("附件暗号是青鸟七号。", encoding="utf-8")

    async def seed():
        async with db.async_session() as s:
            f = db.FileUpload(owner="u1", filename="说明.txt", path=str(doc), size=20, ts="t")
            s.add(f)
            await s.flush()
            c = db.Conversation(username="u1", title="t")
            s.add(c)
            await s.flush()
            s.add(db.Message(conv_id=c.id, role="user", content="附件里的暗号是什么",
                             meta={"files": ["说明.txt"], "file_ids": [f.id]}, seq=1))
            s.add(db.Message(conv_id=c.id, role="assistant", content="旧回答", seq=2))
            await s.commit()
            return c.id

    cid = run_async(seed())
    try:
        st, _h, evs = ask(env, {"query": "附件里的暗号是什么", "conv_id": cid, "regen": True})
        assert st == 200, evs
        assert "青鸟七号" in env["calls"][0]["msgs"][-1]["content"]       # 原提问的附件随 regen 一并送给模型
        m = _conv_messages(cid)
        assert [r[0] for r in m] == ["user", "assistant"] and m[1][1] == "默认回答"
    finally:
        async def wipe():
            async with db.async_session() as s:
                for row in (await s.execute(sa.select(db.FileUpload))).scalars():
                    await s.delete(row)
                await s.commit()

        run_async(wipe())


def test_history_phase_reflects_only_live_turns(env):
    """D147：库里的 phase 只在流收尾时回 idle——服务重启在生成途中会留下陈旧的 streaming。
    历史接口只在本进程确有这一轮在途（_ACTIVE）时才返回非 idle，否则前端会对着死掉的轮次续显空等。"""
    async def seed():
        async with db.async_session() as s:
            c = db.Conversation(username="u1", title="t", phase="streaming")
            s.add(c)
            await s.flush()
            s.add(db.Message(conv_id=c.id, role="user", content="问", seq=1))
            await s.commit()
            return c.id

    cid = run_async(seed())
    t = env["toks"]["u1"]
    st, h = get(env, t, f"/api/chat/history/{cid}")
    assert st == 200 and h["phase"] == "idle", h.get("phase")        # 陈旧的 streaming 不外传
    chat._ACTIVE[cid] = {"cancel": asyncio.Event(), "turn_id": "x", "since": 0}
    try:
        st, h = get(env, t, f"/api/chat/history/{cid}")
        assert st == 200 and h["phase"] == "streaming"               # 真在途才如实返回
    finally:
        chat._ACTIVE.pop(cid, None)


def test_replay_of_an_errored_turn_emits_error_event(env):
    """D147：按幂等键回放一条出错落库的半截回答——要发 error（界面出「未完成 + 重试」），不发 answered。"""
    async def seed():
        async with db.async_session() as s:
            c = db.Conversation(username="u1", title="t")
            s.add(c)
            await s.flush()
            s.add(db.Message(conv_id=c.id, role="user", content="帮我写一句话",
                             meta={"client_pending_id": "k-errored"}, seq=1))
            s.add(db.Message(conv_id=c.id, role="assistant", content="前半段", status="error", seq=2,
                             meta={"interrupted": {"code": "UPSTREAM_TIMEOUT", "reason": "ReadTimeout"}}))
            await s.commit()
            return c.id

    cid = run_async(seed())
    st, _h, raw = post(env, env["toks"]["u1"], {"query": "帮我写一句话", "conv_id": cid,
                                                 "client_pending_id": "k-errored",
                                                 "kb_ids": [], "caps": {"agent": False, "i2t": False}})
    evs = sse_events(raw) if st == 200 else []
    kinds = types(evs)
    err = next((e for e in evs if e.get("type") == "error"), None)
    assert st == 200 and err and err.get("code") == "UPSTREAM_TIMEOUT" and err.get("partial") is True, (st, kinds)
    assert "answered" not in kinds and kinds[-1] == "done" and not env["calls"]


def test_best_basis_judges_by_rerank_scores_when_present():
    """D147：重排只精排预算内的前段，尾段带向量分——有重排分时只看重排分，两套分不混取。"""
    from hanhai_server.routers.chat import _best_basis
    mixed = {"a": {"score": 0.004, "scorer": "rerank"}, "b": {"score": 0.11, "scorer": "vec"}}
    assert _best_basis(mixed) == 0.004                       # 尾段向量分再高也不算起草依据
    assert _best_basis({"a": {"score": 0.3, "scorer": "rerank"}, "b": {"score": 0.11, "scorer": "vec"}}) == 0.3
    assert _best_basis({"b": {"score": 0.11, "scorer": "vec"}}) == 0.11     # 重排端点不可用：原口径取最高分
    assert _best_basis({}) == 0 and _best_basis({"x": {}}) == 0


def test_hard_disconnect_after_first_bytes_marks_cancelled(env):
    """STB-05：客户端在模型出字后硬断开。真断开有两种到达方式：任务取消抛 CancelledError、生成器悬在 yield 上
    被回收抛 GeneratorExit——两者都不是 Exception，此前接不到，落库按 done 写。这里走第②条：直接驱动流式响应的
    生成器、出了正文就 aclose()，断言半截回答按 cancelled 落库、不再落成 done。"""
    from hanhai_server import turnstats as ts
    from hanhai_server.routers import chat

    async def seed_user():
        async with db.async_session() as s:
            return (await s.execute(sa.select(db.User).where(db.User.username == "u1"))).scalar_one()

    u = run_async(seed_user())
    turn = ts.begin(u.username, None, False)
    resp = run_async(chat._chat_stream_impl(
        chat.ChatIn(query="帮我写一句话", kb_ids=[], caps={"agent": False, "i2t": False}), u, turn))
    agen = resp.body_iterator

    async def drive():
        async for ev in agen:
            if '"delta"' in ev:
                break                               # 出了正文就翻脸：不等 done，直接关流
        await agen.aclose()                         # 生成器在 yield 上被回收（真断开的第②条路径）
        await asyncio.sleep(0.4)                    # 回答落库收在独立任务里（D54），给它一拍

    run_async(drive())

    async def last_answer():
        async with db.async_session() as s:
            m = (await s.execute(sa.select(db.Message).where(db.Message.role == "assistant")
                                 .order_by(db.Message.id.desc()).limit(1))).scalar_one()
            return m.status, m.content

    status, content = run_async(last_answer())
    assert status == "cancelled", status            # 不再落成 done
    assert content.strip()                          # 出过字的半截正文照常落库
