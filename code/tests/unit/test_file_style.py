"""D154 内置「改格式」（用户反馈：改了很多次格式还是没改；希望内置能改文件的工具，离线、不从网上拉东西）。

fileops.style 经**真 worker 子进程**（python -P fileops_worker.py）在原文件的副本上改格式：
① Word：版式包 / 显式参数落到字体、字号、配色、行距、对齐、首行缩进、页边距、纸张方向、页码、页眉页脚、表头底色；
② PPT：主题配色（底色 / 标题色 / 正文字色）、字体、幻灯片比例、淡入切换；
③ Excel：表头底色与加粗、边框、列宽自适应、冻结表头；
④ 只动格式不动内容（文字与表格结构原样）、原件不动、产物登记为本人附件、工作目录用完即删；
⑤ 参数白名单：不认识的键、越界的字号、不合法的颜色一律丢弃；什么都没给要如实报错。
目录都指到临时目录、库是单元测试的临时 SQLite。"""
import json
import os
import re
import subprocess
import zipfile
from types import SimpleNamespace as NS

import pytest
import sqlalchemy as sa
from conftest import run_async
from hanhai_server import db, fileops, sbox
from pptx import Presentation

OWNER = "t_filestyle"


@pytest.fixture(autouse=True)
def fresh(monkeypatch, clean_db, tmp_path):
    sbox._running.clear()
    sbox._waiting.clear()
    sbox._recent.clear()
    sbox._cond = None
    monkeypatch.setattr(sbox, "UPLOADS", str(tmp_path))
    monkeypatch.setattr(sbox, "SBOX_DIR", str(tmp_path / "sbox"))
    monkeypatch.setattr(sbox, "PREVIEW_DIR", str(tmp_path / "preview"))
    monkeypatch.setattr(fileops, "UPLOADS", str(tmp_path / "uploads"))
    yield

    async def reset_rows():
        async with db.async_session() as s:
            for r in (await s.execute(sa.select(db.SandboxJob))).scalars().all():
                await s.delete(r)
            for r in (await s.execute(sa.select(db.FileUpload).where(db.FileUpload.owner == OWNER))).scalars().all():
                await s.delete(r)
            await s.commit()
    run_async(reset_rows())


def _docx(path, with_table=True):
    """一份典型公文：居中大标题 + 「一、」一级标题 + 「（一）」二级标题 + 正文 + 表格。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt
    d = Document()
    t = d.add_paragraph()
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    t.add_run("关于加强安全生产工作的通知").font.size = Pt(22)
    d.add_paragraph("各部门、各单位：")
    d.add_paragraph("为做好安全生产工作，现将有关事项通知如下。")
    d.add_paragraph("一、提高认识，加强领导")
    d.add_paragraph("（一）落实责任")
    d.add_paragraph("各部门主要负责人要切实履行第一责任人职责，层层压实责任。")
    if with_table:
        tb = d.add_table(rows=2, cols=2)
        tb.cell(0, 0).text = "科室"
        tb.cell(0, 1).text = "负责人"
        tb.cell(1, 0).text = "综合科"
        tb.cell(1, 1).text = "张三"
    d.save(str(path))


def _pptx(path):
    from pptx import Presentation
    prs = Presentation()                              # 默认模板：4:3，第一版式 = 标题 + 内容
    sl = prs.slides.add_slide(prs.slide_layouts[0])
    sl.shapes.title.text_frame.text = "人工智能发展历程"
    sl.placeholders[1].text_frame.text = "从符号推理到通用智能"
    sl.shapes.add_textbox(1000000, 4500000, 6000000, 600000).text_frame.text = "汇报人：测试"
    prs.save(str(path))


def _xlsx(path):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["单位", "预算（万元）", "备注"])
    ws.append(["综合科", 120, "含设备"])
    ws.append(["财务科", 80.5, ""])
    wb.save(str(path))


def _out(tmp_path, r):
    return os.path.join(str(tmp_path / "uploads"), "chat", OWNER, f"{r['file']['id']}_{r['file']['name']}")


def _ea(run):
    from docx.oxml.ns import qn
    rF = run._element.rPr.find(qn("w:rFonts")) if run._element.rPr is not None else None
    return rF.get(qn("w:eastAsia")) if rF is not None else None


# ---------- 参数白名单（worker 侧） ----------

def test_worker_keeps_only_known_and_sane_options():
    from hanhai_server import fileops_worker as W
    o = W._clean_opts({"font_body": " 仿宋_GB2312 ", "sz_body": 14, "line_pt": 999, "accent": "#1f5aa8",
                       "title_color": "红色", "align": "middle", "page_numbers": True, "margins": [2.54, 2.54, 3.17, 3.17],
                       "margins2": [1, 2], "slide_size": "16：9", "theme": {"bg": "0B1020", "x": "y"},
                       "font": "<script>", "__proto__": "x", "indent": 0, "line_spacing": 1.5})
    assert o["font_body"] == "仿宋_GB2312" and o["sz_body"] == 14 and o["accent"] == "1F5AA8"
    assert "line_pt" not in o and "title_color" not in o and "align" not in o and "margins2" not in o
    assert o["page_numbers"] is True and o["margins"] == [2.54, 2.54, 3.17, 3.17] and o["slide_size"] == "16:9"
    assert o["theme"] == {"bg": "0B1020"} and "font" not in o and "__proto__" not in o
    assert o["indent"] == 0 and o["line_spacing"] == 1.5
    assert W._clean_opts(None) == {} and W._clean_opts("x") == {}


def test_pack_values_and_labels():
    assert fileops.style_values("gov-red", "docx")["font_body"] == "仿宋" and fileops.style_values("gov-red", "pptx")["theme"]["accent"] == "C00000"
    assert fileops.style_values("tech-dark", "pptx")["theme"]["bg"] == "0B1020" and fileops.style_values("tech-dark", "docx")["font_body"] == "微软雅黑"
    assert fileops.style_values("nope", "docx") == {} and fileops.style_values("tech-blue", "pdf") == {}
    assert fileops.MODE_LABEL["style"] == "改格式"
    d = fileops.style_desc({"font_body": "仿宋", "sz_body": 16, "line_spacing": 1.5, "page_numbers": True,
                            "orientation": "landscape"}, "docx")
    assert d == "正文 仿宋 16 磅 · 行距 1.5 倍 · 横向 · 加页码"
    assert fileops.style_desc({"theme": {"font": "微软雅黑"}, "slide_size": "16:9", "animate": True}, "pptx") == "主题配色（微软雅黑） · 比例 16:9 · 淡入切换"


# ---------- Word ----------

def test_style_docx_applies_pack_through_real_worker(tmp_path):
    from docx import Document
    from docx.enum.text import WD_LINE_SPACING
    from docx.oxml.ns import qn
    src = tmp_path / "通知.docx"
    _docx(src)
    orig = src.read_bytes()
    r = run_async(fileops.style(NS(id=0, filename="通知.docx", path=str(src)), OWNER, {"pack": "tech-blue"}))
    assert src.read_bytes() == orig and r["mode"] == "style" and r["label"] == "套用版式：科技蓝"
    assert r["file"]["name"] == "通知-排版.docx" and set(r["applied"]) >= {"font", "size", "color", "line"}
    d = Document(_out(tmp_path, r))
    title, salutation, body, h1 = d.paragraphs[:4]
    assert [p.text for p in d.paragraphs[:6]] == [p.text for p in Document(str(src)).paragraphs[:6]]     # 文字一字不动
    assert _ea(title.runs[0]) == "微软雅黑" and title.runs[0].font.size.pt == 24 and title.runs[0].bold is None
    assert _ea(h1.runs[0]) == "微软雅黑" and h1.runs[0].font.size.pt == 15 and str(h1.runs[0].font.color.rgb) == "1F5AA8"
    assert _ea(body.runs[0]) == "微软雅黑" and body.runs[0].font.size.pt == 12
    assert body.paragraph_format.line_spacing_rule == WD_LINE_SPACING.EXACTLY and body.paragraph_format.line_spacing.pt == 22
    assert "shd" not in salutation._p.xml or "1F5AA8" not in salutation._p.xml                       # 称呼行不是标题：不铺标题色
    cell = d.tables[0].cell(0, 0)
    assert cell._tc.tcPr.find(qn("w:shd")).get(qn("w:fill")) == "DEEAF6" and _ea(cell.paragraphs[0].runs[0]) == "微软雅黑"
    assert d.tables[0].cell(1, 1).text == "张三" and len(d.tables) == 1


def test_style_docx_explicit_options(tmp_path):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    src = tmp_path / "a.docx"
    _docx(src, with_table=False)
    r = run_async(fileops.style(NS(id=0, filename="a.docx", path=str(src)), OWNER, {
        "font_body": "仿宋", "font_title": "方正小标宋简体", "sz_body": 14, "sz_title": 22, "line_spacing": 1.5,
        "align": "center", "indent": 0, "orientation": "landscape", "margins": [2, 2.5, 2.8, 2.6],
        "page_numbers": True, "header": "内部资料", "footer": "瀚海明微", "title_color": "FF0000"}))
    assert r["label"].startswith("改格式：") and "正文 仿宋 14 磅" in r["label"] and "1.5 倍" in r["label"]
    d = Document(_out(tmp_path, r))
    title, h1, para = d.paragraphs[0], d.paragraphs[3], d.paragraphs[5]
    assert _ea(para.runs[0]) == "仿宋" and para.runs[0].font.size.pt == 14 and para.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert para.paragraph_format.line_spacing == 1.5 and para.paragraph_format.line_spacing_rule != "EXACTLY"
    assert para._p.pPr.ind is None or para._p.pPr.ind.get(qn("w:firstLineChars")) is None       # indent 0 = 去掉首行缩进
    assert _ea(title.runs[0]) == "方正小标宋简体" and str(title.runs[0].font.color.rgb) == "FF0000"
    sec = d.sections[0]
    assert sec.orientation == WD_ORIENT.LANDSCAPE and sec.page_width > sec.page_height
    assert [round(x.cm, 1) for x in (sec.top_margin, sec.bottom_margin, sec.left_margin, sec.right_margin)] == [2, 2.5, 2.8, 2.6]
    assert "PAGE" in sec.footer._element.xml and sec.header.paragraphs[0].text == "内部资料"
    assert any(p.text == "瀚海明微" for p in sec.footer.paragraphs)
    assert len([p for p in d.paragraphs]) == 6 and h1.text == "一、提高认识，加强领导"          # 没多没少


def test_style_docx_removes_page_numbers(tmp_path):
    from docx import Document
    src = tmp_path / "a.docx"
    _docx(src, with_table=False)
    r1 = run_async(fileops.style(NS(id=0, filename="a.docx", path=str(src)), OWNER, {"page_numbers": True}))
    r2 = run_async(fileops.style(NS(id=r1["file"]["id"], filename=r1["file"]["name"], path=_out(tmp_path, r1)), OWNER,
                                 {"page_numbers": False}))
    assert "PAGE" in Document(_out(tmp_path, r1)).sections[0].footer._element.xml
    assert "PAGE" not in Document(_out(tmp_path, r2)).sections[0].footer._element.xml


# ---------- PPT ----------

def test_style_pptx_theme_size_and_transition(tmp_path):
    from pptx import Presentation
    src = tmp_path / "a.pptx"
    _pptx(src)
    r = run_async(fileops.style(NS(id=0, filename="a.pptx", path=str(src)), OWNER,
                                {"pack": "tech-dark", "slide_size": "16:9", "animate": True}))
    assert r["label"] == "套用版式：炫彩科技 · 比例 16:9 · 淡入切换" and r["file"]["name"] == "a-排版.pptx"
    out = _out(tmp_path, r)
    prs = Presentation(out)
    assert (prs.slide_width, prs.slide_height) == (12192000, 6858000)                          # 4:3 → 16:9，形状跟着等比挪
    sl = prs.slides[0]
    assert sl.shapes.title.text_frame.text == "人工智能发展历程" and sl.placeholders[1].text_frame.text == "从符号推理到通用智能"
    assert str(sl.shapes.title.text_frame.paragraphs[0].runs[0].font.color.rgb) == "FFFFFF"     # 标题占位符 → 标题色
    assert str(sl.placeholders[1].text_frame.paragraphs[0].runs[0].font.color.rgb) == "8A96AB"  # 副标题占位符（默认模板第二版式位）→ 副标题字色
    with zipfile.ZipFile(out) as z:
        xml = z.read("ppt/slides/slide1.xml").decode("utf-8")
    assert re.search(r"<p:bg>.*0B1020", xml, re.DOTALL) and 'typeface="微软雅黑"' in xml and xml.count("<p:transition") == 2
    box = next(s for s in sl.shapes if s.has_text_frame and s.text_frame.text.startswith("汇报人"))
    assert int(box.left) > 1000000                                                # 原来在 1000000：横向拉伸后右移
    assert str(box.text_frame.paragraphs[0].runs[0].font.color.rgb) == "D6DEEB"  # 普通文本框 → 正文字色


# ---------- Excel ----------

def test_style_xlsx_header_borders_autofit_freeze(tmp_path):
    from openpyxl import load_workbook
    src = tmp_path / "a.xlsx"
    _xlsx(src)
    r = run_async(fileops.style(NS(id=0, filename="a.xlsx", path=str(src)), OWNER,
                                {"pack": "business-navy", "autofit": True, "freeze": True}))
    assert r["label"] == "套用版式：商务深蓝 · 列宽自适应 · 冻结表头"                      # 版式包只报名字（边框、表头是包里带的），显式的逐项列
    ws = load_workbook(_out(tmp_path, r)).active
    assert [c.value for c in ws[1]] == ["单位", "预算（万元）", "备注"] and ws["B3"].value == 80.5      # 数据不动
    assert ws["A1"].fill.fgColor.rgb.endswith("D9E2F3") and ws["A1"].font.bold is True and ws["A1"].font.name == "宋体"
    assert ws["B2"].border.left.style == "thin" and ws.freeze_panes == "A2"
    assert ws.column_dimensions["B"].width >= 12 and ws.column_dimensions["A"].width == 8


def test_style_rejects_empty_unknown_and_unsupported(tmp_path):
    src = tmp_path / "a.docx"
    _docx(src)
    with pytest.raises(fileops.FileOpsError) as e:
        run_async(fileops.style(NS(id=0, filename="a.docx", path=str(src)), OWNER, {}))
    assert "没有可应用的格式参数" in str(e.value) and "Word 认这些格式项" in str(e.value)
    with pytest.raises(fileops.FileOpsError) as e:
        run_async(fileops.style(NS(id=0, filename="a.docx", path=str(src)), OWNER, {"颜色": "红色"}))
    assert "docx 不认 颜色" in str(e.value)
    with pytest.raises(fileops.FileOpsError) as e:
        run_async(fileops.style(NS(id=0, filename="a.pptx", path=str(src)), OWNER, {"line_pt": 28}))
    assert "pptx 不认 line_pt" in str(e.value)                           # 报错里带上这份文件认哪些键，模型能据此改参数


def test_style_workdir_is_cleaned(tmp_path):
    src = tmp_path / "a.xlsx"
    _xlsx(src)
    run_async(fileops.style(NS(id=0, filename="a.xlsx", path=str(src)), OWNER, {"borders": True}))
    assert not os.path.isdir(str(tmp_path / "sbox")) or not os.listdir(str(tmp_path / "sbox"))


# ---------- 说法归一 / 版式包取值完整（换包才能把上一套的格式去掉） ----------

def test_sizes_and_colors_accept_plain_words():
    assert fileops.pt_of("三号") == 16 and fileops.pt_of("小四") == 12 and fileops.pt_of("16磅") == 16
    assert fileops.pt_of("16 pt") == 16 and fileops.pt_of(14) == 14.0 and fileops.pt_of(10.5) == 10.5
    assert fileops.pt_of("再大一点") is None and fileops.pt_of(True) is None and fileops.pt_of("") is None
    assert fileops.color_hex("深蓝") == "17375E" and fileops.color_hex("金色") == "BF9000" and fileops.color_hex("红色") == "C00000"
    assert fileops.color_hex("#1f5aa8") == "1F5AA8" and fileops.color_hex("紫") == "7030A0" and fileops.color_hex("WHITE") == "FFFFFF"
    assert fileops.color_hex("深紫色") == "5B2C87" and fileops.color_hex("更醒目一点") is None and fileops.color_hex("") is None
    n = fileops.normalize_style({"sz_body": "三号", "title_color": "金色", "page_numbers": False, "indent": 0,
                                 "title_rule": "", "head_fill": "", "accent": "不是颜色", "bogus": "x",
                                 "theme": {"title": "深蓝", "font": " 宋体 ", "junk": "y"}})
    assert n == {"sz_body": 16.0, "title_color": "BF9000", "page_numbers": False, "indent": 0, "title_rule": "",
                 "bogus": "x", "theme": {"title": "17375E", "font": "宋体"}}
    assert fileops.normalize_style(None) == {}


def test_pack_values_are_complete_and_remap_follows_the_palette():
    from hanhai_server.styles import STYLE_PACKS
    for pid in STYLE_PACKS:
        d = fileops.style_values(pid, "docx")
        assert set(d) >= set(fileops._GOV["docx"]), pid              # 字体 / 字号 / 强调色 / 分隔线 / 底色都有具体值
        th = fileops.style_values(pid, "pptx")["theme"]
        assert all(th.get(k) for k in ("bg", "title", "accent", "body", "sub", "font")), pid
        assert set(fileops.style_values(pid, "xlsx")) >= set(fileops._GOV["xlsx"]), pid
    assert fileops.style_values("gov-red", "docx")["accent"] == "000000" and fileops.style_values("gov-red", "docx")["title_rule"] == ""
    assert fileops.style_values("tech-blue", "docx")["title_color"] == "1F5AA8"
    dark = fileops.style_values("tech-dark", "pptx")["theme"]
    # 科技蓝 → 炫彩科技：科技蓝里标题色 = 强调色。色块 / 表头 / 渐变跟强调色（青）走，标题文字跟标题色（白）走——
    # 与按炫彩科技原生渲染的一致
    fill, text = fileops.style_remap("tech-blue", "pptx", dark)
    assert fill == {"F5F8FC": "0B1020", "1F5AA8": "00C2FF", "262626": "D6DEEB", "5A6B7B": "8A96AB"}
    assert text == {"F5F8FC": "0B1020", "1F5AA8": "FFFFFF", "262626": "D6DEEB", "5A6B7B": "8A96AB"}
    assert fileops.style_remap("tech-blue", "pptx", {"title": "C00000"}) == ({"1F5AA8": "C00000"},) * 2
    assert fileops.style_remap("tech-blue", "docx", dark) == ({}, {}) and fileops.style_remap("", "pptx", dark) == ({}, {})
    assert fileops.style_desc({"theme": {"title": "BF9000", "bg": "0B1020"}}, "pptx") == "背景色、标题色"


# ---------- 平台出稿的文件换版式（旧调色板 → 新调色板；旧包的分隔线 / 底色去掉） ----------

def _platform(tmp_path, job_id, job_type, content, style_id):
    """平台渲染 worker 真跑一遍（与线上出稿同一条路），返回产物路径。"""
    from hanhai_server import sandbox, styles
    fmt = "docx" if job_type == "chatdoc" else "pptx"
    p = subprocess.run(sandbox.worker_command(), cwd=str(tmp_path), env=sandbox.worker_env(str(tmp_path)), check=False,
                       input=json.dumps({"job_id": job_id, "job_type": job_type, "input_name": "测试文稿", "owner": OWNER,
                                         "job_names": {}, "font": "",
                                         "extra": {"content": content, "fmt": fmt, "toc": False,
                                                   "style": styles.resolve(style_id), "wm": True, "animate": False,
                                                   "charts": []}}).encode("utf-8"),
                       capture_output=True, timeout=180)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")[-600:]
    return str(tmp_path / p.stdout.decode("utf-8", "replace").strip().splitlines()[-1])


def _slide_xml(path):
    with zipfile.ZipFile(path) as z:
        return "".join(z.read(n).decode("utf-8") for n in sorted(z.namelist()) if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))


def _texts(path):
    from pptx import Presentation
    return [[sh.text_frame.text for sh in sl.shapes if sh.has_text_frame] for sl in Presentation(path).slides]


DECK = ("演示主旨：回顾人工智能从技术突破到产业落地的演进历程\n\n## 01 封面：AI发展演进之路\n- 汇报人：测试\n- 日期：2026年12月\n\n"
        "## 02 AI发展三大浪潮\n- 符号主义：规则驱动\n- 2012：AlexNet引爆深度学习\n- 2022：大模型走向实用\n\n"
        "## 03 关键数据\n| 阶段 | 年份 |\n| --- | --- |\n| 深蓝 | 1997 |\n| AlexNet | 2012 |\n")


def test_platform_deck_switches_pack_without_touching_the_text(tmp_path):
    src = _platform(tmp_path, 920001, "chatppt", DECK, "tech-blue")
    before = _texts(src)
    r = run_async(fileops.style(NS(id=0, filename="AI发展演进之路.pptx", path=src), OWNER,
                                {"pack": "tech-dark", "from_pack": "tech-blue"}))
    assert r["label"] == "套用版式：炫彩科技" and r["style"] == "tech-dark" and r["file"]["name"] == "AI发展演进之路-排版.pptx"
    xml = _slide_xml(_out(tmp_path, r))
    assert "F5F8FC" not in xml and "1F5AA8" not in xml and "5A6B7B" not in xml and "262626" not in xml   # 旧调色板一个不剩
    assert 'val="0B1020"' in xml and 'val="00C2FF"' in xml and 'val="D6DEEB"' in xml and 'val="8A96AB"' in xml
    assert 'typeface="微软雅黑"' in xml and "<p:transition" not in xml
    after = _texts(_out(tmp_path, r))
    assert [" ".join(t) for t in after] == [" ".join(t) for t in before]                 # 文字一字不动
    prs = Presentation(_out(tmp_path, r))
    runs = [run for sl in prs.slides for sh in sl.shapes if sh.has_text_frame
            for p in sh.text_frame.paragraphs for run in p.runs if run.text.strip()]
    cover = max((run for run in runs if run.font.size), key=lambda x: x.font.size.pt)
    assert str(cover.font.color.rgb) == "FFFFFF"                                         # 封面标题：标题色（白）
    assert str(next(run for run in runs if run.text.strip() == "•").font.color.rgb) == "00C2FF"    # 项目符号：强调色（青）
    assert r["file"]["name"] == "AI发展演进之路-排版.pptx"
    again = run_async(fileops.style(NS(id=0, filename=r["file"]["name"], path=_out(tmp_path, r)), OWNER,
                                    {"pack": "tech-blue", "from_pack": "tech-dark"}))
    assert again["file"]["name"] == "AI发展演进之路-排版.pptx"                            # 再改一次：文件名不叠加「-排版」
    # 换回去（深色 → 浅色）：辉光去掉，配色回到科技蓝
    r2 = run_async(fileops.style(NS(id=r["file"]["id"], filename=r["file"]["name"], path=_out(tmp_path, r)), OWNER,
                                 {"pack": "tech-blue", "from_pack": "tech-dark"}))
    xml2 = _slide_xml(_out(tmp_path, r2))
    assert "0B1020" not in xml2 and "00C2FF" not in xml2 and "7B5CFF" not in xml2 and "<a:alpha" not in xml2
    assert 'val="F5F8FC"' in xml2 and 'val="1F5AA8"' in xml2 and [" ".join(t) for t in _texts(_out(tmp_path, r2))] == [" ".join(t) for t in before]


def _runs(prs, min_pt=0):
    return [run for sl in prs.slides for sh in sl.shapes if sh.has_text_frame
            for p in sh.text_frame.paragraphs for run in p.runs if run.text.strip()
            and run.font.size is not None and run.font.size.pt >= min_pt]


def _hex(run):
    return str(run.font.color.rgb) if run.font.color.type is not None else None


def test_platform_deck_follows_a_single_colour_request(tmp_path):
    """只点了标题色：只换标题文字。平台出的演示标题是文本框不是占位符——按版面认（上半页最大的字）；
    商务深蓝里标题色 = 强调色，按旧色映射的话强调条 / 项目符号 / 表头会跟着变，所以字色按角色改。"""
    src = _platform(tmp_path, 920002, "chatppt", DECK, "business-navy")
    r = run_async(fileops.style(NS(id=0, filename="a.pptx", path=src), OWNER,
                                {"theme": {"title": "C00000"}, "from_pack": "business-navy"}))
    assert r["label"] == "改格式：标题色" and r["style"] == "business-navy"                 # 只改了一个颜色：仍算原来那套版式
    before, after = Presentation(src), Presentation(_out(tmp_path, r))
    assert {_hex(x) for x in _runs(before, 26)} == {"17375E"}                                # 改之前：封面 40 磅、内容页 26 磅
    assert {_hex(x) for x in _runs(after, 26)} == {"C00000"}                                 # 封面与内容页标题都换了
    others = [(x.text, _hex(x)) for x in _runs(before) if x.font.size.pt < 26]
    assert others == [(x.text, _hex(x)) for x in _runs(after) if x.font.size.pt < 26]       # 项目符号 / 正文 / 表头 / 页码一个没动
    xml = _slide_xml(_out(tmp_path, r))
    assert 'val="17375E"' in xml and 'val="FFFFFF"' in xml                                   # 强调条、表头还是商务深蓝；底色没动


def test_accent_only_change_leaves_titles_alone_on_light_packs(tmp_path):
    src = _platform(tmp_path, 920004, "chatppt", DECK, "business-navy")
    r = run_async(fileops.style(NS(id=0, filename="a.pptx", path=src), OWNER,
                                {"theme": {"accent": "BF9000"}, "from_pack": "business-navy"}))
    assert r["label"] == "改格式：强调色" and r["style"] == "business-navy"
    after = Presentation(_out(tmp_path, r))
    assert {_hex(x) for x in _runs(after, 26)} == {"17375E"}                                 # 没点标题色：标题不动（虽然同色）
    marks = [x for x in _runs(after) if x.text.strip() in ("•", "▪")]
    assert marks and {_hex(x) for x in marks} == {"BF9000"}                                  # 项目符号、强调条跟强调色走
    assert 'val="17375E"' in _slide_xml(_out(tmp_path, r))


def test_model_parameter_names_are_translated_per_file_type(tmp_path):
    """模型按通用名给参数（工具说明里就是这么写的：sz_title / title_color / accent）——PPT 只认 title_pt / theme，
    以前全被过滤掉、工具回「没有可应用的格式参数」（隔离实例 E2E：模型连试两次都失败）。"""
    src = _platform(tmp_path, 920005, "chatppt", DECK, "business-navy")
    r = run_async(fileops.style(NS(id=0, filename="a.pptx", path=src), OWNER,
                                {"sz_title": 44, "title_color": "金色", "accent": "金色", "from_pack": "business-navy"}))
    assert r["style"] == "business-navy" and r["label"] == "改格式：标题色、强调色 · 标题 44 磅"
    after = Presentation(_out(tmp_path, r))
    titles = _runs(after, 30)
    assert titles and {x.font.size.pt for x in titles} == {44} and {_hex(x) for x in titles} == {"BF9000"}
    marks = [x for x in _runs(after) if x.text.strip() in ("•", "▪")]
    assert {_hex(x) for x in marks} == {"BF9000"}
    assert fileops.adapt_style_keys({"sz_title": 40, "font_title": "黑体"}, "pptx") == {"title_pt": 40, "font": "黑体"}
    assert fileops.adapt_style_keys({"sz_title": 12, "font_title": "黑体", "font_body": "宋体", "title_color": "D9D9D9"}, "xlsx") \
        == {"sz_tbl": 12, "font_tbl": "黑体", "font_body": "宋体", "head_fill": "D9D9D9"}
    assert fileops.adapt_style_keys({"sz_title": 12, "accent": "C00000"}, "docx") == {"sz_title": 12, "accent": "C00000"}
    assert fileops.adapt_style_keys({"title_color": "BF9000", "theme": {"title": "C00000"}}, "pptx") == {"theme": {"title": "C00000"}}


def test_relative_size_scales_what_was_named(tmp_path):
    """「标题再大一点」：按文件里现在的字号放大（封面 40、内容页 26 磅各自算），正文不动；「正文字号小一点」只动
    这一页最常见的正文那一档，页码 / 水印的小字不跟着变。"""
    src = _platform(tmp_path, 920006, "chatppt", DECK, "tech-blue")
    r = run_async(fileops.style(NS(id=0, filename="a.pptx", path=src), OWNER, {"title_pt_mul": 1.15}))
    assert r["note"] == "标题字号 26 → 30 磅" and "size" in r["applied"]
    after = Presentation(_out(tmp_path, r))
    assert sorted({x.font.size.pt for x in _runs(after, 26)}) == [30, 46]
    body0 = {x.font.size.pt for x in _runs(Presentation(src)) if x.font.size.pt < 26}
    assert {x.font.size.pt for x in _runs(after) if x.font.size.pt < 46 and x.font.size.pt not in (30,)} == body0
    r2 = run_async(fileops.style(NS(id=0, filename="a.pptx", path=_out(tmp_path, r)), OWNER, {"body_pt_mul": round(1 / 1.15, 4)}))
    assert r2["note"] == "正文字号 20 → 17.5 磅"
    sizes = {x.font.size.pt for x in _runs(Presentation(_out(tmp_path, r2)))}
    assert 17.5 in sizes and 20 not in sizes and 9 in sizes                        # 正文缩了，页码（9 磅）没动
    r3 = run_async(fileops.style(NS(id=0, filename="a.pptx", path=src), OWNER,
                                 {"theme": {"title": "C00000"}, "title_pt": 40, "title_pt_mul": 1.15,
                                  "from_pack": "tech-blue"}))
    after3 = Presentation(_out(tmp_path, r3))
    assert {x.font.size.pt for x in _runs(after3, 26)} == {40} and {_hex(x) for x in _runs(after3, 26)} == {"C00000"}
    assert r3["note"] == ""                                                       # 与具体字号同时给：具体字号优先


def test_docx_relative_size_follows_the_current_sizes(tmp_path):
    from docx import Document
    doc_md = ("# 关于开展安全生产检查的通知\n\n各部门、各单位：\n\n为做好安全生产工作，现将有关事项通知如下。\n\n"
              "一、提高认识\n\n各部门主要负责人要切实履行第一责任人职责。\n")
    src = _platform(tmp_path, 920007, "chatdoc", doc_md, "gov-red")              # 公文红头：标题 22、正文 16 磅
    r = run_async(fileops.style(NS(id=0, filename="通知.docx", path=src), OWNER, {"body_pt_mul": 1.15}))
    assert r["note"] == "正文字号 16 → 18.5 磅"
    d = Document(_out(tmp_path, r))
    body = next(p for p in d.paragraphs if p.text.startswith("各部门主要负责人"))
    assert body.runs[0].font.size.pt == 18.5 and d.styles["Normal"].font.size.pt == 18.5     # run 与样式一起改
    assert d.paragraphs[0].runs[0].font.size.pt == 22                            # 标题没点，不动


def test_foreign_deck_partial_theme_only_touches_what_was_named(tmp_path):
    src = tmp_path / "a.pptx"
    _pptx(src)
    r = run_async(fileops.style(NS(id=0, filename="a.pptx", path=str(src)), OWNER, {"theme": {"title": "BF9000"}}))
    sl = Presentation(_out(tmp_path, r)).slides[0]
    assert str(sl.shapes.title.text_frame.paragraphs[0].runs[0].font.color.rgb) == "BF9000"
    sub = sl.placeholders[1].text_frame.paragraphs[0].runs[0]
    assert sub.font.color.type is None                                                 # 没点名的角色不动（原来没有字色，现在也没有）
    assert "<p:bg>" not in _slide_xml(_out(tmp_path, r))                                             # 没点背景就不铺底色


def test_platform_docx_switches_pack_and_drops_the_old_pack_marks(tmp_path):
    from docx import Document
    from docx.enum.text import WD_LINE_SPACING
    from docx.oxml.ns import qn
    doc_md = ("各部门、各单位：\n\n为做好安全生产工作，现将有关事项通知如下。\n\n"
              "一、提高认识\n\n各部门主要负责人要切实履行第一责任人职责。\n\n（一）落实责任\n\n层层压实责任。\n")
    src = _platform(tmp_path, 920003, "chatdoc", doc_md, "tech-blue")
    r = run_async(fileops.style(NS(id=0, filename="通知.docx", path=src), OWNER, {"pack": "gov-red", "from_pack": "tech-blue"}))
    assert r["label"] == "套用版式：公文红头" and r["style"] == "gov-red"
    d0, d = Document(src), Document(_out(tmp_path, r))
    assert [p.text for p in d.paragraphs] == [p.text for p in d0.paragraphs]
    title = d.paragraphs[0]
    assert title._p.pPr.find(qn("w:pBdr")) is None and str(title.runs[0].font.color.rgb) == "000000"   # 蓝色文头线去掉、标题回黑
    h1 = next(p for p in d.paragraphs if p.text == "一、提高认识")
    assert h1.style.name == "Heading 1" and _ea(h1.runs[0]) == "黑体" and h1.runs[0].font.size.pt == 16
    assert h1._p.pPr is None or h1._p.pPr.find(qn("w:shd")) is None
    st = d.styles["Heading 1"].element
    assert st.find(qn("w:pPr")).find(qn("w:shd")) is None and _ea_style(d.styles["Heading 1"]) == "黑体"
    body = next(p for p in d.paragraphs if p.text.startswith("各部门主要负责人"))
    assert _ea(body.runs[0]) == "仿宋" and body.runs[0].font.size.pt == 16
    assert body.paragraph_format.line_spacing_rule == WD_LINE_SPACING.EXACTLY and body.paragraph_format.line_spacing.pt == 28
    assert _ea_style(d.styles["Normal"]) == "仿宋" and d.styles["Normal"].font.size.pt == 16


def _ea_style(style):
    from docx.oxml.ns import qn
    return style.element.get_or_add_rPr().get_or_add_rFonts().get(qn("w:eastAsia"))


def test_partial_margins_keep_the_other_sides(tmp_path):
    from docx import Document
    src = tmp_path / "a.docx"
    _docx(src, with_table=False)
    r = run_async(fileops.style(NS(id=0, filename="a.docx", path=str(src)), OWNER, {"margins": {"left": 3.0, "top": 2}}))
    sec = Document(_out(tmp_path, r)).sections[0]
    assert (round(sec.left_margin.cm, 1), round(sec.top_margin.cm, 1)) == (3.0, 2.0)
    assert round(sec.right_margin.cm, 2) == round(Document(str(src)).sections[0].right_margin.cm, 2)
    assert "页边距 左 3、上 2 厘米" in r["label"]
