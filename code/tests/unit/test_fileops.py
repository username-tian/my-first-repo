# -*- coding: utf-8 -*-
"""文件能力（D151）：保真转换 / 结构清单 / 原地修改 / 模型脚本 / 平台直通路由 / kb_search 限库。

- fileops：可转矩阵、修改清单校验、原地修改经**真 worker 子进程**（跨 run 替换后样式保留、原件不动、
  工作目录用完即删、产物登记为本人附件）、一处都没改要如实报错、脚本只在显式开关下开放；
- 工具注册表：available 判定——不开放的工具不进发给模型的工具表、调用回「未开放」；
- 平台直通路由（chat._file_direct_route）：整句就是「转格式」或「把 X 改成 Y」才接；一句话里有多件事、
  X 是在描述位置（「表格里的金额」）、X 是代词，都不接，照旧交给模型；
- kb_search / doc_read：默认只在本轮所选知识库内；要点名所选库之外的库得显式 all_kbs=true。
目录都指到临时目录、库是单元测试的临时 SQLite——不碰真实 uploads，也不依赖本机是否装了 LibreOffice。"""
import json
import os
from types import SimpleNamespace as NS

import pytest
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import codesandbox, db, fileops, sbox
from hanhai_server.tools import kb_tools, registry
from hanhai_server.routers import chat

OWNER = "t_fileops"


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
    monkeypatch.delenv("HANHAI_FILE_SCRIPT_DEV", raising=False)
    yield

    async def reset_rows():
        async with db.async_session() as s:
            for r in (await s.execute(sa.select(db.SandboxJob))).scalars().all():
                await s.delete(r)
            for r in (await s.execute(sa.select(db.FileUpload).where(db.FileUpload.owner == OWNER))).scalars().all():
                await s.delete(r)
            await s.commit()
    run_async(reset_rows())


# ---------- fileops：纯函数部分 ----------

def test_convertible_matrix_and_labels():
    assert fileops.ext_of("报告.PDF") == "pdf" and fileops.ext_of("noext") == ""
    for src, target in [("docx", "pdf"), ("docx", "html"), ("xlsx", "csv"), ("xlsx", "pdf"), ("pptx", "pdf"),
                        ("doc", "docx"), ("rtf", "pdf"), ("csv", "xlsx"), ("pdf", "docx")]:
        assert fileops.can_convert(src, target), (src, target)
    for src, target in [("docx", "xlsx"), ("docx", "pptx"), ("pptx", "xlsx"), ("xlsx", "docx"), ("pdf", "pptx"),
                        ("png", "pdf")]:
        assert not fileops.can_convert(src, target), (src, target)
    assert fileops.CONVERTIBLE["pdf"]["docx"]["approx"] is True          # PDF → Word 只能是近似版式
    assert fileops.CONVERTIBLE["docx"]["pdf"]["approx"] is False
    assert fileops.MODE_LABEL["faithful"] == "保真转换" and fileops.TARGET_LABEL["xlsx"] == "Excel"


def test_validate_edits_rejects_empty_and_caps():
    with pytest.raises(fileops.FileOpsError):
        fileops._validate_edits([])
    with pytest.raises(fileops.FileOpsError):
        fileops._validate_edits("replace x")
    with pytest.raises(fileops.FileOpsError):
        fileops._validate_edits([{"op": "bogus"}, "x"])
    items = fileops._validate_edits([{"op": "replace", "find": "a", "replace": "b"}, {"op": "set_cell", "sheet": "S",
                                                                       "cell": "B2", "text": 3}])
    assert items[1] == {"op": "set_cell", "sheet": "S", "cell": "B2", "text": "3"}
    with pytest.raises(fileops.FileOpsError):
        fileops._validate_edits([{"op": "replace", "find": "a", "replace": "b"}] * (fileops.MAX_EDITS + 1))


def test_convert_refuses_impossible_target():
    with pytest.raises(fileops.FileOpsError) as e:
        run_async(fileops.convert("x.png", "a.png", OWNER, "docx"))
    assert "不能转成" in str(e.value)


def test_script_allowed_follows_switch_or_full_isolation(monkeypatch):
    monkeypatch.setattr(codesandbox, "_status", {"level": codesandbox.LEVEL_RESTRICTED})
    assert fileops.script_allowed() is False                     # Windows 受限模式默认关
    monkeypatch.setattr(codesandbox, "_status", {"level": codesandbox.LEVEL_FULL})
    assert fileops.script_allowed() is True                      # Linux + bubblewrap 开放
    monkeypatch.setattr(codesandbox, "_status", {"level": codesandbox.LEVEL_RESTRICTED})
    monkeypatch.setenv("HANHAI_FILE_SCRIPT_DEV", "1")
    assert fileops.script_allowed() is True                      # 开发机显式开关
    names = [t["function"]["name"] for t in registry.openai_schemas()]
    assert "run_file_script" in names and {"doc_outline", "apply_edits", "attach_convert"} <= set(names)
    monkeypatch.delenv("HANHAI_FILE_SCRIPT_DEV")
    assert "run_file_script" not in [t["function"]["name"] for t in registry.openai_schemas()]


# ---------- 工具注册表：available ----------

def test_registry_hides_unavailable_tools_and_refuses_to_run():
    @registry.tool("_t_avail", desc="测试用", params={"type": "object", "properties": {}},
                   available=lambda: False)
    async def _h(args, ctx):
        return {"result": "ran"}
    try:
        assert "_t_avail" not in [t["function"]["name"] for t in registry.openai_schemas()]
        out = run_async(registry.run_tool("_t_avail", "{}", None))
        assert "未开放" in out["result"]
        registry.REGISTRY["_t_avail"].available = lambda: True
        assert "_t_avail" in [t["function"]["name"] for t in registry.openai_schemas()]
        assert run_async(registry.run_tool("_t_avail", "{}", None))["result"] == "ran"
        registry.REGISTRY["_t_avail"].available = lambda: 1 / 0        # 判定函数自己出错按不开放处理
        assert "_t_avail" not in [t["function"]["name"] for t in registry.openai_schemas()]
    finally:
        registry.REGISTRY.pop("_t_avail", None)


# ---------- fileops：真 worker 子进程（原地修改 / 脚本） ----------

def _make_docx(path):
    from docx import Document
    d = Document()
    p = d.add_paragraph()
    r1 = p.add_run("甲方：北京")          # 「北京瀚海公司」故意拆在三个 run 里：替换必须跨 run
    r1.bold = True
    p.add_run("瀚海公司")
    d.add_paragraph("乙方：上海某单位。本合同一式两份。")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "项目"
    t.cell(1, 1).text = "10000"
    d.sections[0].footer.paragraphs[0].text = "瀚海明微制"
    d.save(str(path))


def test_edit_runs_in_worker_keeps_styles_and_registers_attachment(tmp_path):
    from docx import Document
    src = tmp_path / "合同.docx"
    _make_docx(src)
    orig = src.read_bytes()
    row = NS(id=0, filename="合同.docx", path=str(src))
    r = run_async(fileops.edit(row, OWNER, [
        {"op": "replace", "find": "北京瀚海公司", "replace": "上海明微公司"},
        {"op": "replace", "find": "一式两份", "replace": "一式三份"},
        {"op": "replace", "find": "不存在的字", "replace": "x"},
        {"op": "set_cell", "table": 0, "row": 1, "col": 1, "text": "12000"}]))
    assert r["applied"] == 3 and len(r["skipped"]) == 1 and r["skipped"][0]["n"] == 3
    assert r["mode"] == "edit" and r["label"].startswith("原地修改 3 处") and "跳过 1 处" in r["label"]
    assert src.read_bytes() == orig                                        # 原件一字不动
    out = r["file"]
    assert out["ext"] == "docx" and out["name"] == "合同-修改稿.docx" and out["id"] > 0
    dst = os.path.join(str(tmp_path / "uploads"), "chat", OWNER, f"{out['id']}_{out['name']}")
    assert os.path.isfile(dst)
    d = Document(dst)
    p0 = d.paragraphs[0]
    assert p0.text == "甲方：上海明微公司" and p0.runs[0].bold is True   # 字改了、加粗还在
    assert d.paragraphs[1].text == "乙方：上海某单位。本合同一式三份。"
    assert d.tables[0].cell(1, 1).text == "12000" and d.sections[0].footer.paragraphs[0].text == "瀚海明微制"
    async def rows():
        async with db.async_session() as s:
            return (await s.execute(sa.select(db.FileUpload).where(db.FileUpload.owner == OWNER))).scalars().all()
    got = run_async(rows())
    assert len(got) == 1 and got[0].path == dst and got[0].size == os.path.getsize(dst)
    assert not os.path.isdir(str(tmp_path / "sbox")) or not os.listdir(str(tmp_path / "sbox"))   # 工作目录用完即删


def test_edit_reports_when_nothing_matched(tmp_path):
    src = tmp_path / "a.docx"
    _make_docx(src)
    with pytest.raises(fileops.FileOpsError) as e:
        run_async(fileops.edit(NS(id=0, filename="a.docx", path=str(src)), OWNER,
                               [{"op": "replace", "find": "没有这个词", "replace": "y"}]))
    assert "一处都没有改" in str(e.value)


def test_outline_via_worker(tmp_path):
    src = tmp_path / "a.docx"
    _make_docx(src)
    out = run_async(fileops.outline(NS(id=0, filename="a.docx", path=str(src)), OWNER))
    assert out["paragraphs"][0]["text"] == "甲方：北京瀚海公司" and out["tables"][0]["head"][0] == ["项目", ""]


def test_run_script_gated_and_runs_when_allowed(tmp_path, monkeypatch):
    """受限模式（Windows 开发机、没装 bubblewrap 的 Linux）：不开 HANHAI_FILE_SCRIPT_DEV 就拒绝；
    完整隔离（Linux + bubblewrap）：默认就开放，不靠开发开关——CI 与交付机走的是这一支。
    先显式探一次隔离等级：不探的话结果取决于之前有没有别的用例探过（Linux 上单跑与全跑结论不同）。"""
    from hanhai_server import codesandbox
    run_async(codesandbox.status(force=True))
    src = tmp_path / "a.docx"
    _make_docx(src)
    row = NS(id=0, filename="a.docx", path=str(src))
    code = "from docx import Document\nd = Document(INPUT)\n"
    if not fileops.script_allowed():
        with pytest.raises(fileops.FileOpsError) as e:
            run_async(fileops.run_script(row, OWNER, code))
        assert "未开放" in str(e.value)
        monkeypatch.setenv("HANHAI_FILE_SCRIPT_DEV", "1")            # 受限模式下只有开发机显式开关才放开
    code += ("for p in d.paragraphs:\n    for r in p.runs:\n        r.text = r.text.replace('瀚海', 'HANHAI')\n"
             "d.save(OUTPUT)\nprint('done')\n")
    r = run_async(fileops.run_script(row, OWNER, code, title="脚本"))
    assert r["mode"] == "script" and r["file"]["name"] == "脚本-脚本处理.docx" and "done" in r["stdout"]
    from docx import Document
    assert "HANHAI" in Document(os.path.join(str(tmp_path / "uploads"), "chat", OWNER,
                                             f"{r['file']['id']}_{r['file']['name']}")).paragraphs[0].text


def test_run_script_output_missing_is_an_error(tmp_path, monkeypatch):
    src = tmp_path / "a.docx"
    _make_docx(src)
    monkeypatch.setenv("HANHAI_FILE_SCRIPT_DEV", "1")
    with pytest.raises(fileops.FileOpsError) as e:
        run_async(fileops.run_script(NS(id=0, filename="a.docx", path=str(src)), OWNER, "print('x')\n"))
    assert "没有生成输出文件" in str(e.value)                          # worker 如实报，不是空产物


def test_convert_with_libreoffice_when_available(tmp_path):
    """装了 LibreOffice 的机器上走真转换（2026-12-02 隔离实例实锤：产物还留在工作目录里就被 finally 删了，
    登记时 FileNotFoundError——产物必须先搬出工作目录）；没装的机器跳过。"""
    from hanhai_server import preview
    if not preview.soffice_path():
        pytest.skip("本机未安装 LibreOffice")
    src = tmp_path / "合同.docx"
    _make_docx(src)
    r = run_async(fileops.convert(str(src), "合同.docx", OWNER, "pdf"))
    assert r["mode"] == "faithful" and r["label"] == "保真转换" and "file" in r and "job" not in r
    dst = os.path.join(str(tmp_path / "uploads"), "chat", OWNER, f"{r['file']['id']}_{r['file']['name']}")
    with open(dst, "rb") as f:
        assert f.read(5) == b"%PDF-"                                   # 用 Path.read_bytes 以外的写法读产物头
    assert r["file"]["name"] == "合同.pdf" and os.path.getsize(dst) > 1000
    assert not os.listdir(str(tmp_path / "sbox"))                      # 工作目录用完即删


# ---------- 平台直通路由 ----------

def _row(name):
    return NS(id=1, filename=name, path="x:\\" + name)


@pytest.mark.parametrize("name,query,tool", [
    ("a.docx", "把这个转成PDF", "attach_convert"),
    ("a.docx", "把这个转成PDF，谢谢", "attach_convert"),
    ("a.xlsx", "导出成PDF", "attach_convert"),
    ("a.pptx", "转成pdf", "attach_convert"),
    ("a.pdf", "转成word", "attach_convert"),
    ("a.docx", "把北京改成上海", "apply_edits"),
    ("a.docx", "帮我把附件里的北京改成上海", "apply_edits"),
    ("a.docx", "将“一式两份”换成“一式三份”。", "apply_edits"),
    ("a.docx", "把「张三：13800000000」改成「张三：13900000000」", "apply_edits"),
    ("a.docx", "请把文件中的瀚海替换为明微", "apply_edits"),
    ("a.pdf", "把北京改成上海", "apply_edits"),          # PDF 先转 Word（近似）再改
    ("a.docx", "把附件里的「北京瀚海公司」改成「上海明微公司」", "apply_edits"),
    ("a.docx", "把上海明微公司改成深圳明微公司", "apply_edits"),     # 具体名以「公司」结尾：不是位置描述
    ("a.xlsx", "把这个导出成CSV", "attach_convert"),             # csv / 网页 / 文本不在出稿格式表里，转换也认
    ("a.docx", "把这个转成网页", "attach_convert"),
])
def test_direct_route_accepts_single_clear_intent(name, query, tool):
    r = chat._file_direct_route(NS(username="u"), [_row(name)], query)
    assert r and r["tool"] == tool, r


def test_direct_route_extracts_the_literal_to_replace():
    r = chat._file_direct_route(NS(username="u"), [_row("a.docx")], "把附件里的「北京瀚海公司」改成「上海明微公司」")
    words = [c.cell_contents for c in r["run"].__closure__ if isinstance(c.cell_contents, str)]
    assert "北京瀚海公司" in words and "上海明微公司" in words           # 不带「附件里的」、不带引号


@pytest.mark.parametrize("name,query", [
    ("a.docx", "把这个转成PDF，然后把标题改成蓝色"),     # 一句话两件事
    ("a.docx", "导出Excel"),                            # docx → xlsx 不在可转范围
    ("a.docx", "转成docx"),                             # 同格式
    ("a.png", "把这个转成PDF"),                          # 图片不可转
    ("a.docx", "把表格里的金额改为 12000 元"),             # X 是在描述位置
    ("a.docx", "把公司名称改成瀚海明微"),
    ("a.docx", "把这段话改成更正式的说法，然后总结一下全文要点"),
    ("a.docx", "把这个改成那个"),                         # 代词
    ("a.docx", "改成本怎么算"),                           # 根本不是修改指令
    ("a.docx", "把日期改成2026年1月1日"),
    ("a.docx", "把附件里的「北京瀚海公司」改成「上海明微公司」，把「一式两份」改成「一式三份」"),   # 一句话好几处
    ("a.docx", "把这个文档里的金额改成12000"),                # 去掉前缀后是「金额」：仍是在描述位置
    ("a.xlsx", "把附件「预算」工作表的 B2 改成 8000，别动别的。"),   # 引号里是表名、要改的是单元格：按结构改，交给模型
    ("a.docx", "把签约日期改成2026年1月1日"),
])
def test_direct_route_declines_anything_less(name, query):
    assert chat._file_direct_route(NS(username="u"), [_row(name)], query) is None, query


def test_direct_route_needs_a_file_and_short_query():
    assert chat._file_direct_route(NS(username="u"), [], "把这个转成PDF") is None
    assert chat._file_direct_route(NS(username="u"), [_row("a.docx")], "把" + "长" * 300 + "改成x") is None


def test_file_intent_keywords():
    assert chat._file_intent("把这个转成PDF") and chat._file_intent("上一份讲了什么") and chat._file_intent("帮我把标题改一下")
    assert not chat._file_intent("今天天气如何") and not chat._file_intent("写一份总结") and not chat._file_intent("")


def test_tool_ctx_carries_selected_kbs():
    ctx = chat._tool_ctx(NS(username="u"), kb_ids=[3, 1])
    assert ctx.kb_ids == [3, 1]
    assert chat._tool_ctx(NS(username="u")).kb_ids is None          # 调用方没限定 → 不限
    assert chat._tool_ctx(NS(username="u"), kb_ids=[]).kb_ids is None


# ---------- kb_search / doc_read 限库 ----------

def _ctx(kb_ids):
    return NS(user=NS(username="u"), kb_ids=kb_ids, history=None)


def _fake_kbs(monkeypatch, captured):
    kbs = [NS(id=1, name="量子物理库"), NS(id=2, name="人事制度库")]

    async def visible(s, u):
        return kbs

    async def vis_ids(s, u):
        return {k.id for k in kbs}                                   # 真函数返回的是 id 集合
    monkeypatch.setattr(kb_tools, "visible_kbs", visible)
    monkeypatch.setattr(kb_tools, "_visible_ids", vis_ids)

    async def retrieve(q, user):
        captured.append(q.kb_ids)
        return {"records": []}
    monkeypatch.setattr(kb_tools, "retrieve", retrieve)
    monkeypatch.setattr("hanhai_server.speccache.get", lambda *a, **k: None)
    return kbs


def test_scope_ids():
    assert kb_tools._scope_ids(_ctx(None), False) is None
    assert kb_tools._scope_ids(_ctx([]), False) is None
    assert kb_tools._scope_ids(_ctx([5, 3, 5]), False) == [3, 5]
    assert kb_tools._scope_ids(_ctx([5]), True) is None              # 模型显式 all_kbs 才放开
    assert kb_tools._scope_ids(NS(kb_ids=["x"]), False) is None


def test_kb_search_defaults_to_selected_kbs(monkeypatch):
    captured = []
    _fake_kbs(monkeypatch, captured)
    run_async(registry.REGISTRY["kb_search"].handler({"query": "光速"}, _ctx([1])))
    assert captured[-1] == [1]                                        # 不再是「全部可见库」
    run_async(registry.REGISTRY["kb_search"].handler({"query": "光速", "kb_name": "量子物理库"}, _ctx([1])))
    assert captured[-1] == [1]
    run_async(registry.REGISTRY["kb_search"].handler({"query": "光速"}, _ctx([])))
    assert captured[-1] is None                                       # 没选库 = 全部可见库（原行为）


def test_kb_search_refuses_kb_outside_selection_unless_all_kbs(monkeypatch):
    captured = []
    _fake_kbs(monkeypatch, captured)
    out = run_async(registry.REGISTRY["kb_search"].handler(
        {"query": "报销", "kb_name": "人事制度库"}, _ctx([1])))
    d = json.loads(out["result"])
    assert "error" in d and "人事制度库" in d["error"] and "all_kbs=true" in d["hint"]
    assert captured == []                                             # 没有替用户去别的库检索
    run_async(registry.REGISTRY["kb_search"].handler(
        {"query": "报销", "kb_name": "人事制度库", "all_kbs": True}, _ctx([1])))
    assert captured[-1] == [2]                                        # 显式 all_kbs 才跨库


def test_doc_read_scoped_to_selected_kbs(monkeypatch):
    _fake_kbs(monkeypatch, [])
    out = json.loads(run_async(registry.REGISTRY["doc_read"].handler({"doc_title": "x"}, _ctx([1])))["result"])
    assert "所选知识库内" in out["error"]
    out = json.loads(run_async(registry.REGISTRY["doc_read"].handler({"doc_title": "x"}, _ctx(None)))["result"])
    assert "可见文档" in out["error"] and "所选知识库内" not in out["error"]
