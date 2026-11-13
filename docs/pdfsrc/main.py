# -*- coding: utf-8 -*-
"""生成汉海平台三份文档 PDF：操作手册 / 部署指南 / 测试报告。

流程：ReportLab 正文（TOC+页眉页脚）→ cover_render 05 号封面 → pypdf 合并 → 元数据。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import framework  # noqa: F401  注册字体与回退
from framework import build_body, cover_palette
from pypdf import PdfReader, PdfWriter, Transformation

from cover_render import detect_fonts, render_cover

import doc1_ops, doc2_deploy, doc3_test  # noqa: E402

OUT_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
TMP = os.path.join(OUT_DIR, "pdfsrc", "_tmp")
os.makedirs(TMP, exist_ok=True)

DOCS = [
    (doc1_ops, "操作手册", "USER GUIDE", "v2.0",
     "面向全体用户与三员管理员的日常操作说明（含实机截图）：智能对话与引用溯源、"
     "知识库团队授权与双审发布、运维四件套、登记制导出、组织与账号管理、"
     "模型注册表配置及常见问题。"),
    (doc2_deploy, "部署指南", "DEPLOYMENT GUIDE", "v1.0",
     "面向运维人员的离线部署说明：环境要求、交付包校验、一键安装、配置上线、"
     "大模型接入、备份恢复升级与安全加固。"),
    (doc3_test, "测试报告", "TEST REPORT", "v1.0",
     "v0.1.0 功能与安全测试记录：42 项用例结果、密级过滤与越权防护验证、"
     "审计链完整性校验及已知限制。"),
]

A4_W, A4_H = 595.28, 841.89
FONTS = detect_fonts()
PAL = cover_palette()


def normalize(page):
    w, h = float(page.mediabox.width), float(page.mediabox.height)
    if abs(w - A4_W) > 2 or abs(h - A4_H) > 2:
        page.add_transformation(Transformation().scale(sx=A4_W / w, sy=A4_H / h))
        page.mediabox.lower_left = (0, 0)
        page.mediabox.upper_right = (A4_W, A4_H)
    return page


for mod, name, en, ver, summary in DOCS:
    if sys.argv[1:] and name not in sys.argv[1:]:
        continue
    body_pdf = os.path.join(TMP, "body_%s.pdf" % name)
    cover_pdf = os.path.join(TMP, "cover_%s.pdf" % name)
    final_pdf = os.path.join(OUT_DIR, "汉海平台-%s-%s.pdf" % (name, ver))

    story = []
    mod.build(story)
    build_body(story, body_pdf, mod.TITLE, mod.SUBJECT)

    content = {
        "kicker": "%s · %s" % (name, en),
        "hero": "汉海知识平台",
        "summary": summary,
        "meta": "版本 %s · 2026 年 11 月 · 汉海平台项目组" % ver,
        "footer": "HANHAI INTRANET AI KNOWLEDGE PLATFORM",
        "year": "2026", "word": "HANHAI",
    }
    render_cover("05", content, cover_pdf, palette=PAL, fonts=FONTS)

    writer = PdfWriter()
    writer.add_page(normalize(PdfReader(cover_pdf).pages[0]))
    for pg in PdfReader(body_pdf).pages:
        writer.add_page(normalize(pg))
    writer.add_metadata({"/Title": mod.TITLE, "/Author": "Z.ai",
                         "/Creator": "Z.ai", "/Subject": mod.SUBJECT})
    with open(final_pdf, "wb") as f:
        writer.write(f)
    n = len(PdfReader(final_pdf).pages)
    print("OK %-8s -> %s (%d 页, %.1f KB)" % (
        name, final_pdf, n, os.path.getsize(final_pdf) / 1024))
