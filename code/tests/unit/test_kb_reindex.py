# -*- coding: utf-8 -*-
"""按库重建切片索引（D152）：后台任务逐篇重切 + 重新向量化；进度接口；一次只跑一个库。

- _join_chunk_contents：已有的切片拼回正文时去掉上一轮留下的重叠（否则再重切会把重叠算两遍）；
- _run_reindex_job：长段落按新算法重切（≤ 700 字、相邻块带重叠）、文档版本号 +1、没有正文的记失败不中断、
  任务结束状态与通知落库、进程内的「正在重建」标记清掉；
- 接口：不可见 / 不可写的库 403、空库 400、另一个库正在重建 409 + Retry-After、正常发起登记 reindex 任务并写审计。
库是单元测试的临时 SQLite；向量走伪向量（库未配 embedding 模型），不碰引擎。"""
import httpx
import jwt
import pytest
import secrets
import sqlalchemy as sa
import time
from conftest import run_async

from hanhai_server import db
from hanhai_server.auth import JWT_SECRET, _thash
from hanhai_server.routers import kb as kb_router
from hanhai_server.seed import pseudo_vec

LONG = "".join(f"第{i}条 本条款规定相关事项按流程办理并报备。" for i in range(60))     # 约 1140 字、没有空行


async def _wipe(s):
    for q in (sa.select(db.KbIngestJob), sa.select(db.Chunk), sa.select(db.Document), sa.select(db.KbSpace),
              sa.select(db.Notification), sa.select(db.AuditLog), sa.select(db.LoginSession), sa.select(db.User)):
        for r in (await s.execute(q)).scalars().all():
            await s.delete(r)


@pytest.fixture
def env(monkeypatch, clean_db):
    from hanhai_server.main import app
    kb_router._reindex_running.clear()
    now = int(time.time())

    async def seed():
        toks, ids = {}, {}
        async with db.async_session() as s:
            await _wipe(s)
            for name in ("u1", "u2"):
                s.add(db.User(username=name, display_name=name, role="user", pwd="x", status="active"))
                tok = jwt.encode({"sub": name, "role": "user", "iat": now * 1000, "exp": now + 3600,
                                  "jti": secrets.token_hex(4)}, JWT_SECRET, algorithm="HS256")
                s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now * 1000, exp=now + 3600))
                toks[name] = tok
            k = db.KbSpace(name="重建验证库", scope="personal", owner="u1", pub_status="private", embed_model="")
            s.add(k)
            await s.flush()
            ids["kb"] = k.id
            k2 = db.KbSpace(name="空库", scope="personal", owner="u1", pub_status="private", embed_model="")
            s.add(k2)
            await s.flush()
            ids["kb_empty"] = k2.id
            d = db.Document(kb_id=k.id, title="长文档", version=1, enabled=True, updated_at="2026-12-02",
                            kind="doc", status="active")
            s.add(d)
            await s.flush()
            ids["doc"] = d.id
            for i in (1, 2):
                s.add(db.Chunk(doc_id=d.id, chunk_no=i, page_no=i, content=LONG, embedding=pseudo_vec(LONG)))
            s.add(db.Document(kb_id=k.id, title="链接条目", version=1, enabled=True, updated_at="2026-12-02",
                              kind="link", status="active"))
            s.add(db.Document(kb_id=k.id, title="没有正文的条目", version=1, enabled=True, updated_at="2026-12-02",
                              kind="doc", status="active"))
            await s.commit()
        return toks, ids
    toks, ids = run_async(seed())
    yield {"app": app, "toks": toks, "ids": ids}

    async def final():                          # 测完清空本次用到的表（clean_db 的 _wipe 不含这几张）
        async with db.async_session() as s:
            await _wipe(s)
            await s.commit()
    run_async(final())


def _h(tok):
    return {"Authorization": "Bearer " + tok}


async def _call(env, method, path, tok, json_body=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
        r = await c.request(method, path, headers=_h(tok), json=json_body)
        return r.status_code, r.json(), dict(r.headers)


async def _rows(model, **where):
    async with db.async_session() as s:
        q = sa.select(model)
        for k, v in where.items():
            q = q.where(getattr(model, k) == v)
        return [dict(r.__dict__) for r in (await s.execute(q)).scalars().all()]


def test_join_chunk_contents_strips_previous_overlap():
    body1 = "".join(f"第{i}句：本条款规定相关事项按流程办理。" for i in range(40))     # 每句都不同，便于数重叠
    tail = body1[-40:]
    old = [body1, tail + "\n" + "".join(f"续{i}段内容。" for i in range(40)), "第三段。" * 30]
    joined = kb_router._join_chunk_contents(old)
    assert joined.count(tail) == 1 and joined.startswith(body1) and "续39段内容。" in joined and "第三段。" in joined
    assert kb_router._join_chunk_contents([]) == ""


def test_reparse_single_document_strips_previous_overlap(env):
    """单篇「重新解析」与按库重建走同一条路：拼回正文先去掉上一轮的重叠。此前它直接用空行拼接，D152 的 50 字重叠
    会在再重切时被算两遍（每重新解析一次多一遍）。"""
    ids, tok = env["ids"], env["toks"]["u1"]
    body = "".join(f"第{i}句：本条款规定相关事项按流程办理。" for i in range(60))     # 每句都不同，便于数重叠
    tail = body[-50:]

    async def seed_chunks():
        async with db.async_session() as s:
            for r in (await s.execute(sa.select(db.Chunk))).scalars().all():              # 换成本用例的两片
                await s.delete(r)
            await s.flush()
            for i, c in enumerate((body, tail + "\n" + "续写内容。" * 40), 1):            # 上一轮按 D152 切出的两片
                s.add(db.Chunk(doc_id=ids["doc"], chunk_no=i, page_no=i, content=c, embedding=pseudo_vec(c)))
            await s.commit()
    run_async(seed_chunks())
    st, r, _h = run_async(_call(env, "POST", f"/api/kb/documents/{ids['doc']}/reparse", tok))
    assert st == 200 and r.get("chunks", 0) >= 1, (st, r)
    chunks = sorted(run_async(_rows(db.Chunk, doc_id=ids["doc"])), key=lambda c: c["chunk_no"])
    text = kb_router._join_chunk_contents([c["content"] for c in chunks])                # 去掉这一轮的重叠
    assert text.count(tail) == 1 and text.count("续写内容。") == 40, (text.count(tail), text.count("续写内容。"))


def test_reindex_job_resplits_documents_and_reports(env):
    ids = env["ids"]
    kb_router._reindex_running.add(ids["kb"])
    run_async(kb_router._run_reindex_job(10 ** 6, ids["kb"], "u1"))        # 没有任务行：直接结束、不炸
    assert not kb_router._reindex_running

    async def mk_job():
        async with db.async_session() as s:
            j = db.KbIngestJob(kb_id=ids["kb"], username="u1", total=2, status="running", results=[],
                               kind="reindex", created_at="t")
            s.add(j)
            await s.commit()
            return j.id
    jid = run_async(mk_job())
    kb_router._reindex_running.add(ids["kb"])
    run_async(kb_router._run_reindex_job(jid, ids["kb"], "u1"))
    assert not kb_router._reindex_running
    chunks = run_async(_rows(db.Chunk, doc_id=ids["doc"]))
    chunks.sort(key=lambda c: c["chunk_no"])
    assert len(chunks) >= 4 and all(len(c["content"]) <= 700 + 50 for c in chunks)   # 两片 1140 字 → 各拆成 ≤700 的两片
    assert [c["page_no"] for c in chunks] == list(range(1, len(chunks) + 1))
    # D152 词法倒排：重建后每片的词项按新正文重写，旧的随切片级联删掉（没有指向已删切片的词项）
    from hanhai_server import lexindex
    terms = run_async(_rows(db.ChunkTerm))
    live_ids = {c["id"] for c in run_async(_rows(db.Chunk))}
    assert {t["chunk_id"] for t in terms} <= live_ids
    for c in chunks:
        assert sorted(t["term"] for t in terms if t["chunk_id"] == c["id"]) == lexindex.terms_of(c["content"])
    for prev, nxt in zip(chunks, chunks[1:]):
        head = nxt["content"].split("\n")[0]
        assert head and prev["content"].endswith(head)                               # 相邻块带重叠
    docs = run_async(_rows(db.Document, id=ids["doc"]))
    assert docs[0]["version"] == 2
    assert run_async(_rows(db.Document, id=ids["doc"] + 1))[0]["version"] == 1   # 链接条目不参与重建
    jobs = run_async(_rows(db.KbIngestJob, id=jid))
    j = jobs[0]
    assert j["status"] == "done" and j["done"] == 1 and j["failed"] == 1 and j["finished_at"]
    assert any(r.get("doc") == "没有正文的条目" and not r.get("ok") for r in j["results"])
    assert any(r.get("doc") == "长文档" and r.get("before") == 2 and r.get("chunks") == len(chunks) for r in j["results"])
    notes = run_async(_rows(db.Notification, username="u1"))
    assert notes and "重建完成" in notes[-1]["title"]


def test_reindex_api_guards_and_start(env, monkeypatch):
    t, ids = env["toks"], env["ids"]
    st, r, _h = run_async(_call(env, "GET", f"/api/kb/spaces/{ids['kb']}/reindex", t["u2"]))
    assert st == 403
    st, r, _h = run_async(_call(env, "GET", f"/api/kb/spaces/{ids['kb']}/reindex", t["u1"]))
    assert st == 200 and r == {}                                              # 没发起过：空对象
    st, r, _h = run_async(_call(env, "POST", f"/api/kb/spaces/{ids['kb_empty']}/reindex", t["u1"]))
    assert st == 400 and "没有可重建" in r["detail"]
    kb_router._reindex_running.add(999)
    try:
        st, r, hdr = run_async(_call(env, "POST", f"/api/kb/spaces/{ids['kb']}/reindex", t["u1"]))
        assert st == 409 and "正在重建" in r["detail"] and hdr.get("retry-after") == "60"
    finally:
        kb_router._reindex_running.clear()
    spawned = []

    def fake_spawn(coro):
        spawned.append(coro)
        coro.close()
    monkeypatch.setattr("hanhai_server.bgtask.spawn", fake_spawn)
    st, r, _h = run_async(_call(env, "POST", f"/api/kb/spaces/{ids['kb']}/reindex", t["u1"]))
    assert st == 200 and r["total"] == 2 and r["job_id"] and len(spawned) == 1
    assert kb_router._reindex_running == {ids["kb"]}
    kb_router._reindex_running.clear()
    jobs = run_async(_rows(db.KbIngestJob, kb_id=ids["kb"]))
    assert jobs and jobs[-1]["kind"] == "reindex" and jobs[-1]["status"] == "running" and jobs[-1]["total"] == 2
    st, r, _h = run_async(_call(env, "GET", f"/api/kb/spaces/{ids['kb']}/reindex", t["u1"]))
    assert st == 200 and r["id"] == jobs[-1]["id"] and r["total"] == 2 and r["by"] == "u1" and r["chunk_size"] == 700
    audits = run_async(_rows(db.AuditLog, user="u1"))
    assert any(a["action"] == "kb_reindex" for a in audits)
