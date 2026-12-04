# -*- coding: utf-8 -*-
"""PDF 引擎（hanhai_server/docstudio/render/pdf.py，D164）的单测。

本机没有装 WeasyPrint（Windows 缺 Pango；CI / 镜像同样不带），所以「排版引擎主路径」的用例在有 weasyprint 的
机器上才跑（skipif）；本机钉住的是主路径之外的全部：
- Markdown → HTML（to_html / body_html）：确定性（同一输入两次逐字节相同）、标题锚点与目录条目、
  代码块语言类名、公式标记、图片占位、目录条目不足不出目录并给告警；
- Markdown → 文档规格（markdown_to_spec，降级路径给 docx_layouts 用的那份）：章 / 节映射与既有序号去掉、
  列表 / 表格 / 引用 / 代码 / 公式 / 图片的块映射、开头摘要章排成「内容摘要」、章前引言并入第一章；
- 模板：四套内置模板（css + templates.json）都在、look.json 是 docx_layouts 认的样式参数键；
  不认识的模板回默认并给提示；.css 文件路径直通；
- 降级链：没有 weasyprint、没有 LibreOffice → RenderError（中文、不留文件）；给假转换模块 → 走
  LibreOffice 路径出「假 PDF」，告警带降级说明；排版引擎抛错也落降级路径；
- 成品校验：不是 PDF / 太小都算失败。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_pdf.py -p no:cacheprovider -q -W ignore
"""
import importlib
import json
from pathlib import Path

import pytest

from hanhai_server.docstudio import service as ds_service

ds_render = importlib.import_module("hanhai_server.docstudio.render")
ds_base = importlib.import_module("hanhai_server.docstudio.render.base")
pdf = importlib.import_module("hanhai_server.docstudio.render.pdf")

MD = ("# 员工差旅管理制度\n\n## 一、总则\n\n为了规范出差审批，制定本制度。\n\n- 事前审批\n- 标准限额\n\n"
      "1. 第一步\n2. 第二步\n\n## 二、报销标准\n\n| 项目 | 标准 |\n|---|---|\n| 机票 | 经济舱 |\n\n> 未经批准不予报销\n\n"
      "```python\nprint(1)\n```\n\n公式：$E=mc^2$。\n\n![机票照片](tickets.png)\n\n## 三、附则\n\n本制度自发布之日起施行。")
TEMPLATES_DIR = Path(pdf._TEMPLATES)


def test_engine_is_registered_and_templates_are_complete():
    assert "pdf" in ds_base._REGISTRY
    assert ds_service._engine_ready("pdf") is True
    tpls = {t["id"] for t in ds_service.templates("pdf")}
    assert tpls == {"gongwen", "zhidu", "baogao", "shouce"}                       # 四套与 Word 同名
    for tid in tpls:
        assert (TEMPLATES_DIR / f"{tid}.css").is_file()
    look = json.loads((TEMPLATES_DIR / "look.json").read_text(encoding="utf-8"))
    from hanhai_server.docx_layouts import DEFAULTS
    unknown = {k for t in look.values() for k in t if k != "_default"} - set(DEFAULTS)
    assert not unknown, unknown                                                   # 降级路径的样式键版式引擎都认


def test_to_html_is_deterministic_and_complete():
    h1 = pdf.to_html(MD, title="员工差旅管理制度", template="zhidu", meta={"org": "瀚海明微", "date": "2026 年 12 月"},
                     wm="水印：张三 / 2026-12-04（操作人水印，导出自动附加）")
    h2 = pdf.to_html(MD, title="员工差旅管理制度", template="zhidu", meta={"org": "瀚海明微", "date": "2026 年 12 月"},
                     wm="水印：张三 / 2026-12-04（操作人水印，导出自动附加）")
    assert h1 == h2                                                               # 确定性：没有时间戳这类东西进 HTML
    assert 'data-template="zhidu"' in h1 and 'class="cover"' in h1 and 'class="toc"' in h1
    assert '<h2 id="h-1">' in h1 and '<h2 id="h-2">' in h1 and 'href="#h-1"' in h1          # 锚点与目录条目对上
    assert 'class="language-python"' in h1 and "print(1)" in h1
    assert "target-counter" not in h1 and "E=mc" in h1
    for keep in ("事前审批", "经济舱", "未经批准不予报销"):
        assert keep in h1


def test_body_html_map_and_short_body_has_no_toc():
    ctx = pdf._Ctx([])
    _html, entries = pdf.body_html("## 一、甲\n\n正文。\n\n### （一）子题\n\n- 要点", ctx, toc_depth=2)
    assert entries == [(2, "一、甲", "h-1")]                                       # toc_depth=2 只收章；条目带锚点
    warns: list[str] = []
    out = pdf.to_html("# 标题\n\n只有一段话。", toc=True, warnings=warns)
    assert 'class="toc"' not in out and any("没有出目录" in w for w in warns)      # 不足 3 条不出目录并说明
    assert 'class="doc-title"' in out                                             # 正文开头补一行标题


def test_markdown_to_spec_maps_blocks_for_the_fallback_path():
    warns: list[str] = []
    spec = pdf.markdown_to_spec(MD, title="员工差旅管理制度", meta={"org": "瀚海明微", "date": "2026 年 12 月"}, warnings=warns)
    assert spec["kind"] == "pdf" and spec["title"] == "员工差旅管理制度" and spec["toc"] is True
    heads = [(s["level"], s["heading"]) for s in spec["sections"]]
    assert heads == [(1, "总则"), (1, "报销标准"), (1, "附则")]                     # 既有序号去掉：版式引擎自己排号，免得排两遍
    kinds = [[b["type"] for b in s["blocks"]] for s in spec["sections"]]
    assert kinds[0][0] == "para" and "bullets" in kinds[0] and "numbered" in kinds[0]
    assert "table" in kinds[1] and "callout" in kinds[1] and "callout" in kinds[1]
    assert kinds[2] == ["para"]
    assert any("图片" in w for w in warns) and not any(b["type"] == "image" for s in spec["sections"] for b in s["blocks"])

    summary_md = "# 汇报\n\n## 内容摘要\n\n结论先行。\n\n- 要点一\n- 要点二\n\n## 一、正文\n\n正文的话。"
    spec2 = pdf.markdown_to_spec(summary_md)
    assert spec2["summary"] and spec2["summary"]["headline"] == "结论先行。" and len(spec2["summary"]["points"]) == 2
    assert [s["heading"] for s in spec2["sections"]] == ["正文"]                   # 既有序号统一去掉

    lead_md = "# 纪要\n\n开场的话。\n\n## 一、事项\n\n正文。"
    spec3 = pdf.markdown_to_spec(lead_md)
    assert spec3["sections"][0]["blocks"][0]["text"].startswith("开场的话")        # 章前引言并入第一章


def test_template_lookup_falls_back_with_a_note():
    path, tid, note = pdf._template("zhidu")
    assert tid == "zhidu" and note == "" and path.is_file()
    path, tid, note = pdf._template("没有这套")
    assert tid == "zhidu" and "没有叫" in note and path.name == "zhidu.css"
    path, tid, note = pdf._template("")
    assert tid == "zhidu" and note == ""


def test_render_without_weasyprint_or_soffice_fails_in_chinese_and_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf, "_engine", lambda opts: (None, "模拟：没有排版组件"))
    monkeypatch.setattr(pdf, "find_soffice", lambda explicit="": "")
    out = tmp_path / "sub" / "out.pdf"
    with pytest.raises(pdf.RenderError) as e:
        pdf.PdfRenderer().render(MD, str(out), title="员工差旅管理制度", template="zhidu",
                                 options={"owner": "张三", "today": "2026-12-04"})
    assert "排版组件" in e.value.message or "转换组件" in e.value.message
    assert not out.exists()


def test_render_falls_back_to_the_converter_and_is_deterministic(tmp_path, monkeypatch):
    """没有 weasyprint：给一个假转换模块（docx_layouts 的形状），落 LibreOffice 路径出「假 PDF」。"""
    calls = []

    def _render_pdf(spec, out_path, *, style_params=None, owner="", wm=True, soffice="", converter=None, timeout=0, today=""):
        calls.append({"sections": len(spec.get("sections") or []), "summary": bool(spec.get("summary")),
                      "style": dict(style_params or {}), "owner": owner, "wm": wm, "today": today})
        Path(out_path).write_bytes(b"%PDF-1.4\n" + b"\x00" * 900)
        return {"engine": "fake", "pages": 3, "warnings": []}

    fake = type("M", (), {"render_pdf": staticmethod(_render_pdf), "to_pdf": staticmethod(lambda *a, **k: ("", ""))})()
    monkeypatch.setattr(pdf, "_engine", lambda opts: (None, "模拟：没有排版组件"))
    monkeypatch.setattr(pdf, "_layouts", lambda: fake)
    monkeypatch.setattr(pdf, "find_soffice", lambda explicit="": "/usr/bin/soffice")   # CI 上没有 LibreOffice：路径只要非空就走降级链
    out = tmp_path / "out.pdf"
    r1 = pdf.PdfRenderer().render(MD, str(out), title="员工差旅管理制度", template="baogao",
                                  options={"owner": "张三", "today": "2026-12-04"})
    assert out.is_file() and out.read_bytes().startswith(b"%PDF-")
    assert r1.engine == "libreoffice" and r1.pages == 3
    assert any("LibreOffice" in w for w in r1.warnings)                            # 告警说明这是转换组件出的
    assert calls[0]["sections"] == 3 and calls[0]["style"]["accent"].upper() == "1F3864"   # baogao 的降级样式
    r2 = pdf.PdfRenderer().render(MD, str(tmp_path / "out2.pdf"), title="员工差旅管理制度", template="baogao",
                                  options={"owner": "张三", "today": "2026-12-04"})
    assert Path(r1.path).read_bytes() == Path(r2.path).read_bytes()                # 同一输入出同一文件


def test_weasyprint_errors_fall_into_the_converter_path(tmp_path, monkeypatch):
    calls = []

    def _render_pdf(spec, out_path, **kw):
        calls.append(1)
        Path(out_path).write_bytes(b"%PDF-1.4\n" + b"\x00" * 900)
        return {"engine": "fake", "pages": 2, "warnings": []}

    class FakeWP:
        class urls:
            @staticmethod
            def default_url_fetcher(url, *a, **k):
                raise OSError(url)

    def _boom(opts):
        return (FakeWP, "模拟")

    def _typeset(wp, html, css_text, base):
        raise RuntimeError("排版时炸了")
    monkeypatch.setattr(pdf, "_engine", _boom)
    monkeypatch.setattr(pdf, "_typeset", _typeset)
    monkeypatch.setattr(pdf, "_layouts", lambda: type("M", (), {"render_pdf": staticmethod(_render_pdf),
                                                                "to_pdf": staticmethod(lambda *a, **k: ("", ""))})())
    monkeypatch.setattr(pdf, "find_soffice", lambda explicit="": "/usr/bin/soffice")
    out = tmp_path / "out.pdf"
    r = pdf.PdfRenderer().render(MD, str(out), title="员工差旅管理制度", template="zhidu", options={"owner": "张三"})
    assert out.is_file() and calls == [1]
    assert any("改用文档转换组件" in w for w in r.warnings)                        # 排版引擎出错 → 降级并如实说明


def test_verify_rejects_non_pdf_output(tmp_path):
    small = tmp_path / "small.pdf"
    small.write_bytes(b"%PDF-1.4\nshort")
    with pytest.raises(pdf.RenderError):
        pdf._verify(small.read_bytes())
    notpdf = tmp_path / "not.pdf"
    notpdf.write_bytes(b"hello" * 300)
    with pytest.raises(pdf.RenderError):
        pdf._verify(notpdf.read_bytes())


@pytest.mark.skipif(__import__("importlib").util.find_spec("weasyprint") is None, reason="本机没有 WeasyPrint")
def test_weasyprint_main_path_renders_a_real_pdf(tmp_path):
    out = tmp_path / "out.pdf"
    r = pdf.PdfRenderer().render(MD, str(out), title="员工差旅管理制度", template="zhidu",
                                 options={"owner": "张三", "today": "2026-12-04"})
    assert r.engine == "weasyprint" and out.is_file() and out.read_bytes().startswith(b"%PDF-")
