# -*- coding: utf-8 -*-
"""扫描件没识别完时不悄悄丢页（D161，主线追加）。

识别有张数（150）与时长（180 秒）两道封顶：A4 整页密排的扫描页 12-15 秒一页，十几页就到顶。此前超出的页
在知识库里直接没了——PDF 那几页只剩空的文字层、Word 里的图片被跳过，正文与解析摘要里都没有任何痕迹。
现在：知识库正文开头写明「【扫描件只识别了前 N 页（共 M 页），其余页未识别】」，parse 摘要带 partial，
入库结果的 warn 里提醒用户拆分文件。对话附件那份本来就有末尾提示，不变。
识别本身不跑（打桩）：这里只钉「没识别完」这条分支的口径。"""
import io

import pytest
from sqlalchemy import select
from conftest import run_async
from hanhai_server import kbparse, kbparse_ocr
from hanhai_server.routers import kb as KB

NOTE = "【扫描件只识别了前 1 页（共 3 页），其余页未识别】"


def _blank_pdf(path, n: int = 3) -> bytes:
    """n 页没有任何文字层的 PDF（扫描件的样子；页面上不放图：识别打了桩）。"""
    fitz = pytest.importorskip("fitz")
    with fitz.open() as d:
        for _ in range(n):
            d.new_page()
        d.save(str(path))
    return path.read_bytes()


def _stub(monkeypatch, pages, left: int):
    monkeypatch.setattr(kbparse_ocr, "pages",
                        lambda path, kind, data=None, only=None: (list(pages), left))


def test_pdf_declares_pages_left_unrecognized(tmp_path, monkeypatch):
    pdf = tmp_path / "扫描件.pdf"
    data = _blank_pdf(pdf)
    _stub(monkeypatch, [kbparse_ocr.Page(no=1, page_no=1, body="# 某某办法\n\n第一条正文。")], 2)   # 只处理了第 1 页上的图
    text, info = kbparse.extract_structured(str(pdf), data)
    assert text.startswith(NOTE + "\n\n【第1页】") and "【第2页】" not in text
    assert info["backend"].endswith("+ocr") and info["pages"] == 3 and info["headings"] == 1
    assert info["partial"] == {"done": 1, "total": 3}
    _stub(monkeypatch, [kbparse_ocr.Page(no=i, page_no=i, body=t) for i, t in enumerate(
        ("# 某某办法\n\n第一条 为了加强管理。", "第二条 报销须附发票。", "第三条 本办法自发布之日起施行。"), 1)], 0)
    text, info = kbparse.extract_structured(str(pdf), data)            # 识别做完了：没有声明
    assert text.startswith("【第1页】") and "partial" not in info and "只识别了前" not in text


def test_docx_declares_pictures_left_unrecognized(tmp_path, monkeypatch):
    from PIL import Image
    from docx import Document
    from docx.shared import Inches
    buf = io.BytesIO()
    Image.new("RGB", (12, 12), "white").save(buf, format="PNG")
    doc = Document()
    for _ in range(2):                                               # 两个扫描页：整页是图、没有文字层
        doc.add_picture(io.BytesIO(buf.getvalue()), width=Inches(1))
    path = tmp_path / "扫描件.docx"
    doc.save(str(path))
    _stub(monkeypatch, [kbparse_ocr.Page(no=1, page_no=1, body="第一页正文")], 1)
    text, info = kbparse.extract_structured(str(path), path.read_bytes())
    assert text.startswith("【扫描件只识别了前 1 页（共 2 页），其余页未识别】\n\n【第1页】\n\n第一页正文")
    assert info["backend"] == "docx+ocr" and info["partial"] == {"done": 1, "total": 2}


def test_ingest_marks_partial_and_warns(clean_db, monkeypatch, tmp_path):
    """入库：正文带声明进切片，parse 摘要带 partial（前端据此标「部分识别」），结果里提醒用户。"""
    pdf = tmp_path / "扫描件.pdf"
    data = _blank_pdf(pdf)
    _stub(monkeypatch, [kbparse_ocr.Page(no=1, page_no=1, body="# 某某办法\n\n第一条 为了加强管理，制定本办法。")], 2)
    assert KB._parse_summary({"backend": "pdfplumber+ocr", "partial": {"done": "1", "total": "3"}})["partial"] \
        == {"done": 1, "total": 3}

    async def go():
        async with clean_db.async_session() as s:
            kb = clean_db.KbSpace(name="扫描件库", scope="personal", owner="u1", pub_status="private", embed_model="")
            s.add(kb)
            await s.flush()
            results, new_chunks = [], []
            await KB._ingest_bytes(s, kb, "扫描件.pdf", data, results, new_chunks, False, "u1")
            await s.commit()
            assert results[0]["ok"] and "只识别了前 1 页（共 3 页）" in results[0]["warn"]
            doc = (await s.execute(select(clean_db.Document).where(clean_db.Document.kb_id == kb.id))).scalar_one()
            parse = doc.meta["parse"]
            assert parse["backend"].endswith("+ocr") and parse["partial"] == {"done": 1, "total": 3} and KB._is_structured(doc.meta)
            first = min(new_chunks, key=lambda c: c.chunk_no)
            assert first.content.startswith(NOTE) and "# 某某办法" in first.content
    run_async(go())
