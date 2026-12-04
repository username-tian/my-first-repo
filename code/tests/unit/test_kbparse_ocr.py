# -*- coding: utf-8 -*-
"""扫描件的版面识别（D161，kbparse_ocr）。

用 LibreOffice 把一份「有框线表格 + 三级标题 + 两栏正文」的 docx 转成 PDF，PyMuPDF 按 150 dpi 渲成 PNG 当「扫描件」，
走真实的文字识别 → 版面（kbparse_ocr），钉住：
- 有线表格按线框切格，各格文字还原 ≥ 90%（格内折行并成一行）；
- 两栏正文先左栏后右栏，段落序号单调；
- 标题：文档标题（#）、章（##）、「一、」（###）、「（一）」（####）、没有编号的加粗标题；
- 入库链路：扫描版 docx / 图片型 PDF / 直接上传的 PNG 都得到带标记的正文（kbparse.extract_structured），
  结构化切块带标题路径、表格行组带表头；对话附件那份（textproc.extract_text_detail）是不带标记的阅读顺序纯文本。
没装 LibreOffice / PyMuPDF / 文字识别组件的机器跳过识别这几条；另有不依赖识别的几条直接喂识别框、喂现画的表格图。
整个文件的文字识别只有两页；总耗时只打印供人看，不设墙钟断言（2026-12-04，见 test_scanned_pdf_and_picture_share_the_recognition）。"""
import io
import os
import pathlib
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from hanhai_server import kbparse, kbparse_ocr, ocr, textproc as tp

T0 = time.monotonic()
SOFFICE = [p for p in (shutil.which("soffice"), shutil.which("libreoffice"),
                       r"C:\Program Files\LibreOffice\program\soffice.com") if p and os.path.exists(p)]
TITLE = "瀚海测试单位差旅费管理办法"
TABLE = [
    ("人员类别", "目的地", "住宿限额（元/天）", "伙食补助（元/天）"),
    ("部级及相当职务人员", "北京、上海", "900", "130"),
    ("部级及相当职务人员", "省会城市", "800", "120"),
    ("厅局级人员", "北京、上海", "650", "110"),
    ("厅局级人员", "省会城市", "600", "100"),
    ("处级及以下人员", "北京、上海", "500", "100"),
    ("处级及以下人员", "省会城市", "450", "90"),
    ("其他城市（各类人员）", "其他城市", "380", "80"),
]
N_PARA = 12                # 两栏正文里的段数（每段排四行）：左栏排满后溢到右栏
HEADINGS = ("# " + TITLE, "## 第一章", "### 一、开支标准", "#### （一）特殊情况", "### 其他说明事项",
            "### 二、审批与报销", "## 第二章")


def _norm(s: str) -> str:
    """比对口径：去空白，半角括号当全角（识别对括号半全角不稳）。"""
    return re.sub(r"\s+", "", s or "").replace("(", "（").replace(")", "）")


def _build_docx(path) -> None:
    """样例：文档标题 → 章 → 节（一、）→ 有框线表格 → 目（（一））→ 没有编号的加粗标题 → 节；另起一页两栏正文。"""
    from docx import Document
    from docx.enum.section import WD_SECTION
    from docx.oxml.ns import qn
    from docx.shared import Pt
    doc = Document()
    doc.add_paragraph(TITLE).style = doc.styles["Title"]
    doc.add_paragraph("瀚海测试单位发〔2026〕47号 · 自2026年10月1日起施行")
    doc.add_heading("第一章 总则", level=1)
    doc.add_paragraph("第一条 为规范本单位职工差旅费管理，结合本单位实际，制定本办法。")
    doc.add_heading("一、开支标准", level=2)
    doc.add_paragraph("第二条 差旅住宿费和伙食补助费按出差目的地和人员职级分档执行，具体标准如下表。")
    tb = doc.add_table(rows=len(TABLE), cols=4)
    tb.style = doc.styles["Table Grid"]
    for r, row in enumerate(TABLE):
        for c, val in enumerate(row):
            run = tb.cell(r, c).paragraphs[0].add_run(val)
            run.font.size = Pt(10.5)
            run.bold = r == 0
    doc.add_paragraph("第三条 伙食补助费按出差自然天数定额包干，不凭票报销。")
    doc.add_heading("（一）特殊情况", level=3)
    doc.add_paragraph("第四条 机票折扣高于五折的，须书面说明事由并经部门负责人签字后方可报销。")
    doc.add_heading("其他说明事项", level=3)              # 没有编号：只能靠加粗认
    doc.add_paragraph("外聘专家因公出差的费用，参照本单位同级人员标准执行。")
    doc.add_heading("二、审批与报销", level=2)
    doc.add_paragraph("第五条 出差前应当在协同办公系统中填写出差审批单，经部门负责人审批后备案。")
    doc.add_page_break()
    cols = doc.add_section(WD_SECTION.CONTINUOUS)._sectPr.xpath("./w:cols")[0]
    cols.set(qn("w:num"), "2")                            # 两栏正文
    doc.add_heading("第二章 报销流程", level=1)
    for i in range(1, N_PARA + 1):
        doc.add_paragraph(f"第{i:02d}段 出差返岗后应当在财务系统中发起报销申请，并上传机票行程单、住宿发票等原始凭证，"
                          "部门负责人初审后交财务处复核，复核无误后办理付款。")
    doc.save(str(path))


@pytest.fixture(scope="module")
def scanned(tmp_path_factory):
    """两页「扫描件」的 PNG 字节：docx → LibreOffice 转 PDF → PyMuPDF 150 dpi 渲图。没有转换组件就 skip。"""
    if not SOFFICE:
        pytest.skip("没装 LibreOffice，渲不出扫描件")
    fitz = pytest.importorskip("fitz")                 # PyMuPDF
    pytest.importorskip("rapidocr_onnxruntime")
    work = tmp_path_factory.mktemp("hh_scan")
    docx = os.path.join(work, "样例.docx")
    _build_docx(docx)
    profile = "-env:UserInstallation=" + pathlib.Path(work).joinpath("lo").as_uri()     # 自带一份配置：不跟开着的 LibreOffice 抢
    r = subprocess.run(SOFFICE[:1] + [profile, "--headless", "--convert-to", "pdf", "--outdir", work, docx],
                       capture_output=True, text=True, timeout=180)
    pdf = os.path.join(work, "样例.pdf")
    if r.returncode != 0 or not os.path.exists(pdf):
        pytest.skip(f"LibreOffice 转换失败：{r.stderr[-160:]}")
    with fitz.open(pdf) as d:
        pages = [d[i].get_pixmap(dpi=150).tobytes("png") for i in (0, 1)]     # 第 3 页起（如果有）不用
    return pages


def _scanned_docx(path, pictures) -> str:
    """每页一张图的 Word（扫描件的常见形态）。"""
    from docx import Document
    from docx.shared import Inches
    doc = Document()
    for i, blob in enumerate(pictures):
        doc.add_picture(io.BytesIO(blob), width=Inches(6.5))
        if i < len(pictures) - 1:
            doc.add_page_break()
    doc.save(str(path))
    return str(path)


def _rows(text: str) -> list:
    """pipe 表的各行 → [[格, ...]]（去分隔行；格内空白、括号半全角归一——识别对括号半全角不稳）。"""
    return [[_norm(c) for c in ln.strip().strip("|").split("|")]
            for ln in text.split("\n") if ln.startswith("|") and "---" not in ln]


def _bx(x0: float, top: float, text: str, em: float = 30.0) -> tuple:
    """贴着字画的识别框（不跑识别）：宽 = 字数 × 字号，高比字号略矮。"""
    return (x0, top, x0 + em * len(text), top + em - 4, text, 1.0)


LEFT = ["第一条为加强本单位经费管理工作，", "规范审批流程，制定本办法。", "第二条报销时应当提供有效票据，", "并在返回后三十日内提交。"]
PARAS = ["第一条为加强本单位经费管理工作，规范审批流程，制定本办法。",
         "第二条报销时应当提供有效票据，并在返回后三十日内提交。", "第三条出差审批单经负责人签字后"]


def test_scanned_docx_layout(scanned, tmp_path, monkeypatch):
    """扫描版 Word（每页一张图）：表格各格还原、标题分级、两栏阅读顺序；入库那份带标记、对话附件那份不带。"""
    calls = []
    orig = ocr._engine
    monkeypatch.setattr(ocr, "_engine", lambda p: (calls.append(p), orig(p))[1])
    path = _scanned_docx(tmp_path / "扫描件.docx", scanned)
    text, info = kbparse.extract_structured(path, (tmp_path / "扫描件.docx").read_bytes())
    assert info["backend"] == "docx+ocr" and info["tables"] == 1 and info["headings"] == 7
    assert re.findall(r"【第(\d)页】", text) == ["1", "2"]
    flat = _norm(text)
    for h in HEADINGS:                                   # 文档标题 / 章 / 节 / 目 / 没有编号的加粗小标题
        assert _norm(h) in flat, h
    got = _rows(text)
    same = sum(1 for a, b in zip(got, TABLE) for x, y in zip(a, b) if x == y)
    assert len(got) == len(TABLE) and same >= 0.9 * sum(len(r) for r in TABLE)
    assert [int(x) for x in re.findall(r"第(\d\d)段", text)] == list(range(1, N_PARA + 1))
    rec, _left = kbparse_ocr.pages(path, ".docx", (tmp_path / "扫描件.docx").read_bytes())
    assert rec[1] is not None and rec[1].columns == 2
    # 对话附件那份：按阅读顺序的纯文本，不带任何标记
    plain, why = tp.extract_text_detail(path, "扫描件.docx")
    assert why == "" and not re.search(r"^#|【第|【图片|\| ---", plain, re.M)
    assert [int(x) for x in re.findall(r"第(\d\d)段", plain)] == list(range(1, N_PARA + 1))
    assert plain.index("第一条") < plain.index("人员类别 | 目的地") < plain.index("第二章")
    assert len(calls) == 2, "两页扫描件只该识别两遍（入库与对话附件共用结果）"


def test_scanned_pdf_and_picture_share_the_recognition(scanned, tmp_path, monkeypatch):
    """同一个扫描页放进图片型 PDF、直接存成 PNG 上传：按页面像素记忆识别结果，不再识别第二遍。"""
    fitz = pytest.importorskip("fitz")
    for i, blob in enumerate(scanned, 1):
        kbparse_ocr.recognize(blob, i)                   # 单跑这条时先识别；下面只断言「不再识别」
    monkeypatch.setattr(ocr, "_engine", lambda p: pytest.fail(f"同一页重复识别：{p}"))
    pdf = tmp_path / "扫描件.pdf"
    with fitz.open() as d:
        for blob in scanned:
            page = d.new_page(width=612, height=792)
            page.insert_image(page.rect, stream=blob)
        d.save(str(pdf))
    text, info = kbparse.extract_structured(str(pdf), pdf.read_bytes())
    assert info["backend"].endswith("+ocr") and info["pages"] == 2 and info["tables"] == 1
    assert re.findall(r"【第(\d)页】", text) == ["1", "2"] and _norm("## 第二章") in _norm(text)
    png = tmp_path / "第1页.png"
    png.write_bytes(scanned[0])
    t1, i1 = kbparse.extract_structured(str(png), scanned[0])
    assert (i1["backend"], i1["pages"], i1["tables"], i1["headings"]) == ("ocr", 1, 1, 6)
    assert t1.startswith("【第1页】") and _norm(HEADINGS[0]) in _norm(t1)
    assert kbparse.extract_structured(str(tmp_path / "a.txt"), b"hello")[0] is None       # 不是位图 / 文档
    # 耗时只打印、不设墙钟断言（2026-12-04）：这条用例对机器负载敏感——空机器 36 秒、三条重任务
    # 并排时实测 196 秒（打分报告 4-6），并发负载下会误红。正确性由上面的还原断言钉住；
    # 耗时回归靠人对照这行输出（单跑参考值：36 秒上下）。
    print(f"\n[kbparse_ocr] 两页 150 dpi 扫描件：识别 + 版面 + 切块共 {time.monotonic() - T0:.1f} 秒")


def test_scanned_chunks_carry_heading_path_and_table_header(scanned, tmp_path):
    """带标记的扫描件正文 → 结构化切片：每片带「文档 › 章节」，表格按行组切、每组都带表头，页码不丢。"""
    path = Path(_scanned_docx(tmp_path / "扫描件.docx", scanned))
    text, _info = kbparse.extract_structured(str(path), path.read_bytes())
    pieces = tp.split_marked(text, 200, 50, "扫描件.docx")      # 片放小：表格被切成几个行组
    assert pieces and pieces[0].pages == (1,)
    assert all(pc.ctx.startswith(TITLE) for pc in pieces if pc.ctx)
    assert any(" › 第一章" in pc.ctx for pc in pieces) and any(" › 第二章" in pc.ctx for pc in pieces)
    names = ("部级及相当职务人员", "厅局级人员", "处级及以下人员", "其他城市")
    groups = [pc for pc in pieces if any(n in pc.content for n in names)]
    assert len(groups) >= 2 and all(pc.content.startswith("| 人员类别") for pc in groups)
    assert all("第一章" in pc.ctx and "一、开支标准" in pc.ctx for pc in groups)
    first = next(pc for pc in pieces if "第01段" in pc.content)
    assert "第二章" in first.ctx and first.pages == (2,) and any("【第2页】" in pc.content for pc in pieces)


def test_layout_orders_two_columns_without_ocr():
    """不跑识别、直接喂框：两栏正文先左栏后右栏。右栏比左栏短（带里一侧只剩一段）也照样先左后右——
    不能因为一侧只剩一段就按行左右交替。"""
    # ① 栏距贯穿整页
    page = kbparse_ocr.layout([_bx(100, y, t) for y, t in zip((200, 250, 300, 350), LEFT)]
                              + [_bx(640, 305, "第三条出差审批单经负责人签字后")], 1240, 1754)
    assert page.columns == 2 and page.plain == "\n".join(PARAS)
    # ② 文档标题横跨两栏：先按段距切成带，带里右栏只有一段
    page = kbparse_ocr.layout([_bx(100, 80, "某某单位经费管理办法", 60)]
                              + [_bx(100, y, t) for y, t in zip((200, 250, 350, 400), LEFT)]
                              + [_bx(640, 350, "第三条出差审批单经负责人签字后")], 1240, 1754)
    assert page.plain == "\n".join(["某某单位经费管理办法"] + PARAS)
    assert page.marked == "【第1页】\n\n# 某某单位经费管理办法\n\n" + "\n\n".join(PARAS)
    # ③ 标题横跨两栏、与正文挨得近（切不出带）：栏距被标题盖住，也得认出两栏；标题先读，再左栏、右栏
    head = "第二章经费管理办法与报销流程的若干暂行规定"
    page = kbparse_ocr.layout([_bx(100, 80, head)]
                              + [_bx(100, y, t) for y, t in zip((120, 160, 200, 240), LEFT)]
                              + [_bx(640, 120, "第三条出差审批单经负责人签字后"), _bx(640, 160, "第四条本规定自发布之日起施行。")],
                              1240, 1754)
    assert page.columns == 2
    assert page.plain == "\n".join([head] + PARAS + ["第四条本规定自发布之日起施行。"])


def test_ruled_table_from_a_drawn_page():
    """现画的一页（不跑识别）：有框线表格按线切格，表头的合并单元格认得出来；表外的字照常进正文。"""
    cv2 = pytest.importorskip("cv2")
    from PIL import Image, ImageDraw
    im = Image.new("L", (1000, 1400), 255)
    d = ImageDraw.Draw(im)
    xs, ys = [100, 320, 540, 760], [300, 360, 420, 480, 540]
    for y in ys:
        d.rectangle([100, y - 1, 760, y + 1], fill=0)
    for x in xs:
        d.rectangle([x - 1, 300, x + 1, 540], fill=0)
    d.rectangle([539, 300, 541, 359], fill=255)         # 表头第 2、3 列是合并单元格：中间的竖线擦掉
    buf = io.BytesIO()
    im.save(buf, format="PNG")

    def cell(cx, cy, text):
        w = 28 * (0.55 if text.isascii() else 1.0) * len(text)
        return (cx - w / 2, cy - 12, cx + w / 2, cy + 12, text, 1.0)

    boxes = [(100, 100, 268, 138, "人员名单", 1.0), (323, 318, 547, 342, "职务与联系方式", 1.0), cell(210, 330, "姓名"),
             (100, 620, 520, 644, "以上人员名单经人事处核对无误。", 1.0)]
    for i, row in enumerate((("张三", "工程师", "13800000000"), ("李四", "会计", "13900000000"),
                             ("王五", "出纳", "13700000000"))):
        boxes += [cell(cx, 390 + 60 * i, t) for cx, t in zip((210, 430, 650), row)]
    page = kbparse_ocr.layout(boxes, 1000, 1400, buf.getvalue(), page_no=3)
    assert (page.tables, page.headings, page.columns) == (1, 1, 1)
    assert _rows(page.marked) == [["姓名", "职务与联系方式", ""], ["张三", "工程师", "13800000000"],
                                  ["李四", "会计", "13900000000"], ["王五", "出纳", "13700000000"]]
    assert page.marked.startswith("【第3页】\n\n## 人员名单\n\n| 姓名")
    assert page.marked.endswith("以上人员名单经人事处核对无误。")
    assert cv2 is not None
    # 识别把相邻两格的字连成一个框：框跨过真有的竖线，按字位拆回两格（「张三」在左格里居中，「工程师」在右格里居中）
    im = Image.new("L", (400, 400), 255)
    d = ImageDraw.Draw(im)
    for x in (50, 200, 350):
        d.rectangle([x - 1, 100, x + 1, 170], fill=0)
    for y in (100, 170):
        d.rectangle([50, y - 1, 350, y + 1], fill=0)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    tabs = kbparse_ocr._fill(kbparse_ocr.find_tables(buf.getvalue(), 28), [(125, 118, 335, 142, "张三工程师", 1.0)], 28)
    assert len(tabs) == 1 and tabs[0].grid == [["张三", "工程师"]]


def test_wrapped_title_and_small_pictures():
    """跨行的大字标题并成一行；不像页面的图（截图条、证件）不做版面，照旧按原始行给。"""
    boxes = [_bx(100, 80, "瀚海测试单位差旅费管理办法（试", 56), _bx(100, 138, "行）", 56),
             _bx(100, 260, "第一条为规范本单位职工差旅费管理，结合本单位实际，", 26), _bx(100, 296, "制定本办法。", 26),
             _bx(100, 360, "第二条本办法自发布之日起施行。", 26)]
    page = kbparse_ocr.layout(boxes, 1240, 1754)
    assert page.marked == ("【第1页】\n\n# 瀚海测试单位差旅费管理办法（试行）\n\n"
                           "第一条为规范本单位职工差旅费管理，结合本单位实际，制定本办法。\n\n第二条本办法自发布之日起施行。")
    page = kbparse_ocr.layout([(10, 10, 210, 30, "接待标准测试图", 1.0)], 1000, 320)
    assert not page.page_like and page.marked == "" and page.plain == "接待标准测试图"
    assert kbparse_ocr.image_kind(b"\x89PNG\r\n\x1a\n") == ".png" and kbparse_ocr.image_kind(b"%PDF-1.7") == ""


def test_attachment_text_keeps_picture_blocks_for_non_pages(monkeypatch, tmp_path):
    """对话附件那份：像页面的图给阅读顺序的纯文本；不像页面的图照旧「【图片 n】」；没识别完的如实注明。"""
    pages = [kbparse_ocr.Page(no=1, page_no=1, page_like=True, body="# 某某办法\n\n第一条……。", plain="某某办法\n第一条……。"),
             kbparse_ocr.Page(no=2, plain="截图条上的字"), None, None]
    monkeypatch.setattr(kbparse_ocr, "pages", lambda *a, **k: (pages, 2))
    text, done, total, left = ocr.layer_text("封面上的几个字", ".docx", str(tmp_path / "a.docx"))
    assert (done, total, left) == (2, 6, True)
    assert text.split("\n\n") == ["封面上的几个字", "某某办法\n第一条……。", "【图片1】\n截图条上的字",
                                  "（本文档共 6 张图片，只识别了前 4 张；请拆分成几个文件分次上传）"]
