# -*- coding: utf-8 -*-
"""产物与附件在线预览接口（GET /api/files/{id}/preview、GET /api/jobs/{id}/preview）的审计留痕
（2026-12-04，对齐知识库切片预览 kb_doc_preview 的口径——预览与下载等价于把整份内容给出去）：
- 本人预览 → 一条 file_preview / artifact_preview：谁、哪份（编号 + 文件名）、体量多少字节
  （size_bytes 取登记列 / stat，不为审计多读文件）；文件正文不进审计链；
- 保密员监督预览照旧只记 sec_artifact_inspect，不重复记 file_preview / artifact_preview；
- 他人 403、不存在 404：无预览审计；
- 审计写失败不影响响应（容错写，只记 warning），链校验仍通过。
附件与产物都用真 PDF（native 路径原样返回），不依赖 LibreOffice。"""
import json
import logging
import secrets
import time

import httpx
import jwt
import pytest
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import audit, db
from hanhai_server.auth import JWT_SECRET, _thash

# 文件正文里的标记串：断言它不出现在审计记录里（正文不进链）
BODY_MARK = "预览正文标记PvBODY-20261204"
PDF_BYTES = b"%PDF-1.4\n" + BODY_MARK.encode("utf-8") + b"\n%%EOF\n"


async def _wipe(s):
    for q in (sa.select(db.AuditLog), sa.select(db.LoginSession), sa.select(db.User),
              sa.select(db.FileUpload), sa.select(db.DocJob),
              sa.select(db.Setting).where(db.Setting.key == "audit_sig_since")):
        for r in (await s.execute(q)).scalars().all():
            await s.delete(r)


@pytest.fixture
def env(monkeypatch, clean_db, tmp_path):
    monkeypatch.setenv("HANHAI_AUDIT_KEY", "file-preview-audit-key-" + "k" * 40)
    audit._key_cache = None
    from hanhai_server.main import app
    src = tmp_path / "说明.pdf"
    src.write_bytes(PDF_BYTES)
    art = tmp_path / "报告.pdf"
    art.write_bytes(PDF_BYTES)
    now, toks, ids = int(time.time()), {}, {}

    async def seed():
        async with db.async_session() as s:
            await _wipe(s)
            for name, role in (("u1", "user"), ("u2", "user"), ("s1", "sec")):
                s.add(db.User(username=name, display_name=name, role=role, pwd="x", status="active"))
                tok = jwt.encode({"sub": name, "role": role, "iat": now * 1000, "exp": now + 3600,
                                  "jti": secrets.token_hex(4)}, JWT_SECRET, algorithm="HS256")
                s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now * 1000, exp=now + 3600))
                toks[name] = tok
            f = db.FileUpload(owner="u1", filename="说明.pdf", path=str(src),
                              size=src.stat().st_size, ts="t")
            j = db.DocJob(job_type="chatdoc", input_name="产物", status="done", owner="u1",
                          artifact=str(art), created_at="t")
            s.add_all([f, j])
            await s.flush()
            ids["file"], ids["job"] = f.id, j.id
            await s.commit()
    run_async(seed())
    yield {"app": app, "toks": toks, "ids": ids, "size": src.stat().st_size}

    async def final():
        async with db.async_session() as s:
            await _wipe(s)
            await s.commit()
        audit._key_cache = None
    run_async(final())


async def _get(env, tok, path):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
        return await c.get(path, headers={"Authorization": "Bearer " + tok})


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


def _no_body_text(row):
    """这条审计的可见字段里不含文件正文标记（正文不进审计链）。"""
    blob = (row["object"] or "") + json.dumps(row["detail"], ensure_ascii=False)
    assert BODY_MARK not in blob, blob


def test_owner_file_preview_writes_audit_with_size(env):
    tok, fid = env["toks"]["u1"], env["ids"]["file"]
    r = run_async(_get(env, tok, f"/api/files/{fid}/preview"))
    assert r.status_code == 200 and r.content == PDF_BYTES                    # 响应与改动前一致
    assert r.headers["x-preview-kind"] == "pdf" and r.headers["x-preview-mode"] == "native"
    rows = _rows("file_preview")
    assert len(rows) == 1, rows
    a = rows[0]
    assert a["user"] == "u1" and a["object"] == f"file{fid} 说明.pdf", a
    assert a["detail"] == {"name": "说明.pdf", "size_bytes": env["size"], "file_id": fid}, a
    assert len(a["ts"]) == 19 and len(a["hash"]) == 64                        # 带日期、在签名链上
    _no_body_text(a)
    assert _rows("artifact_preview") == [] and _verify_ok()


def test_owner_artifact_preview_writes_audit_with_size(env):
    tok, jid = env["toks"]["u1"], env["ids"]["job"]
    r = run_async(_get(env, tok, f"/api/jobs/{jid}/preview"))
    assert r.status_code == 200 and r.content == PDF_BYTES
    rows = _rows("artifact_preview")
    assert len(rows) == 1, rows
    a = rows[0]
    assert a["user"] == "u1" and a["object"] == f"job{jid} 报告.pdf", a
    assert a["detail"] == {"name": "报告.pdf", "size_bytes": env["size"], "job_id": jid}, a
    _no_body_text(a)
    assert _rows("file_preview") == [] and _verify_ok()


def test_other_user_and_sec_leave_no_preview_audit(env):
    """u2 403、不存在 404：无预览审计；保密员监督预览只记 sec_artifact_inspect。"""
    t, ids = env["toks"], env["ids"]
    assert run_async(_get(env, t["u2"], f"/api/files/{ids['file']}/preview")).status_code == 403
    assert run_async(_get(env, t["u2"], f"/api/jobs/{ids['job']}/preview")).status_code == 403
    assert run_async(_get(env, t["u1"], "/api/files/99999/preview")).status_code == 404
    assert run_async(_get(env, t["u1"], "/api/jobs/99999/preview")).status_code == 404
    assert _rows("file_preview") == [] and _rows("artifact_preview") == []
    r = run_async(_get(env, t["s1"], f"/api/files/{ids['file']}/preview"))
    assert r.status_code == 200 and r.content == PDF_BYTES
    r = run_async(_get(env, t["s1"], f"/api/jobs/{ids['job']}/preview"))
    assert r.status_code == 200 and r.content == PDF_BYTES
    assert _rows("file_preview") == [] and _rows("artifact_preview") == []
    sec = _rows("sec_artifact_inspect")
    assert len(sec) == 2 and all(row["user"] == "s1" for row in sec), sec      # 保密员通道口径不变
    assert _verify_ok()


def test_audit_write_failure_does_not_affect_the_response(env, monkeypatch, caplog):
    """审计写失败：响应照常 200，只记一条 warning，链上不多出半条记录。"""
    tok, fid = env["toks"]["u1"], env["ids"]["file"]

    async def boom(*a, **k):
        raise RuntimeError("数据库不可写")
    monkeypatch.setattr(audit, "write_bg", boom)
    with caplog.at_level(logging.WARNING, logger="hanhai_server.audit"):
        r = run_async(_get(env, tok, f"/api/files/{fid}/preview"))
        assert r.status_code == 200 and r.content == PDF_BYTES
    assert _rows("file_preview") == []
    msgs = [rec.getMessage() for rec in caplog.records]
    assert sum("审计写入失败" in m for m in msgs) == 1, msgs
