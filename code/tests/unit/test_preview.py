# -*- coding: utf-8 -*-
"""文件预览（D141 ①项）：对话里 Word / PPT / Excel / 老格式与上传附件点开即看。

- preview.kind_of：扩展名 → 预览方式；PDF / 图片 / 文本原样给，办公格式才转换，其它看不了；
- preview.abuild：没装 soffice 时退到「文本概览 PDF」（页首标注、正文来自 textproc），结果按文件指纹
  缓存——同一份只转一次，文件变了重转；
- 接口：GET /api/files/{id} 取回附件原件（仅上传者；保密员监督下载记审计；他人 403）；
  GET /api/files/{id}/preview 与 /api/jobs/{id}/preview 以 inline 返回并带 X-Preview-Kind / X-Preview-Mode，
  不支持的类型 415、不存在 404；
- 历史接口：D141 之前只存文件名的老消息，按本人同名上传回查 file_ids（只改响应不改库）。"""
import secrets
import time
from urllib.parse import unquote

import httpx
import jwt
import pytest
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import db, preview
from hanhai_server.auth import JWT_SECRET, _thash

WIPE = ("messages", "conversations", "file_uploads", "doc_jobs", "audit_logs", "login_sessions", "users")


async def wipe():
    async with db.async_session() as s:
        for t in WIPE:
            await s.execute(sa.text(f"DELETE FROM {t}"))
        await s.commit()


@pytest.mark.parametrize("name,kind", [("a.docx", "office"), ("A.PDF", "pdf"), ("x.png", "img"), ("t.md", "text"),
                                       ("p.pptx", "office"), ("s.xlsx", "office"), ("老文档.doc", "office"),
                                       ("z.zip", ""), ("noext", "")])
def test_kind_of(name, kind):
    assert preview.kind_of(name) == kind


def test_build_native_and_unsupported(tmp_path, monkeypatch):
    """PDF / 图片 / 文本原样给（mode=native），不支持的类型 kind=''。"""
    monkeypatch.setattr(preview, "CACHE_DIR", str(tmp_path / "cache"))
    for n in ("a.pdf", "b.png", "c.md"):
        p = tmp_path / n
        p.write_bytes(b"x")
        assert run_async(preview.abuild(str(p), n)) == (str(p), preview.kind_of(n), "native")
    p = tmp_path / "z.zip"
    p.write_bytes(b"x")
    assert run_async(preview.abuild(str(p), "z.zip")) == (str(p), "", "native")


def test_build_falls_back_to_text_outline_without_soffice(tmp_path, monkeypatch):
    """没装 soffice：docx 退到文本概览 PDF（页首标注 + 抽出的正文），按文件指纹缓存；文件变了重转。"""
    from docx import Document
    monkeypatch.setattr(preview, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(preview, "soffice_path", lambda: "")
    calls = []
    real = preview.text_pdf

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(preview, "text_pdf", counted)
    d = tmp_path / "样例.docx"
    doc = Document()
    doc.add_paragraph("预览测试：这是第一段正文。")
    doc.save(str(d))
    out, kind, mode = run_async(preview.abuild(str(d), d.name, preview.default_font()))
    assert (kind, mode) == ("office", "text") and out.endswith(".pdf")
    data = open(out, "rb").read()
    from pypdf import PdfReader
    page_text = "".join(p.extract_text() for p in PdfReader(out).pages)
    assert data.startswith(b"%PDF") and "这是第一段正文" in page_text and "版式不保真" in page_text   # 正文 + 页首标注
    assert run_async(preview.abuild(str(d), d.name)) == (out, kind, "text") and len(calls) == 1   # 第二次走缓存
    doc.add_paragraph("又加了一段，文件指纹变了。")
    doc.save(str(d))
    out2, _, mode2 = run_async(preview.abuild(str(d), d.name))
    assert out2 != out and mode2 == "text" and len(calls) == 2


def test_text_pdf_without_cJK_font(tmp_path):
    """没有自托管字体也不报错：中文折成 '?'，仍是合法 PDF。"""
    p = tmp_path / "a.txt"
    p.write_text("hello 中文", encoding="utf-8")
    assert preview.text_pdf(str(p), "a.txt", "").startswith(b"%PDF")


def test_failed_conversion_is_not_cached_and_mode_is_stored(tmp_path, monkeypatch):
    """装了 soffice 却没转成（超时 / 被强杀 / 文件坏）：文本概览只给这一次、不落缓存——下次预览会再试转换；
    转成功的结果连同方式一起缓存（sidecar），命中时如实报 soffice。"""
    import os
    from pathlib import Path
    from docx import Document
    monkeypatch.setattr(preview, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(preview, "soffice_path", lambda: "soffice")
    calls = []

    async def flaky(src, owner):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("转换超时（>1s）")
        return b"%PDF-1.7 converted"
    monkeypatch.setattr(preview, "_soffice_pdf", flaky)
    d = tmp_path / "坏文件.docx"
    Document().save(str(d))
    out, kind, mode = run_async(preview.abuild(str(d), d.name, preview.default_font(), "u1"))
    # 这一次给的是临时文件（tmp- 前缀、由预览接口发完即删），缓存路径上什么都没有
    assert (kind, mode) == ("office", "text") and os.path.basename(out).startswith("tmp-") and not Path(out).read_bytes()[:4] == b""
    assert Path(out).read_bytes().startswith(b"%PDF") and not os.path.exists(preview._cache(str(d))) and len(calls) == 1
    out, _, mode = run_async(preview.abuild(str(d), d.name, preview.default_font(), "u1"))
    assert mode == "soffice" and Path(out).read_bytes().startswith(b"%PDF") and len(calls) == 2
    out3, _, mode3 = run_async(preview.abuild(str(d), d.name, preview.default_font(), "u1"))     # 命中缓存
    assert (out3, mode3) == (out, "soffice") and len(calls) == 2 and preview._cached_mode(out) == "soffice"
    assert Path(out + ".mode").exists()


def _docx(path, text):
    from docx import Document
    d = Document()
    d.add_paragraph(text)
    d.save(str(path))


def _pptx(path, text):
    from pptx import Presentation
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[1]).shapes.title.text = text
    prs.save(str(path))


@pytest.fixture
def env(monkeypatch, clean_db, tmp_path):
    """u1 两份附件 + 一份看不了的；u1 两个产物（PDF 原样给、PPTX 转换）；u2 普通用户；s1 保密员。"""
    from hanhai_server.main import app
    monkeypatch.setattr(preview, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(preview, "soffice_path", lambda: "")   # 单测不依赖本机是否装了 LibreOffice
    d = tmp_path
    (d / "说明.txt").write_text("第一行\n第二行\n", encoding="utf-8")
    _docx(d / "方案.docx", "方案正文")
    (d / "数据.zip").write_bytes(b"PK\x03\x04\x00\x00")
    (d / "报告.pdf").write_bytes(b"%PDF-1.4 fake pdf body")
    _pptx(d / "幻灯.pptx", "第一页标题")
    now = int(time.time())

    async def seed():
        await wipe()
        toks, ids = {}, {}
        async with db.async_session() as s:
            for name, role in (("u1", "user"), ("u2", "user"), ("s1", "sec")):
                s.add(db.User(username=name, display_name=name, role=role, pwd="x", status="active"))
                tok = jwt.encode({"sub": name, "role": role, "iat": now * 1000, "exp": now + 3600,
                                  "jti": secrets.token_hex(4)}, JWT_SECRET, algorithm="HS256")
                s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now * 1000, exp=now + 3600))
                toks[name] = tok
            for n, sz in (("说明.txt", 12), ("方案.docx", 100), ("数据.zip", 8)):
                f = db.FileUpload(owner="u1", filename=n, path=str(d / n), size=sz, ts="t")
                s.add(f)
                await s.flush()
                ids[n] = f.id
            for n in ("报告.pdf", "幻灯.pptx"):
                j = db.DocJob(job_type="chatdoc", input_name="产物", status="done", owner="u1",
                              artifact=str(d / n), created_at="t")
                s.add(j)
                await s.flush()
                ids[n] = j.id
            c = db.Conversation(username="u1", title="t")
            s.add(c)
            await s.flush()
            ids["conv"] = c.id
            # 老消息：只有文件名、没有 file_ids（D141 之前落库的样子）
            s.add(db.Message(conv_id=c.id, role="user", content="看看附件",
                             meta={"files": ["说明.txt", "方案.docx", "不存在的.docx"]}, seq=1))
            await s.commit()
        return toks, ids
    toks, ids = run_async(seed())
    return {"app": app, "toks": toks, "ids": ids, "dir": d}


def _h(tok):
    return {"Authorization": "Bearer " + tok}


async def _get(env, tok, path):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
        return await c.get(path, headers=_h(tok))


def test_download_original_and_access_control(env):
    """原件可取回（attachment + 原文件名）；他人 403；保密员可监督下载且记审计；不存在 404。"""
    t, ids = env["toks"], env["ids"]
    r = run_async(_get(env, t["u1"], f"/api/files/{ids['方案.docx']}"))
    assert r.status_code == 200 and r.content == open(env["dir"] / "方案.docx", "rb").read()
    cd = unquote(r.headers["content-disposition"])   # 非_ascii 文件名按 RFC 5987 编码成 filename*=utf-8''…
    assert cd.startswith("attachment") and "方案.docx" in cd
    assert run_async(_get(env, t["u2"], f"/api/files/{ids['方案.docx']}")).status_code == 403
    r = run_async(_get(env, t["s1"], f"/api/files/{ids['方案.docx']}"))
    assert r.status_code == 200

    async def audited():
        async with db.async_session() as s:
            return (await s.execute(sa.text(
                "select count(*) from audit_logs where action='sec_artifact_inspect' and \"user\"='s1'"))).scalar()
    assert run_async(audited()) == 1
    assert run_async(_get(env, t["u1"], "/api/files/99999")).status_code == 404


def test_preview_files(env):
    """文本原样给（kind=text）；docx 转换（这里没 soffice → 文本概览，mode=text）；不支持的类型 415。"""
    t, ids = env["toks"], env["ids"]
    r = run_async(_get(env, t["u1"], f"/api/files/{ids['说明.txt']}/preview"))
    assert r.status_code == 200 and r.headers["x-preview-kind"] == "text" and r.headers["x-preview-mode"] == "native"
    assert "第一行" in r.text and "inline" in r.headers["content-disposition"]
    r = run_async(_get(env, t["u1"], f"/api/files/{ids['方案.docx']}/preview"))
    assert r.status_code == 200 and r.headers["x-preview-kind"] == "office" and r.headers["x-preview-mode"] == "text"
    assert r.headers["content-type"].startswith("application/pdf") and r.content.startswith(b"%PDF")
    r = run_async(_get(env, t["u1"], f"/api/files/{ids['数据.zip']}/preview"))
    assert r.status_code == 415
    assert run_async(_get(env, t["u2"], f"/api/files/{ids['方案.docx']}/preview")).status_code == 403
    assert run_async(_get(env, t["u1"], "/api/files/99999/preview")).status_code == 404


def test_preview_artifacts(env):
    """产物：PDF 原样给（native）；PPTX 走转换（这里退文本概览）；他人 403；不存在 404。"""
    t, ids = env["toks"], env["ids"]
    r = run_async(_get(env, t["u1"], f"/api/jobs/{ids['报告.pdf']}/preview"))
    assert r.status_code == 200 and r.headers["x-preview-kind"] == "pdf" and r.headers["x-preview-mode"] == "native"
    assert r.content.startswith(b"%PDF-1.4") and "inline" in r.headers["content-disposition"]
    r = run_async(_get(env, t["u1"], f"/api/jobs/{ids['幻灯.pptx']}/preview"))
    assert r.status_code == 200 and r.headers["x-preview-kind"] == "office" and r.headers["x-preview-mode"] == "text"
    assert r.content.startswith(b"%PDF")
    assert run_async(_get(env, t["u2"], f"/api/jobs/{ids['报告.pdf']}/preview")).status_code == 403
    assert run_async(_get(env, t["u1"], "/api/jobs/99999/preview")).status_code == 404


def test_history_resolves_old_attachment_names(env):
    """老消息按本人同名上传回查 file_ids：取到的给 id、回不到的给 0；库里那条消息的 meta 不被改写。"""
    t, ids = env["toks"], env["ids"]
    r = run_async(_get(env, t["u1"], f"/api/chat/history/{ids['conv']}"))
    assert r.status_code == 200, r.text
    m = r.json()["messages"][0]
    assert m["meta"]["files"] == ["说明.txt", "方案.docx", "不存在的.docx"]
    assert m["meta"]["file_ids"] == [ids["说明.txt"], ids["方案.docx"], 0]

    # D147：同名上传多份时分不清是哪一份——一律不回查（此前取最新一份，会把旧消息绑到另一份文件上）
    async def dup():
        async with db.async_session() as s:
            s.add(db.FileUpload(owner="u1", filename="方案.docx", path=str(env["dir"] / "方案2.docx"),
                                size=1, ts="t"))
            await s.commit()
    run_async(dup())
    r = run_async(_get(env, t["u1"], f"/api/chat/history/{ids['conv']}"))
    assert r.json()["messages"][0]["meta"]["file_ids"] == [ids["说明.txt"], 0, 0]

    async def stored():
        async with db.async_session() as s:
            return (await s.execute(sa.text("select meta from messages"))).scalar()
    assert "file_ids" not in run_async(stored())
    run_async(wipe())
