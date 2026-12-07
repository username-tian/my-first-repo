# -*- coding: utf-8 -*-
"""Word 引擎（hanhai_server/docstudio/render/word.py，D164）的单测。

覆盖：找不到 pandoc 时抛 RenderError 且不留文件；有 pandoc 时——标题层级与中文段内换行、表格（铺满 / 边框 / 表头 / 列宽）、
编号与项目列表（保留 Word 编号、不缩进）、公式是 Word 原生公式对象（m:oMath）、封面与目录（域 + 缓存条目 + updateFields）、
页眉页脚与操作人水印、四套内置模板都能出文件且样式互不相同、cover=False / toc=False、图片（嵌入 / 缺失 / 网络 / 不支持的格式）、
单元格里的 <br> 是真换行、同一份输入两次渲染内容逐字节相同、引擎出错不留半截文件、沙箱那种按路径加载（-P 子进程）也能渲染、
给了 soffice 时目录回填页码（本机没装 LibreOffice 就 skip）。不连库、不调模型；需要 pandoc 的用例在没装 pandoc 的机器上 skip。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_word.py -p no:cacheprovider -q -W ignore
"""
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml import etree

from hanhai_server.docstudio.render import RenderError, base, render, templates
from hanhai_server.docstudio.render import word as W      # 注意：不能写 import hanhai_server.docstudio.render.word——
                                                          # docstudio/__init__ 把同名的 render() 函数导出成了包属性，那种写法会 ImportError

SERVER = Path(__file__).resolve().parents[2] / "server"
TPL_IDS = ["gongwen", "zhidu", "baogao", "shouce"]
TPL_FACE = {"gongwen": ("仿宋", 16), "zhidu": ("宋体", 12), "baogao": ("宋体", 12), "shouce": ("微软雅黑", 10.5)}
OPTS = {"owner": "张三", "today": "2026-12-04", "meta": {"org": "瀚海明微科技有限公司", "subtitle": "2026 年版", "presenter": "李四"}}
FILLER = "正文内容足够长，用来过「正文过短」的门槛，不需要关心具体写了什么。"
WM = "水印：张三 / 2026-12-04（操作人水印，导出自动附加）"
MATH = ("# 设备可靠性评估报告\n\n## 一、评估模型\n\n平均故障间隔时间按指数分布假设，可靠度函数为\n\n$$\nR(t) = e^{-\\lambda t}, \\quad \\lambda = "
        "\\frac{1}{\\text{MTBF}}\n$$\n\n其中 $\\lambda$ 为失效率，$R_s(t) = \\prod_{i=1}^{n} R_i(t)$。\n\n## 二、测算结果\n\n| 部件 | MTBF | "
        "1 万小时可靠度 |\n|---|---|---|\n| 电源模块 | 120000 | 92.0% |\n| 主控板 | 200000 | 95.1% |\n\n## 三、结论\n\n1. 串联系统的可靠度低于任一部件。\n"
        "2. 优先更换风扇可将系统可靠度提升约 7 个百分点。\n")
# 开发机上预装的 pandoc（任务指定的测试用位置；别的机器没有就 skip）。也可以用环境变量 HANHAI_PANDOC 指定。
_DEV_PANDOC = r"C:\Users\LSNL\.zcode\preinstalled-tools\production\bin\pandoc.exe"
PANDOC = next((p for p in (os.environ.get("HANHAI_PANDOC", ""), str(SERVER.parents[1] / "tools" / "pandoc" / "bin" / "pandoc.exe"),
                           shutil.which("pandoc") or "", _DEV_PANDOC) if p and os.path.isfile(p)), "")
SOFFICE = next((p for p in (os.environ.get("HANHAI_TEST_SOFFICE", ""), r"C:\Program Files\LibreOffice\program\soffice.exe") if p and os.path.isfile(p)), "")
_BY_PATH = r'''
import importlib.util, os, sys
s = importlib.util.spec_from_file_location("word_engine", sys.argv[1])
m = importlib.util.module_from_spec(s)
s.loader.exec_module(m)                     # 不登记 sys.modules，同 sandbox_worker._load_engine
res = m.WordRenderer().render("# 按路径加载\n\n## 一章\n\n正文一段。\n", sys.argv[2], template="zhidu",
                              options={"today": "2026-12-04", "cover": False, "toc": False})
print("PLATFORM_IMPORTED", "hanhai_server" in sys.modules, res.engine, os.path.isfile(sys.argv[2]))
'''


@pytest.fixture
def with_pandoc(monkeypatch):
    """把 pandoc 的位置只放进本进程的环境变量（不动系统环境）。"""
    if not PANDOC:
        pytest.skip("本机没有 pandoc（可用环境变量 HANHAI_PANDOC 指定）：需要转换组件的用例跳过")
    monkeypatch.setenv("HANHAI_PANDOC", PANDOC)
    return PANDOC


def _no_pandoc(monkeypatch, tmp_path):
    monkeypatch.setattr(W, "_bundled", lambda: [])            # 仓库自带的 pandoc 也当没有
    monkeypatch.delenv("HANHAI_PANDOC", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))


def _render(tmp_path, md, name="doc.docx", **kw):
    kw.setdefault("options", dict(OPTS))
    out = tmp_path / name
    return out, render(md, str(out), format="docx", **kw)


def _xml(path, part="word/document.xml"):
    return parse_xml(zipfile.ZipFile(path).read(part))      # 用 python-docx 的解析器：元素带 pPr / tblPr 这些属性


def _body(path):
    return _xml(path).find(qn("w:body"))


def _text(el):
    return "".join(t.text or "" for t in el.iter(qn("w:t")))


def _toc(path):
    """目录内容控件里的各行文字；没有目录返回 None。"""
    sdt = _body(path).find(qn("w:sdt"))
    if sdt is None:
        return None
    return [_text(p) for p in sdt.find(qn("w:sdtContent")).findall(qn("w:p"))]


def _styled(path):
    return [(p.style.name, p.text) for p in Document(str(path)).paragraphs]


def _png(path):
    """不依赖图像库：用标准库写一张 40×20 的 PNG。"""
    w, h = 40, 20
    raw = b"".join(b"\x00" + bytes([40, 90, 170] * w) for _ in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _face(path):
    """成品正文样式的中文字体与字号（看模板有没有生效）。"""
    st = Document(str(path)).styles["Body Text"]
    return st.element.rPr.find(qn("w:rFonts")).get(qn("w:eastAsia")), st.font.size.pt


# ============================ 不需要 pandoc ============================

def test_no_pandoc_raises_render_error_and_leaves_nothing(tmp_path, monkeypatch):
    _no_pandoc(monkeypatch, tmp_path)
    assert W.find_pandoc() == ""
    out = tmp_path / "doc.docx"
    with pytest.raises(RenderError) as e:
        render("# 标题\n\n" + FILLER, str(out), format="docx")
    assert "pandoc" in e.value.message and "没有安装文档转换组件" in e.value.message
    assert not out.exists() and list(tmp_path.iterdir()) == []          # 不生成空文件、不留工作目录


def test_engine_is_registered_and_free_of_platform_imports():
    assert base._REGISTRY["docx"] == "hanhai_server.docstudio.render.word:WordRenderer"
    assert isinstance(base._engine("docx"), W.WordRenderer) and W.WordRenderer.format == "docx"
    src = Path(W.__file__).read_text(encoding="utf-8")
    mods = re.findall(r"^\s*(?:from|import)\s+([\w.]+)", src, re.MULTILINE)
    assert not {m.split(".")[0] for m in mods} & {"hanhai_server", "sqlalchemy", "fastapi", "pypdf"}
    assert not re.search(r"^from __future__ import annotations|^@dataclass", src, re.MULTILINE)   # 按路径加载的坑（见 mdcheck 模块头）


def test_template_listing_and_fallback(tmp_path):
    assert [t["id"] for t in templates("docx")] == TPL_IDS
    assert all(set(t) == {"id", "name", "note"} and t["note"] for t in templates("docx"))
    assert (W._TEMPLATES / "templates.json").is_file() and (base.TEMPLATES_DIR / "docx" / "templates.json").is_file()
    for tpl in TPL_IDS:                                                  # 清单里的模板都有参考文档，外观参数齐全
        assert (W._TEMPLATES / f"{tpl}.docx").is_file()
        assert set(W._look(tpl)) >= {"rule", "tbl_pt", "tbl_font", "tbl_fill", "tbl_border"}
    path, tpl, note = W._template("zhidu")
    assert path.name == "zhidu.docx" and tpl == "zhidu" and note == ""
    path, tpl, note = W._template("没有这个模板")
    assert tpl == W.DEFAULT_TEMPLATE and "没有叫「没有这个模板」的模板" in note
    assert W._template("zhidu/../../etc/passwd")[1] == W.DEFAULT_TEMPLATE    # 不像 id 的一律当不认识，不会拼出目录外的路径
    custom = tmp_path / "my.docx"
    shutil.copyfile(W._TEMPLATES / "zhidu.docx", custom)
    assert W._template(str(custom)) == (custom, "", "")                    # 也可以直接给一个 .docx 文件当模板
    assert W._template("")[1] == W.DEFAULT_TEMPLATE


def test_prepare_puts_images_in_place_and_marks_cells(tmp_path):
    _png(tmp_path / "a.png")
    (tmp_path / "b.webp").write_bytes(b"nope")
    md = "# T\n\n![图一](a.png)\n\n![图二](b.webp)\n\n![图三](nope.png)\n\n![图四](https://x/y.png)\n\n```\n![代码里的](a.png)\n```\n\n" \
         "| 甲<br>乙 | 丙<BR/>丁 |\n|---|---|\n| `<br>` 不动 | x |\n"
    warns = []
    src = W._prepare(md, tmp_path, str(tmp_path), warns)
    text = src.read_text(encoding="utf-8")
    assert "![图一](media/img1.png)" in text and (tmp_path / "media" / "img1.png").is_file()
    assert "图片未能插入：图二" in text and "图片未能插入：图三" in text and "图片未能插入：图四" in text
    assert "![代码里的](a.png)" in text                                   # 围栏代码里的不动
    assert text.count("`<w:r><w:br/></w:r>`{=openxml}") == 2 and text.count("<br>") == 1 and "<BR/>" not in text
    assert len(warns) == 3 and warns[0].startswith("图片格式 .webp") and warns[1].startswith("图片文件找不到") and warns[2].startswith("离线环境")
    assert (tmp_path / "pandoc_data" / "translations" / "zh.yaml").is_file()


def test_place_image_rejects_refs_outside_base_dir(tmp_path):
    """图片引用收口：只认 base_dir 里的图——目录之外的本地绝对路径 / ../ 越界引用一律不读取（0.9.84）。"""
    inside = tmp_path / "docs"
    inside.mkdir()
    _png(inside / "in.png")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _png(outside / "out.png")
    warns = []
    got = W._place_image("内", "in.png", str(inside), tmp_path, [0], warns)
    assert "img1.png" in got and not warns
    got = W._place_image("外", str(outside / "out.png"), str(inside), tmp_path, [1], warns)
    assert got == "【图片未能插入：外】" and "图片引用不在本篇的图片目录" in warns[0]
    got = W._place_image("越界", "../elsewhere/out.png", str(inside), tmp_path, [2], warns)
    assert got == "【图片未能插入：越界】" and len(warns) == 2


# ============================ 需要 pandoc ============================

def test_headings_levels_and_cjk_soft_line_break(tmp_path, with_pandoc):
    md = "# 制度标题\n\n### 直接写成了三级\n\n中文段落中间\n换了一行，不应变成硬换行。\n\n## 第二章\n\n#### 四级\n\n" + FILLER
    out, res = _render(tmp_path, md, options={"today": "2026-12-04", "cover": False, "toc": False})
    styles = [s for s, _ in _styled(out)]
    assert styles[:5] == ["Title", "Heading 2", "First Paragraph", "Heading 2", "Heading 3"]     # 跳级的先由校验器降下来（章 2 级、节 3 级）
    para = _body(out).findall(qn("w:p"))[2]
    assert _text(para) == "中文段落中间换了一行，不应变成硬换行。" and para.find(f".//{qn('w:br')}") is None
    assert res.engine == "pandoc+python-docx" and res.warnings == ["2 个标题跳了级，已降到上一级之下"]   # 校验器的修正说明原样带出来


def test_table_is_full_width_with_borders_header_and_content_based_columns(tmp_path, with_pandoc):
    md = "# 标题\n\n| 序号 | 说明（这一列文字明显长得多，用来验证列宽按内容分配） | 状态 |\n|---|---|---|\n| 1 | 第一条说明文字比较长 | 生效 |\n| 2 | 短 | 废止 |\n\n" + FILLER
    out, _ = _render(tmp_path, md, template="baogao", options={"today": "2026-12-04", "cover": False, "toc": False})
    doc = Document(str(out))
    assert len(doc.tables) == 1
    tbl = doc.tables[0]._tbl
    sec = doc.sections[0]
    width = int((sec.page_width - sec.left_margin - sec.right_margin) / 635)       # EMU → twips
    tblpr = tbl.tblPr
    assert tblpr.find(qn("w:tblW")).get(qn("w:w")) == str(width) and tblpr.find(qn("w:tblLayout")).get(qn("w:type")) == "fixed"
    assert [e.tag.split("}")[1] for e in tblpr.find(qn("w:tblBorders"))] == ["top", "left", "bottom", "right", "insideH", "insideV"]
    head = tbl.findall(qn("w:tr"))[0]
    assert head.find(f"{qn('w:trPr')}/{qn('w:tblHeader')}") is not None            # 跨页时重复表头
    assert all(tc.tcPr.find(qn("w:shd")).get(qn("w:fill")) == "D9E2F3" for tc in head.findall(qn("w:tc")))
    runs = head.findall(f".//{qn('w:r')}")
    assert len(runs) >= 3 and all(r.find(f"{qn('w:rPr')}/{qn('w:b')}") is not None for r in runs)     # 表头加粗
    assert {int(x.get(qn("w:val"))) for x in head.iter(qn("w:sz"))} == {21}                        # 表格字号 10.5 磅
    cols = [int(g.get(qn("w:w"))) for g in tbl.tblGrid.findall(qn("w:gridCol"))]
    assert sum(cols) == width and cols[1] > cols[0] * 1.5 and min(cols) >= 900     # 文字长的列更宽，窄列也放得下字
    assert [[c.text for c in r.cells] for r in doc.tables[0].rows][1] == ["1", "第一条说明文字比较长", "生效"]


def test_lists_keep_word_numbering_and_lose_first_line_indent(tmp_path, with_pandoc):
    md = "# 标题\n\n1. 第一项\n2. 第二项\n3. 第三项\n\n- 圆点甲\n- 圆点乙\n\n- 松散的一\n\n- 松散的二\n\n" + FILLER
    out, _ = _render(tmp_path, md, options={"today": "2026-12-04", "cover": False, "toc": False})
    numbered = [p for p in _body(out).findall(qn("w:p")) if p.pPr is not None and p.pPr.numPr is not None]
    assert [_text(p) for p in numbered] == ["第一项", "第二项", "第三项", "圆点甲", "圆点乙", "松散的一", "松散的二"]
    ids = [p.pPr.numPr.numId.val for p in numbered]
    assert ids[:3] == ids[:1] * 3 and ids[3:5] == ids[3:4] * 2 and ids[0] != ids[3]     # 编号列表与项目列表是两个编号定义
    numbering = etree.fromstring(zipfile.ZipFile(out).read("word/numbering.xml"))
    ordered = next(a for a in numbering.findall(qn("w:abstractNum")) if a.find(f"{qn('w:lvl')}/{qn('w:numFmt')}").get(qn("w:val")) == "decimal")
    assert ordered.find(f"{qn('w:lvl')}/{qn('w:lvlText')}").get(qn("w:val")) == "%1."
    assert all(p.pPr.ind.get(qn("w:firstLineChars")) == "0" for p in numbered)       # 列表项不吃正文样式的首行缩进


def test_math_is_native_word_equations(tmp_path, with_pandoc):
    out, res = _render(tmp_path, MATH, template="baogao")
    x = zipfile.ZipFile(out).read("word/document.xml")
    assert x.count(b"<m:oMath>") >= 3 and b"<m:oMathPara>" in x and b"<m:f>" in x       # 行内 + 独立公式 + 分式，都是原生公式对象
    assert "$" not in "".join(t for _, t in _styled(out)) and "\\lambda" not in "".join(t for _, t in _styled(out))
    assert res.warnings == ["目录里没有排页码：在 Word / WPS 里打开文档时会自动更新出页码"]     # 三章 → 有目录；没给 soffice 就没有页码


def test_cover_and_toc_exist(tmp_path, with_pandoc):
    md = "# 员工差旅管理制度\n\n## 第一章 总则\n\n" + FILLER + "\n\n## 第二章 出差审批\n\n" + FILLER + "\n\n### 一节\n\n" + FILLER + "\n\n## 第三章 附则\n\n" + FILLER
    out, res = _render(tmp_path, md)
    body = _body(out)
    kids = list(body)
    toc_i = next(k for k, el in enumerate(kids) if el.tag == qn("w:sdt"))
    cover = "".join(_text(el) for el in kids[:toc_i - 1])
    for want in ("员工差旅管理制度", "瀚海明微科技有限公司", "汇报人：李四", "2026年12月4日", "2026 年版"):
        assert want in cover
    assert kids[toc_i - 1].tag == qn("w:p") and kids[toc_i - 1].pPr.find(qn("w:pageBreakBefore")) is not None     # 封面之后另起一页
    titles = [p for p in body.findall(qn("w:p")) if _text(p) == "员工差旅管理制度"]
    assert len(titles) == 1 and titles[0].find(f".//{qn('w:sz')}").get(qn("w:val")) == "70"       # 只在封面上，不在正文里重复
    toc = _toc(out)
    assert toc == ["目录", "第一章 总则", "第二章 出差审批", "第三章 附则"]                    # 三级标题不进目录；没实排就不带页码
    instr = " ".join(t.text for t in body.iter(qn("w:instrText")))
    assert 'TOC \\o "1-2"' in instr
    kinds = [f.get(qn("w:fldCharType")) for f in body.iter(qn("w:fldChar"))]
    assert kinds == ["begin", "separate", "end"] and body.find(f".//{qn('w:fldChar')}").get(qn("w:dirty")) == "true"
    settings = etree.fromstring(zipfile.ZipFile(out).read("word/settings.xml"))
    assert settings.find(qn("w:updateFields")).get(qn("w:val")) == "true"
    assert kids[toc_i + 1].pPr.find(qn("w:pageBreakBefore")) is not None                          # 目录之后正文另起一页
    assert body.find(qn("w:sectPr")).find(qn("w:titlePg")) is not None                            # 封面不排页眉页脚
    assert Document(str(out)).core_properties.title == "员工差旅管理制度"
    assert res.warnings == ["目录里没有排页码：在 Word / WPS 里打开文档时会自动更新出页码"]


def test_header_footer_and_watermark(tmp_path, with_pandoc):
    md = "# 标题文档\n\n" + FILLER
    out, _ = _render(tmp_path, md, name="wm.docx", options={"owner": "张三", "today": "2026-12-04", "cover": False, "toc": False})
    sec = Document(str(out)).sections[0]
    assert WM in sec.footer.paragraphs[0].text and "第" in sec.footer.paragraphs[0].text and sec.different_first_page_header_footer is False
    instr = " ".join(t.text for t in sec.footer._element.iter(qn("w:instrText")))
    assert "PAGE" in instr and "NUMPAGES" in instr
    assert sec.header.paragraphs[0].text == W.BRAND + "\t标题文档"
    out, _ = _render(tmp_path, md, name="nowm.docx", options={"wm": False, "today": "2026-12-04", "cover": False, "toc": False})
    sec = Document(str(out)).sections[0]
    assert "水印" not in sec.footer.paragraphs[0].text and "第" in sec.footer.paragraphs[0].text
    out, _ = _render(tmp_path, md, name="anon.docx", options={"today": "2026-12-04", "cover": False, "toc": False, "header": "某某单位文件"})
    sec = Document(str(out)).sections[0]
    assert "未记录操作人" in sec.footer.paragraphs[0].text and sec.header.paragraphs[0].text == "某某单位文件\t标题文档"


@pytest.mark.parametrize("tpl", TPL_IDS)
def test_builtin_templates_all_render(tmp_path, with_pandoc, tpl):
    out, res = _render(tmp_path, MATH, name=f"{tpl}.docx", template=tpl)
    assert out.is_file() and out.stat().st_size > 8000
    assert res.warnings in ([], ["目录里没有排页码：在 Word / WPS 里打开文档时会自动更新出页码"])
    assert _face(out) == TPL_FACE[tpl]
    assert _toc(out) == ["目录", "一、评估模型", "二、测算结果", "三、结论"]
    assert out.read_bytes()[:2] == b"PK"


def test_templates_are_visibly_different(tmp_path, with_pandoc):
    faces, margins, heads = set(), set(), set()
    for tpl in TPL_IDS:
        out, _ = _render(tmp_path, MATH, name=f"{tpl}.docx", template=tpl)
        doc = Document(str(out))
        faces.add(_face(out))
        margins.add(doc.sections[0].top_margin.cm)
        h2 = doc.styles["Heading 2"]
        heads.add((h2.font.color.rgb, h2.paragraph_format.alignment, h2.element.pPr.find(qn("w:pBdr")) is not None,
                   h2.element.pPr.find(qn("w:shd")) is not None, h2.element.rPr.find(qn("w:rFonts")).get(qn("w:eastAsia")), h2.font.size.pt))
    assert len(faces) >= 3 and len(margins) >= 3 and len(heads) == 4                   # 字体字号、版心、章标题样式各不相同


def test_cover_false_and_toc_false(tmp_path, with_pandoc):
    md = "# 标题\n\n## 一章\n\n" + FILLER + "\n\n## 二章\n\n" + FILLER + "\n\n## 三章\n\n" + FILLER
    out, res = _render(tmp_path, md, name="nocover.docx", options={"today": "2026-12-04", "cover": False})
    body = _body(out)
    assert body[0].tag == qn("w:sdt") and _styled(out)[0] == ("Title", "标题")             # 目录在前，正文第一行是标题，没有封面
    assert not {s for s, _ in _styled(out)} & {"Author", "Date", "Subtitle"}
    assert Document(str(out)).sections[0].different_first_page_header_footer is False
    out, res = _render(tmp_path, md, name="notoc.docx", options={"today": "2026-12-04", "toc": False})
    assert _toc(out) is None and ("Title", "标题") in _styled(out) and res.warnings == []
    assert "updateFields" not in zipfile.ZipFile(out).read("word/settings.xml").decode("utf-8")
    out, res = _render(tmp_path, "# 标题\n\n## 一章\n\n" + FILLER + "\n\n## 二章\n\n" + FILLER, name="short.docx", options={"today": "2026-12-04"})
    assert _toc(out) is None and res.warnings == ["正文只有 2 个章节标题，没有出目录"]     # 一页纸的东西不出目录
    out, res = _render(tmp_path, "# 我的短文\n\n正文一段话。", name="tiny.docx", title="外部标题", options={"today": "2026-12-04"})
    assert [s for s, _ in _styled(out)].count("Title") == 2 and _styled(out)[-1][1] == "正文一段话。" and "Date" in [s for s, _ in _styled(out)]


def test_images_embedded_or_replaced_by_placeholder(tmp_path, with_pandoc):
    _png(tmp_path / "pic.png")
    md = "# 标题\n\n## 一章\n\n![示意图](pic.png)\n\n![缺的](nope.png)\n\n![网络的](https://example.com/x.png)\n\n" \
         "| 项目 | 说明<br>备注 |\n|---|---|\n| 甲<br>乙 | `<br>` 保留 |\n\n## 二章\n\n" + FILLER
    out, res = _render(tmp_path, md, options={"today": "2026-12-04", "cover": False, "toc": False, "base_dir": str(tmp_path)})
    names = zipfile.ZipFile(out).namelist()
    assert [n for n in names if n.startswith("word/media/")] and len([n for n in names if n.startswith("word/media/")]) == 1
    body = _body(out)
    assert _text(body).count("图片未能插入") == 2 and "图片未能插入：缺的" in _text(body) and "图片未能插入：网络的" in _text(body)
    img_p = next(p for p in body.findall(qn("w:p")) if p.find(f".//{qn('w:drawing')}") is not None)
    assert img_p.pPr.find(qn("w:jc")).get(qn("w:val")) == "center"
    assert any("图片文件找不到" in w for w in res.warnings) and any("离线环境" in w for w in res.warnings)
    cell = body.find(f".//{qn('w:tbl')}").findall(qn("w:tr"))[1].findall(qn("w:tc"))[0]
    brs = cell.findall(f".//{qn('w:br')}")
    assert len(brs) == 1 and brs[0].getparent().tag == qn("w:r")                          # 单元格里的 <br> 是 run 里的真换行
    assert [[c.text for c in r.cells] for r in Document(str(out)).tables[0].rows] == [["项目", "说明\n备注"], ["甲\n乙", "<br> 保留"]]


def test_same_input_gives_identical_document_and_failures_leave_nothing(tmp_path, with_pandoc, monkeypatch):
    a, _ = _render(tmp_path, MATH, name="a.docx", options={"today": "2026-12-04"})
    b, _ = _render(tmp_path, MATH, name="b.docx", options={"today": "2026-12-04"})
    assert zipfile.ZipFile(a).read("word/document.xml") == zipfile.ZipFile(b).read("word/document.xml")

    def boom(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(W, "_pandoc", boom)
    out = tmp_path / "fail.docx"
    with pytest.raises(RenderError) as e:
        W.WordRenderer().render(MATH, str(out))
    assert e.value.reason == "RuntimeError: boom" and not out.exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".docstudio_word_")]   # 工作目录连半截文件一起清掉
    with pytest.raises(RenderError):
        render("", str(out), format="docx")                                                # 空内容：不输出空文件
    assert not out.exists()


def test_loads_by_path_like_the_sandbox(tmp_path, with_pandoc):
    """worker 以 -P 启动、按路径加载引擎、不登记 sys.modules：这种加载方式下也能出文件，且没有 import 平台包。"""
    out = tmp_path / "bypath.docx"
    r = subprocess.run([sys.executable, "-X", "utf8", "-P", "-c", _BY_PATH, str(Path(W.__file__)), str(out)], cwd=str(tmp_path),
                       capture_output=True, text=True, encoding="utf-8", timeout=180, env={**os.environ, "HANHAI_PANDOC": PANDOC})
    assert r.returncode == 0, r.stderr[-400:]
    assert "PLATFORM_IMPORTED False pandoc+python-docx True" in r.stdout and out.is_file()
    assert [s for s, _ in _styled(out)][:2] == ["Title", "Heading 2"]


def test_bad_soffice_path_degrades_to_toc_without_page_numbers(tmp_path, with_pandoc):
    md = "# 标题\n\n## 一章\n\n" + FILLER + "\n\n## 二章\n\n" + FILLER + "\n\n## 三章\n\n" + FILLER
    out, res = _render(tmp_path, md, options={"today": "2026-12-04", "soffice": str(tmp_path / "没有" / "soffice.exe")})
    assert out.is_file() and res.pages is None and _toc(out) == ["目录", "一章", "二章", "三章"]
    assert res.warnings[0].startswith("目录页码没能实排") and "自动更新" in res.warnings[-1]


@pytest.mark.skipif(not SOFFICE, reason="本机没有 LibreOffice（可用环境变量 HANHAI_TEST_SOFFICE 指定）：目录页码回填的用例跳过")
def test_soffice_backfills_real_toc_page_numbers(tmp_path, with_pandoc):
    md = "# 标题\n\n## 一章\n\n" + (FILLER + "\n\n") * 40 + "## 二章\n\n" + (FILLER + "\n\n") * 40 + "## 三章\n\n" + FILLER
    out, res = _render(tmp_path, md, options={"today": "2026-12-04", "soffice": SOFFICE})
    entries = _toc(out)[1:]
    pages = [int(re.sub(r"\D", "", t)) for t in entries]
    assert all(t[-1].isdigit() for t in entries) and res.warnings == []
    assert pages[0] == 3 and pages == sorted(pages) and pages[1] > pages[0] and pages[-1] == res.pages >= 4   # 封面 1、目录 2、正文从 3 起
    assert "〓" not in etree.tostring(_body(out), encoding="unicode")                       # 探针记号不进成品
