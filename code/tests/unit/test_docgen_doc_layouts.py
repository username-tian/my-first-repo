# -*- coding: utf-8 -*-
"""Word / PDF / Excel 版式引擎（hanhai_server/docx_layouts.py、xlsx_layouts.py，D159 三 · R3）的单测。

覆盖：两个引擎只依赖第三方库、沙箱子进程那种「按路径加载」也能用、对外签名与 worker 的调用对得上；
Word 版的结构（封面 / 目录域与缓存页码 / 内容摘要 / 三级标题排号 / 段落缩进 / 表格 / 提示框 / 指标卡 / 附录 /
页眉页脚与操作人水印）、样式包覆盖、给定页码与总页数；没有 LibreOffice 时的页码估算；用假 PDF 阅读器测
「各标题在第几页」的找法；两遍法出 PDF（假转换器，含页码漂移加排一遍、转换失败退回）；to_markdown；自检 audit_docx。
Excel 版：活公式 / 合计行 / 原生图表 / 冻结与筛选 / 说明页 / 页脚水印，文字列里以 = 开头的文字不当公式。
全部渲染到临时目录；不调真的 LibreOffice（单测不依赖它），不碰服务进程。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docgen_doc_layouts.py -p no:cacheprovider -q -W ignore
"""
import importlib.util
import inspect
import os
import re
import zipfile
from pathlib import Path

import pypdf
from docgen_samples import doc_dict, xlsx_dict
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from hanhai_server import docx_layouts as D
from hanhai_server import xlsx_layouts as X
from openpyxl import Workbook, load_workbook

SERVER = Path(__file__).resolve().parents[2] / "server"
TITLE = "2027 年度销售规划"
LABELS = ["一、现状盘点", "（一）人员现状", "1. 岗位职责", "（二）经费保障", "二、目标设定", "三、重点举措", "四、节奏安排",
          "五、保障措施", "六、风险与应对"]
HEADING_STYLES = ["Heading 1", "Heading 2", "Heading 3", "Heading 2"] + ["Heading 1"] * 5
NO_LO = "未安装转换组件（LibreOffice）"
WM = "水印：张三 / 2026-12-04（操作人水印，导出自动附加）"


def _render(tmp_path, spec=None, owner="张三", **kw):
    tmp_path.mkdir(parents=True, exist_ok=True)
    out = tmp_path / "doc.docx"
    return out, D.render_spec(spec or doc_dict(), str(out), owner=owner, today="2026-12-04", **kw)


def _toc(texts):
    """目录的 9 行（Word 版「目　录」后第一段是 TOC 域的开头、空段；PDF 版没有域，条目紧接其后）。"""
    i = texts.index("目　录")
    return [t for t in texts[i + 1:i + 12] if t.strip()][:9]


def _cells(ws, row):
    return [c.value for c in ws[row]]


# ============================ 公开接口 ============================

def test_engines_import_nothing_from_platform_and_load_by_path_like_the_sandbox(tmp_path):
    for name in ("docx_layouts.py", "xlsx_layouts.py"):
        src = (SERVER / "hanhai_server" / name).read_text(encoding="utf-8")
        mods = re.findall(r"^\s*(?:from|import)\s+([\w.]+)", src, re.MULTILINE)
        assert not {m.split(".")[0] for m in mods} & {"hanhai_server", "sqlalchemy", "fastapi", "docgen"}, name
        spec = importlib.util.spec_from_file_location(name[:-3] + "_by_path", SERVER / "hanhai_server" / name)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert mod.__file__ and mod.__file__.endswith(name)
        if name.startswith("docx"):
            info = mod.render_spec(doc_dict(), str(tmp_path / "by_path.docx"), owner="路径加载")
            assert (info["headings"], info["tables"], info["engine"]) == (9, 1, "estimate")
            bad = mod.render_pdf(doc_dict(), str(tmp_path / "by_path.pdf"), converter=lambda *a, **k: ("", "没有转换组件"))
            assert bad["engine"] == "unavailable" and bad["reason"] == "没有转换组件"
        else:
            info = mod.render_spec(xlsx_dict(), str(tmp_path / "by_path.xlsx"), owner="路径加载")
            assert (info["sheets"], info["formulas"], info["charts"]) == (3, 14, 1)
            assert mod.audit_xlsx(str(tmp_path / "by_path.xlsx")) == []
    assert list(inspect.signature(D.render_spec).parameters) == [
        "spec", "out_path", "style_params", "owner", "wm", "today", "page_map", "total_pages", "toc_field", "soffice", "converter", "timeout"]
    assert list(inspect.signature(D.render_pdf).parameters) == [
        "spec", "out_path", "style_params", "owner", "wm", "soffice", "converter", "timeout", "today"]
    assert list(inspect.signature(X.render_spec).parameters) == ["spec", "out_path", "style_params", "owner", "wm", "today"]
    for fn in (D.render_spec, D.render_pdf, X.render_spec):
        kinds = [p.kind for p in inspect.signature(fn).parameters.values()]
        assert kinds[:2] == [inspect.Parameter.POSITIONAL_OR_KEYWORD] * 2 and set(kinds[2:]) == {inspect.Parameter.KEYWORD_ONLY}


# ============================ Word 版 ============================

def test_headings_are_numbered_and_the_toc_keeps_as_many_levels_as_fit_on_a_page():
    hs = D.headings_of(doc_dict())
    assert [(h["index"], h["level"], h["label"]) for h in hs] == list(zip(range(9), [1, 2, 3, 2, 1, 1, 1, 1, 1], LABELS))
    st = D.Style({})
    assert [e["text"] for e in D.toc_entries(doc_dict(), st)] == LABELS

    def book(n1, n2, n3):
        return {"sections": [{"level": 1, "heading": f"第{k}部分", "blocks": [{"type": "para", "text": "正文"}]} for k in range(1, n1 + 1)]
                + [{"level": 2, "heading": f"子{k}", "blocks": []} for k in range(1, n2 + 1)]
                + [{"level": 3, "heading": f"孙{k}", "blocks": []} for k in range(1, n3 + 1)]}
    assert [max(e["level"] for e in D.toc_entries(book(10, 20, 15), st))] == [3]      # 45 条：三级都收
    two = D.toc_entries(book(20, 20, 15), st)                                          # 55 条收不下三级：收两级
    assert len(two) == 40 and max(e["level"] for e in two) == 2
    one = D.toc_entries(book(30, 30, 30), st)                                          # 90 条：只收一级
    assert len(one) == 30 and max(e["level"] for e in one) == 1
    text = D.toc_entries({"sections": [{"level": 1, "heading": "很" * 60, "blocks": []}]}, st)[0]["text"]
    room = int(D.TEXT_W_PT // st.sz_body) - 8
    assert len(text) == room and text.endswith("…")                                   # 一行放不下的截到一行
    assert D.cn_no(10) == "十" and D.cn_no(21) == "二十一" and D.numbered(3, "甲", 9, 2, 4) == "4. 甲"


def test_style_params_default_to_the_official_document_look_and_derive_the_palette():
    st = D.Style({})
    assert (st.font_title, st.font_h1, st.font_h2, st.font_h3, st.font_body, st.font_tbl) == ("宋体", "黑体", "楷体", "仿宋", "仿宋", "宋体")
    assert (st.sz_title, st.sz_body, st.sz_tbl, st.line_pt, st.cpl, st.lpp, st.indent_twips) == (22.0, 16.0, 10.5, 28.0, 27, 22, 640)
    assert (st.head_fill, st.h1_fill, st.accent, st.rule, st.zebra, st.box, st.card, st.muted) == (
        "D9D9D9", "", "404040", "404040", "EAEAEA", "EBEBEB", "EDEDED", "595959")
    assert D.resolve_style(None).accent == "404040" and D.resolve_style({}).sz_body == 16.0
    st = D.Style({"font_body": "宋体", "sz_body": 12, "line_pt": "22", "accent": "c00000", "head_fill": None, "h1_fill": "e7e6e6",
                  "font_h1": "", "title_rule": "FF0000"})
    assert (st.font_body, st.sz_body, st.line_pt, st.cpl, st.lpp, st.accent, st.rule, st.h1_fill) == (
        "宋体", 12.0, 22.0, 36, 28, "C00000", "FF0000", "E7E6E6")
    assert st.head_fill == "D9D9D9" and st.font_h1 == "黑体"                              # 空值不盖默认
    assert D.Style({"head_fill": "zzz"}).zebra == "F2F2F2"                                # 颜色写坏了：退回浅灰，不崩
    assert D._tint("000000", 0.5) == "7F7F7F" and D._tint("FFFFFF", 0.0) == "FFFFFF"
    xs = X.Style({})
    assert (xs.font, xs.sz, xs.head_fill, xs.accent, xs.zebra, xs.total_fill) == ("宋体", 10.5, "D9D9D9", "000000", "ECECEC", "E2E2E2")
    assert X.Style({"accent": "1f5aa8", "chart_palette": ["111111", "222222"]}).palette == ["111111", "222222"]
    assert X.FIRST_DATA_ROW == 3 and X.HEADER_ROW == 2 and X.NOTES_NAME == "说明"


def test_docx_has_cover_toc_summary_numbered_headings_blocks_appendix_and_page_furniture(tmp_path):
    out, info = _render(tmp_path)
    assert (info["engine"], info["pages"], info["sections"], info["headings"], info["tables"], info["words"], info["toc_pages"],
            info["warnings"]) == ("estimate", None, 6, 9, 1, 2384, 1, [])
    doc = Document(str(out))
    texts = [p.text for p in doc.paragraphs]
    assert texts[:5] == [""] * 5 and texts[5] == "瀚海明微" and texts[6] == TITLE and texts[7] == ""   # 封面：单位、标题、题线
    assert texts[8] == "人工智能大模型一体机 · 山东市场" and "编制：销售负责人　2026 年 12 月" in texts
    toc = _toc(texts)
    assert [t.split("\t")[0] for t in toc] == LABELS                                   # 目录：标题 + 点线 + 页码
    pages = [int(t.split("\t")[1]) for t in toc]
    est = D.estimate_pages(doc_dict())[0]
    assert pages == [est[k] for k in range(9)] and pages[0] >= 4                       # 没装 LibreOffice：页码是估算的，正文在封面 / 目录 / 摘要之后
    i = texts.index("内容摘要")
    assert texts[i + 1] == "目标可达成，前提是 Q1 补齐资质" and texts[i + 2:i + 4] == ["• 国产化替代是准入门槛", "• 三条产品线撑起增量"]
    assert [(p.style.name, p.text) for p in doc.paragraphs if p.style.name.startswith("Heading")] == list(zip(HEADING_STYLES, LABELS))
    body = doc.paragraphs[texts.index("一、现状盘点") + 1]
    assert body.text.startswith("第1段，围绕年度经营目标") and body.alignment == WD_ALIGN_PARAGRAPH.JUSTIFY
    assert body._p.pPr.ind.get(qn("w:firstLineChars")) == "200"                          # 首行缩进两字符
    assert all(run._element.rPr.find(qn("w:rFonts")).get(qn("w:eastAsia")) == "仿宋" for run in body.runs)
    h1 = next(p for p in doc.paragraphs if p.text == "一、现状盘点")
    assert h1.paragraph_format.keep_with_next is True and h1.runs[0].font.size.pt == 16.0
    assert texts.index("表 1　各产品线目标") < texts.index("注：数据来源：销售部测算")             # 表名在前、表注在后
    k = texts.index("附：待填事项与依据来源")
    assert texts[k + 1] == "以下数据平台没有依据，正文里以「（待填）」标出，请核实后补入：" and texts[k + 2] == "1. 2026 年各产品线实际完成金额"
    assert texts[k + 3] == "依据来源" and texts[k + 4] == "• 用户提供的经营情况"           # 附录：待填事项 + 依据来源
    # 三张表：内容表（表头底色加粗、跨页重复、行不拆开）、提示框、指标卡
    assert len(doc.tables) == 3
    callout, kpi, content = doc.tables                                                  # 文档里的先后：提示框、指标卡在前，内容表在后
    assert [[c.text for c in r.cells] for r in content.rows] == [
        ["产品线", "2026 年", "2027 年"], ["一体机", "1,800 万（待填）", "3,600 万（目标）"], ["软件", "900 万（待填）", "1,800 万（目标）"]]
    assert content.style.name == "Table Grid"
    assert content.rows[0].cells[0]._tc.tcPr.find(qn("w:shd")).get(qn("w:fill")) == "D9D9D9"
    assert content.rows[0].cells[0].paragraphs[0].runs[0].font.bold is True
    assert content.rows[0]._tr.trPr.find(qn("w:tblHeader")) is not None
    assert all(r._tr.trPr.find(qn("w:cantSplit")) is not None for r in content.rows[1:])
    assert [[p.text for p in c.paragraphs] for c in callout.rows[0].cells] == [["结论", "经费按项目单独列支。"]]
    assert callout.rows[0].cells[0]._tc.tcPr.find(qn("w:shd")).get(qn("w:fill")) == "EBEBEB"
    assert [[p.text for p in c.paragraphs] for c in kpi.rows[0].cells] == [
        ["6,000 万", "全年签约目标", "同比 +50%（测算）"], ["12 人", "销售编制"]]
    assert kpi.rows[0].cells[0]._tc.tcPr.find(qn("w:shd")).get(qn("w:fill")) == "EDEDED"
    # 页眉页脚：封面不排；页眉 = 品牌 + 标题；页脚 = 操作人水印 +「第 X 页 共 Y 页」（PAGE / NUMPAGES 域）
    sec = doc.sections[0]
    assert sec.different_first_page_header_footer is True and round(sec.page_width.cm, 1) == 21.0 and round(sec.page_height.cm, 1) == 29.7
    assert sec.header.paragraphs[0].text == "瀚海明微 · 自动生成\t" + TITLE
    assert sec.footer.paragraphs[0].text == f"{WM}\t第 1 页 共 1 页"
    fxml = sec.footer._element.xml
    assert " PAGE " in fxml and " NUMPAGES " in fxml
    # Word 版带 TOC 域（打开时按自己的分页刷新）并置了「打开时更新域」
    assert ' TOC \\o "1-3" \\h \\z \\u ' in doc.element.xml
    with zipfile.ZipFile(out) as z:
        assert b"updateFields" in z.read("word/settings.xml")
    assert D.audit_docx(str(out)) == []


def test_render_honours_a_given_page_map_total_pages_style_overrides_watermark_switch_and_odd_specs(tmp_path):
    out, info = _render(tmp_path, page_map={k: 20 + k for k in range(9)}, total_pages=40, wm=False,
                        style_params={"font_body": "宋体", "sz_body": 12, "line_pt": 22, "accent": "C00000", "h1_fill": "E7E6E6",
                                      "font_h1": "微软雅黑", "sz_h1": 15})
    assert info["engine"] == "given"                                   # 给了页码就不再去量
    doc = Document(str(out))
    texts = [p.text for p in doc.paragraphs]
    assert [t.split("\t")[1] for t in _toc(texts)] == [str(20 + k) for k in range(9)]
    footer = doc.sections[0].footer
    assert "NUMPAGES" not in footer._element.xml and footer.paragraphs[0].text == "\t第 1 页 共 40 页"   # 总页数写死
    body = doc.paragraphs[texts.index("一、现状盘点") + 1]
    run = body.runs[0]
    assert run._element.rPr.find(qn("w:rFonts")).get(qn("w:eastAsia")) == "宋体" and run.font.size.pt == 12.0
    assert body._p.pPr.ind.get(qn("w:firstLineChars")) == "200" and body.paragraph_format.line_spacing.pt == 22.0
    h1 = next(p for p in doc.paragraphs if p.text == "一、现状盘点")
    assert h1._p.pPr.find(qn("w:shd")).get(qn("w:fill")) == "E7E6E6"
    assert h1.runs[0]._element.rPr.find(qn("w:rFonts")).get(qn("w:eastAsia")) == "微软雅黑" and h1.runs[0].font.size.pt == 15.0
    assert D.audit_docx(str(out)) == []
    out2, info2 = _render(tmp_path / "second", spec={**doc_dict(), "toc": False, "summary": None, "todo": [], "sources": []}, owner="")
    doc2 = Document(str(out2))
    texts2 = [p.text for p in doc2.paragraphs]
    assert "目　录" not in texts2 and "内容摘要" not in texts2 and "附：待填事项与依据来源" not in texts2
    assert texts2.index("一、现状盘点") == 17 and info2["toc_pages"] == 0              # 没有目录：正文紧接封面（段前分页，没有分页符空段）
    assert "水印" not in doc2.sections[0].footer._element.xml                         # 没给操作人：不落水印
    out3, info3 = _render(tmp_path / "third", spec={"sections": [
        {"level": 1, "heading": "甲", "blocks": [{"type": "table", "columns": ["a", "b"], "rows": []}, {"type": "kpi", "items": []},
                                                 {"type": "zzz", "x": 1}, {"type": "para", "text": "\x00去掉控制字符"}]},
        {"level": 1, "heading": "乙", "blocks": [{"type": "para", "text": "第二部分"}]}]})
    doc3 = Document(str(out3))
    assert doc3.paragraphs[5].text == "未命名文档" and info3["tables"] == 0 and len(doc3.tables) == 0   # 没给标题：封面写「未命名文档」
    assert [p.text for p in doc3.paragraphs if p.style.name == "Heading 1"] == ["一、甲", "二、乙"]     # 画不出来的块跳过，也不计入表数
    assert any(p.text == "去掉控制字符" for p in doc3.paragraphs) and D.audit_docx(str(out3)) == []


def test_parts_start_on_a_new_page_without_break_only_paragraphs(tmp_path):
    """各部分另起一页靠「段前分页」，不插入只含分页符的空段落：目录正好排满一页时，那个空段落会被挤到下一页、留下一张白页
    （实测 21 条目录：PDF 第 3 页只有页眉页脚）。封面之后没有内容时分页要求落空，末尾也不留分页符。"""
    long_dir = {"title": "目录排满一页", "summary": {"headline": "摘要", "points": ["要点"]},
                "sections": [{"level": 1 if k % 3 == 0 else 2, "heading": f"第{k}项管理规定",
                              "blocks": [{"type": "para", "text": "正文。" * 20}]} for k in range(21)]}
    cases = [doc_dict(), {**doc_dict(), "toc": False}, {**doc_dict(), "summary": None}, {**doc_dict(), "todo": [], "sources": []},
             long_dir, {"title": "只有封面", "sections": []}]
    for k, spec in enumerate(cases):
        out, _ = _render(tmp_path / f"c{k}", spec=spec)
        paras = Document(str(out)).paragraphs
        assert not [p for p in paras if not p.text.strip() and p._p.findall(".//" + qn("w:br"))]     # 没有只含分页符的段落
        texts = [p.text for p in paras]
        starts = [texts.index(t) for t in ("目　录", "内容摘要", "附：待填事项与依据来源") if t in texts]
        starts += [next((i for i, p in enumerate(paras) if p.style.name == "Heading 1"), None)]        # 正文第一个标题（目录里也有同样的字，按样式找）
        starts = [i for i in starts if i is not None]
        assert all(paras[i].paragraph_format.page_break_before is True for i in starts)             # 每部分的第一段另起一页
        assert not any(p.paragraph_format.page_break_before for i, p in enumerate(paras) if i not in starts)
        assert D.audit_docx(str(out)) == ([] if spec["sections"] else ["没有任何标题（Heading 样式的段落）"])  # 只有封面的空稿：自检照常报出来


def test_page_estimate_without_libreoffice_is_monotonic_and_starts_after_the_front_matter():
    st = D.Style({})
    pm, total = D.estimate_pages(doc_dict())
    assert sorted(pm) == list(range(9)) and pm[0] == 4                                  # 封面 1 + 目录 1 + 摘要 1
    assert list(dict(sorted(pm.items())).values()) == sorted(pm.values()) and total >= pm[8]
    assert D.front_pages(doc_dict(), st) == 3
    no_toc = {**doc_dict(), "toc": False}
    assert D.estimate_pages(no_toc)[0][0] == 3 and D.front_pages(no_toc, st) == 2
    bare = {**no_toc, "summary": None}
    assert D.estimate_pages(bare)[0][0] == 2 and D.front_pages(bare, st) == 1
    assert D.front_pages({"sections": [{"level": 1, "heading": f"第{k}部分", "blocks": []} for k in range(30)]}, st) == 3   # 30 条目录占两页
    big = {**doc_dict(), "sections": [{"level": 1, "heading": f"第{k}部分", "blocks": [{"type": "para", "text": "字" * 400}] * 12 + [
        {"type": "table", "columns": ["a", "b"], "rows": [["1", "2"]] * 8}, {"type": "callout", "text": "提示"},
        {"type": "kpi", "items": [{"value": "1", "label": "甲"}, {"value": "2", "label": "乙"}]}]} for k in range(1, 13)]}
    pm2, total2 = D.estimate_pages(big)
    assert total2 > total * 2 and pm2[0] == 4 and pm2[11] > pm2[0] and total2 >= pm2[11]


class _Page:
    def __init__(self, text):
        self._t = text

    def extract_text(self):
        return self._t


class _FakeReader:
    """替换 pypdf.PdfReader：按给定的各页文字回答（heading_pages 只用到页数与 extract_text()）。"""
    texts = ()

    def __init__(self, _path):
        self.pages = [_Page(t) for t in _FakeReader.texts]


FOUND = {"pages": {0: 4, 1: 4, 2: 5, 3: 5, 4: 6, 5: 8, 6: 8, 7: 10, 8: 10}, "total": 10}
PAGES = [                                                                                   # 10 页的「PDF」（正文页上不能有点线，那会被当成目录页）
    f"{TITLE} 人工智能大模型一体机 · 山东市场",                                               # 0 封面
    "目　录 一、现状盘点 …… 4 （一）人员现状 …… 4 1. 岗位职责 …… 5",                            # 1 目录（带点线）
    "内容摘要 目标可达成，前提是 Q1 补齐资质",                                                # 2 摘要
    "一、现状盘点 第1段，围绕年度目标。 （一）人员现状 第1段，围绕年度目标。",                  # 3
    "1. 岗位职责 第1段，围绕年度目标。 （二）经费保障 结论 经费按项目单独列支。",              # 4
    "二、目标设定 表 1　各产品线目标 第1段，围绕年度目标。",                                   # 5
    "",                                                                                     # 6
    "三、重点举措 第1段，围绕年度目标。 四、节奏安排 第1段，围绕年度目标。",                   # 7
    "",                                                                                     # 8
    "五、保障措施 第1段，围绕年度目标。",                                                    # 9（最后一个标题哪页都没有：沿用前一个）
]


def test_heading_pages_find_each_heading_in_order_and_fall_back_sensibly(monkeypatch):
    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    hs = [h for h in D.headings_of(doc_dict()) if h["heading"]]
    _FakeReader.texts = PAGES
    assert D.heading_pages("x.pdf", hs, 3) == FOUND
    assert D.heading_pages("x.pdf", hs, 1)["pages"] == FOUND["pages"]                 # 前置页数报少了：目录页有标题文字但带点线，不会认错
    assert D.heading_pages("x.pdf", hs, 9)["total"] == 10                             # 前置页数报多了：夹到最后一个正文页之前
    _FakeReader.texts = ["什么都没有", "另一页"]
    assert D.heading_pages("x.pdf", hs, 1) == {"pages": dict.fromkeys(range(9), 2), "total": 2}   # 一个都没找到：全算在正文起始页
    _FakeReader.texts = [PAGES[k] for k in (0, 1, 2, 7, 8, 9)]                        # 前五个标题哪页都找不到、正文第一页上就是「三、」
    assert D.heading_pages("x.pdf", hs, 3)["pages"] == {0: 4, 1: 4, 2: 4, 3: 4, 4: 4, 5: 4, 6: 4, 7: 6, 8: 6}


def _fake_converter(seen, pages_of):
    """假的 LibreOffice：记下每一遍的 docx（目录里印的页码、页脚），按 pages_of(文件名) 给出这一遍「PDF」的各页文字。"""
    def conv(docx_path, out_dir, **_kw):
        name = os.path.basename(docx_path)
        seen.append(name)
        doc = Document(docx_path)
        seen.append(([t.split("\t")[-1] for t in _toc([p.text for p in doc.paragraphs])],
                     doc.sections[0].footer.paragraphs[0].text, " TOC \\o" in doc.element.xml))
        _FakeReader.texts = pages_of(name)
        out = os.path.join(out_dir, name[:-5] + ".pdf")
        Path(out).write_bytes(b"%PDF-1.4\n% fake")
        return out, ""
    return conv


def test_render_pdf_measures_real_pages_in_two_passes_and_re_paginates_when_the_numbers_shift(tmp_path, monkeypatch):
    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    seen = []
    out = tmp_path / "book.pdf"
    info = D.render_pdf(doc_dict(), str(out), owner="张三", today="2026-12-04", converter=_fake_converter(seen, lambda _n: PAGES))
    assert (info["engine"], info["pages"], info["passes"], info["toc_pages"], info["sections"], info["headings"]) == (
        "libreoffice", 10, 1, 2, 6, 9)
    assert seen[0::2] == ["pass1.docx", "pass2.docx"]                                   # 两遍转换：先量页码，再写进静态目录
    assert seen[1] == (["0"] * 9, f"{WM}\t第 1 页 共 1 页", False)                       # 第一遍：占位页码；PDF 版不带 TOC 域
    assert seen[3] == (["4", "4", "5", "5", "6", "8", "8", "10", "10"], f"{WM}\t第 1 页 共 10 页", False)
    assert out.exists() and out.read_bytes().startswith(b"%PDF") and list(tmp_path.iterdir()) == [out]   # 工作目录清干净，只留成品

    shifted = PAGES[:6] + ["", ""] + PAGES[6:]                                          # 第二遍排出来多了一页：再按新页码排一遍
    seen = []
    info = D.render_pdf(doc_dict(), str(out), owner="张三", converter=_fake_converter(seen, lambda n: PAGES if n == "pass1.docx" else shifted))
    assert (info["pages"], info["passes"]) == (12, 2) and seen[0::2] == ["pass1.docx", "pass2.docx", "pass3.docx"]
    assert seen[5][0] == ["4", "4", "5", "5", "6", "10", "10", "12", "12"] and seen[5][1].endswith("第 1 页 共 12 页")

    def failing(_p, _d, **_k):
        return "", "转换超时（>45 秒）"
    info = D.render_pdf(doc_dict(), str(out), converter=failing)
    assert (info["engine"], info["reason"], info["passes"], info["headings"]) == ("unavailable", "转换超时（>45 秒）", 1, 9)
    assert list(tmp_path.iterdir()) == [out]                                             # 没有产出新文件


def test_without_libreoffice_the_word_version_estimates_and_reports_why(tmp_path, monkeypatch):
    src = tmp_path / "src.docx"
    Document().save(str(src))
    assert D.to_pdf(str(src), str(tmp_path / "o1"), soffice="") == ("", NO_LO)
    assert D.to_pdf(str(src), str(tmp_path / "o2"), soffice=str(tmp_path / "没有" / "soffice.exe")) == ("", NO_LO)
    assert D.to_pdf(str(src), str(tmp_path / "o3"), soffice=str(tmp_path / "soffice.exe")) == ("", NO_LO)
    assert not (tmp_path / "o1").exists() and not (tmp_path / "o2").exists()           # 组件都不在：不起进程、不留目录
    assert D.measure_pages(doc_dict()) is None                                           # 默认走 to_pdf：没给 soffice 就是量不了
    assert D.measure_pages(doc_dict(), converter=lambda *a, **k: ("", "x")) is None
    out, info = _render(tmp_path, soffice=str(tmp_path / "没有" / "soffice.exe"))
    assert info["engine"] == "estimate" and D.audit_docx(str(out)) == []
    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    _FakeReader.texts = PAGES
    assert D.measure_pages(doc_dict(), converter=_fake_converter([], lambda _n: PAGES)) == FOUND
    out, info = _render(tmp_path / "measured", converter=_fake_converter([], lambda _n: PAGES))
    assert info["engine"] == "libreoffice"                                               # 装了转换组件：Word 版目录里印实排页码
    assert [t.split("\t")[1] for t in _toc([p.text for p in Document(str(out)).paragraphs])] == ["4", "4", "5", "5", "6", "8", "8", "10", "10"]


def test_to_markdown_is_what_the_single_shot_pdf_path_accepts():
    lines = D.to_markdown(doc_dict()).split("\n")
    assert lines[:4] == ["【内容摘要】", "目标可达成，前提是 Q1 补齐资质", "- 国产化替代是准入门槛", "- 三条产品线撑起增量"]
    assert lines[4] == "" and lines[5] == "一、现状盘点" and lines[6].startswith("第1段，围绕年度经营目标")
    assert "（一）人员现状" in lines and "1. 岗位职责" in lines and "> 结论：经费按项目单独列支。" in lines
    assert "- 6,000 万 全年签约目标：同比 +50%（测算）" in lines and "- 12 人 销售编制" in lines
    k = lines.index("各产品线目标")
    assert lines[k + 1:k + 5] == ["| 产品线 | 2026 年 | 2027 年 |", "|---|---|---|",
                                  "| 一体机 | 1,800 万（待填） | 3,600 万（目标） |", "| 软件 | 900 万（待填） | 1,800 万（目标） |"]
    assert lines[k + 5] == "注：数据来源：销售部测算"
    assert lines[-5:] == ["附：待填事项", "以下数据平台没有依据，正文里以「（待填）」标出，请核实后补入：", "1. 2026 年各产品线实际完成金额",
                          "依据来源", "- 用户提供的经营情况"]
    numbered = D.to_markdown({"sections": [{"level": 3, "heading": "步骤", "blocks": [{"type": "numbered", "items": ["甲", "乙"]}]}]})
    assert numbered.split("\n") == ["1. 步骤", "1. 甲", "2. 乙", ""]
    assert D.to_markdown({}) == ""


def test_audit_docx_reports_what_is_wrong(tmp_path):
    plain = tmp_path / "plain.docx"
    Document().save(str(plain))
    assert D.audit_docx(str(plain)) == ["没有任何标题（Heading 样式的段落）", "页脚没有页码域"]
    doc = Document()
    doc.add_heading("", level=1)
    doc.add_paragraph("正文")
    doc.add_table(rows=2, cols=2)
    out = tmp_path / "bad.docx"
    doc.save(str(out))
    assert D.audit_docx(str(out)) == ["空标题（Heading 1）", "页脚没有页码域"]


# ============================ Excel 版 ============================

def test_xlsx_has_live_formulas_totals_a_native_chart_freeze_filter_notes_and_watermark(tmp_path):
    out = tmp_path / "book.xlsx"
    info = X.render_spec(xlsx_dict(), str(out), owner="张三", wm=True, today="2026-12-04")
    assert info == {"sheets": 3, "rows": [5, 5], "formulas": 14, "charts": 1, "totals": 2, "warnings": []}
    wb = load_workbook(str(out))
    assert wb.sheetnames == ["目标分解", "占比", "说明"] and wb.properties.title == "2027 年销售目标测算"
    ws = wb["目标分解"]
    assert ws["A1"].value == "目标分解　按产品线拆到季度，含合计"
    assert [str(r) for r in ws.merged_cells.ranges] == ["A1:D1", "A10:D10"]                 # 标题行、口径说明行各合并一次
    assert _cells(ws, 2) == ["产品线", "Q1 目标（万元）", "Q2 目标（万元）", "合计（万元）"]
    assert ws["B2"].font.bold is True and ws["B2"].fill.fgColor.rgb == "00D9D9D9"
    assert (_cells(ws, 3), _cells(ws, 7)) == (["一体机", 100, 120, "=SUM(B3:C3)"], ["运维", 500, 600, "=SUM(B7:C7)"])
    assert ws["D3"].data_type == "f" and ws["B3"].data_type == "n" and ws["A3"].data_type == "s"     # 活公式：打开时由表格软件算
    assert ws["B3"].number_format == "#,##0" and ws["B3"].alignment.horizontal == "right" and ws["A3"].alignment.horizontal == "left"
    assert ws["B4"].fill.fgColor.rgb == "00ECECEC" and ws["B3"].fill.fgColor.rgb == "00000000"      # 隔行浅底
    assert _cells(ws, 8) == ["合计", "=SUM(B3:B7)", "=SUM(C3:C7)", "=SUM(D3:D7)"] and ws["A8"].font.bold is True
    assert ws["A8"].border.top.style == "medium"
    assert ws["A10"].value == "注：口径：签约额，含税" and ws["A9"].value is None
    assert ws.freeze_panes == "A3" and ws.auto_filter.ref == "A2:D7" and ws.print_title_rows in ("2:2", "$2:$2")
    assert ws.column_dimensions["A"].width == 14 and ws.column_dimensions["B"].width == 12
    assert ws.page_setup.orientation == "landscape" and ws.page_setup.fitToWidth == 1
    assert len(ws._charts) == 1 and type(ws._charts[0]).__name__ == "BarChart"
    chart = ws._charts[0]
    assert chart.series[0].val.numRef.f.endswith("$D$3:$D$7") and chart.series[0].cat.numRef.f.endswith("$A$3:$A$7")
    assert chart.anchor._from.col == 5 and chart.anchor._from.row == 2                      # 默认放在表格右侧（F3）
    share = wb["占比"]
    assert share["B3"].value == "='目标分解'!D3/'目标分解'!D8" and share["B3"].number_format == "0.0%"
    assert _cells(share, 8) == ["合计", "=SUM(B3:B7)"] and share._charts == [] and share.auto_filter.ref == "A2:B7"
    flat = [[c.value for c in r] for r in wb["说明"].iter_rows()]
    assert flat[0][0] == "2027 年销售目标测算" and flat[1][0] == "按产品线、按季度拆分"
    assert flat[2][0] == "编制：销售负责人　瀚海明微　2026 年 12 月" and flat[3] == [None, None]
    assert flat[4][0] == "工作表" and flat[5][0] == "目标分解"
    assert flat[5][1] == "按产品线拆到季度，含合计（5 行；列：产品线、Q1 目标（万元）、Q2 目标（万元）、合计（万元））"
    assert flat[6][0] == "占比" and flat[8][0] == "测算假设" and flat[9] == ["1.", "季度占比 40% / 60%（测算）"]
    assert flat[11][0] == "待填事项（表中相应格子留空，请核实后补入）" and flat[12] == ["1.", "2026 年各产品线实际完成额"]
    assert flat[14] == ["依据来源", None] and flat[15] == ["1.", "用户提供的经营情况"]
    assert all(ws.oddFooter.center.text == "操作人：张三 · 2026-12-04 · 瀚海明微" for ws in wb.worksheets)
    assert X.audit_xlsx(str(out)) == []
    X.render_spec(xlsx_dict(), str(out), wm=False)
    assert all(not ws.oddFooter.center.text for ws in load_workbook(str(out)).worksheets)
    X.render_spec(xlsx_dict(), str(out), owner="", wm=True)
    assert not load_workbook(str(out))["说明"].oddFooter.center.text                      # 没给操作人：不落水印


def test_xlsx_keeps_leading_equals_in_text_columns_as_text_and_sanitises_sheet_names(tmp_path):
    col = lambda key, title, typ="text": {"key": key, "title": title, "type": typ, "fmt": "", "width": 0}  # noqa: E731
    spec = {"sheets": [
        {"name": "目标/分解:2027", "purpose": "", "columns": [col("name", "名称"), col("full", "全名"), col("amount", "金额", "number"),
                                                               col("calc", "算式")],
         "rows": [{"name": "=HYPERLINK(\"http://x\",\"点我\")", "full": "=A3&\"-甲\"", "amount": 100, "calc": "=1+1"},
                  {"name": "乙", "full": "=A4&\"-甲\"", "amount": 200, "calc": "看情况"},
                  {"name": "丙", "full": "=A5&\"-甲\"", "amount": "=SUM(B3:B4)", "calc": "—"}],
         "totals": [{"label": "合计", "sum": ["amount"], "cells": {"calc": "=IF(B6>0,\"有\",\"无\")"}}], "chart": None, "note": ""},
        {"name": "汇总", "purpose": "", "columns": [col("a", "甲", "number"), col("b", "乙", "number")], "rows": [], "totals": [],
         "chart": {"type": "pie", "title": "没有数据画不出", "categories": "a", "series": ["b"]}, "note": ""},
        {"name": "汇总", "purpose": "", "columns": [col("a", "甲")], "rows": [], "totals": [], "chart": None, "note": ""},
        {"name": "说明", "purpose": "", "columns": [col("a", "甲"), col("b", "乙")], "rows": [], "totals": [], "chart": None, "note": ""}]}
    out = tmp_path / "guard.xlsx"
    info = X.render_spec(spec, str(out))
    wb = load_workbook(str(out))
    assert wb.sheetnames == ["目标分解2027", "汇总", "汇总_2", "说明", "说明（来源与待填）"]        # 非法字符去掉、重名加序号、说明页让位
    ws = wb["目标分解2027"]
    assert ws["A3"].value == "=HYPERLINK(\"http://x\",\"点我\")" and ws["A3"].data_type == "s"     # 文字列里零星一格以 = 开头：按文字存
    assert ws["D3"].data_type == "s" and ws["D3"].value == "=1+1"
    assert ws["B3"].data_type == "f" and ws["B5"].data_type == "f" and ws["B4"].data_type == "f"   # 成列的文字公式：照常是公式
    assert ws["C5"].data_type == "f" and ws["C3"].data_type == "n"                               # 数字列：公式照常、数字照常
    assert info["formulas"] == 6                                                       # 数字列 1 + 成列的文字公式 3 + 合计行 2；两格文字不算
    assert ws["D6"].value == "=IF(B6>0,\"有\",\"无\")" and ws["D6"].data_type == "f"      # 合计行：sum 列现生成 SUM，其余列用 cells 里的公式
    assert ws["A6"].value == "合计" and ws["C6"].value == "=SUM(C3:C5)" and ws["B6"].value is None
    empty = wb["汇总"]
    assert _cells(empty, 2) == ["甲", "乙"] and empty.auto_filter.ref is None and empty._charts == [] and empty["A3"].value is None
    one_col = wb["汇总_2"]
    assert one_col["A1"].value == "汇总_2" and _cells(one_col, 2) == ["甲"] and not one_col.merged_cells.ranges   # 标题行写最终表名；单列不合并
    assert X.audit_xlsx(str(out)) == []
    bare = tmp_path / "bare.xlsx"
    assert X.render_spec({}, str(bare))["sheets"] == 1 and X.audit_xlsx(str(bare)) == ["没有任何公式"]   # 只剩一张说明页
    book = Workbook()
    book.active["A1"], book.active["A2"] = "甲", "=1+1"
    book.save(str(bare))
    assert X.audit_xlsx(str(bare)) == []


def test_xlsx_column_widths_come_from_the_spec_or_from_the_content(tmp_path):
    assert X._width_of(["abc"], 20) == 20 and X._width_of(["abc"], 99) == 42 and X._width_of(["abc"], 2) == 6
    assert X._width_of(["产品线目标分解", "x"], 0) == 17 and X._width_of([], 0) == 9                     # 汉字算 2：14 + 3
    used = set()
    assert X._safe_title("  '我的 表' ", used) == "我的 表" and used == {"我的 表"}
    assert X._safe_title("", used) == "表" and X._safe_title("表", used) == "表_2" and X._safe_title("History", used) == "History"
    assert X._safe_title("很" * 40, set()) == "很" * 31 and X._clean("a\x00b\x1fc") == "abc"
    spec = xlsx_dict()
    spec["sheets"][0]["columns"][1]["width"] = 0                                       # 不给列宽：按内容估
    out = tmp_path / "w.xlsx"
    X.render_spec(spec, str(out))
    ws = load_workbook(str(out))["目标分解"]
    assert ws.column_dimensions["B"].width == 18.0 and ws.column_dimensions["C"].width == 12.0             # 「Q1 目标（万元）」15 字符宽 + 3；给了宽度的照用
    assert X._is_formula("=A1") and not X._is_formula("=") and not X._is_formula(3)
