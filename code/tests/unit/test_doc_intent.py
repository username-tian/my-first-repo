# -*- coding: utf-8 -*-
"""D139 产物意图 + 文档水印（conv 3046 实锤）。

① 出稿意图：同一对话里出过 PDF，追问「美化一下」「给每页配上图表」「这个样式不好看换个样式」
   既不出稿也不带文件直出提示，模型答「无法直接生成 PDF」。钉住：显式格式词 > 修改类追问继承上一份；
   点名样式解析；「换个样式」轮换；「只要文字」退出；「写一份…」是另起新稿。
② 水印：策略 Setting doc_wm（always 默认 / optional / off）× 请求值 → resolve_wm 矩阵；
   worker 子进程真渲染四种格式，wm=True 文件里有操作人、wm=False 没有。"""
import json
import os
import re
import subprocess
import zipfile

import pytest

from hanhai_server import sandbox, styles
from hanhai_server.routers import chat
from conftest import run_async

JOB_NAMES = {"chatdoc": "对话生成文档", "chatppt": "对话生成 PPT", "chatxls": "对话生成表格"}
OWNER = "wmtester"
BODY = "差旅住宿标准说明\n一、一般人员\n省会城市每人每天 450 元。"


# ---------------- 意图 ----------------
@pytest.mark.parametrize("q,fmt", [
    ("这个文件的内容分析一下，出个总结的pdf给我", "pdf"),
    ("转成10页ppt", "pptx"),
    ("我要的pdf呢", "pdf"),
    ("导出成Excel表格", "xlsx"),
    ("转成Word", "docx"),
    ("美化一下", ""),
    ("给每页配上合适的图表", ""),
    ("写一份会议通知", ""),
])
def test_explicit_fmt(q, fmt):
    assert chat._explicit_fmt(q) == fmt


@pytest.mark.parametrize("q,revise", [
    ("pdf的样式不好看，换个好看样式", True),     # conv 3046 第 2 轮
    ("美化一下", True),                          # 第 4 轮
    ("给每页配上合适的图表", True),              # 第 5 轮
    ("这个样式不好看换个样式", True),            # 第 7 轮
    ("这个不好看", True),                        # 单说不好看也算修改意见
    ("用科技蓝重新出一版", True),                # 点名样式 + 「重新」
    ("商务差旅标准是多少", False),               # 「商务」是样式简称也是常用词：纯问答不触发
    ("红头文件怎么写", False),
    ("谢谢", False),
    ("这个数据来源是哪", False),
    ("写一份会议通知", False),                   # 另起新稿
])
def test_wants_revise(q, revise):
    assert chat._wants_revise(q) is revise


def test_no_doc_and_new_doc():
    assert chat._wants_no_doc("不用出文件，直接说") and chat._wants_no_doc("只要文字")
    assert not chat._wants_no_doc("重新出文件")
    assert chat._wants_new_doc("写一份会议通知，出pdf") and chat._wants_new_doc("帮我起草一份函")
    assert not chat._wants_new_doc("转成10页ppt") and not chat._wants_new_doc("美化一下")


@pytest.mark.parametrize("q,style", [
    ("用科技蓝重新出一版", "tech-blue"),
    ("换成商务深蓝", "business-navy"),
    ("用极简黑白的", "minimal-bw"),
    ("红头文件格式", "gov-red"),
    ("换个样式", ""),
])
def test_style_from_query(q, style):
    assert chat._style_from_query(q) == style


def test_style_change_and_rotation():
    assert chat._wants_style_change("这个样式不好看换个样式")
    assert chat._wants_style_change("太素了") and not chat._wants_style_change("用科技蓝")
    # 默认(空 / gov-red) → 科技蓝 → 极简黑白 → 商务深蓝 → 炫彩科技（D153）→ 默认
    rot = [chat._next_style(p) for p in ("", "tech-blue", "minimal-bw", "business-navy", "tech-dark", "gov-red")]
    assert rot == ["tech-blue", "minimal-bw", "business-navy", "tech-dark", "gov-red", "tech-blue"]
    # D153（用户反馈「格式太单调了」没反应、纯问答里的常用词不能误触发）
    assert chat._wants_style_change("格式太单调了") and chat._wants_style_change("版式太素了，不够炫")
    assert not chat._wants_style_change("普通发票报销流程是什么") and not chat._wants_style_change("岗位轮换避免工作单调")


@pytest.mark.parametrize("q,style", [
    ("写一份会议通知", "gov-red"),
    ("起草一份关于规范差旅报销的请示", "gov-red"),
    ("做一份技术方案", "tech-blue"),              # 技术 / 方案同时命中 → 技术优先
    ("写一份接口说明文档", "tech-blue"),
    ("写个采购清单", "minimal-bw"),
    ("帮我写一份年度工作总结", "business-navy"),
    ("做个项目汇报PPT", "business-navy"),
    ("今天天气怎么样", ""),
])
def test_auto_pick_by_doc_type(q, style):
    """D141 默认版式随文档类型：用户没选没点名时的兜底，不再千篇一律公文红头。"""
    assert styles.auto_pick(q) == style


def test_style_v2_params_present():
    """D141 四套肉眼可辨：非默认包都带 v2 键（标题字号 / 分隔线 / PDF 字体面）；默认包保持空 = D70 原样。"""
    assert styles.resolve("") == {} and styles.resolve("gov-red") == {} and styles.resolve("nope") == {}
    keys = {"sz_h1", "sz_h2", "title_rule", "h1_fill", "pdf_face_head", "pdf_face_body"}
    for sid in ("tech-blue", "minimal-bw", "business-navy"):
        assert keys <= set(styles.resolve(sid)), sid
    assert styles.resolve("business-navy")["pdf_face_body"] == "serif"
    assert styles.resolve("tech-blue")["h1_fill"] == "DEEAF6"


def test_inherit_decision_table():
    """复刻 _chat_stream_impl 的判定：上一份是 pdf 时，conv 3046 七句的出稿口径。"""
    prev_ext = "pdf"
    cases = {  # query -> (inherit, pdf_out, fmt)
        "这个文件的内容分析一下，出个总结的pdf给我": (False, True, "pdf"),
        "pdf的样式不好看，换个好看样式": (True, True, "pdf"),      # 点名的就是上一份的格式 → 仍按迭代处理
        "转成10页ppt": (False, False, "pptx"),
        "美化一下": (True, True, ""),
        "给每页配上合适的图表": (True, True, ""),
        "我要的pdf呢": (False, True, "pdf"),
        "这个样式不好看换个样式": (True, True, ""),
        "重新写一份会议通知，要科技蓝的": (False, False, ""),     # 另起新稿：不继承格式 / 文件名
        "美化一下，不用出文件": (False, False, ""),
    }
    for q, (inh, pdf, fmt) in cases.items():
        f = chat._explicit_fmt(q)
        i = (bool(prev_ext) and chat._wants_revise(q) and (not f or f == prev_ext)
             and not chat._wants_no_doc(q) and not chat._wants_new_doc(q))
        assert (i, "pdf" in q.lower() or (i and prev_ext == "pdf"), f) == (inh, pdf, fmt), q
    # 明示只要文字 → 不继承
    q = "美化一下，不用出文件"
    assert not (chat._wants_revise(q) and not chat._wants_no_doc(q))


# ---------------- 水印 ----------------
@pytest.mark.parametrize("mode,req,want", [
    ("always", None, True), ("always", True, True), ("always", False, True),   # 涉密基线：用户关不掉
    ("optional", None, True), ("optional", True, True), ("optional", False, False),
    ("off", None, False), ("off", True, False), ("off", False, False),
])
def test_resolve_wm_matrix(mode, req, want):
    assert sandbox.resolve_wm(mode, req) is want


def test_doc_wm_mode_reads_setting(clean_db):
    from hanhai_server.db import Setting, async_session
    assert run_async(sandbox.doc_wm_mode()) == "always"            # 未设置 = 涉密基线
    async def put(v):
        async with async_session() as s:
            row = await s.get(Setting, "doc_wm")
            if row is None:
                s.add(Setting(key="doc_wm", value=v, updated_by="unit"))
            else:
                row.value = v
            await s.commit()
    run_async(put("optional"))
    assert run_async(sandbox.doc_wm_mode()) == "optional"
    run_async(put("off"))
    assert run_async(sandbox.doc_wm_mode()) == "off"
    run_async(put("bogus"))
    assert run_async(sandbox.doc_wm_mode()) == "always"            # 非法值回落到 always


def test_wm_modes_catalog():
    assert set(sandbox.WM_MODES) == {"always", "optional", "off"}


# ---------------- gen_doc（强档工具链）：会话层决策优先于模型参数 ----------------
def _gen_doc(monkeypatch, args, doc, policy="always"):
    """进程内直调 handler（d75 范式）：spawn 换成记录器，不占沙箱。"""
    import types
    from hanhai_server.tools import doc_tools
    seen = {}

    async def fake_doc(owner, title, content=None, fmt="docx", style="", wm=True):
        seen.update(owner=owner, title=title, fmt=fmt, style=style, wm=wm, content=content)
        return {"id": 7, "name": title, "ext": fmt}

    async def fake_xls(owner, title, content=None, style="", wm=True):
        return await fake_doc(owner, title, content=content, fmt="xlsx", style=style, wm=wm)

    async def fake_mode():
        return policy

    monkeypatch.setattr(sandbox, "spawn_chatdoc", fake_doc)
    monkeypatch.setattr(sandbox, "spawn_chatxls", fake_xls)
    monkeypatch.setattr(sandbox, "doc_wm_mode", fake_mode)
    ctx = types.SimpleNamespace(user=types.SimpleNamespace(username="u1"), doc=doc)
    out = run_async(doc_tools.gen_doc(args, ctx))
    return out, seen


def test_gen_doc_honors_turn_hints(monkeypatch):
    """对话流注入 doc={'wm': False, 'style', 'fmt', 'title'} → 水印关、沿用上一份格式与文件名、样式切换；
    模型参数里的 docx / gov-red / 自拟标题都不生效（D139：修改类追问继承）。"""
    out, seen = _gen_doc(monkeypatch, {"title": "模型自拟", "content": "正文", "fmt": "docx", "style": "gov-red"},
                         {"wm": False, "style": "tech-blue", "fmt": "pdf", "title": "上一份通知"})
    assert seen["fmt"] == "pdf" and seen["style"] == "tech-blue" and seen["wm"] is False
    assert seen["title"] == "上一份通知"
    assert out["artifact"] == {"id": 7, "name": "上一份通知", "ext": "pdf", "style": "tech-blue", "wm": False}


def test_gen_doc_falls_back_to_model_args_and_policy(monkeypatch):
    """智能任务等直调（无 doc）→ 格式 / 样式 / 标题听模型的，水印按策略（optional 默认带、off 不带）。"""
    _, seen = _gen_doc(monkeypatch, {"title": "模型自拟", "content": "正文", "fmt": "xlsx", "style": "minimal-bw"},
                       None, policy="off")
    assert seen["fmt"] == "xlsx" and seen["style"] == "minimal-bw" and seen["wm"] is False
    assert seen["title"] == "模型自拟"
    _, seen = _gen_doc(monkeypatch, {"content": "正文", "fmt": "ppt", "style": "bogus"}, None, policy="optional")
    assert seen["fmt"] == "docx" and seen["style"] == "" and seen["wm"] is True   # 非法值回落
    assert seen["title"] == "对话产物"


def test_tool_ctx_carries_doc_hint():
    import types
    ctx = chat._tool_ctx(types.SimpleNamespace(username="u1"), None, {"wm": False})
    assert ctx.doc == {"wm": False} and ctx.files == [] and ctx.file is None
    assert chat._tool_ctx(types.SimpleNamespace(username="u1")).doc is None


# ---------------- worker 真渲染 ----------------
def _run(tmp_path, job_id, job_type, **extra):
    cmd = sandbox.worker_command()
    p = subprocess.run(cmd, cwd=tmp_path, env=sandbox.worker_env(str(tmp_path)),
                       input=json.dumps({"job_id": job_id, "job_type": job_type, "input_name": "水印探针",
                                         "owner": OWNER, "job_names": JOB_NAMES, "font": sandbox._pdf_font(),
                                         "extra": extra}).encode("utf-8"),
                       capture_output=True, timeout=180)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")[-600:]
    out = p.stdout.decode("utf-8", "replace").strip().splitlines()[-1]
    path = os.path.join(tmp_path, out)
    assert os.path.isfile(path), out
    return path


def _xml_text(path, *parts):
    """把 zip 里若干 XML 部件的文本节点拼起来（水印是文字，不在属性里）。"""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        chunks = []
        for pat in parts:
            for n in names:
                if re.fullmatch(pat, n):
                    chunks.append("".join(re.findall(r"<(?:\w+:)?t(?:\s[^>]*)?>([^<]*)</(?:\w+:)?t>",
                                                     z.read(n).decode("utf-8"))))
        return "\n".join(chunks)


def _pdf_text(path):
    from pypdf import PdfReader
    return "\n".join((pg.extract_text() or "") for pg in PdfReader(path).pages)


@pytest.mark.parametrize("wm", [True, False])
def test_docx_footer_wm(tmp_path, wm):
    path = _run(tmp_path, 780100 + wm, "chatdoc", content=BODY, fmt="docx", wm=wm)
    txt = _xml_text(path, r"word/footer\d+\.xml", r"word/document\.xml")
    assert (OWNER in txt) is wm, txt[-300:]
    assert "450" in _xml_text(path, r"word/document\.xml")      # 正文不受水印开关影响


@pytest.mark.parametrize("wm", [True, False])
def test_pdf_wm(tmp_path, wm):
    path = _run(tmp_path, 780110 + wm, "chatdoc", content=BODY, fmt="pdf", wm=wm)
    txt = _pdf_text(path)
    assert (OWNER in txt) is wm, txt[:300]
    assert "450" in txt


@pytest.mark.parametrize("wm", [True, False])
def test_pptx_wm(tmp_path, wm):
    path = _run(tmp_path, 780120 + wm, "chatppt", content="一、概况\n要点甲\n要点乙", wm=wm)
    txt = _xml_text(path, r"ppt/slides/slide\d+\.xml")
    assert (OWNER in txt) is wm, txt[-300:]
    assert "要点甲" in txt


@pytest.mark.parametrize("wm", [True, False])
def test_xlsx_wm(tmp_path, wm):
    """xlsx 自 11-26 净化环境起全部 failed（openpyxl 在用户级 site-packages，被 sandbox_env 屏蔽）；
    D139 给 worker 补 PYTHONPATH 后恢复。页脚水印在 sheet XML 的 oddFooter 里。"""
    path = _run(tmp_path, 780130 + wm, "chatxls", content="项目\t金额\n差旅\t450", wm=wm)
    with zipfile.ZipFile(path) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert (OWNER in sheet) is wm, sheet[-300:]
    assert "450" in sheet
