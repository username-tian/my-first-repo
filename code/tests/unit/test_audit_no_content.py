# -*- coding: utf-8 -*-
"""三员分立红线（2026-12-04 打分整改 5-1 / 5-3，甲档 1）：
- 常见提问 / 出稿动作的审计记录（object 与 detail）不落用户输入原文——只有
  textproc.content_sig（"len=<字数> h=<sha256 前 8 位>"）与命中库 / 模型 / 场景等元数据；
- /api/screen/metrics 响应里没有失败任务的提示词与输入文件名，也没有知识库名
  （kb_top 已改为只回数量 kb_stat）。
进程内走完整链路（鉴权 → 业务 → 落审计），库是单元测试的临时 SQLite；对话轮复用
test_chat_turn 的假模型链路。排查口径：拿可疑问题串本地算 sha256 前 8 位
（textproc.content_hash8），对审计里的 h= 反查；原文一律不留。"""
import asyncio
import json
import secrets
import time
from types import SimpleNamespace

import httpx
import jwt
import pytest
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import db
from hanhai_server import retrieval as R
from hanhai_server.auth import JWT_SECRET, _thash
from hanhai_server.routers import agent_tasks, codelab, chat, gen, kb, memory, screen
from hanhai_server.seed import pseudo_vec
from hanhai_server.textproc import content_hash8, content_sig
from test_chat_turn import CHAIN, wipe_chat_rows

MARK_Q = "蓝方补给站使用几号预案"
MARK_GOAL = "整理滨海风电项目标书要点并出汇报稿"
MARK_PROMPT = "黄昏时分海面上一座灯塔的水彩画"
MARK_DOC = "滨海风电可研报告终稿.pdf"
MARK_KB = "滨海风电项目资料库"

WIPE_TABLES = ("audit_logs", "gen_jobs", "agent_tasks", "notifications", "usage_logs",
               "kb_spaces", "documents", "chunks", "doc_jobs")


async def _wipe_extra():
    async with db.async_session() as s:
        for tbl in WIPE_TABLES:
            await s.execute(sa.text(f"DELETE FROM {tbl}"))
        await s.commit()


@pytest.fixture
def env(monkeypatch, clean_db):
    """用户 + 令牌 + 假模型对话链路（收窄自 test_chat_turn.env，只留一条正常轮要用的桩）。"""
    from hanhai_server.main import app
    from hanhai_server import turnstats as ts
    now = int(time.time())

    async def seed():
        await wipe_chat_rows()
        await _wipe_extra()
        async with db.async_session() as s:
            toks = {}
            for name in ("u1",):
                s.add(db.User(username=name, display_name=name, role="user", pwd="x", status="active"))
                tok = jwt.encode({"sub": name, "role": "user", "iat": now * 1000, "exp": now + 3600,
                                  "jti": secrets.token_hex(4)}, JWT_SECRET, algorithm="HS256")
                s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now * 1000,
                                      exp=(now + 3600) * 1000, ts=time.strftime("%Y-%m-%d %H:%M:%S")))
                toks[name] = tok
            await s.commit()
            return toks

    toks = run_async(seed())

    def set_finish(reason):
        def _do(stats):
            stats["finish_reason"] = reason
        return _do

    async def no_distill(*a, **k):
        return None

    async def no_retr(*a, **k):
        return {"records": []}

    async def ctx_of(chain):
        return 32768, True

    async def no_queue(base):
        return 0

    async def fake_stream(msgs, chain, **kw):
        act = [set_finish("stop"), ("delta", "默认回答")]
        for item in act:
            if callable(item):
                item(kw.get("stats") or {})
                continue
            if item[0] == "delta" and kw.get("stats") is not None:
                kw["stats"]["model"] = "fake"      # 出内容即记实际服务的模型（与 llm_client 一致）
            yield item

    monkeypatch.setattr(memory, "distill_conv", no_distill)          # 记忆蒸馏不调模型
    monkeypatch.setattr(chat, "retrieve", no_retr)                   # 不查库（A7：统一入口 retrieve）
    monkeypatch.setattr(chat.cfg, "user_model_names", lambda *a, **k: ["fake"])
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: False)
    monkeypatch.setattr(chat, "build_chain", lambda want="", username="": [CHAIN[0]])
    monkeypatch.setattr(chat, "_model_ctx", ctx_of)
    monkeypatch.setattr(chat, "_WAIT_FIRST", 0.01)
    monkeypatch.setattr(chat, "_WAIT_EVERY", 0.01)
    monkeypatch.setattr(chat, "_QUEUE_MAX", 4)
    monkeypatch.setattr(chat._llm, "queued", no_queue)
    monkeypatch.setattr(chat._llm, "engine_load", lambda: {"active": 0, "waiting": 0, "engines": {}})
    monkeypatch.setattr(ts, "_inflight", 0)
    monkeypatch.setattr(ts, "_finish", ts.collections.Counter())
    monkeypatch.setattr(ts, "_recent", ts.collections.deque(maxlen=500))
    monkeypatch.setattr(ts, "_ttft", ts.collections.deque(maxlen=300))
    monkeypatch.setattr(ts, "_tps", ts.collections.deque(maxlen=300))
    monkeypatch.setattr(ts, "_per_user", ts.collections.Counter())
    monkeypatch.setattr(chat, "stream_chat", fake_stream)
    yield {"app": app, "tok": toks["u1"]}
    run_async(wipe_chat_rows())


def _sig_ok(row, mark):
    """审计行（object / detail）不带原文、带对的 len+h。"""
    blob = json.dumps({"object": row.object, "detail": row.detail}, ensure_ascii=False, default=str)
    assert mark not in blob, blob
    assert f"h={content_hash8(mark)}" in blob, blob
    assert f"len={len(mark)}" in blob, blob


def _last_audit(action):
    async def go():
        async with db.async_session() as s:
            return (await s.execute(
                sa.text("SELECT object, detail FROM audit_logs WHERE action = :a "
                        "ORDER BY id DESC LIMIT 1").bindparams(a=action))).fetchone()
    return run_async(go())


# ---------- content_sig 本体 ----------

def test_content_sig_shape():
    assert content_sig("abc").startswith("len=3 h=")
    assert content_sig("abc").endswith(content_hash8("abc"))
    assert content_sig("") == f"len=0 h={content_hash8('')}"
    assert content_hash8("abc") == content_hash8("abc") != content_hash8("abd")


# ---------- 提问 / 出稿动作的审计不含原文 ----------

def test_chat_qa_audit_has_no_question_text(env):
    body = {"query": MARK_Q, "kb_ids": [], "caps": {"agent": False, "i2t": False}}

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]),
                                     base_url="http://t") as c:
            async with c.stream("POST", "/api/chat/stream", json=body,
                                headers={"Authorization": "Bearer " + env["tok"]}) as r:
                assert r.status_code == 200
                await r.aread()
        await asyncio.sleep(0.05)          # 让落库跑完

    run_async(go())
    _sig_ok(_last_audit("chat_qa"), MARK_Q)


def test_retrieval_audit_has_no_query_text(clean_db, monkeypatch):
    async def prep(self, ctx, s):
        ctx.query = "改写后的差旅问题"
    monkeypatch.setattr(R.Retriever, "prepare", prep)

    out = run_async(R.retrieve(R.RetrQuery(query=MARK_Q, kb_ids=[]),
                               SimpleNamespace(username="u1")))
    assert out["rewrite"] == "改写后的差旅问题"     # 响应里改写句照给（本人可见），审计里不给
    row = _last_audit("retrieval")
    _sig_ok(row, MARK_Q)
    detail = json.loads(row.detail) if isinstance(row.detail, str) else row.detail
    assert detail["rewrite_sig"] == content_sig("改写后的差旅问题")
    assert "改写后的差旅问题" not in json.dumps(detail, ensure_ascii=False)


def test_kb_test_gen_agent_codelab_audits_have_no_input_text(monkeypatch, clean_db, tmp_path):
    u = SimpleNamespace(username="u1", role="user")

    # kb_test：库内检索调试——问题原文不落审计，库名作为元数据保留
    async def kb_seed():
        async with db.async_session() as s:
            k = db.KbSpace(name=MARK_KB, scope="personal", owner="u1", pub_status="private",
                           embed_model="")
            s.add(k)
            await s.flush()
            d = db.Document(kb_id=k.id, title="制度文档", version=1, enabled=True,
                            updated_at="2026-12-04", kind="doc", status="active")
            s.add(d)
            await s.flush()
            s.add(db.Chunk(doc_id=d.id, chunk_no=1, page_no=1,
                           content="第一条 为规范差旅管理，制定本办法。", embedding=pseudo_vec("第一条 为规范差旅管理，制定本办法。")))
            await s.commit()
            return k.id
    kid = run_async(kb_seed())
    run_async(kb.kb_test(kid, kb.TestQuery(query=MARK_Q, top_k=3), u))
    row = _last_audit("kb_test")
    assert f"kb={MARK_KB}" in row.object                 # 命中的库是元数据，保留
    _sig_ok(row, MARK_Q)

    # gen_t2i：文生图提交——提示词不落审计，模型元数据保留
    monkeypatch.setattr(gen, "spawn", lambda coro: coro.close())
    monkeypatch.setattr(gen.cfg, "effective_menus", lambda role: {"gent2i", "genvid"})
    monkeypatch.setattr(gen.cfg, "user_model_names", lambda user, kind: ["fake-img"])
    run_async(gen._submit("t2i", gen.GenIn(prompt=MARK_PROMPT), u))
    row = _last_audit("gen_t2i")
    _sig_ok(row, MARK_PROMPT)
    assert "fake-img" in json.dumps(row.detail, ensure_ascii=False)

    # agent_task_run：智能体任务目标不落审计（任务号 / 库 id / 模型保留）
    monkeypatch.setattr(agent_tasks.bgtask, "spawn", lambda coro: coro.close())
    run_async(agent_tasks.agent_run(agent_tasks.GoalIn(goal=MARK_GOAL), u))
    _sig_ok(_last_audit("agent_task_run"), MARK_GOAL)

    # codelab_ai：代码工坊助手提问不落审计，语言元数据进 detail
    monkeypatch.setattr(codelab.cfg, "user_model_names", lambda user, kind: ["fake"])
    monkeypatch.setattr(codelab.cfg, "user_default_model", lambda user: "fake")
    monkeypatch.setattr(codelab, "build_chain", lambda want="", username="": [CHAIN[0]])

    async def fake_complete(msgs, chain, **kw):
        return "好的"

    monkeypatch.setattr(codelab, "llm_complete", fake_complete)
    monkeypatch.setattr(codelab, "_ws", lambda username: str(tmp_path / "ws"))
    run_async(codelab.ai_help(codelab.AiIn(code="print(1)\n", question=MARK_Q, path="a.py"), u))
    row = _last_audit("codelab_ai")
    _sig_ok(row, MARK_Q)
    assert "Python" in json.dumps(row.detail, ensure_ascii=False)     # lang 元数据保留


def test_conv_rename_audit_has_no_title_text(env):
    conv_id = {}

    async def make_conv():
        async with db.async_session() as s:
            c = db.Conversation(username="u1", title="旧标题",
                                created_at=time.strftime("%m-%d %H:%M"))
            s.add(c)
            await s.commit()
            conv_id["id"] = c.id
    run_async(make_conv())

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]),
                                     base_url="http://t") as c:
            r = await c.patch(f"/api/chat/convs/{conv_id['id']}",
                              json={"title": MARK_Q + "的新标题"},
                              headers={"Authorization": "Bearer " + env["tok"]})
            assert r.status_code == 200, r.text
    run_async(go())
    row = _last_audit("conv_rename")
    assert "旧标题" not in row.object
    assert f"h={content_hash8('旧标题')}" in row.object
    _sig_ok(row, MARK_Q + "的新标题")


# ---------- 大屏响应不带业务内容 ----------

def test_screen_metrics_has_no_prompt_no_docname_no_kbname(clean_db):
    async def seed():
        async with db.async_session() as s:
            k = db.KbSpace(name=MARK_KB, scope="personal", owner="u1", pub_status="private",
                           embed_model="")
            s.add(k)
            await s.flush()
            s.add(db.Document(kb_id=k.id, title="制度文档", version=1, enabled=True,
                              updated_at="2026-12-04", kind="doc", status="active"))
            s.add(db.GenJob(kind="t2i", model="", prompt=MARK_PROMPT, status="failed",
                            owner="u1", created_at=time.strftime("%m-%d %H:%M")))
            s.add(db.DocJob(job_type="docgen", input_name=MARK_DOC, status="failed",
                            owner="u1", created_at=time.strftime("%H:%M")))
            await s.commit()
    run_async(seed())
    body = run_async(screen.metrics(SimpleNamespace(username="aud1", role="audit")))
    blob = json.dumps(body, ensure_ascii=False, default=str)
    for mark in (MARK_PROMPT, MARK_DOC, MARK_KB):
        assert mark not in blob, blob
    assert "kb_top" not in body and body["kb_stat"] == {"libs": 1, "docs": 1}
    for j in body["failed_jobs"]:
        assert "name" not in j and "prompt" not in j
        assert set(j) == {"id", "kind", "user", "ts"}
