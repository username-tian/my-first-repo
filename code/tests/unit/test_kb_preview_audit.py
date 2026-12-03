# -*- coding: utf-8 -*-
"""切片预览接口（GET /api/kb/documents/{id}/chunks）的审计留痕：
- 可见文档预览 → 一条 kb_doc_preview（谁、哪份文档、多少切片 / 多少字），响应体不变；
- 不可见文档 → 照旧 403，并有一条 kb_doc_preview_denied（带原因）；不存在 / 已删除 → 404 + 拒绝审计；
- 审计写入失败不影响响应（容错写，只记 warning）；
- 预览不记成 export：/kb/exports「导出记录」不被预览刷屏。
进程内走完整接口链路（鉴权 → 处理 → 落库），库是单元测试的临时 SQLite。"""
import httpx
import jwt
import logging
import secrets
import sqlalchemy as sa
import time

import pytest
from conftest import run_async

from hanhai_server import audit, db
from hanhai_server.auth import JWT_SECRET, _thash
from hanhai_server.seed import pseudo_vec

CHUNKS = ["第一条 为规范差旅管理，制定本办法。", "第二条 本办法适用于全体员工。", "第三条 本办法自发布之日起施行。"]


async def _wipe(s):
    for q in (sa.select(db.AuditLog), sa.select(db.LoginSession), sa.select(db.User), sa.select(db.Chunk),
              sa.select(db.Document), sa.select(db.KbSpace),
              sa.select(db.Setting).where(db.Setting.key == "audit_sig_since")):
        for r in (await s.execute(q)).scalars().all():
            await s.delete(r)


@pytest.fixture
def env(monkeypatch, clean_db):
    monkeypatch.setenv("HANHAI_AUDIT_KEY", "kb-preview-audit-key-" + "k" * 40)
    audit._key_cache = None
    from hanhai_server.main import app
    now, toks, ids = int(time.time()), {}, {}

    async def seed():
        async with db.async_session() as s:
            await _wipe(s)
            for name in ("u1", "u2"):
                s.add(db.User(username=name, display_name=name, role="user", pwd="x", status="active"))
                tok = jwt.encode({"sub": name, "role": "user", "iat": now * 1000, "exp": now + 3600,
                                  "jti": secrets.token_hex(4)}, JWT_SECRET, algorithm="HS256")
                s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now * 1000, exp=now + 3600))
                toks[name] = tok
            k1 = db.KbSpace(name="预览验证库", scope="personal", owner="u1", pub_status="private", embed_model="")
            k2 = db.KbSpace(name="别人的库", scope="personal", owner="u2", pub_status="private", embed_model="")
            s.add_all([k1, k2])
            await s.flush()
            ids["kb"], ids["kb_other"] = k1.id, k2.id
            d1 = db.Document(kb_id=k1.id, title="制度文档", version=1, enabled=True, updated_at="2026-12-03",
                             kind="doc", status="active")
            d2 = db.Document(kb_id=k1.id, title="已删除条目", version=1, enabled=True, updated_at="2026-12-03",
                             kind="doc", status="deleted")
            d3 = db.Document(kb_id=k2.id, title="自己的文档", version=1, enabled=True, updated_at="2026-12-03",
                             kind="doc", status="active")
            d4 = db.Document(kb_id=k1.id, title="没有正文的条目", version=1, enabled=True, updated_at="2026-12-03",
                             kind="doc", status="active")
            s.add_all([d1, d2, d3, d4])
            await s.flush()
            ids["doc"], ids["doc_deleted"], ids["doc_other"] = d1.id, d2.id, d3.id
            ids["doc_empty"] = d4.id
            for no, c in enumerate(CHUNKS, 1):
                s.add(db.Chunk(doc_id=d1.id, chunk_no=no, page_no=no, content=c, embedding=pseudo_vec(c)))
                s.add(db.Chunk(doc_id=d2.id, chunk_no=no, page_no=no, content=c, embedding=pseudo_vec(c)))
            s.add(db.Chunk(doc_id=d3.id, chunk_no=1, page_no=1, content="自己的正文", embedding=pseudo_vec("x")))
            await s.commit()
    run_async(seed())
    yield {"app": app, "toks": toks, "ids": ids}

    async def final():                          # 测完清空本次用到的表（clean_db 的 _wipe 不含这几张）
        async with db.async_session() as s:
            await _wipe(s)
            await s.commit()
        audit._key_cache = None
    run_async(final())


async def _call(env, path, tok):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
        r = await c.get(path, headers={"Authorization": "Bearer " + tok})
        return r.status_code, r.json()


def _rows(action):
    async def go():
        async with db.async_session() as s:
            return [dict(r.__dict__) for r in (await s.execute(
                sa.select(db.AuditLog).where(db.AuditLog.action == action)
                .order_by(db.AuditLog.id))).scalars().all()]
    return run_async(go())


def _verify_ok():
    async def go():
        async with db.async_session() as s:
            return await audit.verify_chain(s)
    return run_async(go())["ok"]


def _path(env, key="doc"):
    return f"/api/kb/documents/{env['ids'][key]}/chunks"


def test_visible_preview_writes_audit_with_counts(env):
    ids, tok = env["ids"], env["toks"]["u1"]
    st, body = run_async(_call(env, _path(env), tok))
    assert st == 200 and body == CHUNKS, (st, body)                  # 响应体与改动前一致：按序的切片正文
    rows = _rows("kb_doc_preview")
    assert len(rows) == 1, rows
    a = rows[0]
    assert a["user"] == "u1" and a["object"] == "doc=制度文档", a
    assert a["detail"] == {"kb": "预览验证库", "chunks": 3, "chars": sum(len(c) for c in CHUNKS),
                           "doc_id": ids["doc"]}, a
    assert len(a["ts"]) == 19 and len(a["hash"]) == 64              # 带日期、在签名链上
    assert _rows("kb_doc_preview_denied") == [] and _verify_ok()

    st, exports = run_async(_call(env, "/api/kb/exports", tok))
    assert st == 200 and exports == []                               # 预览不是 export：导出记录不被刷屏

    st, body = run_async(_call(env, _path(env, "doc_empty"), tok))     # 没有正文的条目：请求照样留痕
    assert st == 200 and body == []
    assert _rows("kb_doc_preview")[-1]["detail"] == {"kb": "预览验证库", "chunks": 0, "chars": 0,
                                                      "doc_id": ids["doc_empty"]}


def test_invisible_doc_is_403_with_a_denial_audit(env):
    ids, t = env["ids"], env["toks"]
    st, body = run_async(_call(env, _path(env), t["u2"]))
    assert st == 403 and body == {"detail": "该文档所在知识库对您不可见"}, (st, body)   # 对外行为不变
    rows = _rows("kb_doc_preview_denied")
    assert len(rows) == 1, rows
    a = rows[0]
    assert a["user"] == "u2" and a["object"] == f"doc#{ids['doc']} 制度文档", a
    assert a["detail"] == {"status": 403, "reason": "该文档所在知识库对您不可见",
                           "kb_id": ids["kb"], "kb": "预览验证库"}, a
    assert _rows("kb_doc_preview") == []

    st, body = run_async(_call(env, _path(env, "doc_other"), t["u2"]))      # 同一人看自己的文档照常
    assert st == 200 and body == ["自己的正文"]
    assert [r["user"] for r in _rows("kb_doc_preview")] == ["u2"]
    assert _verify_ok()


def test_missing_and_deleted_docs_are_404_with_a_denial_audit(env):
    ids, tok = env["ids"], env["toks"]["u1"]
    st, body = run_async(_call(env, "/api/kb/documents/999999/chunks", tok))
    assert st == 404 and body == {"detail": "文档不存在"}, (st, body)
    st, body = run_async(_call(env, _path(env, "doc_deleted"), tok))
    assert st == 404 and body == {"detail": "文档不存在"}, (st, body)
    rows = _rows("kb_doc_preview_denied")
    assert len(rows) == 2, rows
    assert rows[0]["user"] == "u1" and rows[0]["object"] == "doc#999999", rows[0]
    assert rows[0]["detail"] == {"status": 404, "reason": "文档不存在"}, rows[0]       # 真不存在的：只有编号
    assert rows[1]["object"] == f"doc#{ids['doc_deleted']} 已删除条目", rows[1]
    assert rows[1]["detail"] == {"status": 404, "reason": "文档不存在",
                                 "kb_id": ids["kb"], "kb": "预览验证库"}, rows[1]      # 已删除的：审计里说清是哪一条
    assert _rows("kb_doc_preview") == []


def test_audit_write_failure_does_not_affect_the_response(env, monkeypatch, caplog):
    """审计写失败（这里让落链的那一步抛错）：三种响应照常，只记 warning；链上不多出半条记录。"""
    t = env["toks"]

    async def boom(*a, **k):
        raise RuntimeError("数据库不可写")
    monkeypatch.setattr(audit, "write_bg", boom)
    with caplog.at_level(logging.WARNING, logger="hanhai_server.audit"):
        st, body = run_async(_call(env, _path(env), t["u1"]))
        assert st == 200 and body == CHUNKS, (st, body)
        st, body = run_async(_call(env, _path(env), t["u2"]))
        assert st == 403 and body == {"detail": "该文档所在知识库对您不可见"}, (st, body)
        st, body = run_async(_call(env, "/api/kb/documents/999999/chunks", t["u1"]))
        assert st == 404 and body == {"detail": "文档不存在"}, (st, body)
    assert _rows("kb_doc_preview") == [] and _rows("kb_doc_preview_denied") == []
    msgs = [rec.getMessage() for rec in caplog.records]
    assert sum("审计写入失败" in m for m in msgs) == 3, msgs
    assert any("kb_doc_preview_denied" in m and "u2" in m for m in msgs), msgs
