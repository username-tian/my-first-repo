# -*- coding: utf-8 -*-
"""Word / PDF / Excel 接进出稿流水线（R3，D159 三的产品路径）：对话侧触发判定、成稿摘要、成稿与回退、换版式的规格重渲染、干跑。

- 触发判定 _spec_turn：哪些话轮进流水线（点名格式 + 写作动词 + 有主题 + 长文），哪些不进（短文 / 只提格式 / 没主题 /
  带附件 / 只要文字 / 直通轮 / 取不到规格的继承轮……）——逐行钉在触发表里；修改词表每新增一个词都有正例；
- 成稿摘要 _spec_summary：三种格式各给章节（或工作表）与字数（或行列数）；
- 进程内全链路（test_chat_turn 的 env 夹具：只把模型换成脚本）：流水线成稿 → 产物卡 / meta；流水线失败 → 回退单次生成
  且一定出文件；继承轮带旧规格 + 意见；没有规格的继承轮不跑流水线；开关关闭不跑；
- _style_route：规格产物「换个版式」按规格重渲染、不调模型（docx / xlsx / pdf；0.9.81 起演示也是——只换风格 / 只点名样式包 /
  「美化一下」一律重渲染，演示按固定环轮换），识别「换风格」一族的两条闸门口径一致，带旧规格重跑沿用页数；
- dryrun --kind：三条线各自的报告。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docgen_spec_turn.py -p no:cacheprovider -q -W ignore
"""
import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from docgen_samples import doc_dict, doc_plan_dict, xlsx_dict, xlsx_plan_dict
from hanhai_server.docgen import dryrun, pipeline
from hanhai_server.docgen.errors import DocgenError
from hanhai_server.docgen.review import ReviewReport
from hanhai_server.docgen.review_doc import DocReview
from hanhai_server.docgen.review_xlsx import XlsxReview
from hanhai_server.routers import chat

STATS = {"models": {"complex": "glm-5.4", "fast": "glm-5.3-flash"}, "calls": [], "total_seconds": 1.5,
         "stages": {"plan": {"seconds": 0.5, "calls": 1}, "write": {"seconds": 1.0, "calls": 6, "max_concurrency": 3},
                    "plan+write": {"seconds": 1.5}, "review": {"seconds": 0.01}},
         "parts": [{"index": 1, "heading": "现状盘点", "target": 300, "chars": 322, "sections": 4, "kept": False, "repair": True}],
         "sheets": [{"index": 1, "name": "目标分解", "rows": 5, "todo": 0, "kept": False, "repair": False}]}


def _result(kind):
    if kind in ("docx", "pdf"):
        rep = DocReview(sections=6, headings=9, levels={1: 6, 2: 2, 3: 1}, words=2384, tables=1, callouts=1, kpis=1,
                        part_chars=["一、现状盘点 500 字（目标 300）"], score_hints=["[达标] 标题 9 个"], passed=True)
        return pipeline.DeckResult(spec=doc_dict(kind), issues=["已自动修：一处"], stats=dict(STATS), review=rep, plan=doc_plan_dict())
    rep = XlsxReview(sheets=2, rows=10, columns=6, formulas=14, charts=1, totals_rows=2,
                     sheet_lines=["目标分解：5 行 × 4 列，公式 6 个，合计 1 行，图表 1 张"], score_hints=["[达标] 工作表 2 张"],
                     passed=True)
    return pipeline.DeckResult(spec=xlsx_dict(), issues=[], stats=dict(STATS), review=rep, plan=xlsx_plan_dict())


# ---------- dryrun --kind ----------

def _dryrun_env(monkeypatch):
    async def _reg(username):
        return ["glm-5.4", "glm-5.3-flash"]
    monkeypatch.setattr(dryrun, "_load_registry", _reg)
    monkeypatch.delenv("HANHAI_DOCGEN_KEEP_TEXT", raising=False)     # main 会置上；用完由 monkeypatch 撤掉，不带给别的用例
    calls = []

    async def _build(brief, *, kind="pptx", username, pinned="", **kw):
        calls.append((kind, kw))
        return _result(kind)
    monkeypatch.setattr(pipeline, "build", _build)
    return calls


def test_dryrun_runs_the_matching_line_for_each_kind(tmp_path, monkeypatch, capsys):
    calls = _dryrun_env(monkeypatch)
    seen = {}
    for kind in ("docx", "pdf", "xlsx"):
        out = tmp_path / f"{kind}.json"
        assert dryrun.main(["写一份销售规划", "--kind", kind, "--out", str(out), "--pages", "5",
                            "--complex", "glm-5.4", "--fast", "glm-5.3-flash"]) == 0
        seen[kind] = capsys.readouterr().out
        spec = json.loads(out.read_text(encoding="utf-8"))
        report = json.loads((tmp_path / f"{kind}.json.report.json").read_text(encoding="utf-8"))
        assert spec["kind"] == kind and report["kind"] == kind and report["passed"] is True
        assert report["review"]["passed"] is True and report["plan"]["title"]
        assert "pages_hint" not in calls[-1][1]                           # 页数只对演示有意义，不传给这三条线
    assert [c[0] for c in calls] == ["docx", "pdf", "xlsx"]
    assert _result("pdf").spec["pdf"] is True
    assert "一级标题 6 个（全文标题 9 个：二级 2 / 三级 1）· 正文 2384 字 · 表格 1 张" in seen["docx"]
    assert "第1部分 现状盘点：目标 300 字 · 实写 322 字 · 4 个标题 · 修复过" in seen["docx"]
    assert "一级标题 6 个" in seen["pdf"] and "未达标" not in seen["pdf"]
    assert "工作表 2 张 · 数据 10 行 × 6 列 · 公式 14 个 · 图表 1 张 · 合计行 2 行" in seen["xlsx"]
    assert "第1张表 目标分解：5 行" in seen["xlsx"] and "一级标题" not in seen["xlsx"]
    assert "类型 xlsx" in seen["xlsx"] and "验收线" in seen["xlsx"] and "passed=True" in seen["xlsx"]


def test_dryrun_reports_a_pipeline_failure_and_exits_1(tmp_path, monkeypatch, capsys):
    _dryrun_env(monkeypatch)

    async def _boom(brief, *, kind="pptx", username, **kw):
        raise DocgenError("规划未通过校验：标题缺失", stage="plan", stats={"calls": [{"stage": "规划"}], "models": {}})
    monkeypatch.setattr(pipeline, "build", _boom)
    out = tmp_path / "bad.json"
    assert dryrun.main(["写一份总结", "--kind", "docx", "--out", str(out)]) == 1
    report = json.loads((tmp_path / "bad.json.report.json").read_text(encoding="utf-8"))
    assert report["kind"] == "docx" and "规划未通过校验" in report["error"] and report["spec_path"] is None
    assert not out.exists() and "失败：[plan] 规划未通过校验" in capsys.readouterr().out


def test_dryrun_without_kind_still_runs_the_deck(tmp_path, monkeypatch, capsys):
    calls = _dryrun_env(monkeypatch)

    async def _deck(brief, *, kind="pptx", username, **kw):
        calls.append(kind)
        return NS(spec={"kind": "pptx"}, issues=[], stats=dict(STATS),
                  review=ReviewReport(pages=13, content_pages=10, chapters=3, layout_kinds=6, avg_chars=120, min_chars=80,
                                      passed=True), plan={})
    monkeypatch.setattr(pipeline, "build", _deck)
    out = tmp_path / "deck.json"
    assert dryrun.main(["做一份 PPT", "--out", str(out), "--pages", "16"]) == 0
    assert calls == ["pptx"] and "页数 13（内容页 10 / 3 章）· 版式 6 种" in capsys.readouterr().out


# ---------- 触发表（最终版；改判定先改这张表） ----------

NEW = {}                                                                 # 新任务
DOC = {"prev_ext": "docx", "prev_spec": True, "inherit": True}          # 上一份是流水线出的 Word
PDF = {"prev_ext": "pdf", "prev_spec": True, "inherit": True}
XLS = {"prev_ext": "xlsx", "prev_spec": True, "inherit": True}
NOSPEC = {"prev_ext": "docx", "prev_spec": False, "inherit": True}      # 上一份是单次生成的 Word（没有规格）
PPT = {"prev_ext": "pptx", "prev_spec": True, "inherit": True}

TRIGGER = [
    # 新任务：点名格式 + 写作动词 + 有主题 + 长文
    ("帮我写一份2027年度销售规划方案，出Word给我", NEW, "docx"),
    ("写一份 2027 年度销售规划方案 Word 文档", NEW, "docx"),
    ("起草一份档案管理制度，要 Word 版", NEW, "docx"),
    ("写一份不少于 3000 字的安全生产调研报告 Word", NEW, "docx"),
    ("写一份 8000 字的年度总结 Word", NEW, "docx"),
    ("写一份费用报销制度 Word", NEW, "docx"),
    ("用公文红头格式写一份差旅费管理办法 Word", NEW, "docx"),
    ("做一份新厂区建设可行性研究报告 PDF", NEW, "pdf"),
    ("生成一份员工培训计划书 PDF", NEW, "pdf"),
    ("做一份2027年销售目标测算表 Excel", NEW, "xlsx"),
    ("来一份各部门季度预算 Excel 表格", NEW, "xlsx"),
    ("导出一份产品对比分析 Excel", NEW, "xlsx"),
    # 修改意见：上一份是流水线产物、没点别的格式 → 带旧规格重跑（修改词表新增的词每个一行正例）
    ("第三部分展开写细一点", DOC, "docx"),                              # 展开 / 写细
    ("把第二章删掉", DOC, "docx"),                                      # 删掉
    ("删去最后一段", DOC, "docx"),                                      # 删去
    ("去掉关于预算的内容", DOC, "docx"),                                # 去掉
    ("内容再充实一些", DOC, "docx"),                                    # 充实
    ("把开头痛快点，改写得正式一些", DOC, "docx"),                      # 改写
    ("第二部分重写，换个角度", DOC, "docx"),                            # 重写
    ("把措施部分再细化一下", DOC, "docx"),                              # 细化
    ("第一部分写详细一点", DOC, "docx"),                                # 写详细
    ("再写详细一点，还出 Word", DOC, "docx"),                           # 点名的就是上一份的格式：仍按迭代处理
    ("第三部分展开写细一点", PDF, "pdf"),
    ("把第二张表删掉", XLS, "xlsx"),
    # 不走：只提格式、没有写作动词
    ("Word 和 PDF 有什么区别", NEW, ""),
    ("word 文档打不开怎么办", NEW, ""),
    ("什么是 Excel 宏", NEW, ""),
    # 不走：短文（一句话 / 一页纸 / 短文文种 / 点名了不超过 800 字）
    ("写一句话通知，出 Word", NEW, ""),
    ("写一份年终安全检查通知 Word", NEW, ""),
    ("帮我写一份会议通知，要 PDF", NEW, ""),
    ("起草一份关于开展安全检查的公告 Word", NEW, ""),
    ("写一份 500 字以内的产品简介 Word", NEW, ""),
    ("写一份 800 字的工作总结 Word", NEW, ""),
    ("写一份培训总结，简短一些，出 Word", NEW, ""),
    ("写一份一页纸的汇报材料 PDF", NEW, ""),
    ("帮我写一封邮件 Word", NEW, ""),
    ("做一份我的简历 PDF", NEW, ""),
    # 不走：没有主题（交给模型问一句）或测试示例
    ("出一份 Word", NEW, ""),
    ("帮我写个 Word 文档", NEW, ""),
    ("做个 Excel 表格", NEW, ""),
    ("随便写一份 Word", NEW, ""),
    ("帮我写一份测试文档 Word", NEW, ""),
    ("写一份方案 Word", NEW, ""),
    ("写一份总结报告 PDF", NEW, ""),
    ("写一份培训计划 Word", NEW, ""),
    ("用公文红头格式写一份 Word", NEW, ""),
    ("写一份测试方案，看看效果", NEW, ""),
    # 不走：只要文字、别的格式、没有规格的继承轮（「继续输出」那一轮见下面的补充行）
    ("写一份销售规划方案，只要文字不要 Word", NEW, ""),
    ("做一份销售规划 PPT", NEW, ""),
    ("美化一下", PPT, ""),                                              # 演示不在这三种之列（由 _ppt_turn 管）
    ("第三部分展开写细一点", NOSPEC, ""),                               # 上一份是单次生成的：没有规格，交给模型重写
    ("美化一下", NOSPEC, ""),
    ("把这个转成 PDF", DOC, ""),                                       # 换格式另起炉灶，本版不按规格转
    ("第三部分展开写细一点，还是出 Word", PDF, ""),
    ("请紧接上一条回答的末尾继续输出，不要重复已有的内容。", DOC, ""),
    # 0.9.81：像「换风格」「美化」、其实带内容词的，照旧是修改意见（流水线带旧规格重跑）；只说外观的短句
    # （「换种风格呢」「美化一下」）_spec_turn 也放行，但对话里先被 _style_route 的规格重渲染接住、轮不到流水线
    # ——见本文件末尾的进程内用例；问答（「商务风格的公司有哪些」）照旧不进
    ("换成更详细的写法", DOC, "docx"),                                  # 「换成更」是内容修改
    ("把第二章的风格改成更口语化", DOC, "docx"),                        # 改的是写法，不是版式
    ("把第二页美化一下并补一条数据", DOC, "docx"),
    ("美化一下第二页", DOC, "docx"),
    ("商务风格的公司有哪些", NEW, ""),
    ("这份 PPT 风格不错，再补一页竞品对比", PPT, ""),                     # 内容修改：演示的修改意见由 _ppt_turn 管
]


@pytest.mark.parametrize("q,kw,kind", TRIGGER)
def test_trigger_table(q, kw, kind):
    assert chat._spec_turn(q, **kw) == kind, q


def test_inherit_flag_alone_does_not_send_a_spec_less_revision_to_the_pipeline():
    """prev_spec 默认 False：只凭 inherit（修改词命中）不会进流水线——规格是这条路的入场券。"""
    assert chat._spec_turn("第二部分删掉", prev_ext="docx", inherit=True) == ""
    assert chat._spec_turn("第二部分删掉", prev_ext="docx", prev_spec=True, inherit=True) == "docx"
    assert chat._spec_turn("第二部分删掉", prev_ext="docx", prev_spec=True, inherit=False) == ""


def test_new_revise_words_do_not_turn_style_only_sentences_into_content_requests():
    """修改词表新增的 10 个词：带它们的句子不是「只提格式」（_style_opts 不接，不会不调模型就改文件）；
    只提格式的句子照旧由 _style_route 接住——那条路看的是 _style_words / _style_opts，不看修改词表。"""
    for w in chat._REVISE_KW_MORE:
        assert chat._wants_revise(f"第二段{w}一点") and not chat._wants_style_change(f"第二段{w}一点")
        if w != "去掉":                                       # 「去掉」不进内容词表：「去掉页码」「去掉动效」是格式项
            assert not chat._format_only(f"第二段{w}一点，字体换成仿宋")
    assert chat._format_only("去掉页码") and not chat._format_only("去掉第二段，字体换成仿宋")   # 两种「去掉」各归各
    assert not chat._format_only("第二段展开一点，字体换成仿宋")                   # 混着内容修改：不是纯格式轮
    assert chat._style_opts("把第二段删掉，字体换成仿宋", "docx") is None                # 混着内容修改：交给模型
    assert chat._style_opts("内容删掉一段，换成商务深蓝", "docx") is None
    for q in ("字体换成仿宋", "换成商务深蓝", "行距改成28磅", "这个样式不好看，换个样式", "正文用仿宋，字号小四"):
        got = chat._style_opts(q, "docx", "gov-red")
        assert got is not None and chat._style_words(q), q                              # 纯格式轮：仍走改格式直通
        route = chat._style_route(NS(username="u1"), NS(id=-5, filename="a.docx", path="x:\\a.docx"), q, "gov-red")
        assert route is not None and route["tool"] == "apply_style", q
    r = chat._style_route(NS(username="u1"), NS(id=-5, filename="a.docx", path="x:\\a.docx"), "换成商务深蓝", "gov-red")
    assert r["tool"] == "apply_style" and r["label"] == "套用版式《a.docx》"


# ---------- 成稿摘要 ----------

def test_summary_lists_sections_with_word_counts_for_documents():
    res = _result("docx")
    text = chat._spec_summary(res.spec, res.review, note="有几处标题按规划恢复了。", by="出稿分工：甲规划大纲、乙撰写正文。")
    lines = text.splitlines()
    assert lines[0] == "已生成《2027 年度销售规划》（Word 文档，正文 2384 字，6 个一级标题、1 张表）。"
    assert "**目标可达成，前提是 Q1 补齐资质**" in lines and "1. 国产化替代是准入门槛" in lines
    heads = [x for x in lines if x.startswith("- **")]
    assert len(heads) == 6 and heads[0].startswith("- **一、现状盘点**（") and heads[0].endswith("：人员现状、经费保障")
    assert heads[1].startswith("- **二、目标设定**（") and "：" not in heads[1] and heads[-1].startswith("- **六、风险与应对**（")
    g1 = 357 + 102 + 102 + len("经费按项目单独列支。") + len("6,000 万") + len("全年签约目标") + len("同比 +50%（测算）") \
        + len("12 人") + len("销售编制")
    assert int(re.search(r"（(\d+) 字）", heads[0]).group(1)) == g1                     # 一级标题的字数含它下面的二、三级
    assert "- 2026 年各产品线实际完成金额" in lines and "有几处标题按规划恢复了。" in lines
    assert "出稿分工：甲规划大纲、乙撰写正文。" in lines
    assert "「第二部分展开写细一点」" in text and "「换成商务深蓝」" in text and lines[-1].startswith("要改可以直接说")
    pdf = chat._spec_summary(_result("pdf").spec, _result("pdf").review)
    assert pdf.startswith("已生成《2027 年度销售规划》（PDF 文档，") and "待填" in pdf


def test_summary_lists_sheets_rows_and_formulas_for_workbooks():
    res = _result("xlsx")
    lines = chat._spec_summary(res.spec, res.review, note="公式检算发现 1 处除零，已照原样出稿。").splitlines()
    assert lines[0] == "已生成《2027 年销售目标测算》（Excel 工作簿，2 张表、10 行数据、14 个公式）。"
    assert "- **目标分解**（5 行 × 4 列，合计 1 行，带图表）：按产品线拆到季度，含合计" in lines
    assert "- **占比**（5 行 × 2 列，合计 1 行）：各产品线占全年目标的比例" in lines
    assert "- 季度占比 40% / 60%（测算）" in lines and "- 2026 年各产品线实际完成额" in lines
    assert "公式检算发现 1 处除零，已照原样出稿。" in lines and any("加一张按季度的表" in x for x in lines)
    assert "**章节**" not in lines and lines[-1].startswith("要改可以直接说")


def test_spec_note_reports_formula_and_length_problems_only():
    x = _result("xlsx")
    assert chat._spec_note("xlsx", x) == ""
    x.review.formula_problems = ["目标分解!E5：除数为 0", "占比!B3：引用了空单元格"]
    assert chat._spec_note("xlsx", x) == "有 2 处公式没通过平台检算（除数为 0、引用了空格等），已照原样写进表里，打开后请核对这几处。"
    d = _result("docx")
    assert chat._spec_note("docx", d) == "" and chat._spec_note("pdf", NS()) == ""
    d.review.off_target = ["一、现状盘点：120 字，目标 300（差 60%）", "二、目标设定：900 字，目标 300（差 200%）", "三、多出来的"]
    assert chat._spec_note("docx", d) == ("有 3 个部分的篇幅与规划目标相差超过三成，说一声可以单独扩写或精简："
                                        "一、现状盘点：120 字，目标 300（差 60%）；二、目标设定：900 字，目标 300（差 200%）")


# ---------- 进程内全链路（鉴权 → 对话流 → 落库），只把模型与外部依赖换成记录器 ----------

import sqlalchemy as sa  # noqa: E402

from conftest import run_async  # noqa: E402
from hanhai_server import db, sandbox  # noqa: E402
from test_chat_turn import ask, conv_of, env as _chat_env, get, set_finish, types  # noqa: E402

env = _chat_env                       # 夹具：进程内全链路，只把模型换成脚本（标准档、不查库、kb_ids = []）
CAPS = {"agent": False, "i2t": False}
LONG_DOC = ("# 2027 年度销售规划\n\n一、现状盘点\n\n各部门要充分认识年度销售工作的重要意义，把签约目标分解到每个岗位、"
            "每名人员，落实到具体项目上。\n\n二、目标设定\n\n全年签约目标 6,000 万元，其中一体机 3,600 万元、软件与服务 2,400 万元，"
            "按季度分解到三条产品线。\n\n三、重点举措\n\n（一）渠道下沉。把销售网络延伸到地市一级，发展 20 家区域合作伙伴。\n\n"
            "（二）方案先行。围绕智慧城市、智慧园区两个场景形成标准化解决方案，售前团队随叫随到。\n\n四、节奏安排\n\n"
            "一季度完成资质补齐与团队组建，二、三季度集中签约，四季度收官并回款。")
DECK_MD = ("# 2027 年销售规划\n\n## 全年签约 6,000 万\n- 一体机占比过半，是压舱石\n- 软件与服务同步增长\n- 渠道下沉到地市一级\n\n"
           "## 三条产品线撑起增量\n- 一体机守住存量市场\n- 软件打开新增场景\n- 服务做成续约抓手")


def _pipeline(monkeypatch, result_fn=None, error=None, on=True, delay=0.0):
    """出稿流水线的外部依赖全换成记录器：开关、pipeline.build、按规格出稿（spawn_chatspec），
    以及回退时走的单次生成（spawn_chatdoc / chatxls / chatppt）。返回调用记录。
    delay > 0：让「流水线」跑过一次进度刷新的间隔（1.5 秒），才看得到进度行。"""
    from hanhai_server.docgen import models as dg_models
    calls = {"build": [], "spec": [], "doc": [], "xls": [], "ppt": []}

    async def _on():
        return on
    monkeypatch.setattr(dg_models, "pipeline_enabled", _on)

    async def _build(brief, *, kind="pptx", username="", pinned="", **kw):
        calls["build"].append({"brief": brief, "kind": kind, "username": username, "pinned": pinned, **kw})
        if error is not None:
            raise error
        if delay:
            (kw.get("progress") or (lambda t: None))("规划大纲：6 个一级标题")
            await asyncio.sleep(delay)
        return result_fn(kind)
    monkeypatch.setattr(pipeline, "build", _build)

    async def _spec(owner, title, spec, style="", wm=True, animate=False, style_extra=None):
        calls["spec"].append({"owner": owner, "title": title, "style": style, "wm": wm, "animate": animate, "spec": spec})
        return {"id": 8801, "name": title, "ext": str(spec.get("kind")), "queue_pos": 0}

    async def _doc(owner, title, content=None, fmt="docx", style="", wm=True, toc=False):
        calls["doc"].append({"title": title, "fmt": fmt, "style": style, "len": len(content or "")})
        return {"id": 8802, "name": title, "ext": fmt, "queue_pos": 0}

    async def _xls(owner, title, content=None, style="", wm=True):
        calls["xls"].append({"title": title, "style": style, "len": len(content or "")})
        return {"id": 8804, "name": title, "ext": "xlsx", "queue_pos": 0}

    async def _ppt(owner, title, content=None, style="", wm=True, animate=False):
        calls["ppt"].append({"title": title, "style": style})
        return {"id": 8803, "name": title, "ext": "pptx", "queue_pos": 0}
    monkeypatch.setattr(sandbox, "spawn_chatspec", _spec)
    monkeypatch.setattr(sandbox, "spawn_chatdoc", _doc)
    monkeypatch.setattr(sandbox, "spawn_chatxls", _xls)
    monkeypatch.setattr(sandbox, "spawn_chatppt", _ppt)
    return calls


def _text(evs):
    return "".join(e["text"] for e in evs if e.get("type") == "delta")


def _art(evs):
    return next(e for e in evs if e.get("type") == "artifact")


def _assistant_meta(env, conv, job_id):
    """最后一条产物指向这个任务号的回答的 meta（同一个任务号可能出现多次，比如换版式又出了一份）。"""
    _st, hs = get(env, env["toks"]["u1"], f"/api/chat/history/{conv}")
    return next((m.get("meta") or {}) for m in reversed(hs["messages"]) if m.get("role") == "assistant"
                and (m.get("meta") or {}).get("artifact_job_id") == job_id)


@pytest.mark.parametrize("q,kind,pack", [
    ("帮我写一份2027年度销售规划方案，出Word给我", "docx", "business-navy"),       # 方案 → 自动判定商务深蓝
    ("做一份新厂区建设可行性研究报告 PDF", "pdf", "tech-blue"),                  # 「研究」命中科技蓝（自动判定的既有口径）
    ("来一份各部门季度预算 Excel 表格", "xlsx", "minimal-bw"),                   # 表格 → 极简黑白
])
def test_pipeline_turn_delivers_the_file_without_calling_the_chat_model(env, monkeypatch, q, kind, pack):
    calls = _pipeline(monkeypatch, _result, delay=1.6)
    st, _h, evs = ask(env, {"query": q, "caps": CAPS})
    assert st == 200 and env["calls"] == [] and len(calls["build"]) == 1        # 没调对话模型：成稿出自流水线的两个模型
    b = calls["build"][0]
    assert b["kind"] == kind and b["brief"] == q and b["username"] == "u1"
    assert b["previous"] is None and b["feedback"] is None and b["pages_hint"] is None and b["kb_extras"] == []
    prog = [e["text"] for e in evs if e.get("type") == "progress"]
    assert prog == ["规划大纲：6 个一级标题 · 已等待 1 秒"]                       # 进度行：阶段 + 已等待秒数（兼心跳）
    assert types(evs)[-1] == "done" and types(evs)[-2] == "stats"
    assert next(e for e in evs if e.get("type") == "tool")["label"] == chat._SPEC_LABEL[kind]
    art = _art(evs)
    assert art["job_id"] == 8801 and art["ext"] == kind and art["label"] == chat._SPEC_LABEL[kind]
    assert art["style"] == pack and art["wm"] is True and "animate" not in art
    assert calls["spec"][0]["style"] == pack and calls["spec"][0]["animate"] is False and calls["spec"][0]["owner"] == "u1"
    text = _text(evs)
    if kind == "xlsx":
        assert text.startswith("已生成《2027 年销售目标测算》（Excel 工作簿，2 张表、10 行数据、14 个公式）。")
    else:
        assert text.startswith(f"已生成《2027 年度销售规划》（{chat._SPEC_KIND_NAME[kind]}，正文 2384 字，6 个一级标题、1 张表）。")
        assert "**一、现状盘点**（" in text and "出稿分工：glm-5.4 规划大纲、glm-5.3-flash 撰写正文" in text
    meta = _assistant_meta(env, conv_of(evs), 8801)
    assert meta["artifact_ext"] == kind and meta["artifact_style"] == pack and "出稿流水线" in meta["tools"]
    assert next(e for e in evs if e["type"] == "stats")["model"] == "glm-5.4 + glm-5.3-flash"


@pytest.mark.parametrize("q,kind,err,spawner", [
    ("来一份各部门季度预算 Excel 表格", "xlsx", DocgenError("规划未通过校验：标题缺失", stage="plan"), "xls"),
    ("写一份员工培训计划书 Word", "docx", DocgenError("规划未通过校验：标题缺失", stage="plan"), "doc"),
    ("写一份员工培训计划书 PDF", "pdf", RuntimeError("流水线内部出错"), "doc"),        # 不是 DocgenError 的异常也回退
])
def test_pipeline_failure_falls_back_to_single_generation_and_still_delivers_a_file(env, monkeypatch, q, kind, err, spawner):
    calls = _pipeline(monkeypatch, error=err)
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    st, _h, evs = ask(env, {"query": q, "caps": CAPS})
    assert st == 200 and len(calls["build"]) == 1 and len(env["calls"]) == 1    # 流水线没成：调模型一次
    assert not calls["spec"] and calls[spawner] and calls[spawner][-1]["len"] > 200
    art = _art(evs)
    assert art["ext"] == kind and art["job_id"] != 8801 and _text(evs).startswith("# 2027 年度销售规划")   # 对话里是模型的稿
    if spawner == "doc":
        assert calls["doc"][-1]["fmt"] == kind
    assert types(evs)[-1] == "done" and not [e for e in evs if e.get("type") == "progress"]


def test_pipeline_switch_off_sends_spec_turns_to_single_generation(env, monkeypatch):
    calls = _pipeline(monkeypatch, _result, on=False)
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    st, _h, evs = ask(env, {"query": "帮我写一份2027年度销售规划方案，出Word给我", "caps": CAPS})
    assert st == 200 and calls["build"] == [] and len(env["calls"]) == 1 and len(calls["doc"]) == 1
    assert _art(evs)["job_id"] == 8802


def test_revision_of_a_pipeline_document_reruns_with_the_old_spec_and_the_feedback(env, monkeypatch, tmp_path):
    calls = _pipeline(monkeypatch, _result)
    monkeypatch.setattr(sandbox, "SPEC_DIR", str(tmp_path / "specs"))
    st, _h, evs = ask(env, {"query": "帮我写一份2027年度销售规划方案，出Word给我", "caps": CAPS})
    conv = conv_of(evs)
    old = calls["spec"][0]["spec"]
    sandbox.save_spec(8801, old)                                      # 按规格出稿时规格随任务号落盘（sandbox.spawn_chatspec）
    for feedback in ("第二部分展开写细一点", "第三部分删掉", "内容再充实一些"):
        st, _h, evs2 = ask(env, {"query": feedback, "conv_id": conv, "caps": CAPS})
        b = calls["build"][-1]
        assert st == 200 and env["calls"] == [] and b["kind"] == "docx"
        assert b["previous"] == old and b["feedback"] == feedback and b["brief"] == feedback
        art = _art(evs2)
        assert art["ext"] == "docx" and art["style"] == "business-navy" and art["name"] == "2027 年度销售规划"   # 版式与文件名沿用
        assert calls["spec"][-1]["style"] == "business-navy"
    assert len(calls["build"]) == 4 and not calls["doc"]


def test_revision_of_a_single_shot_product_goes_to_the_model_not_to_the_pipeline(env, monkeypatch):
    """上一份是单次生成的 Word / PPT（没有规格）：修改意见不当成新需求跑流水线，交给模型重写、照旧出文件。"""
    calls = _pipeline(monkeypatch, _result)
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    st, _h, evs = ask(env, {"query": "写一份会议通知", "as_doc": True, "caps": CAPS})     # 通知：短文，本就不进流水线
    conv = conv_of(evs)
    assert st == 200 and calls["build"] == [] and len(calls["doc"]) == 1
    env["calls"].clear()
    env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
    st, _h, evs2 = ask(env, {"query": "第三部分展开写细一点", "conv_id": conv, "caps": CAPS})
    assert st == 200 and calls["build"] == [] and len(env["calls"]) == 1
    assert len(calls["doc"]) == 2 and calls["doc"][-1]["fmt"] == "docx" and calls["doc"][-1]["title"] == calls["doc"][0]["title"]
    env["calls"].clear()
    env["scripts"].append([set_finish("stop"), ("delta", DECK_MD)])
    st, _h, evs3 = ask(env, {"query": "随便做一份测试 PPT", "caps": CAPS})                 # 测试轮：单次生成的演示
    conv3 = conv_of(evs3)
    assert st == 200 and calls["build"] == [] and len(calls["ppt"]) == 1
    env["calls"].clear()
    env["scripts"].append([set_finish("stop"), ("delta", DECK_MD)])
    st, _h, evs4 = ask(env, {"query": "美化一下", "conv_id": conv3, "caps": CAPS})
    assert st == 200 and calls["build"] == [] and len(env["calls"]) == 1    # 「美化一下」不再被当成需求跑流水线
    assert "规划大纲" not in _text(evs4) and types(evs4)[-1] == "done"


def test_selected_kb_without_hits_is_not_made_up_by_the_pipeline(env, monkeypatch):
    """选了知识库、库内没有检索命中：不进流水线成稿（照旧是标准档的「库内没有」说明）；有命中才进，检索片段交给规划。"""
    calls = _pipeline(monkeypatch, _result)
    q = "根据知识库起草一份档案管理制度 Word"
    st, _h, evs = ask(env, {"query": q, "kb_ids": [1], "caps": CAPS})
    assert st == 200 and calls["build"] == [] and env["calls"] == []
    assert not [e for e in evs if e.get("type") == "artifact"]

    async def with_records(*a, **k):
        return {"records": [{"doc_title": "档案管理办法", "page_no": 3, "score": 0.3, "scorer": "rerank",
                             "content": "档案由办公室统一管理，各科室每年三月前完成归档。" * 8}],
                "filtered_out": 0, "rewrite": ""}
    monkeypatch.setattr(chat, "retrieve", with_records)
    st, _h, evs2 = ask(env, {"query": q, "kb_ids": [1], "caps": CAPS})
    assert st == 200 and len(calls["build"]) == 1 and env["calls"] == []
    assert calls["build"][0]["kb_extras"][0]["doc_title"] == "档案管理办法"
    assert _art(evs2)["ext"] == "docx" and "库内没有" not in _text(evs2)


def test_attachment_turns_stay_on_single_generation(env, monkeypatch, tmp_path):
    """带附件的轮次本版不进流水线（撰写模型看不到材料原文）：照旧由模型读附件写，单次生成出文件。"""
    calls = _pipeline(monkeypatch, _result)
    doc = tmp_path / "材料.txt"
    doc.write_text("附件里的要点：今年签约 6,000 万元，明年目标翻倍。" * 6, encoding="utf-8")

    async def seed():
        async with db.async_session() as s:
            f = db.FileUpload(owner="u1", filename="材料.txt", path=str(doc), size=200, ts="t")
            s.add(f)
            await s.commit()
            return f.id
    fid = run_async(seed())
    try:
        env["scripts"].append([set_finish("stop"), ("delta", LONG_DOC)])
        st, _h, evs = ask(env, {"query": "根据这份材料写一份销售规划方案 Word", "file_ids": [fid], "caps": CAPS})
        assert st == 200 and calls["build"] == [] and len(env["calls"]) == 1 and calls["doc"]
        assert "材料.txt" in json.dumps(env["calls"][0]["msgs"], ensure_ascii=False)       # 模型看得到附件
    finally:
        async def drop():
            async with db.async_session() as s:
                await s.execute(sa.delete(db.FileUpload).where(db.FileUpload.id == fid))
                await s.commit()
        run_async(drop())


# ---------- 换版式：规格产物按规格重渲染（不调模型） ----------

def _fake_spec_spawner(monkeypatch):
    seen = []

    async def _spec(owner, title, spec, style="", wm=True, animate=False, style_extra=None):
        seen.append({"owner": owner, "title": title, "style": style, "wm": wm, "animate": animate,
                     "extra": style_extra, "spec": spec})
        return {"id": 9001, "name": title, "ext": str(spec.get("kind"))}
    monkeypatch.setattr(sandbox, "spawn_chatspec", _spec)
    return seen


def _spec_file(name, spec, **kw):
    """_last_job_file 带回的那类对象：id = -任务号，带按任务号取回的规格。"""
    return NS(id=-77, filename=name, path="x:\\" + name, spec=spec, **kw)


def _no_inplace(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("按规格出的产物换版式不该走原地改文件")
    monkeypatch.setattr(chat.fileops, "style", _boom)


def test_pack_change_on_a_spec_product_rerenders_from_the_spec_without_the_model(monkeypatch):
    from hanhai_server import fileops
    seen = _fake_spec_spawner(monkeypatch)
    _no_inplace(monkeypatch)
    u = NS(username="u1")
    doc = _spec_file("规划.docx", doc_dict())

    r = chat._style_route(u, doc, "换成商务深蓝", "gov-red")
    assert r["tool"] == "apply_style" and r["label"] == "套用版式《规划.docx》" and "rerender" not in r
    out = run_async(r["run"]())
    assert seen[-1] == {"owner": "u1", "title": "规划", "style": "business-navy", "wm": True, "animate": False,
                        "extra": None, "spec": doc.spec}
    assert out["job"] == {"id": 9001, "name": "规划", "ext": "docx"} and out["style"] == "business-navy" and out["wm"] is True
    assert out["label"] == "套用版式" and out["pack_name"] == "商务深蓝"
    said = r["say"](out)
    assert said.startswith("已把《规划.docx》从《公文红头》换成《商务深蓝》版式，按原规格重新排版（白底 + 深蓝标题条 + 金色细线），"
                           "内容没变、没有调模型；右侧可预览、下载。")

    same = chat._style_route(u, doc, "换成商务深蓝", "business-navy")          # 同包再说一次：只说明，不出产物
    assert "现在就是《商务深蓝》版式" in run_async(same["run"]())["message"] and len(seen) == 1

    r = chat._style_route(u, doc, "换成公文红头，正文三号仿宋", "business-navy")   # 引擎认得的格式项叠在包参数上
    out = run_async(r["run"]())
    assert seen[-1]["style"] == "gov-red" and seen[-1]["extra"] == {"font_body": "仿宋", "sz_body": 16.0}
    assert out["label"] == "套用版式：正文字体 仿宋 · 正文 16 磅" and "正文字体 仿宋 · 正文 16 磅" in r["say"](out)
    assert seen[-1]["spec"] is doc.spec and len(seen) == 2

    x = _spec_file("测算.xlsx", xlsx_dict())
    r = chat._style_route(u, x, "表头改成灰色", "")                          # 没点包、只有格式项：照旧原地改
    assert r["label"] == "改格式《测算.xlsx》" and len(seen) == 2
    r = chat._style_route(u, x, "换个样式", "gov-red")                        # 没点名 → 轮换到下一套
    out = run_async(r["run"]())
    assert seen[-1]["style"] == "tech-blue" and seen[-1]["spec"] is x.spec and out["job"]["ext"] == "xlsx"

    pdf = _spec_file("规划.pdf", doc_dict("pdf"))
    r = chat._style_route(u, pdf, "这个样式不好看，换个样式", "gov-red")
    out = run_async(r["run"]())
    assert r["label"] == "套用版式《规划.pdf》" and "rerender" not in r and seen[-1]["spec"] is pdf.spec
    assert "重新出了 PDF（PDF 不能原地改版式）" in r["say"](out) and len(seen) == 4
    refuse = chat._style_route(u, pdf, "字体换成仿宋", "gov-red")           # PDF 的显式格式项：口径不变，照旧拒绝
    with pytest.raises(fileops.FileOpsError, match="PDF 成稿不能原地改格式"):
        run_async(refuse["run"]())
    same = chat._style_route(u, pdf, "换成公文红头", "gov-red")              # 同包：只说明
    assert "现在就是《公文红头》版式" in run_async(same["run"]())["message"] and len(seen) == 4


def test_spec_product_with_keys_the_engine_cannot_render_still_goes_in_place(monkeypatch):
    """句子里有引擎不认的格式项（加页码 / 冻结表头…）：仍走原地改文件（它全都认），不按规格重渲染。"""
    from hanhai_server import fileops
    seen = _fake_spec_spawner(monkeypatch)
    called = []

    async def _style(f, owner, opts, desc=""):
        called.append(opts)
        return {"file": {"id": 5, "name": f.filename, "ext": fileops.ext_of(f.filename)}, "label": "x", "note": ""}
    monkeypatch.setattr(fileops, "style", _style)
    u = NS(username="u1")
    r = chat._style_route(u, _spec_file("规划.docx", doc_dict()), "换成商务深蓝，加页码", "gov-red")
    run_async(r["run"]())
    assert called == [{"page_numbers": True, "from_pack": "gov-red", "pack": "business-navy"}] and seen == []
    r = chat._style_route(u, _spec_file("测算.xlsx", xlsx_dict()), "换成商务深蓝，冻结表头", "gov-red")
    run_async(r["run"]())
    assert called[-1] == {"freeze": True, "from_pack": "gov-red", "pack": "business-navy"} and seen == []
    ppt = NS(id=-77, filename="a.pptx", path="x:\\a.pptx", spec={"kind": "pptx"})
    r = chat._style_route(u, ppt, "换成炫彩科技，字体换成仿宋", "tech-blue")   # 演示：引擎不认的格式项（字体）仍原地改
    run_async(r["run"]())
    assert called[-1] == {"font": "仿宋", "pack": "tech-dark", "from_pack": "tech-blue"} and seen == []
    r = chat._style_route(u, ppt, "标题改成金色", "tech-blue")                  # 没换包、只改具体格式项：原地改
    run_async(r["run"]())
    assert called[-1] == {"theme": {"title": "BF9000"}, "from_pack": "tech-blue"} and seen == []
    plain = NS(id=-77, filename="c.pptx", path="x:\\c.pptx")                    # 没规格的演示（单句产物）：原行为
    r = chat._style_route(u, plain, "换成炫彩科技", "tech-blue")
    run_async(r["run"]())
    assert called[-1] == {"pack": "tech-dark", "from_pack": "tech-blue"} and seen == []
    foreign = NS(id=5, filename="b.docx", path="x:\\b.docx")                 # 用户上传的附件没有规格：原行为
    r = chat._style_route(u, foreign, "换成炫彩科技", "")
    run_async(r["run"]())
    assert called[-1] == {"pack": "tech-dark"} and seen == []


def test_change_the_pack_on_a_pipeline_document_in_conversation_rerenders_without_the_model(env, monkeypatch, tmp_path):
    calls = _pipeline(monkeypatch, _result)
    monkeypatch.setattr(sandbox, "SPEC_DIR", str(tmp_path / "specs"))
    _no_inplace(monkeypatch)
    st, _h, evs = ask(env, {"query": "帮我写一份2027年度销售规划方案，出Word给我", "caps": CAPS})
    conv = conv_of(evs)
    old = calls["spec"][0]["spec"]
    sandbox.save_spec(8801, old)                                           # spawn_chatspec 建任务时就落盘了
    art_file = tmp_path / "job8801_规划.docx"
    art_file.write_bytes(b"PK")

    async def add_job():
        async with db.async_session() as s:
            s.add(db.DocJob(id=8801, job_type="chatspec", input_name="2027 年度销售规划", status="done", owner="u1",
                            artifact=str(art_file), created_at="2026-12-04 09:00:00"))
            await s.commit()
    run_async(add_job())
    try:
        env["calls"].clear()
        st, _h, evs2 = ask(env, {"query": "换成公文红头", "conv_id": conv, "caps": CAPS})
        assert st == 200 and env["calls"] == [] and len(calls["build"]) == 1          # 不调模型，也不重跑流水线
        assert types(evs2)[0] == "meta" and "tool" in types(evs2) and types(evs2)[-1] == "done"
        art = _art(evs2)
        assert art["job_id"] == 8801 and art["ext"] == "docx" and art["style"] == "gov-red" and art["label"] == "套用版式"
        assert calls["spec"][-1]["style"] == "gov-red" and calls["spec"][-1]["spec"] == old \
            and calls["spec"][-1]["spec"] is not old                                # 规格是按任务号从盘上读回的那一份
        assert "从《商务深蓝》换成《公文红头》版式，按原规格重新排版" in _text(evs2) and "内容没变、没有调模型" in _text(evs2)
        assert next(e for e in evs2 if e.get("type") == "tool")["label"] == "套用版式《2027 年度销售规划.docx》"
        meta = _assistant_meta(env, conv, 8801)
        assert meta["artifact_style"] == "gov-red" and "apply_style" in meta["tools"]
        env["calls"].clear()
        st, _h, evs3 = ask(env, {"query": "换成公文红头", "conv_id": conv, "caps": CAPS})   # 同包再说一次：只说明
        assert env["calls"] == [] and not [e for e in evs3 if e.get("type") == "artifact"]
        assert "现在就是《公文红头》版式" in _text(evs3) and len(calls["spec"]) == 2
    finally:
        async def drop():
            async with db.async_session() as s:
                await s.execute(sa.delete(db.DocJob).where(db.DocJob.id == 8801))
                await s.commit()
        run_async(drop())


def test_last_job_file_carries_the_spec_only_for_spec_rendered_jobs(env, monkeypatch, tmp_path):
    calls = _pipeline(monkeypatch, _result)
    monkeypatch.setattr(sandbox, "SPEC_DIR", str(tmp_path / "specs"))
    st, _h, evs = ask(env, {"query": "来一份各部门季度预算 Excel 表格", "caps": CAPS})
    conv = conv_of(evs)
    sandbox.save_spec(8801, calls["spec"][0]["spec"])
    files = {"chatspec": tmp_path / "job8801_x.xlsx", "chatdoc": tmp_path / "job8802_x.docx"}
    for p in files.values():
        p.write_bytes(b"PK")

    async def add_jobs():
        async with db.async_session() as s:
            for jid, jtype in ((8801, "chatspec"), (8802, "chatdoc")):
                s.add(db.DocJob(id=jid, job_type=jtype, input_name="x", status="done", owner="u1",
                                artifact=str(files[jtype]), created_at="2026-12-04 09:00:00"))
            await s.commit()
    run_async(add_jobs())
    try:
        f = run_async(chat._last_job_file(conv, "u1", None))
        assert f is not None and f.id == -8801 and f.spec == calls["spec"][0]["spec"] and f.filename.endswith(".xlsx")
        sandbox.save_spec(8802, calls["spec"][0]["spec"])                  # 单次生成的任务：即便旁边有别的规格文件也不认
        run_async(_point_meta_at(conv, 8802, files["chatdoc"]))
        f = run_async(chat._last_job_file(conv, "u1", None))
        assert f is not None and f.id == -8802 and f.spec is None
        assert run_async(chat._last_job_file(conv, "someone-else", None)) is None       # 只认本人的
    finally:
        async def drop():
            async with db.async_session() as s:
                await s.execute(sa.delete(db.DocJob).where(db.DocJob.id.in_((8801, 8802))))
                await s.commit()
        run_async(drop())


async def _point_meta_at(conv, job_id, path):
    """把会话里最后一条回答的产物指向另一个任务（模拟之后又单次生成了一份 Word）。"""
    async with db.async_session() as s:
        m = (await s.execute(sa.select(db.Message).where(db.Message.conv_id == conv, db.Message.role == "assistant")
                              .order_by(db.Message.id.desc()).limit(1))).scalar_one()
        m.meta = {**(m.meta or {}), "artifact_job_id": job_id, "artifact_ext": "docx", "artifact_name": "y"}
        await s.commit()


# ---------- 0.9.81：「换种风格呢」「美化一下」（线上会话 3344）——按规格出的产物换一套重渲染，不走原地改 ----------

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures_deck"
RING = ("business-clean", "tech-dark", "business-navy", "gov-red", "tech-blue", "minimal-bw")
RING_NAMES = ["商务简约", "炫彩科技", "商务深蓝", "公文红头", "科技蓝", "极简黑白"]
STYLE_FAMILY = [   # 只说「换风格」的短句（正着说 / 倒着说 / 带量词 / 带语气词 / 带引导语）：两条闸门口径必须一致
    "换种风格呢", "换个风格", "换一种风格", "换成别的风格", "换成另一种风格", "换个新的风格", "换成其他配色", "变个样式",
    "改一下版式", "调整一下风格", "风格调整一下", "换个模板试试", "风格换一个", "风格换成别的", "风格换个", "风格换一下",
    "风格改改", "配色调一调", "版式变一变", "换换风格", "改改样式", "换下风格", "风格换掉", "风格能不能换一个",
    "风格可以换吗", "换个色调", "换成别的版式看看", "能不能换个风格", "可以换个风格吗", "想换个风格", "给它换个风格",
    "换个风格行不", "把这份 PPT 换个风格",
]
LOOK_ALIKE = [    # 像「换风格」、其实不是：问答 / 新稿 / 改内容 / 改写法 / 页码
    "不换风格", "别换风格", "商务风格的公司有哪些", "这份 PPT 风格不错，再补一页竞品对比", "写一份科技蓝风格的 PPT",
    "换成更详细的写法", "换个角度看问题", "改一下", "风格不错", "把第二章的风格改成更口语化", "把风格改得活泼一点",
    "换成口语化风格", "第 3 页改成时间轴",
]


@pytest.mark.parametrize("q", STYLE_FAMILY)
def test_style_family_passes_both_gates_the_same_way(q):
    """护栏：凡 _wants_style_change 判为「要换风格」的短句，_style_words 一定为真（会去找最近一份产物），
    规格产物上 _style_opts 一定认得、_style_route 一定接得住——不会再出现「一路放行、另一路不认」。"""
    assert chat._wants_style_change(q) and chat._wants_revise(q) and chat._style_words(q), q
    got = chat._style_opts(q, "pptx", "business-clean", spec="pptx")
    assert got is not None and got[0] == {} and got[1] == "tech-dark", q       # 没点名：按规格出的演示走固定环的下一套
    route = chat._style_route(NS(username="u1"), _spec_file("a.pptx", {"kind": "pptx"}), q, "business-clean")
    assert route is not None and route["label"] == "套用版式《a.pptx》", q


@pytest.mark.parametrize("q", LOOK_ALIKE)
def test_look_alikes_are_not_style_changes(q):
    assert not chat._wants_style_change(q), q
    assert not chat._style_words(q) or chat._style_opts(q, "pptx") is None, q   # 有风格词也不是「整句只说格式」


def test_spec_deck_rotates_through_a_fixed_ring_and_other_products_keep_the_old_order():
    """按规格出的演示「换种风格」：商务简约 → 炫彩科技 → 商务深蓝 → 公文红头 → 科技蓝 → 极简黑白 → 商务简约
    （蓝系与其它色系交替，相邻两套一眼能分清）；单句产物 / 上传文件维持 STYLE_PACKS 的顺序。"""
    assert chat._PPT_SPEC_RING == RING
    assert [chat._next_style(p, ring=True) for p in RING] == list(RING[1:] + RING[:1])
    assert chat._next_style("", ring=True) == "tech-dark"                       # 不在环里的起点：从「商务简约」的下一套起
    assert [chat._pack_name(p) for p in RING] == RING_NAMES
    assert chat._style_menu("pptx") == "商务简约 / 公文红头 / 科技蓝 / 极简黑白 / 商务深蓝 / 炫彩科技"   # 可选版式：演示多一套「商务简约」
    assert chat._style_menu("docx") == "公文红头 / 科技蓝 / 极简黑白 / 商务深蓝 / 炫彩科技"
    assert chat._next_style("") == "tech-blue" and chat._next_style("business-clean") == "tech-blue"
    assert chat._next_style("business-navy") == "tech-dark" and chat._next_style("tech-dark") == "gov-red"
    # 没规格的演示（单句产物）：原顺序——从空起点起是科技蓝；规格产物里的 Word 也按原顺序
    assert chat._style_opts("换种风格呢", "pptx", "business-clean")[1] == "tech-blue"
    assert chat._style_opts("换种风格呢", "docx", "gov-red", spec="docx")[1] == "tech-blue"


def test_spec_deck_style_change_rerenders_from_the_spec_and_never_edits_the_file(monkeypatch):
    """按规格出的演示：换风格 / 点名样式包（可带动效）→ spawn_chatspec 按规格重渲染，绝不走 fileops.style。"""
    seen = _fake_spec_spawner(monkeypatch)
    _no_inplace(monkeypatch)
    u = NS(username="u1")
    spec = {"kind": "pptx", "title": "入职指引", "chapters": [{"title": "一、规章", "pages": [{"title": "考勤", "layout": "bullets"}]}]}
    deck = _spec_file("入职指引.pptx", spec, animate=False)

    r = chat._style_route(u, deck, "换种风格呢", "business-clean")
    assert r["tool"] == "apply_style" and r["label"] == "套用版式《入职指引.pptx》" and "rerender" not in r
    out = run_async(r["run"]())
    assert seen[-1] == {"owner": "u1", "title": "入职指引", "style": "tech-dark", "wm": True, "animate": False,
                        "extra": None, "spec": spec}
    assert out["job"] == {"id": 9001, "name": "入职指引", "ext": "pptx"} and out["style"] == "tech-dark"
    assert out["pack_name"] == "炫彩科技" and out["was_name"] == "商务简约" and out["label"] == "套用版式"
    said = r["say"](out)
    assert said.startswith("已把《入职指引.pptx》从《商务简约》换成《炫彩科技》版式，按原规格重新排版（深色底 + 霓虹青紫渐变），"
                           "内容没变、没有调模型；右侧可预览、下载。")

    s1 = out["style"]
    r2 = chat._style_route(u, deck, "换种风格呢", s1)                            # 连续第二次：再换一套
    out2 = run_async(r2["run"]())
    s2 = out2["style"]
    assert (s1, s2) == ("tech-dark", "business-navy") and len({s1, s2, "business-clean"}) == 3
    assert "从《炫彩科技》换成《商务深蓝》版式" in r2["say"](out2)
    assert [x["spec"] for x in seen] == [spec, spec] and len(seen) == 2

    for q, pack in (("换成炫彩科技", "tech-dark"), ("换成科技蓝", "tech-blue"), ("换个公文红头风格", "gov-red")):   # 点名：用点名的那套
        r = chat._style_route(u, deck, q, "business-clean")
        out = run_async(r["run"]())
        assert r["label"] == "套用版式《入职指引.pptx》" and out["style"] == pack and seen[-1]["style"] == pack
        assert seen[-1]["spec"] is spec and out["pack_name"] == chat._pack_name(pack)
    assert seen[-1]["style"] == "gov-red" and len(seen) == 5

    same = chat._style_route(u, deck, "换成炫彩科技", "tech-dark")               # 点的就是现在这套：只说明，不出产物
    msg = run_async(same["run"]())["message"]
    assert same["label"] == "改格式《入职指引.pptx》" and "现在就是《炫彩科技》版式" in msg
    assert "商务简约 / 公文红头 / 科技蓝 / 极简黑白 / 商务深蓝 / 炫彩科技" in msg and len(seen) == 5

    r = chat._style_route(u, deck, "换个风格，加个淡入动画", "business-clean")     # 动效：渲染器按规格出，随重渲染带上
    out = run_async(r["run"]())
    assert seen[-1]["animate"] is True and seen[-1]["style"] == "tech-dark" and out["label"] == "套用版式：加淡入切换"
    loud = _spec_file("入职指引.pptx", spec, animate=True)
    out = run_async(chat._style_route(u, loud, "换种风格呢", "business-clean")["run"]())
    assert out["animate"] is True and seen[-1]["animate"] is True                # 上一版带动效：换风格时沿用


BEAUTIFY = ["美化一下", "再美化一下", "做得好看点", "排版好看点", "把这份 PPT 美化一下", "这个好看点"]
BEAUTIFY_CONTENT = ["把第二页美化一下并补一条数据", "美化一下第二页", "美化一下并补充数据", "这份 PPT 风格不错，再补一页竞品对比"]


@pytest.mark.parametrize("q", BEAUTIFY)
def test_beautify_on_a_spec_product_rotates_the_pack_and_rerenders(monkeypatch, q):
    """「美化一下」与「不好看」是同一意图：目标按规格出的成稿时换到下一套重渲染，回复说明换了哪套、内容没变；
    没规格的（单句产物 / 上传文件）不接，照旧交给模型。"""
    seen = _fake_spec_spawner(monkeypatch)
    _no_inplace(monkeypatch)
    u = NS(username="u1")
    assert chat._wants_beautify(q)
    deck = _spec_file("a.pptx", {"kind": "pptx"})
    r = chat._style_route(u, deck, q, "business-clean")
    out = run_async(r["run"]())
    assert r["label"] == "套用版式《a.pptx》" and seen[-1]["style"] == "tech-dark" and seen[-1]["spec"] is deck.spec
    assert "从《商务简约》换成《炫彩科技》版式，按原规格重新排版" in r["say"](out) and "内容没变、没有调模型" in r["say"](out)
    doc = _spec_file("规划.docx", doc_dict())
    r = chat._style_route(u, doc, q, "gov-red")                                  # 按规格出的 Word 同理（按原顺序轮换）
    out = run_async(r["run"]())
    assert seen[-1]["style"] == "tech-blue" and seen[-1]["spec"] is doc.spec and "从《公文红头》换成《科技蓝》版式" in r["say"](out)
    plain = NS(id=-77, filename="b.pptx", path="x:\\b.pptx")
    assert chat._style_opts(q, "pptx", "business-navy") is None and chat._style_route(u, plain, q, "business-navy") is None


@pytest.mark.parametrize("q", BEAUTIFY_CONTENT)
def test_beautify_with_content_words_is_left_to_the_model(monkeypatch, q):
    assert not chat._wants_beautify(q), q
    assert chat._style_opts(q, "pptx", "business-clean", spec="pptx") is None, q
    assert chat._style_route(NS(username="u1"), _spec_file("a.pptx", {"kind": "pptx"}), q, "business-clean") is None, q


def test_pages_hint_keeps_the_previous_page_count_unless_this_sentence_says_otherwise():
    """带旧规格重跑：这句没提页数 → 沿用上一版成稿页数；点了数 / 加减页照这句的；压缩扩写没点数交给规划；页码不算页数。"""
    ph = chat._pages_hint
    assert ph("做一份 15 页的 PPT") == 15 and ph("做一份 15 页的 PPT", 20) == 15 and ph("10 页以内", 20) == 10
    assert ph("换种风格呢", 14) == 14 and ph("第二部分重写，结论更明确", 14) == 14
    assert ph("压缩到 10 页以内", 14) == 10 and ph("再补一页", 14) == 15 and ph("再加 2 页", 14) == 16 and ph("补充一页竞品对比", 14) == 15
    assert ph("删掉第 3 页", 14) == 13 and ph("去掉第 2 页和第 5 页", 14) == 12
    assert ph("第 3 页改成时间轴", 14) == 14 and ph("第 3 页改成时间轴") is None
    assert ph("展开讲讲第二部分", 14) is None and ph("精简一点", 14) is None and ph("扩写第三部分", 14) is None
    assert ph("再补一页") is None and ph("做一份 100 页的 PPT") is None and ph("最多 15 页", 14) == 15


def test_deck_pages_is_the_page_count_the_engine_renders(tmp_path):
    """沿用页数用的「上一版成稿页数」与版式引擎实际排出来的页数一致，也与对话摘要里报的页数一致。"""
    import importlib.util
    spec = json.loads((FIXTURES / "spec_sales_plan.json").read_text(encoding="utf-8"))
    assert chat._deck_pages(spec) == 20 and chat._deck_summary(spec).startswith("已生成《2027 年度销售规划》（20 页，3 章）。")
    loader = importlib.util.spec_from_file_location("ppt_layouts_by_path", Path(chat.__file__).resolve().parents[1] / "ppt_layouts.py")
    mod = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(mod)
    assert mod.render_spec(spec, str(tmp_path / "a.pptx"))["pages"] == chat._deck_pages(spec)


def _deck_result(kind="pptx"):
    spec = json.loads((FIXTURES / "spec_sales_plan.json").read_text(encoding="utf-8"))
    rep = ReviewReport(pages=20, content_pages=12, chapters=3, layout_kinds=6, avg_chars=120, min_chars=80, passed=True)
    return pipeline.DeckResult(spec=spec, issues=[], stats=dict(STATS), review=rep, plan={})


def _deck_turn(env, monkeypatch, tmp_path):
    """第 1 轮：流水线出一份演示（20 页）；补上任务行，让 _last_job_file 取得到这份产物与规格。"""
    calls = _pipeline(monkeypatch, _deck_result)
    monkeypatch.setattr(sandbox, "SPEC_DIR", str(tmp_path / "specs"))
    _no_inplace(monkeypatch)
    st, _h, evs = ask(env, {"query": "给新员工做一份入职培训 PPT，介绍公司规章制度和报销流程，10 页以内", "caps": CAPS})
    conv = conv_of(evs)
    old = calls["spec"][0]["spec"]
    name = _art(evs)["name"]
    assert calls["build"][0]["pages_hint"] == 10 and _art(evs)["style"] == "business-clean"
    sandbox.save_spec(8801, old)
    art_file = tmp_path / "job8801_入职培训.pptx"
    art_file.write_bytes(b"PK")

    async def add_job():
        async with db.async_session() as s:
            s.add(db.DocJob(id=8801, job_type="chatspec", input_name="入职培训", status="done", owner="u1",
                            artifact=str(art_file), created_at="2026-12-04 09:00:00"))
            await s.commit()
    run_async(add_job())
    env["calls"].clear()
    return calls, conv, old, art_file, name


def _drop_job():
    async def drop():
        async with db.async_session() as s:
            await s.execute(sa.delete(db.DocJob).where(db.DocJob.id == 8801))
            await s.commit()
    run_async(drop())


def test_style_change_on_a_pipeline_deck_in_conversation_rerenders_without_the_model(env, monkeypatch, tmp_path):
    calls, conv, old, _f, name = _deck_turn(env, monkeypatch, tmp_path)
    try:
        st, _h, evs = ask(env, {"query": "换种风格呢", "conv_id": conv, "caps": CAPS})
        assert st == 200 and env["calls"] == [] and len(calls["build"]) == 1          # 不调模型，流水线也没有重跑
        assert types(evs)[0] == "meta" and "progress" not in types(evs) and types(evs)[-1] == "done"
        art = _art(evs)
        assert art["job_id"] == 8801 and art["src"] == "job" and art["ext"] == "pptx"
        assert art["style"] == "tech-dark" and art["label"] == "套用版式"
        assert calls["spec"][-1]["style"] == "tech-dark" and calls["spec"][-1]["spec"] == old \
            and calls["spec"][-1]["spec"] is not old
        assert "从《商务简约》换成《炫彩科技》版式" in _text(evs) and "《炫彩科技》" in _text(evs)
        assert next(e for e in evs if e.get("type") == "tool")["label"] == f"套用版式《{name}.pptx》"
        meta = _assistant_meta(env, conv, 8801)
        assert meta["artifact_style"] == "tech-dark" and meta["artifact_ext"] == "pptx" and "apply_style" in meta["tools"]

        st, _h, evs = ask(env, {"query": "换种风格呢", "conv_id": conv, "caps": CAPS})       # 第二次：与前两套都不同
        assert _art(evs)["style"] == "business-navy" and "从《炫彩科技》换成《商务深蓝》版式" in _text(evs)
        assert calls["spec"][-1]["spec"] == old and env["calls"] == [] and len(calls["build"]) == 1
        st, _h, evs = ask(env, {"query": "换成炫彩科技", "conv_id": conv, "caps": CAPS})     # 点名：用点名的那套
        assert _art(evs)["style"] == "tech-dark" and "从《商务深蓝》换成《炫彩科技》版式" in _text(evs)
        st, _h, evs = ask(env, {"query": "换成炫彩科技", "conv_id": conv, "caps": CAPS})     # 点的就是现在这套：只说明
        assert not [e for e in evs if e.get("type") == "artifact"] and "现在就是《炫彩科技》版式" in _text(evs)
        assert len(calls["spec"]) == 4 and env["calls"] == [] and len(calls["build"]) == 1
    finally:
        _drop_job()


def test_beautify_on_a_pipeline_deck_swaps_the_pack_instead_of_rerunning_the_pipeline(env, monkeypatch, tmp_path):
    calls, conv, old, _f, _n = _deck_turn(env, monkeypatch, tmp_path)
    try:
        st, _h, evs = ask(env, {"query": "美化一下", "conv_id": conv, "caps": CAPS})
        assert env["calls"] == [] and len(calls["build"]) == 1 and _art(evs)["style"] == "tech-dark"
        assert calls["spec"][-1]["spec"] == old and "从《商务简约》换成《炫彩科技》版式" in _text(evs) \
            and "内容没变、没有调模型" in _text(evs)
    finally:
        _drop_job()


def test_when_the_file_is_gone_a_style_change_still_rotates_the_pack_on_the_rerun(env, monkeypatch, tmp_path):
    """兜底：产物文件没了、没走进直通 → 流水线带旧规格重跑时也要换一套（按同一个环），不能原样继承。"""
    calls, conv, old, art_file, _n = _deck_turn(env, monkeypatch, tmp_path)
    try:
        art_file.unlink()
        st, _h, evs = ask(env, {"query": "换种风格呢", "conv_id": conv, "caps": CAPS})
        assert len(calls["build"]) == 2 and calls["build"][-1]["previous"] == old and calls["build"][-1]["kind"] == "pptx"
        assert calls["spec"][-1]["style"] == "tech-dark" and _art(evs)["style"] == "tech-dark"
        art_file.write_bytes(b"PK")
        sandbox.save_spec(8801, calls["spec"][-1]["spec"])
        st, _h, evs = ask(env, {"query": "再美化一下", "conv_id": conv, "caps": CAPS})
        assert _art(evs)["style"] == "business-navy" and "从《炫彩科技》换成《商务深蓝》版式" in _text(evs)
        assert len(calls["build"]) == 2 and env["calls"] == []
    finally:
        _drop_job()


def test_revision_of_a_pipeline_deck_keeps_its_page_count(env, monkeypatch, tmp_path):
    """带旧规格重跑：这句没提页数 → pages_hint = 上一版成稿页数；「压缩到 12 页」「补充一页」照这句的。"""
    calls, conv, old, _f, _n = _deck_turn(env, monkeypatch, tmp_path)
    try:
        st, _h, evs = ask(env, {"query": "第二部分重写，结论更明确", "conv_id": conv, "caps": CAPS})
        assert len(calls["build"]) == 2 and calls["build"][-1]["previous"] == old and calls["build"][-1]["pages_hint"] == 20
        assert calls["spec"][-1]["style"] == "business-clean"                       # 内容修改不顺手换版式
        st, _h, evs = ask(env, {"query": "压缩到 12 页", "conv_id": conv, "caps": CAPS})
        assert len(calls["build"]) == 3 and calls["build"][-1]["pages_hint"] == 12
        st, _h, evs = ask(env, {"query": "补充一页竞品对比", "conv_id": conv, "caps": CAPS})
        assert len(calls["build"]) == 4 and calls["build"][-1]["pages_hint"] == 21
    finally:
        _drop_job()


@pytest.mark.parametrize("q", ["换种风格呢", "美化一下"])
def test_style_only_sentence_on_a_pipeline_word_rerenders_instead_of_rerunning(env, monkeypatch, tmp_path, q):
    """按规格出的 Word 上「换种风格呢」「美化一下」：此前落进修改意见把流水线重跑一遍（内容重写、外观不变）；
    现在按原顺序换到下一套、按规格重渲染，不调模型。"""
    calls = _pipeline(monkeypatch, _result)
    monkeypatch.setattr(sandbox, "SPEC_DIR", str(tmp_path / "specs"))
    _no_inplace(monkeypatch)
    st, _h, evs = ask(env, {"query": "帮我写一份2027年度销售规划方案，出Word给我", "caps": CAPS})
    conv = conv_of(evs)
    old = calls["spec"][0]["spec"]
    sandbox.save_spec(8801, old)
    art_file = tmp_path / "job8801_规划.docx"
    art_file.write_bytes(b"PK")

    async def add_job():
        async with db.async_session() as s:
            s.add(db.DocJob(id=8801, job_type="chatspec", input_name="2027 年度销售规划", status="done", owner="u1",
                            artifact=str(art_file), created_at="2026-12-04 09:00:00"))
            await s.commit()
    run_async(add_job())
    try:
        env["calls"].clear()
        st, _h, evs = ask(env, {"query": q, "conv_id": conv, "caps": CAPS})
        assert st == 200 and env["calls"] == [] and len(calls["build"]) == 1 and "progress" not in types(evs)
        art = _art(evs)
        assert art["job_id"] == 8801 and art["src"] == "job" and art["ext"] == "docx" and art["style"] == "tech-dark"
        assert calls["spec"][-1]["style"] == "tech-dark" and calls["spec"][-1]["spec"] == old
        assert "从《商务深蓝》换成《炫彩科技》版式，按原规格重新排版" in _text(evs) and "内容没变、没有调模型" in _text(evs)
    finally:
        _drop_job()
