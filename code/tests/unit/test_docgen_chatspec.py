# -*- coding: utf-8 -*-
"""按规格渲染（job_type = chatspec，D159 三）的沙箱 worker 回归：kind 四路分派 + 规格引擎没出成时的回退。

与 test_sandbox_worker 同一机制：按 sandbox.worker_command() 起真子进程（-P、净化后的环境），stdin 喂任务参数，
产物落在临时目录。用到 LibreOffice 的两条在没有转换组件的机器上自动跳过；「不可用」分支用 soffice="" 显式覆盖。
钉住：
- docx：标题层级 / 表格 / 目录域 / 页脚页码域；给了 soffice 时目录页码来自实排（引擎 = libreoffice），没给时估算；
- pdf：没有转换组件 → 退回 fpdf2，文头下如实标「版式重排」；有 → 两遍法出带目录的 PDF；
- xlsx：公式是活公式（data_type == "f"）、合计行 SUM、跨表引用、原生图表、说明页；
- 回退：规格引擎抛错时 Word / Excel / PDF 都仍有产物（Excel 保持规格的版面、公式地址不串行；摊平也出错时只留文字）；
- pptx 分支行为不变；kind 不认识 → 非 0 退出、不出产物。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docgen_chatspec.py -p no:cacheprovider -q -W ignore
"""
import io
import json
import re
import runpy
import subprocess
import sys

import pytest
import sqlalchemy as sa
from docx import Document

from docgen_samples import doc_dict, xlsx_dict
from hanhai_server import preview, sandbox

JOB_NAMES = {"chatspec": "按规格生成文档"}
FONT = sandbox._pdf_font()
SOFFICE = preview.soffice_path()
needs_lo = pytest.mark.skipif(not SOFFICE, reason="本机没有 LibreOffice，实排相关的两条跳过（降级分支另有用例）")
needs_font = pytest.mark.skipif(not FONT, reason="自托管字体不在（static/fonts / portal/public），fpdf2 出不了 PDF")


def _run(tmp_path, spec, kind, ok=True, **extra):
    """起一个真 worker 子进程渲染这份规格；返回 (产物路径, stderr)。ok=False 时断言它失败且没有产物。"""
    params = {"job_id": 910001, "job_type": "chatspec", "input_name": "2027 年度销售规划", "owner": "unit",
              "job_names": JOB_NAMES, "font": FONT,
              "extra": {"spec": spec, "kind": kind, "style": {}, "wm": True, "soffice": "", **extra}}
    cmd = sandbox.worker_command()
    p = subprocess.run(cmd, cwd=tmp_path, env=sandbox.worker_env(str(tmp_path)),
                       input=json.dumps(params, ensure_ascii=False).encode("utf-8"), capture_output=True, timeout=240)
    err = p.stderr.decode("utf-8", "replace")
    if not ok:
        assert p.returncode != 0, err[-600:]
        assert not [x for x in tmp_path.iterdir() if x.suffix in (".docx", ".pdf", ".xlsx", ".pptx")]
        return None, err
    assert p.returncode == 0, err[-800:]
    out = p.stdout.decode("utf-8", "replace").strip().splitlines()[-1]
    path = tmp_path / out
    assert path.is_file(), out
    return path, err


def _toc_pages(path):
    """目录里缓存的页码：目录标题之后、每个条目「标题 + 制表符 + 页码」。"""
    doc = Document(path)
    texts = [p.text for p in doc.paragraphs]
    i = next(k for k, t in enumerate(texts) if t.replace("\u3000", "") == "目录")
    pages = {}
    for t in texts[i + 1:]:
        m = re.match(r"^(.+?)\s+(\d+)$", t.strip())
        if m:
            pages[m.group(1)] = int(m.group(2))
        elif t.strip().startswith("一、") is False and pages and not t.strip():
            break
    return pages, doc


# ---------- docx ----------

def test_chatspec_docx_without_libreoffice_keeps_structure_and_estimates_toc(tmp_path):
    path, err = _run(tmp_path, doc_dict(), "docx", soffice="")
    assert path.suffix == ".docx" and path.name.startswith("job910001_")
    assert "chatspec(docx) 引擎 estimate" in err and "退回单次渲染" not in err, err[-400:]
    pages, doc = _toc_pages(path)
    heads = [p for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert [p.style.name for p in heads] == ["Heading 1", "Heading 2", "Heading 3", "Heading 2"] + ["Heading 1"] * 5
    assert heads[0].text.startswith("一、现状盘点") and heads[1].text.startswith("（一）人员现状")
    assert heads[2].text.startswith("1. 岗位职责")                      # 平台排号，规格里的 heading 不带序号
    assert any(len(t.columns) == 3 and len(t.rows) == 3 for t in doc.tables)   # 内容表 3 列 × 3 行（提示框 / 指标卡也排成表格）
    assert len(doc.tables) == 3
    xml = doc.element.xml
    assert "TOC \\o" in xml and "updateFields" in doc.settings.element.xml   # 真目录域：Word / WPS 打开时更新页码
    assert "PAGE" in doc.sections[0].footer._element.xml and "NUMPAGES" in doc.sections[0].footer._element.xml
    assert "水印：unit" in doc.sections[0].footer._element.xml               # 操作人水印（D139）
    assert pages.get("一、现状盘点", 0) >= 2 and len(pages) == 9            # 估算页码：正文在封面 / 目录 / 摘要之后


@needs_lo
def test_chatspec_docx_with_libreoffice_measures_toc_pages(tmp_path):
    path, err = _run(tmp_path, doc_dict(), "docx", soffice=SOFFICE)
    assert "chatspec(docx) 引擎 libreoffice" in err and "自检 0" in err, err[-400:]
    pages, _doc = _toc_pages(path)
    assert pages.get("一、现状盘点") == 4 and pages.get("六、风险与应对", 0) > pages.get("一、现状盘点", 0), pages


# ---------- pdf ----------

@needs_font
def test_chatspec_pdf_without_libreoffice_falls_back_to_fpdf2_and_says_so(tmp_path):
    path, err = _run(tmp_path, doc_dict("pdf"), "pdf", soffice="")
    data = path.read_bytes()
    assert path.suffix == ".pdf" and data.startswith(b"%PDF-") and len(data) > 3000
    assert "chatspec(pdf) 退回单次渲染：没有可用的转换组件" in err and "引擎 fpdf2" in err, err[-400:]
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    assert len(reader.pages) >= 3
    first = reader.pages[0].extract_text()
    assert "LibreOffice" in first and "fpdf" not in first              # 文头下如实标「版式重排」（说明里点名缺的组件）


@needs_lo
@needs_font
def test_chatspec_pdf_with_libreoffice_renders_a_toc_by_two_pass(tmp_path):
    path, err = _run(tmp_path, doc_dict("pdf"), "pdf", soffice=SOFFICE)
    assert "chatspec(pdf) 引擎 libreoffice" in err and "退回单次渲染" not in err, err[-400:]
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    toc = reader.pages[1].extract_text()
    assert len(reader.pages) >= 6 and "目录" in toc.replace("\u3000", "")
    assert re.search(r"一、现状盘点\.{3,}\s*4", toc), toc[-300:]            # 目录页码 = 正文实际所在页（封面 1 / 目录 2 / 摘要 3）


# ---------- xlsx ----------

def test_chatspec_xlsx_keeps_formulas_live_with_chart_and_notes(tmp_path):
    path, err = _run(tmp_path, xlsx_dict(), "xlsx")
    from openpyxl import load_workbook
    assert path.suffix == ".xlsx" and "退回单次渲染" not in err, err[-400:]
    assert "chatspec(xlsx) 引擎 openpyxl" in err and "工作表 3" in err and "公式 14" in err and "图表 1" in err \
        and "自检 0" in err, err[-400:]
    wb = load_workbook(path)
    assert wb.sheetnames == ["目标分解", "占比", "说明"]
    ws = wb["目标分解"]
    assert ws["A1"].value == "目标分解　按产品线拆到季度，含合计" and ws["A2"].value == "产品线"   # 标题行 / 表头行
    assert ws["A3"].value == "一体机" and ws["B3"].value == 100 and ws["B3"].number_format == "#,##0"
    assert ws["D3"].value == "=SUM(B3:C3)" and ws["D3"].data_type == "f"       # 活公式：不预先算值
    assert ws["A8"].value == "合计" and ws["B8"].value == "=SUM(B3:B7)" and ws["D8"].data_type == "f"
    assert ws.freeze_panes == "A3" and ws.auto_filter.ref == "A2:D7"
    assert len(ws._charts) == 1                                               # 原生图表对象（可编辑）
    assert wb["占比"]["B3"].value == "='目标分解'!D3/'目标分解'!D8" and wb["占比"]["B3"].data_type == "f"
    notes = " ".join(str(c.value) for row in wb["说明"].iter_rows() for c in row if c.value)
    assert "测算假设" in notes and "2026 年各产品线实际完成额" in notes and "用户提供的经营情况" in notes
    assert "操作人：unit" in ws.oddFooter.center.text


# ---------- 规格引擎没出成：回退 ----------

def test_xlsx_engine_failure_keeps_the_spec_layout_so_formulas_stay_correct(tmp_path):
    spec = xlsx_dict()
    spec["sheets"][0]["columns"][1]["width"] = "abc"                     # 引擎在这里抛 ValueError
    path, err = _run(tmp_path, spec, "xlsx")
    assert "chatspec(xlsx) 退回单次渲染：规格引擎出错 ValueError" in err and "引擎 reflow" in err, err[-400:]
    from openpyxl import load_workbook
    wb = load_workbook(path)
    ws = wb["目标分解"]
    assert ws["A1"].value == "目标分解" and ws["B2"].value == "Q1 目标（万元）" and ws["B3"].value == 100
    assert ws["D3"].value == "=SUM(B3:C3)" and ws["D3"].data_type == "f"   # 版面没变：行公式地址不用改
    assert ws["A8"].value == "合计" and ws["B8"].value == "=SUM(B3:B7)"    # 合计行按版面约定现生成
    assert ws.freeze_panes == "A3" and "操作人：unit" in ws.oddFooter.center.text
    assert wb.sheetnames == ["目标分解", "占比"]                            # 没有图表和说明页（降级版）


def _broken_engine(monkeypatch, tmp_path, source):
    """把 worker 的 _load_engine("docx_layouts") 换成一份临时模块：runpy 在进程内跑 worker 源码，走真分派。"""
    import importlib.util as ilu
    mod = tmp_path / "broken_engine.py"
    mod.write_text(source, encoding="utf-8")
    real = ilu.spec_from_file_location

    def fake(name, path=None, *a, **k):
        return real(name, str(mod)) if name == "docx_layouts" else real(name, path, *a, **k)
    monkeypatch.setattr(ilu, "spec_from_file_location", fake)
    monkeypatch.chdir(tmp_path)


def _run_inline(monkeypatch, capsys, tmp_path, spec, kind, **extra):
    params = {"job_id": 910002, "job_type": "chatspec", "input_name": "规划", "owner": "unit",
              "job_names": JOB_NAMES, "font": FONT,
              "extra": {"spec": spec, "kind": kind, "style": {}, "wm": True, "soffice": "", **extra}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(params, ensure_ascii=False)))
    runpy.run_path(sandbox.worker_command()[2], run_name="__main__")
    return tmp_path / capsys.readouterr().out.strip().splitlines()[-1]


def test_docx_engine_failure_falls_back_to_the_single_shot_renderer(monkeypatch, capsys, tmp_path):
    _broken_engine(monkeypatch, tmp_path, "def render_spec(spec, out, **kw):\n    raise RuntimeError('boom')\n"
                   "def to_markdown(spec):\n    return '一、现状盘点\\n\\n第一段正文，说明现状。\\n\\n二、目标设定\\n\\n- 要点一\\n- 要点二'\n")
    path = _run_inline(monkeypatch, capsys, tmp_path, doc_dict(), "docx")
    assert path.name == "job910002_规划.docx" and path.is_file()
    doc = Document(path)
    texts = [p.text for p in doc.paragraphs]
    assert texts[0] == "2027 年度销售规划" and "一、现状盘点" in texts        # 单次生成的文头（规格标题）+ 中文序号标题
    assert texts.count("2027 年度销售规划") == 1                             # 书名只在文头出现一次
    assert any(t.startswith("• 要点一") for t in texts)                        # 要点按单次生成的项目符号排


def test_docx_engine_and_flattening_both_fail_keeps_the_text(monkeypatch, capsys, tmp_path):
    spec = doc_dict()
    spec["sections"][3]["level"] = "x"                                      # 引擎与 to_markdown 都在这一步抛 ValueError
    path, err = _run(tmp_path, spec, "docx", soffice="")
    assert "规格摊平也出错，只保留文字" in err and "引擎 reflow" in err, err[-400:]
    body = "\n".join(p.text for p in Document(path).paragraphs)
    assert "现状盘点" in body and "第1段" in body and "各产品线目标" in body     # 文字都在，结构不保证


@needs_font
def test_pdf_engine_failure_falls_back_to_a_marked_fpdf2(monkeypatch, capsys, tmp_path):
    _broken_engine(monkeypatch, tmp_path, "def render_pdf(spec, out, **kw):\n    raise RuntimeError('boom')\n"
                   "def to_markdown(spec):\n    return '一、现状盘点\\n\\n第一段正文，说明现状。'\n")
    path = _run_inline(monkeypatch, capsys, tmp_path, doc_dict("pdf"), "pdf")
    assert path.suffix == ".pdf" and path.read_bytes().startswith(b"%PDF-")
    from pypdf import PdfReader
    first = PdfReader(str(path)).pages[0].extract_text()
    assert "LibreOffice" in first                                            # 引擎抛错走的那条回退同样标「版式重排」


# ---------- 其余分派 ----------

def test_chatspec_pptx_branch_is_unchanged(tmp_path):
    spec = {"version": 1, "kind": "pptx", "title": "季度汇报",
            "chapters": [{"title": "要点", "pages": [{"layout": "bullets", "title": "三条结论",
                                                       "items": [{"head": "结论一", "points": ["说明一", "说明二"]}]}]}]}
    path, err = _run(tmp_path, spec, "pptx")
    assert path.suffix == ".pptx" and re.search(r"chatspec \d+ 页", err) and "自检" not in err, err[-400:]


def test_chatspec_unknown_kind_fails_loudly(tmp_path):
    _p, err = _run(tmp_path, doc_dict(), "rtf", ok=False)
    assert "kind「rtf」不认识" in err


@needs_font
def test_kind_defaults_to_the_spec_and_explicit_kind_wins(tmp_path):
    spec = doc_dict("pdf")
    path, err = _run(tmp_path, spec, "", soffice="")                       # 没下发 kind：取规格里的
    assert path.suffix == ".pdf" and "chatspec(pdf)" in err
    path, err = _run(tmp_path, doc_dict("pdf"), "docx", soffice="")       # 下发的 kind 说了算（同一份规格出 Word）
    assert path.suffix == ".docx" and "chatspec(docx)" in err and "退回单次渲染" not in err


# ---------- sandbox.spawn_chatspec：建任务这一侧 ----------

def test_spawn_chatspec_dispatches_four_kinds_and_saves_the_spec(clean_db, monkeypatch, tmp_path):
    """按 kind 选沙箱任务类（docx / pdf 走 convert，pptx / xlsx 走 render）、下发 LibreOffice 路径、规格落盘可按任务号取回；
    style_extra 叠在样式包参数上（D154 换版式的规格重渲染用），审计里写明。"""
    import asyncio
    from types import SimpleNamespace as NS
    from conftest import run_async
    from hanhai_server import db, sbox

    async def _wipe():
        async with db.engine.begin() as conn:
            await conn.execute(sa.text("DELETE FROM doc_jobs"))
    run_async(_wipe())
    monkeypatch.setattr(sandbox, "SPEC_DIR", str(tmp_path / "specs"))
    reserved, seen = [], {}

    async def _reserve(owner, label, kind="render"):
        reserved.append(kind)
        return NS(kind=kind, owner=owner)
    monkeypatch.setattr(sandbox, "_reserve_slot", _reserve)
    monkeypatch.setattr(sbox, "position", lambda sj: 0)

    async def _run(job_id, job_type, input_name, owner, extra=None, sjob=None):
        seen[job_id] = extra
        async with db.async_session() as s:
            j = await s.get(db.DocJob, job_id)
            j.status = "done"
            await s.commit()
    monkeypatch.setattr(sandbox, "_run_job", _run)
    specs = {"pptx": {"kind": "pptx", "title": "演示", "chapters": []}, "docx": doc_dict(), "pdf": doc_dict("pdf"),
             "xlsx": xlsx_dict()}
    exts = {"pptx": "pptx", "docx": "docx", "pdf": "pdf", "xlsx": "xlsx"}

    async def _go():
        out = {}
        for kind in ("pptx", "docx", "pdf", "xlsx"):
            out[kind] = await sandbox.spawn_chatspec("unit", "稿", specs[kind], style="business-navy" if kind == "docx" else "",
                                                     style_extra={"sz_body": 14, "font_h1": ""} if kind == "docx" else None)
            await asyncio.sleep(0)                                    # 让后台任务跑起来（它读 extra）
        await asyncio.gather(*list(sandbox._bg_tasks), return_exceptions=True)   # 等四个后台任务收尾（事件循环随 run_async 关闭）
        return out

    async def _rows():
        async with db.async_session() as s:
            return ((await s.execute(sa.select(db.AuditLog))).scalars().all(),
                    (await s.execute(sa.select(db.DocJob).order_by(db.DocJob.id))).scalars().all())
    sandbox._PENDING.clear()
    try:
        out = run_async(_go())
        assert reserved == ["render", "convert", "convert", "render"]
        assert [out[k]["ext"] for k in specs] == list(exts.values()) and out["docx"]["name"] == "稿"
        so = preview.soffice_path()
        for kind in specs:
            extra = seen[out[kind]["id"]]
            assert extra["kind"] == kind and extra["spec"] is specs[kind] and extra["wm"] is True
            assert extra["soffice"] == (so if kind in ("docx", "pdf") else "")    # Word / PDF 才带转换组件路径
            assert sandbox.load_spec(out[kind]["id"]) == specs[kind]             # 规格随任务号落盘，下一轮按任务号取回
        assert seen[out["pptx"]["id"]]["theme"] == "business-clean" and seen[out["pptx"]["id"]]["animate"] is False
        sty = seen[out["docx"]["id"]]["style"]
        assert sty["sz_body"] == 14 and sty["font_body"] == "宋体" and "accent" in sty    # 包参数 + 显式格式项（空值忽略）
        assert seen[out["xlsx"]["id"]]["style"] == {}                          # 没点版式包：空字典 = 默认常量
        rows, jobs = run_async(_rows())
        assert [j.job_type for j in jobs] == ["chatspec"] * 4 and all(j.status == "done" for j in jobs)
        objs = sorted((r.action, r.object) for r in rows)
        assert ("chat_doc", "稿（按规格生成 Word 文档·business-navy·改格式项）") in objs
        assert ("chat_doc", "稿（按规格生成 PDF 文档）") in objs and ("chat_xls", "稿（按规格生成 Excel 表格）") in objs
        assert ("chat_ppt", "稿（按规格生成 PPT）") in objs and len(objs) == 4
        with pytest.raises(ValueError, match="不认识"):
            run_async(sandbox.spawn_chatspec("unit", "稿", {"kind": "rtf"}))
        assert reserved == ["render", "convert", "convert", "render"]           # kind 不认识：不占沙箱名额、不建任务
    finally:
        sandbox._PENDING.clear()
        run_async(_wipe())
