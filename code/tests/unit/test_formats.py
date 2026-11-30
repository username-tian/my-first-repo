# -*- coding: utf-8 -*-
"""老格式读取器（hanhai_server/formats）单元测试：样本取 tests/fixtures_upload/。
断言的是「切片里有没有真内容、垃圾有没有漏进来」，不是只看解析成功。"""
import os
import zipfile

import pytest

from hanhai_server import formats as fmt
from hanhai_server.textproc import extract_text_detail

FX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures_upload")


def fx(name):
    with open(os.path.join(FX, name), "rb") as f:
        return f.read()


def test_sniff_by_content_not_extension():
    assert fmt.sniff(fx("policy97.doc")) == "ole"
    assert fmt.sniff(fx("budget.ods")) == "zip"
    assert fmt.sniff(fx("policy_libo.rtf")) == "rtf"
    assert fmt.sniff(b"<!DOCTYPE html><html><body>x</body></html>") == "html"
    assert fmt.sniff(b"%PDF-1.7\n%...\n") == "pdf"
    assert fmt.sniff(b"\x00\x01\x02garbage") == ""


def test_word_97_text_and_tables():
    text = fmt.doc_text(fmt.CompoundFile(fx("policy97.doc")))
    assert "差旅费管理办法" in text and "司局级 | 650 | 130" in text
    assert "\x00" not in text


def test_word_fields_keep_result_drop_code():
    text = fmt.doc_text(fmt.CompoundFile(fx("fields.doc")))
    assert "打开门户" in text and "PAGE" not in text and "NUMPAGES" not in text


def test_word_97_english_compressed_pieces():
    text = fmt.doc_text(fmt.CompoundFile(fx("travel_en.doc")))
    assert "Travel Expense Policy" in text and "650 RMB per night" in text


def test_xls_sheets_values_and_dates():
    sheets = fmt.xls_sheets(fmt.CompoundFile(fx("budget97.xls")))
    flat = "\n".join(" | ".join(c for c in row) for _n, rows in sheets for row in rows)
    assert "HX2026001" in flat and "2026-12-31 00:00:00" in flat and "253.75" in flat


def test_xls_big_table_and_errors():
    flat = "\n".join(" | ".join(c for c in row) for _n, rows in fmt.xls_sheets(fmt.CompoundFile(fx("bigtable97.xls")))
                     for row in rows)
    assert "第400号项目" in flat and "#DIV/0!" in flat and "FALSE" in flat


def test_ppt_text_includes_notes():
    text = fmt.ppt_text(fmt.CompoundFile(fx("report97.ppt")))
    assert "【第1页】" in text and "【第3页】" in text and "汇报时长控制在 15 分钟" in text


def test_rtf_destinations_are_dropped():
    text = fmt.rtf_text(fx("policy_wordstyle.rtf"))
    assert "关于加强机房管理的通知" in text and "点此查看制度原文" in text
    for junk in ("HYPERLINK", "shapeType", "\\pard", "fonttbl"):
        assert junk not in text


def test_html_script_style_dropped():
    text = fmt.html_text(b"<html><head><style>.a{color:red}</style></head>"
                         b"<body><table><tr><td>A</td><td>B</td></tr></table>"
                         b"<script>alert(1)</script><p>after</p></body></html>")
    assert "A | B" in text and "after" in text and "alert" not in text and "color" not in text


def test_odf_text_and_zip_kind(tmp_path):
    assert fmt.zip_doc_kind(os.path.join(FX, "policy.odt")) == "odt"
    assert fmt.zip_doc_kind(os.path.join(FX, "budget.xlsx")) == "xlsx"
    with pytest.raises(Exception):
        fmt.zip_doc_kind(os.path.join(FX, "policy97.doc"))      # 不是 zip 容器


def test_odf_blocks(tmp_path):
    with zipfile.ZipFile(os.path.join(FX, "policy.odt")) as z:
        blocks = fmt.odf_blocks(z, "odt")
    joined = "\n".join(b[1] if b[0] == "p" else "\n".join(" | ".join(r) for r in b[1]) for b in blocks)
    assert "差旅费管理办法" in joined and "处级及以下 | 500 | 130" in joined


def test_corrupt_ole_is_rejected_with_readable_reason():
    with pytest.raises(fmt.FormatError):
        fmt.CompoundFile(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)


def test_mimetype_guard(tmp_path):
    """D129：mimetype 成员解压前先看声明大小——此前整读再切片，超大成员会把内存吃光。"""
    p = tmp_path / "bomb.odt"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", b"application/vnd.oasis.opendocument.text" + b"\0" * (50 << 20))
        z.writestr("content.xml", "<office:document-content/>")
    import tracemalloc
    tracemalloc.start()
    assert fmt.zip_doc_kind(str(p)) == ""                  # 超大 mimetype：不当 ODF，也不解压它
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < (8 << 20), f"mimetype 仍被整读进内存（峰值 {peak >> 20}MB）"


def test_extract_text_detail_gives_reason_not_garbage(tmp_path):
    bad = tmp_path / "假文本.txt"
    bad.write_bytes(os.urandom(4096))
    text, reason = extract_text_detail(str(bad), bad.name)
    assert text == "" and reason                        # 读不出：给原因，不把二进制当文本入库
    good = tmp_path / "制度.rtf"
    good.write_bytes(fx("policy_libo.rtf"))
    text, reason = extract_text_detail(str(good), good.name)
    assert "差旅费管理办法" in text and reason == ""
