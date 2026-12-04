# -*- coding: utf-8 -*-
"""文档出稿流水线（hanhai_server/docgen/docpipe.py，D159 三 · R3）的单元测试。

覆盖：规格契约 schema_doc（自动修与回炉、规划与成稿、PDF 标记、拆段）；篇幅预算；规划修复；按部分撰写
（太薄重写、空标题兜底、不能用的内容块、对齐时多写的标题不丢、沿用整节不调模型）；组装；审校 review_doc 各项；
pipeline.build(kind="docx" | "pdf") 的进度 / 并发 / 取消 / 失败回退。
模型调用全部用假函数替换 llm_client.complete，不触网、不触库。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docgen_docpipe.py -p no:cacheprovider -q -W ignore
"""
import asyncio
import re

import pydantic
import pytest
from conftest import run_async
from docgen_samples import KPI, doc_dict, doc_plan_dict, paras, written_part
from hanhai_server import llm_client
from hanhai_server.docgen import docpipe as D
from hanhai_server.docgen import pipeline, prompts_doc as P
from hanhai_server.docgen import schema_doc as S
from hanhai_server.docgen.errors import DocgenError
from hanhai_server.docgen.jsoncall import RETRY_SUFFIX, new_stats
from hanhai_server.docgen.review_doc import DocReview, review_doc
from hanhai_server.docgen.schema import FIXED_PREFIX as FIXED
from hanhai_server.docgen.schema import REWORK_PREFIX as REWORK, rework_issues
from test_docgen_pipeline import CHAIN, Fake, J, registry, settings

WORDS = 2384                                   # doc_dict() 的正文字数
GROUP_CHARS = [603, 353, 357, 357, 357, 357]    # 各一级标题（含二、三级）的字数
ONE_CARD = {"sections": [                      # 指标卡只给 1 张：不足 2 张，这个块不能用
    {"level": 1, "heading": "现状盘点", "blocks": paras(7)},
    {"level": 2, "heading": "人员现状", "blocks": paras(2)},
    {"level": 3, "heading": "岗位职责", "blocks": paras(2)},
    {"level": 2, "heading": "经费保障", "blocks": [
        {"type": "callout", "kind": "key", "title": "结论", "text": "经费按项目单独列支。"}, {"type": "kpi", "items": KPI[:1]}]}]}


def _part(i=1):
    return D.parts_of(doc_plan_dict(), "需求原话")[i - 1]


def _write(monkeypatch, part, drafts, style="plan"):
    """write_part 的一次过程：drafts 依次是每次调用的模型输出（替换 llm_client.complete）→ (标题列表, issues, stats, 假模型)。"""
    fake = Fake([J(d) for d in drafts])
    monkeypatch.setattr(llm_client, "complete", fake)
    stats = new_stats()

    async def go():
        return await D.write_part(part, doc_title="全书", style=style, chain_fast=CHAIN, stats=stats)
    secs, issues = run_async(go())
    return secs, issues, stats, fake


# ============================ 规格契约 ============================

def test_valid_document_spec_is_strictly_valid_and_keeps_the_contract_order():
    for kind in ("docx", "pdf"):
        obj, issues = S.coerce_doc(doc_dict(kind))
        assert obj is not None and issues == [] and obj.pdf is (kind == "pdf") and obj.kind == kind
        d = S.doc_spec_dict(obj)
        assert list(d) == ["version", "kind", "pdf", "title", "subtitle", "meta", "style", "toc", "summary", "sections",
                           "todo", "sources"]
        assert S.DocSpec.model_validate(d) and list(d["sections"][0]) == ["level", "heading", "target_chars", "blocks"]
        assert d["sections"][3]["blocks"][0] == {"type": "callout", "kind": "key", "title": "结论", "text": "经费按项目单独列支。"}
        assert d["sections"][3]["blocks"][1] == {"type": "kpi", "items": KPI}
    st = S.doc_stats(S.doc_spec_dict(S.coerce_doc(doc_dict())[0]))
    assert st == {"sections": 6, "headings": 9, "levels": {1: 6, 2: 2, 3: 1}, "words": WORDS, "tables": 1, "callouts": 1,
                  "kpis": 1, "paragraphs": 45, "items": 0, "blocks": 48}
    assert [g["chars"] for g in S.top_groups(doc_dict())] == GROUP_CHARS
    assert [g["target"] for g in S.top_groups(doc_dict())] == [650, 350, 350, 350, 350, 350]
    assert len(S.top_groups(doc_dict())[0]["sections"]) == 4                    # 二、三级归在它前面最近的一级标题下


def test_coerce_doc_fixes_what_it_can():
    raw = doc_dict()
    raw["sections"] = [
        {"level": 1, "heading": "一、第一部分", "blocks": [{"type": "para", "text": "这里留空：____ 和 ××，另见【待填】。"}]},
        {"level": 3, "heading": "直接跳级", "blocks": [{"type": "para", "text": "三级的内容。"}]},
        {"level": 2, "heading": "表格行不齐", "blocks": [{"type": "table", "columns": ["甲", "乙", "丙"], "rows": [["1", "2"], ["1", "2", "3", "4"], ["合计", "", ""]]}]},
        {"level": 2, "heading": "只有一条", "blocks": [{"type": "bullets", "items": ["唯一的一条"]}]},
        {"level": 2, "heading": "按形状认", "blocks": [{"type": "whatever", "items": ["甲", "乙"]},
                                                    {"kind": "zzz", "columns": ["a", "b"], "rows": [["1", "2"]]}]},
        {"level": 1, "heading": "长段落", "blocks": [{"type": "para", "text": "很长的句子。" * 200}]},
        {"level": 1, "heading": "九条要点", "blocks": [{"type": "numbered", "items": [f"要点{k}" for k in range(1, 10)]}]},
    ]
    obj, issues = S.coerce_doc(raw)
    assert not rework_issues(issues), issues
    d = S.doc_spec_dict(obj)
    sec = d["sections"]
    assert sec[0]["heading"] == "第一部分" and sec[0]["blocks"][0]["text"] == "这里留空：（待填） 和 （待填），另见（待填）。"
    assert any("有 3 处空占位（____ / ××），已改成「（待填）」" in s for s in issues)
    assert sec[1]["level"] == 2 and any("层级从 1 跳到 3，已降为 2 级" in s for s in issues)
    assert sec[2]["blocks"][0]["rows"] == [["1", "2", "（待填）"], ["1", "2", "3"], ["合计", "—", "—"]]
    assert any("只有 2 格，列数是 3，缺的已补「（待填）」" in s for s in issues) and any("有 4 格，列数是 3，多出的已去掉" in s for s in issues)
    assert any("第3行有 2 格是空的，已写成「—」" in s for s in issues)
    assert sec[3]["blocks"] == [{"type": "para", "text": "唯一的一条"}] and any("只有 1 条，已并成正文段落" in s for s in issues)
    assert [b["type"] for b in sec[4]["blocks"]] == ["bullets", "table"]
    assert any("的 type=「whatever」不认识，按形状当成 bullets" in s for s in issues)
    assert any("的 type=「zzz」不认识，按形状当成 table" in s for s in issues) and sec[4]["blocks"][1]["rows"] == [["1", "2"]]
    assert len(sec[5]["blocks"]) == 2 and [len(b["text"]) for b in sec[5]["blocks"]] == [798, 402]      # 1200 字在句末拆成两段
    assert [len(b["items"]) for b in sec[6]["blocks"]] == [7, 2] and any("有 9 条，超过一块的上限 8，已拆成多块" in s for s in issues)
    assert S.DocSpec.model_validate(d)                                   # 自动修之后严格合法，可直接送渲染


def test_coerce_doc_flags_what_it_cannot_fix():
    raw = doc_dict()
    raw["sections"] = [
        {"level": 1, "heading": "", "blocks": [{"type": "para", "text": "有内容"}]},
        {"level": 1, "heading": "下面没内容"},
        {"level": 1, "heading": "块不认识", "blocks": [{"type": "zzz", "foo": "bar"}]},
        {"level": 1, "heading": "内容块不是数组", "blocks": "只是一段文字"},
        {"level": 1, "heading": "指标卡只有一张", "blocks": [{"type": "kpi", "items": KPI[:1]}]},
    ]
    obj, issues = S.coerce_doc(raw)
    assert [x.replace(REWORK, "") for x in rework_issues(issues)] == [
        "第1个标题.heading缺失（必填）", "第2个标题内容块不是数组",
        "第3个标题内容块第1块 type=「zzz」不是可用内容块（可用：para / bullets / numbered / table / callout / kpi）",
        "第5个标题内容块第1块指标卡不足 2 张（可用 2–4 张）",
        "「下面没内容」下面没有任何内容", "「块不认识」下面没有任何内容", "「指标卡只有一张」下面没有任何内容"]
    d = S.doc_spec_dict(obj)
    assert [s["heading"] for s in d["sections"]] == ["下面没内容", "块不认识", "内容块不是数组", "指标卡只有一张"]
    assert d["sections"][2]["blocks"] == [{"type": "para", "text": "只是一段文字"}]      # 整串文字当段落：修得了
    assert d["sections"][1]["blocks"] == [] and d["sections"][3]["blocks"] == []        # 不能用的块没进成稿
    assert S.DocSpec.model_validate(d)                                   # 回炉的块没进成稿：成稿结构仍然合法


def test_pdf_flag_and_plan_rules():
    plan = doc_plan_dict()
    obj, issues = S.coerce_doc_plan(plan)
    assert isinstance(obj, S.DocPlan) and issues == [] and not hasattr(obj.sections[0], "blocks")
    assert obj.sections[0].target_chars == 650 and obj.sections[0].points and obj.sections[0].keep == ""
    assert list(S.doc_spec_dict(obj)["sections"][0]) == ["level", "heading", "target_chars", "points", "todo", "keep"]
    _o, iss = S.coerce_doc_plan({**plan, "kind": "pdf", "pdf": False})
    assert _o.kind == "pdf" and _o.pdf is True and any("kind = pdf 但没写 pdf = true，已补上" in s for s in iss)
    _o, iss = S.coerce_doc_plan({**plan, "kind": "docx", "pdf": True})
    assert _o.kind == "pdf" and any("pdf = true 但 kind 写成了 docx，已按 pdf" in s for s in iss)
    _o, iss = S.coerce_doc_plan({**plan, "kind": "rtf", "style": "zzz"})
    assert _o.kind == "docx" and _o.style == "report" and any("style「zzz」不认识，已按 report" in s for s in iss)
    clamp = doc_plan_dict()
    clamp["sections"][0]["target_chars"] = 99999
    assert S.coerce_doc_plan(clamp)[0].sections[0].target_chars == 3000
    kept = {**plan, "sections": [{"level": 1, "heading": "沿用上一版", "keep": "S2"}, {"level": 1, "heading": "新写的", "points": ["〔用户〕事实"]}]}
    assert not rework_issues(S.coerce_doc_plan(kept)[1])                 # 只写 keep、不写 points：合法
    nopoints = doc_plan_dict()
    nopoints["sections"].pop(2)
    nopoints["sections"][2]["points"] = []
    _o, iss = S.coerce_doc_plan(nopoints)
    assert any("既没有要写的事实（points），也没有沿用上一版的标记（keep）" in s for s in rework_issues(iss))
    thin = {**plan, "summary": {"headline": "只有一条", "points": ["唯一"]}}
    _o, iss = S.coerce_doc_plan(thin)
    assert _o.summary is None and not rework_issues(iss) and any("要点不足 2 条，已去掉摘要页" in s for s in iss)
    with pytest.raises(pydantic.ValidationError):                      # 严格模型自己拦：表格每行格数
        S.DocSpec.model_validate({**doc_dict(), "sections": [
            {"level": 1, "heading": "甲", "blocks": [{"type": "table", "columns": ["a", "b"], "rows": [["1", "2", "3"]]}]}]})
    with pytest.raises(pydantic.ValidationError):                      # 层级跳级
        S.DocSpec.model_validate({**doc_dict(), "sections": [{"level": 1, "heading": "甲", "blocks": []},
                                                             {"level": 3, "heading": "乙", "blocks": []}]})


def test_text_helpers_placeholders_levels_and_paragraph_splitting():
    assert S.heading_level_of("一、总则") == 1 and S.heading_level_of("第三章 组织") == 1
    assert S.heading_level_of("（二）职责") == 2 and S.heading_level_of("3. 分工") == 3 and S.heading_level_of("总则") is None
    text, n = S.fix_placeholders("甲方：____ 乙方：×× 日期：__")
    assert text == "甲方：（待填） 乙方：（待填） 日期：（待填）" and n == 3
    assert S.placeholder_count("（待填）与____") == 2
    unit = "很长的句子。"
    parts = S.split_paragraphs(unit * 200)                                 # 1200 字，只有句末能断
    assert len(parts) == 2 and parts[0] == unit * 133 and parts[1] == unit * 67
    parts = S.split_paragraphs(unit * 2000)                                # 最多 6 段写满，余下的截到上限（句末收）
    assert len(parts) == 7 and all(len(p) <= S.PARA_MAX for p in parts) and [len(p) for p in parts[:6]] == [798] * 6
    assert len(parts[6]) == 798 and parts[6].endswith("。")
    assert S.split_paragraphs("甲\n\n乙\n丙") == ["甲", "乙", "丙"] and S.split_paragraphs("") == []
    assert S.split_paragraphs("没", limit=1) == ["没"]
    huge = S.split_paragraphs("无" * 9000)                                 # 一个断点都没有：截到上限加省略号
    assert len(huge) == 1 and len(huge[0]) <= S.PARA_MAX and huge[0].endswith("…")
    assert P.numbered(1, "现状", 2, 0, 0) == "二、现状" and P.numbered(2, "人员", 1, 3, 0) == "（三）人员"
    assert P.numbered(3, "职责", 1, 1, 12) == "12. 职责" and P.numbered(1, "", 21, 0, 0) == "二十一、"
    assert P.outline_lines([{"level": 1, "heading": "甲"}, {"level": 2, "heading": "乙"}, {"level": 3, "heading": "丙"},
                            {"level": 1, "heading": "丁"}]) == ["一、甲", "    （一）乙", "        1. 丙", "二、丁"]


# ============================ 篇幅与规划 ============================

def test_budget_follows_the_request():
    b = P.doc_budget("写一份销售规划方案")
    assert (b["total"], b["sections"], b["per"], b["short"], b["long"], b["hint"]) == (6000, 7, [850] * 7, False, False, 0)
    assert P.budget_text(b).startswith("用户没有点名篇幅：全文正文约 6000 字，分 7 个一级标题，各一部分的目标字数依次约为 850")
    b = P.doc_budget("不少于 3000 字")
    assert (b["hint"], b["total"], b["sections"], b["per"][0]) == (3000, 3000, 4, 750) and "用户点名了篇幅（约 3000 字）" in P.budget_text(b)
    for q, total in (("写 3000 字", 3000), ("3000字左右", 3000), ("写 3 千字", 3000), ("1.5 万字", 15000), ("2 万字", 15000),
                     ("三千五百字", 3500), ("一万五千字", 15000), ("两万字", 15000), ("5000字以上", 5000)):
        assert P.doc_budget(q)["total"] == total, q                        # 点名了篇幅：以用户为准（1500–15000）
    assert P.doc_budget("写详细一些")["total"] == 8000 and P.doc_budget("一页纸，简明")["total"] == 3500
    assert P.doc_budget("写短一些")["short"] and P.doc_budget("越详细越好")["long"]
    assert P.budget_text(P.doc_budget("简短")).startswith("用户要求简短：全文正文约 3500 字")
    assert P.budget_text(P.doc_budget("写详细")).startswith("用户要求写详细：全文正文约 8000 字")
    per_part = P.doc_budget("每段 200 字左右，每个章节不超过 1500 字，摘要 300 字以内，全文不少于 2500 字")
    assert (per_part["hint"], per_part["total"]) == (2500, 2500)           # 说的是局部的篇幅，不算全篇
    assert P.doc_budget("每条不超过 100 字")["total"] == 6000 and P.doc_budget("2027 年 12 月的规划")["total"] == 6000


def test_plan_doc_repairs_a_rejected_plan_once_then_raises(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    plan = doc_plan_dict()
    fake = Fake([J(plan)])
    monkeypatch.setattr(llm_client, "complete", fake)
    st = new_stats()

    async def ok():
        return await D.plan_doc("写一份销售规划方案，出 PDF", kind="pdf", chain_complex=CHAIN, stats=st,
                                attach_text="附件：去年完成 1,200 万")
    got, issues = run_async(ok())
    assert isinstance(got, dict) and got["kind"] == "pdf" and got["pdf"] is True and issues == []
    assert st["budget"]["total"] == P.DEFAULT_TOTAL and st["budget"]["sections"] == 7 and st["budget"]["kind"] == "pdf"
    assert [c["stage"] for c in st["calls"]] == ["规划"] and st["calls"][0]["model"] == "B"
    assert fake.calls[0]["max_tokens"] == D.PLAN_MAX_TOKENS and fake.calls[0]["system"] == P.DOC_PLAN_SYSTEM
    assert "PDF 文档" in fake.calls[0]["user"] and "全文正文约 6000 字" in fake.calls[0]["user"]
    assert "【附件文字】" in fake.calls[0]["user"] and "去年完成 1,200 万" in fake.calls[0]["user"]
    assert "【上一版规格】" not in fake.calls[0]["user"] and "【重出规则】" not in fake.calls[0]["user"]

    bad = doc_plan_dict()
    bad["sections"] = [{"level": 1, "heading": "只有标题"},                # 没有要写的事实：回炉
                       {"level": 1, "heading": "有要点", "points": ["〔用户〕事实一", "〔用户〕事实二"]},
                       {"level": 1, "heading": "也有要点", "points": ["〔用户〕事实三", "〔用户〕事实四"]}]
    fake = Fake([J(bad), J(plan)])
    monkeypatch.setattr(llm_client, "complete", fake)
    got, issues = run_async(D.plan_doc("需求", kind="docx", chain_complex=CHAIN, stats=new_stats()))
    assert len(got["sections"]) == 9 and issues == [f"{FIXED}第一稿规划有 1 条需回炉，已按错误清单重规划"]
    assert fake.n == 2 and "你上一稿规划没有通过平台校验" in fake.calls[1]["user"]
    assert "【错误清单】\n- 需回炉：第1个标题既没有要写的事实（points）" in fake.calls[1]["user"] and "【原始要求】" in fake.calls[1]["user"]

    monkeypatch.setattr(llm_client, "complete", Fake([J(bad), J(bad)]))
    with pytest.raises(DocgenError, match="规划未通过校验：第1个标题既没有要写的事实") as e:
        run_async(D.plan_doc("需求", kind="docx", chain_complex=CHAIN, stats=new_stats()))
    assert e.value.stage == "plan" and [c["stage"] for c in e.value.stats["calls"]] == ["规划", "规划修复"]

    fake = Fake(["不是 JSON", "还不是", "仍然不是"])
    monkeypatch.setattr(llm_client, "complete", fake)
    with pytest.raises(DocgenError, match="模型三次都没有返回可解析的 JSON") as e:
        run_async(D.plan_doc("需求", kind="docx", chain_complex=CHAIN, stats=new_stats()))
    assert e.value.stage == "plan" and fake.n == 3 and [c["temperature"] for c in fake.calls] == [0.3, 0.0, 0.0]
    assert fake.calls[1]["user"].endswith(RETRY_SUFFIX) and "输出不是可解析的 JSON" in e.value.stats["events"][0]

    monkeypatch.setattr(llm_client, "complete", Fake([RuntimeError("端点挂了")]))
    with pytest.raises(DocgenError, match="模型调用失败：端点挂了") as e:
        run_async(D.plan_doc("需求", kind="docx", chain_complex=CHAIN, stats=new_stats()))
    assert e.value.stage == "plan" and len(e.value.stats["calls"]) == 1   # 失败也带出已花掉的调用

    with pytest.raises(DocgenError, match="没有可用的模型端点"):
        run_async(D.plan_doc("需求", kind="docx", chain_complex=[], stats=new_stats()))


# ============================ 撰写 ============================

def test_parts_split_the_plan_by_top_level_heading():
    parts = D.parts_of(doc_plan_dict(), "需求原话")
    assert [(p["index"], p["heading"], p["target"], len(p["sections"])) for p in parts] == [
        (1, "现状盘点", 650, 4), (2, "目标设定", 350, 1), (3, "重点举措", 350, 1), (4, "节奏安排", 350, 1),
        (5, "保障措施", 350, 1), (6, "风险与应对", 350, 1)]
    assert all(p["total"] == 6 and p["brief"] == "需求原话" and len(p["outline"]) == 6 for p in parts)
    bare = {"sections": [{"level": 2, "heading": "开头就是二级"}, {"level": 1, "heading": "一"}, {"level": 2, "heading": "二"}]}
    got = D.parts_of(bare, budget={"per": [400, 500]})                     # 规划没给字数目标：按篇幅预算补
    assert [(p["index"], p["heading"], p["target"], len(p["sections"])) for p in got] == [(1, "开头就是二级", 400, 1), (2, "一", 500, 2)]


def test_write_part_first_draft_is_used_when_it_is_good(monkeypatch):
    part = _part(2)
    secs, issues, st, fake = _write(monkeypatch, part, [written_part(part)], style="gov")
    assert [s["heading"] for s in secs] == ["目标设定"] and secs[0]["blocks"][0]["type"] == "table"
    assert issues == [] and fake.n == 1 and st["parts"] == [{"index": 2, "heading": "目标设定", "target": 350, "chars": 353,
                                                             "sections": 1, "kept": False, "repair": False, "blocks": 7}]
    assert fake.calls[0]["max_tokens"] == D.WRITE_MAX_TOKENS and fake.calls[0]["system"] == P.WRITE_DOC_SYSTEM
    assert "【这一部分】第 2 / 6 部分：目标设定——正文目标不少于 350 字" in fake.calls[0]["user"]
    assert "【文体】公文：" in fake.calls[0]["user"] and "【全书】《全书》" in fake.calls[0]["user"]
    assert "- 【表】各产品线目标" in fake.calls[0]["user"] and "（现在写这一部分）" in fake.calls[0]["user"]


def test_write_part_rewrites_a_thin_part_once_and_keeps_the_thicker_draft(monkeypatch):
    part = _part()
    secs, issues, st, fake = _write(monkeypatch, part, [written_part(part, thin=True), written_part(part)])
    assert sum(S.section_chars(s) for s in secs) == 603 and fake.n == 2
    assert "【这一部分】第 1 / 6 部分：现状盘点" in fake.calls[0]["user"] and "【文体】方案书" in fake.calls[0]["user"]
    assert "【指标卡】全年签约目标" in fake.calls[0]["user"]
    assert "这一部分正文只有 195 字，目标不少于 650 字" in fake.calls[1]["user"] and "【上一稿】" in fake.calls[1]["user"]
    assert issues == [f"{FIXED}第1部分首轮正文偏薄（195 字），重写后已解决（603 字）"]
    assert st["events"] == ["撰写第1部分：太薄，带着问题清单让撰写模型重写一次"]
    assert st["parts"] == [{"index": 1, "heading": "现状盘点", "target": 650, "chars": 603, "sections": 4, "kept": False,
                            "repair": True, "blocks": 13}]


def test_write_part_keeps_the_first_draft_when_the_rewrite_is_not_better(monkeypatch):
    part = _part(3)                                                     # 目标 350：首轮只写 1 段（51 字）就是太薄
    thin = written_part(part, thin=True)
    secs, issues, st, fake = _write(monkeypatch, part, [thin, thin])
    assert sum(S.section_chars(s) for s in secs) == 51 and fake.n == 2 and issues == []
    assert st["parts"][0]["repair"] is True


def test_write_part_fills_headings_the_model_left_blank_with_the_planned_points(monkeypatch):
    part = _part(2)                                                     # 目标 350：标题下留空也会带着问题清单重写一次
    blank = {"sections": [{"level": 1, "heading": "目标设定", "blocks": []}]}
    secs, issues, st, fake = _write(monkeypatch, part, [blank, blank])
    assert fake.n == 2 and "下面没有任何内容块的标题：目标设定" in fake.calls[1]["user"]
    assert "这一部分正文只有 0 字，目标不少于 350 字" in fake.calls[1]["user"]
    assert st["events"] == ["撰写第2部分：太薄、有标题没内容，带着问题清单让撰写模型重写一次"]
    assert secs[0]["blocks"] == [{"type": "bullets", "items": ["目标设定的事实1", "目标设定的事实2", "目标设定的事实3", "各产品线目标"]}]
    assert issues == [f"{FIXED}「目标设定」撰写模型没写内容，已用规划里的要点事实平铺成要点块"]
    assert not [s for s in issues if s.startswith(REWORK)]               # 过程里的「需回炉」不进成稿的问题清单
    short = {"level": 2, "heading": "只有一句话的要点", "points": ["〔待填〕短"]}
    secs, issues, _st, _fake = _write(monkeypatch, {**part, "target": 0, "sections": [short]}, [blank, blank])
    assert _fake.n == 2 and secs[0]["blocks"] == []                        # 要点太短（不足 4 字）：不拿它编要点块
    assert issues == [f"{FIXED}第2部分第1个标题与规划不一致，已按规划恢复"]


def test_write_part_asks_the_model_to_fix_an_unusable_block_and_reports_what_stays_unusable(monkeypatch):
    part = _part()
    good = written_part(part)
    secs, issues, st, fake = _write(monkeypatch, part, [ONE_CARD, good])              # 字数够，但指标卡只给了 1 张
    assert fake.n == 2 and "有内容块不能用" in st["events"][0]
    assert ("有 1 个内容块不能用、已被去掉：第4个标题内容块第2块指标卡不足 2 张（可用 2–4 张）" in fake.calls[1]["user"]
            and "指标卡 2–4 张" in fake.calls[1]["user"])
    assert issues == [f"{FIXED}第1部分首轮1 个内容块不能用，重写后已解决（603 字）"]
    assert secs[3]["blocks"][1] == {"type": "kpi", "items": KPI}
    secs, issues, st, fake = _write(monkeypatch, part, [ONE_CARD, ONE_CARD])          # 重写后还是不能用：块不进成稿，但如实记下来
    assert fake.n == 2 and secs[3]["blocks"] == [{"type": "callout", "kind": "key", "title": "结论", "text": "经费按项目单独列支。"}]
    assert issues == [f"{FIXED}第1部分有 1 个内容块不能用、没有进成稿：第4个标题内容块第2块指标卡不足 2 张（可用 2–4 张）"]
    assert not rework_issues(issues) and st["parts"][0]["repair"] is True


def test_write_part_returns_kept_sections_without_the_model(monkeypatch):
    previous = S.doc_spec_dict(S.coerce_doc(doc_dict())[0])
    kept = [dict(s) for s in previous["sections"][:4]]
    part = {**_part(), "sections": [{**_part()["sections"][0], "keep_sections": kept}]}
    secs, issues, st, fake = _write(monkeypatch, part, [])
    assert secs == kept and issues == [] and fake.n == 0
    assert st["parts"] == [{"index": 1, "heading": "现状盘点", "target": 650, "chars": GROUP_CHARS[0], "sections": 4,
                            "kept": True, "repair": False, "blocks": 13}]


def test_align_sections_follows_the_plan():
    planned = [{"level": 1, "heading": "现状盘点"}, {"level": 2, "heading": "人员现状"}, {"level": 2, "heading": "经费保障"}]
    written = [{"level": 1, "heading": "经费保障", "blocks": [{"type": "para", "text": "丙"}]},
               {"level": 1, "heading": "一、现状盘点", "blocks": [{"type": "para", "text": "甲"}]}]   # 层级、序号都不对
    issues = []
    out = D.align_sections(planned, written, issues, "第1部分")
    assert [(s["level"], s["heading"]) for s in out] == [(1, "现状盘点"), (2, "人员现状"), (2, "经费保障")]
    assert out[0]["blocks"] == [{"type": "para", "text": "甲"}] and out[1]["blocks"] == []
    assert out[2]["blocks"] == [{"type": "para", "text": "丙"}]            # 按标题相似度对回规划的位置，层级以规划为准
    assert out[0]["target_chars"] == 0 and issues == [f"{FIXED}第1部分规划 3 个标题、模型写了 2 个，已按标题对齐"]
    issues = []
    merged = D.align_sections([{"level": 1, "heading": "只有一级"}],
                              [{"heading": "上半", "blocks": [{"type": "para", "text": "一"}]},
                               {"heading": "下半", "blocks": [{"type": "para", "text": "二"}]}], issues, "x")
    assert len(merged) == 1 and len(merged[0]["blocks"]) == 2            # 多写出来的标题：内容并进规划标题，不丢
    assert issues == [f"{FIXED}x规划 1 个标题、模型写了 2 个，已按标题对齐", f"{FIXED}x模型多写了标题「下半」，内容已并进「只有一级」",
                      f"{FIXED}x第1个标题与规划不一致，已按规划恢复"]
    assert D.align_sections([{"level": 1, "heading": "甲"}], [], [])[0]["blocks"] == []
    renamed = D.align_sections([{"level": 1, "heading": "规划标题"}], [{"heading": "模型自拟", "blocks": []}], [])
    assert renamed[0]["heading"] == "规划标题"                            # 标题以规划为准
    assert D.sections_of({"data": written}) == written and D.sections_of([{"heading": "x"}]) == [{"heading": "x"}]
    assert D.sections_of({"section": {"heading": "x"}}) == [{"heading": "x"}] and D.sections_of("不行") == []


def test_assemble_doc_normalises_and_dedupes_todo():
    plan = doc_plan_dict()
    plan["todo"] = ["2026 年各产品线实际完成金额", "2026年各产品线实际完成金额"] + [
        "去年同期签约金额", "销售编制人数", "渠道伙伴数量", "高校客户名单", "军校准入清单", "存储产品线价格表", "一体机成本价",
        "软件许可续费率", "培训课时单价", "运维人员数量", "季度回款计划", "应收账款账龄", "市场活动预算", "差旅费用标准",
        "上一年度客户流失率", "竞争对手报价", "国产化认证证书编号", "试用期转正人数", "渠道返点比例", "客户满意度得分"]
    plan["sections"][1]["todo"] = ["经费预算"]
    sections, issues = [], []
    for i in range(1, 7):
        sections += written_part(_part(i))["sections"]
    doc = D.assemble_doc(plan, sections, issues, "pdf")
    assert doc["kind"] == "pdf" and doc["pdf"] is True and doc["style"] == "plan" and doc["toc"] is True
    assert doc["todo"][0] == "2026 年各产品线实际完成金额" and "2026年各产品线实际完成金额" not in doc["todo"]
    assert issues == [f"{FIXED}待填清单有 1 条与别的条目是同一件事，已合并（留写得全的）：2026年各产品线实际完成金额",
                      f"{FIXED}待填清单去重后还有 22 条，封顶 {S.TODO_CAP_DOC} 条，已截掉 2 条"]
    assert len(doc["todo"]) == S.TODO_CAP_DOC and "经费预算" not in doc["todo"]       # 22 条封顶 20：排在最后的两条被截
    assert [s["heading"] for s in doc["sections"]][:4] == ["现状盘点", "人员现状", "岗位职责", "经费保障"]
    assert "blocks" in doc["sections"][0] and "points" not in doc["sections"][0] and doc["meta"]["date"] == "2026 年 12 月"
    bare = D.assemble_doc({"title": "无日期"}, sections, [], "docx")
    assert bare["pdf"] is False and bare["meta"]["date"] and bare["style"] == "report" and bare["toc"] is True
    obj, iss = S.coerce_doc(bare)
    assert obj is not None and not rework_issues(iss) and S.DocSpec.model_validate(S.doc_spec_dict(obj))


# ============================ 审校 ============================

def test_review_doc_passes_a_good_document_and_flags_a_bad_one():
    rep = review_doc(doc_dict())
    assert rep.passed is True and (rep.sections, rep.headings, rep.words, rep.tables, rep.callouts, rep.kpis) == (6, 9, WORDS, 1, 1, 1)
    assert rep.part_chars[:2] == ["一、现状盘点 603 字（目标 650）", "二、目标设定 353 字（目标 350）"]
    assert rep.off_target == [] and rep.duplicate_titles == [] and rep.empty_sections == []
    assert all(line.startswith("[达标]") for line in rep.score_hints[:4]) and "重复标题 0 组" in rep.score_hints[3]
    assert "数字写法不一致 0 处（只记录）" in rep.score_hints[4]

    bad = doc_dict(top=3)                                               # 一级标题 3 个（审校线 4–12）
    bad["sections"][2]["heading"] = "现状盘点"                          # 重复标题（与第一个一级标题重名）
    bad["sections"][0]["target_chars"] = 100                            # 字数与目标差得远
    bad["sections"][4]["target_chars"] = 150
    bad["sections"][5]["target_chars"] = 3000
    bad["sections"][2]["blocks"] = []                                   # 下同级的标题却留空
    bad["sections"][3]["blocks"] = [{"type": "para", "text": "全年签约 3,000 万元，其中软件 3000万元。实际完成额（待填），留空处：____。"}]
    bad["sections"][4]["blocks"] = paras(7)                             # 没有表
    rep = review_doc(bad, issues=[f"{FIXED}第3行有 5 格，列数是 3，多出的已去掉", f"{FIXED}别的事"])
    assert rep.passed is False and (rep.sections, rep.headings, rep.tables, rep.callouts, rep.kpis) == (3, 6, 0, 0, 0)
    assert rep.duplicate_titles == [["现状盘点", ["一、现状盘点", "1. 现状盘点"]]] and rep.empty_sections == ["1. 现状盘点"]
    assert len(rep.off_target) == 3 and rep.off_target[0] == "一、现状盘点：504 字，目标 100（差 404%）"
    assert rep.off_target[1].startswith("二、目标设定：357 字，目标 150") and rep.off_target[2].startswith("三、重点举措：357 字，目标 3000")
    assert rep.table_rows_fixed == 1 and rep.placeholders == 1 and rep.blank_placeholders == 1
    assert len(rep.number_inconsistencies) == 1 and "3000万" in rep.number_inconsistencies[0] and "3,000万" in rep.number_inconsistencies[0]
    hints = rep.score_hints
    assert hints[0].startswith("[未达标] 标题 6 个（一级 3 / 二级 2 / 三级 1；") and hints[1].startswith("[提示] 正文")
    assert hints[2].startswith("[提示] 与字数目标相差超过 30% 的部分：") and hints[3].startswith("[未达标] 表格 0 张")
    assert "已自动修 1 处" in hints[3] and hints[4].startswith("[提示] 重复标题 1 组、没有内容的标题 1 个")
    assert hints[5].startswith("[提示] 数字写法不一致 1 处") and "残留空占位 1 处" in hints[6]
    assert DocReview().as_dict()["passed"] is False


# ============================ build：端到端 ============================

class DocRouter(Fake):
    """按提示词分流：规划 → 规划 JSON（修复轮也是它）；撰写 → 按规划里那一部分的标题生成成稿。
    thin_once：每个部分首轮只给一小段（太薄），修复轮给足；answer(part, fixing) 可自定义输出。"""

    def __init__(self, plan, delay=0.03, thin_once=False):
        super().__init__(handler=self.route)
        self.plan, self.delay, self.thin_once, self.thinned = plan, delay, thin_once, set()
        self.on_write = self.answer = None

    async def route(self, messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system == P.DOC_PLAN_SYSTEM:
            self.calls[-1]["stage"] = "planfix" if "你上一稿规划没有通过平台校验" in user else "plan"
            return J(self.plan)
        assert system == P.WRITE_DOC_SYSTEM, system[:40]
        m = re.search(r"【这一部分】第 (\d+) / (\d+) 部分：", user)
        idx = int(m.group(1))
        fixing = "【问题】" in user
        self.calls[-1]["stage"] = f"write{idx}" + ("fix" if fixing else "")
        self.live += 1
        self.max_live = max(self.max_live, self.live)
        try:
            if self.on_write is not None:
                self.on_write()
            await asyncio.sleep(self.delay)
        finally:
            self.live -= 1
        part = D.parts_of(self.plan, "需求")[idx - 1]
        if self.answer is not None:
            return J(self.answer(part, fixing))
        thin = False
        if self.thin_once and idx not in self.thinned:
            self.thinned.add(idx)
            thin = True
        return J(written_part(part, thin=thin))


def test_build_runs_plan_then_parallel_writes_then_review(monkeypatch):
    registry(monkeypatch, ("A", "B"))
    settings(monkeypatch, {"complex": "A", "fast": "B", "pipeline": True})
    router = DocRouter(doc_plan_dict(), delay=0.05)
    monkeypatch.setattr(llm_client, "complete", router)
    seen = []

    async def scenario():
        return await pipeline.build("帮我写一份2027年度销售规划方案，出Word给我", kind="word", username="u", pinned="B",
                                    progress=seen.append)
    res = run_async(scenario())
    assert [c["stage"] for c in router.calls] == ["plan"] + [f"write{i}" for i in range(1, 7)]
    assert 1 <= router.max_live <= 3 and res.stats["models"] == {"complex": "A", "fast": "B"}
    assert res.stats["stages"]["write"]["max_concurrency"] == router.max_live and res.stats["stages"]["write"]["calls"] == 6
    assert res.stats["stages"]["plan"]["calls"] == 1 and res.stats["stages"]["plan+write"]["seconds"] > 0
    kinds = [re.match(r"规划大纲|撰写第 (\d)/6 部分|审校", s).group(0).split("：")[0] for s in seen]
    assert kinds[0] == kinds[1] == "规划大纲" and seen[0] == "规划大纲（A）" and kinds[-1] == "审校"
    assert seen[1] == "规划大纲：6 个一级标题 / 9 个标题" and seen[2] == "撰写第 1/6 部分：现状盘点"
    assert [k for k in kinds if k.startswith("撰写第")] == [f"撰写第 {i}/6 部分" for i in range(1, 7)]
    assert res.spec["kind"] == "docx" and res.spec["pdf"] is False and S.DocSpec.model_validate(res.spec)
    assert res.review.passed is True and res.stats["passed"] is True
    assert (res.stats["words"], res.stats["sections"], res.stats["headings"], res.stats["tables"]) == (WORDS, 6, 9, 1)
    assert len(res.stats["parts"]) == 6 and res.stats["parts"][0]["chars"] == 603 and res.stats["total_seconds"] >= 0.1
    assert res.plan["title"] == "2027 年度销售规划" and res.spec["todo"] == ["2026 年各产品线实际完成金额"]
    assert res.issues == [] and res.stats["events"] == ["规划：6 个一级标题 / 9 个标题 / 目标 6000 字"]

    router = DocRouter(doc_plan_dict())
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("需求", kind="pdf", username="u"))
    assert res.spec["kind"] == "pdf" and res.spec["pdf"] is True and res.review.passed is True
    assert "PDF 文档" in router.calls[0]["user"] and '【kind】顶层 "kind" 写 "docx"、"pdf" 写 true。' in router.calls[0]["user"]


def test_build_rewrites_thin_parts_before_review(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    router = DocRouter(doc_plan_dict(), thin_once=True)
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("需求", kind="docx", username="u"))
    stages = [c["stage"] for c in router.calls]
    assert stages.count("plan") == 1 and sum(1 for s in stages if s.endswith("fix")) == 6      # 六个部分首轮都太薄：各重写一次
    assert res.review.passed is True and res.stats["words"] == WORDS
    assert sum("首轮正文偏薄" in s and "重写后已解决" in s for s in res.issues) == 6
    assert all(p["repair"] for p in res.stats["parts"]) and res.stats["stages"]["write"]["calls"] == 12


def test_build_carries_kept_sections_from_the_previous_spec_without_the_model(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    plan = doc_plan_dict()
    plan["sections"][0]["keep"] = "S1"                                   # 按意见重出：第一部分整节沿用上一版
    router = DocRouter(plan)
    monkeypatch.setattr(llm_client, "complete", router)
    previous = doc_dict()
    marker = "这一段是上一版原文，不该被重写。"
    previous["sections"][0]["blocks"][0]["text"] = marker
    g1 = S.top_groups(previous)[0]
    seen = []
    res = run_async(pipeline.build("第二部分再详细一点", kind="docx", username="u", previous=previous,
                                   feedback="第二部分再详细一点", progress=seen.append))
    assert [c["stage"] for c in router.calls] == ["plan"] + [f"write{i}" for i in range(2, 7)]     # 第一部分没调模型
    prompt = router.calls[0]["user"]
    assert f"【上一版规格】（S 序号 = 一级标题的序号，供下方 keep 引用）\n题目：{previous['title']}" in prompt
    assert f"S1（{g1['chars']} 字 / 目标 650）" in prompt and "一、现状盘点" in prompt and "（一）人员现状" in prompt
    assert "【用户意见】\n第二部分再详细一点" in prompt and "【重出规则】" in prompt
    assert not [s for s in seen if s.startswith("撰写第 1/")]              # 沿用的部分不报撰写进度
    first = res.spec["sections"][0]
    assert first["heading"] == "现状盘点" and first["blocks"][0]["text"] == marker and first["target_chars"] == 650
    assert [s["heading"] for s in res.spec["sections"]][:4] == ["现状盘点", "人员现状", "岗位职责", "经费保障"]
    assert any("第1部分「现状盘点」按意见重出时沿用上一版第 1 部分「现状盘点」整节" in s for s in res.issues)
    assert any("「现状盘点」整节沿用上一版，规划里多写的 3 个下级标题已去掉" in s for s in res.issues)
    assert res.stats["words"] == WORDS - 51 + len(marker) and len(res.stats["parts"]) == 6
    kept_stat = res.stats["parts"][0]
    assert (kept_stat["kept"], kept_stat["repair"], kept_stat["chars"], kept_stat["sections"]) == (True, False, GROUP_CHARS[0] - 51 + len(marker), 4)
    assert res.review.passed is True

    plan = doc_plan_dict()
    plan["sections"][0]["keep"] = "S9"                                   # 对不上上一版：这一部分照常重写
    router = DocRouter(plan)
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("再出一版", kind="docx", username="u", previous=previous, feedback="再出一版"))
    assert [c["stage"] for c in router.calls][1] == "write1" and any("keep=「S9」对不上上一版，第1部分改为重写" in s for s in res.issues)
    assert res.spec["sections"][0]["blocks"][0]["text"] != marker and res.stats["words"] == WORDS


def test_build_fixes_an_unusable_block_in_the_same_rewrite_round(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    router = DocRouter(doc_plan_dict())
    router.answer = lambda part, fixing: (written_part(part) if fixing else ONE_CARD) if part["index"] == 1 else written_part(part)
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("需求", kind="docx", username="u"))
    assert [c["stage"] for c in router.calls if c["stage"].endswith("fix")] == ["write1fix"]
    assert res.spec["sections"][3]["blocks"][1] == {"type": "kpi", "items": KPI} and res.review.kpis == 1
    assert res.issues == [f"{FIXED}第1部分首轮1 个内容块不能用，重写后已解决（603 字）"]


def test_build_failures_raise_docgen_error_with_the_stage_and_the_calls_spent(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch, {"complex": "", "fast": "", "pipeline": False})

    async def off():
        with pytest.raises(DocgenError, match="已关闭") as e:
            await pipeline.build("需求", kind="docx", username="u")
        assert e.value.stage == "config" and "演示流水线" in e.value.reason
    run_async(off())
    settings(monkeypatch)
    fake = Fake(["不是 JSON"] * 3)
    monkeypatch.setattr(llm_client, "complete", fake)

    async def parse():
        with pytest.raises(DocgenError) as e:
            await pipeline.build("需求", kind="pdf", username="u")
        assert e.value.stage == "plan" and len(e.value.stats["calls"]) == 3
        with pytest.raises(ValueError, match="不认识的产物类型「rtf」"):
            await pipeline.build("需求", kind="rtf", username="u")     # 调用方（对话流）据此回退单次生成
    run_async(parse())
    assert fake.n == 3

    def boom(*a, **k):
        raise RuntimeError("流水线自己的 bug")
    real_plan_doc = D.plan_doc
    monkeypatch.setattr(D, "plan_doc", boom)

    async def internal():
        with pytest.raises(DocgenError, match="流水线异常：RuntimeError: 流水线自己的 bug") as e:
            await pipeline.build("需求", kind="docx", username="u")
        assert e.value.stage == "internal" and isinstance(e.value.__cause__, RuntimeError) and e.value.stats["calls"] == []
    run_async(internal())
    monkeypatch.setattr(D, "plan_doc", real_plan_doc)
    router = DocRouter(doc_plan_dict())
    monkeypatch.setattr(llm_client, "complete", router)
    monkeypatch.setattr(D, "assemble_doc", boom)

    async def internal_late():
        with pytest.raises(DocgenError, match="流水线异常") as e:
            await pipeline.build("需求", kind="docx", username="u")
        assert e.value.stage == "internal" and len(e.value.stats["calls"]) == 7    # 已经花掉的 7 次调用带出来
    run_async(internal_late())


def test_build_drops_only_the_block_the_strict_model_rejects_at_the_last_check(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    router = DocRouter(doc_plan_dict())
    monkeypatch.setattr(llm_client, "complete", router)
    real_coerce = D.coerce_doc
    seen = []

    def leaky(raw, **kw):                                   # 模拟「校修器放过了、严格模型不收」的一个块（按契约不该有）
        obj, iss = real_coerce(raw, **kw)
        if not kw and not seen:
            seen.append(1)
            return None, iss + [f"{REWORK}sections.5.blocks.0.text：String should have at least 1 character"]
        return obj, iss
    monkeypatch.setattr(D, "coerce_doc", leaky)
    res = run_async(pipeline.build("需求", kind="docx", username="u"))
    assert len(res.spec["sections"][5]["blocks"]) == 6 and len(res.spec["sections"][4]["blocks"]) == 7 and res.review.passed is True
    assert res.issues == [f"{FIXED}最后一道校验没过的 1 个内容块没有进成稿：第6个标题「重点举措」第1块（String should have at least 1 character）"]
    assert res.stats["events"][-1] == "最后一道校验没过：去掉 1 个内容块后再校一次" and res.stats["words"] == WORDS - 51

    seen.clear()

    def leaky_top(raw, **kw):                               # 错不在内容块这一级（标题数不够）：救不了，照常报错
        obj, iss = real_coerce(raw, **kw)
        if not kw and not seen:
            seen.append(1)
            return None, iss + [f"{REWORK}sections：List should have at least 2 items after validation, not 1"]
        return obj, iss
    monkeypatch.setattr(D, "coerce_doc", leaky_top)

    async def unsalvageable():
        with pytest.raises(DocgenError, match="成稿规格未通过校验：sections：List should have at least 2 items") as e:
            await pipeline.build("需求", kind="docx", username="u")
        assert e.value.stage == "assemble" and len(e.value.stats["calls"]) == 7
    run_async(unsalvageable())


def test_cancel_stops_before_spending_and_cuts_in_flight_writes(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    router = DocRouter(doc_plan_dict(), delay=0.2)
    monkeypatch.setattr(llm_client, "complete", router)
    seen = []

    async def prog(text: str) -> None:
        seen.append(text)

    async def scenario():
        ev = asyncio.Event()
        ev.set()
        with pytest.raises(asyncio.CancelledError):
            await pipeline.build("需求", kind="docx", username="u", progress=prog, cancel=ev)
        assert seen == [] and router.n == 0                              # 开工前就取消：不调模型
        ev2 = asyncio.Event()
        router.on_write = ev2.set
        with pytest.raises(asyncio.CancelledError):
            await pipeline.build("需求", kind="docx", username="u", progress=prog, cancel=ev2)
        assert seen[-1].startswith("撰写第") and router.live == 0         # 在途的撰写被掐断，没有留悬挂
        assert 1 <= router.n <= 4 and not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    run_async(scenario())


def test_build_survives_a_review_crash(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    router = DocRouter(doc_plan_dict())
    monkeypatch.setattr(llm_client, "complete", router)

    def boom(*a, **k):
        raise RuntimeError("审校炸了")
    monkeypatch.setattr(D, "review_doc", boom)
    res = run_async(pipeline.build("需求", kind="docx", username="u"))
    assert isinstance(res.review, DocReview) and res.review.passed is False and res.stats["passed"] is False
    assert (res.review.words, res.review.sections, res.review.tables, res.review.kpis, res.review.part_chars) == (WORDS, 6, 1, 1, [])
    assert res.review.score_hints == ["[提示] 审校没有跑完，下面只是规格统计", f"正文 {WORDS} 字 · 一级标题 6 个 · 表格 1 张"]
    assert res.stats["events"][-1] == "审校没有跑完（成稿不受影响）：RuntimeError: 审校炸了" and res.spec["kind"] == "docx"
