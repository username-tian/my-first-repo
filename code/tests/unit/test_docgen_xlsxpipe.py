# -*- coding: utf-8 -*-
"""表格出稿流水线（hanhai_server/docgen/xlsxpipe.py + schema_xlsx.py + formulas.py + review_xlsx.py，D159 三 · R3）的单元测试。

覆盖：工作表名 / 列键 / 数字格式 / 数字单元格的规范化；行数据的各种写法与数字解析；规划与成稿规格的校修（自动修与回炉）、
沿用上一版的表可以不写列；公式占位符换算、小算式器（合计 / 同比 / IF / 循环引用 / 检算不了）；套公式（本表与跨表占位符）；
审校 review_xlsx；plan_xlsx 修复；write_sheet 重填与沿用；pipeline.build(kind="xlsx") 端到端（进度 / 并发 / 公式修正轮 /
修正失败照常出稿 / 沿用 / 取消 / 失败回退 / 检算崩溃不丢成稿）。
模型调用全部用假函数替换 llm_client.complete，不触网、不触库。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docgen_xlsxpipe.py -p no:cacheprovider -q -W ignore
"""
import asyncio
import re

import pydantic
import pytest
from conftest import run_async
from docgen_samples import LINES, xlsx_dict, xlsx_plan_dict, xlsx_rows_plan
from hanhai_server import llm_client
from hanhai_server.docgen import formulas as fm
from hanhai_server.docgen import pipeline, prompts_doc as P
from hanhai_server.docgen import schema_xlsx as X
from hanhai_server.docgen import xlsxpipe as Xp
from hanhai_server.docgen.errors import DocgenError
from hanhai_server.docgen.jsoncall import new_stats
from hanhai_server.docgen.review_xlsx import XlsxReview, review_xlsx
from hanhai_server.docgen.schema import FIXED_PREFIX as FIXED
from hanhai_server.docgen.schema import REWORK_PREFIX as REWORK, rework_issues
from test_docgen_pipeline import CHAIN, Fake, J, registry, settings

PLAN = xlsx_plan_dict()
COLS1 = PLAN["sheets"][0]["columns"]                    # line / q1 / q2 / total
SHARE_TPL = "='目标分解'!D{row}/{total:目标分解.total}"
BAD_SHARE_TPL = "={total:目标分解.total}/{col:q1}{row}"   # 引用了本表没有的列 q1：占位符换不掉
TEXT_PROBLEM = "数字列里放了文字（数字列只能填数字；实在没有依据的格子不要写这个键，并写进 todo）"


def _sheet(i):
    return xlsx_plan_dict()["sheets"][i - 1]


def _fill(monkeypatch, sheet_plan, drafts, index=1):
    """write_sheet 的一次过程：drafts 依次是每次调用的模型输出（替换 llm_client.complete）→ (行, 待填, issues, stats, 假模型)。"""
    fake = Fake([J(d) for d in drafts])
    monkeypatch.setattr(llm_client, "complete", fake)
    stats = new_stats()

    async def go():
        return await Xp.write_sheet(sheet_plan, book_title="全书", brief="需求", index=index, total=3, chain_fast=CHAIN, stats=stats)
    rows, todo, issues = run_async(go())
    return rows, todo, issues, stats, fake


def _design(plan, answers):
    """像 run() 那样把规划与填表结果拼成待套公式的各表：answers = [(行, 待填), …]。"""
    sheets, formulas_by = [], {}
    for sp, (rows, _todo) in zip(plan["sheets"], answers):
        sh = {"name": sp["name"], "purpose": sp["purpose"], "columns": sp["columns"], "rows": rows, "totals": sp["totals"], "note": ""}
        if sp.get("chart"):
            sh["chart"] = sp["chart"]
        sheets.append(sh)
        if sp.get("formulas"):
            formulas_by[sh["name"]] = dict(sp["formulas"])
    return sheets, formulas_by


ANSWERS = [(xlsx_rows_plan(1)["rows"], []), (xlsx_rows_plan(2)["rows"], xlsx_rows_plan(2)["todo"])]

# ============================ 规范化小件 ============================


def test_sheet_names_keys_formats_and_number_cells_are_normalised():
    assert X.clean_sheet_name("目标/分解:2027", set()) == ("目标分解2027", "")
    assert X.clean_sheet_name("目标 分解", {"目标 分解"}) == ("目标 分解_2", "工作表名与前面的表重名，已改为 目标 分解_2")
    assert X.clean_sheet_name("", set()) == ("表1", "工作表名为空") and X.clean_sheet_name("  ", {"表1"})[0] == "表2"
    assert X.clean_sheet_name("History", set()) == ("History表", "History 是 Excel 保留名，已改名")
    name, note = X.clean_sheet_name("很" * 40, set())
    assert len(name) == 31 and note == "工作表名超过 31 字，已截短"
    assert X.clean_key("Q1 目标", 1, []) == ("Q1___", False) and X.clean_key("", 2, []) == ("c2", True)
    assert X.clean_key("1q", 3, []) == ("c1q", False) and X.clean_key("q1", 4, ["q1"]) == ("q1_2", False)
    assert X.clean_key("x" * 30, 5, [])[0] == "x" * 24 and X.clean_key("中文", 6, [])[1] is False
    assert X.check_fmt("") == (X.DEFAULT_FMT, True) and X.check_fmt("0.0%") == ("0.0%", True)
    assert X.check_fmt("#,##0;[Red]-#,##0") == ("#,##0;[Red]-#,##0", True) and X.check_fmt("###") == ("###", True)
    assert X.check_fmt("0.0;;;") == (X.DEFAULT_FMT, False) and X.check_fmt("[red") == (X.DEFAULT_FMT, False)
    assert X.check_fmt("#,##0_") == (X.DEFAULT_FMT, False) and X.check_fmt("#,##0_x") == ("#,##0_x", True)
    assert X.check_fmt("x" * 41) == (X.DEFAULT_FMT, False)
    assert X.number_value(1200) == (1200, "") and X.number_value("1,200") == (1200, "") and X.number_value("１２００") == (1200, "")
    assert X.number_value("-3.5") == (-3.5, "") and X.number_value(True) == (1, "")
    assert X.number_value("12%", "") == (0.12, "带 % 的写法已按小数录入") and X.number_value("12%", "占比 %") == (0.12, "")
    assert X.number_value("300 万", "Q1 目标（万元）") == (300, "带「万 / 亿」的写法已按列标题的单位换算")
    assert X.number_value("1.2 亿", "金额（万元）") == (12000, "带「万 / 亿」的写法已按列标题的单位换算")
    assert X.number_value("2 亿", "金额（亿元）") == (2, "带「万 / 亿」的写法已按列标题的单位换算")
    assert X.number_value("300 万", "") == (3000000, "带「万 / 亿」的写法已按列标题的单位换算")
    assert X.number_value("约 500", "") == (500, "") and X.number_value("500万元", "金额（万元）") == (500, "带「万 / 亿」的写法已按列标题的单位换算")
    assert X.number_value("500", "金额（万元）") == (500, "")
    for empty in ("—", "-", "（待填）", "待填", "暂无", "无", "N/A", "", None):
        assert X.number_value(empty, "") == (None, ""), empty                       # 空值词：留空
    assert X.number_value("视情况", "") == (None, "不是数字「视情况」") and X.number_value("1,800 万（待填）", "")[1].startswith("不是数字")


def test_coerce_rows_accepts_every_row_shape_and_parses_numbers():
    fx = X._Fx()
    raw = [
        {"line": "一体机", "q1": "1,200", "q2": 1500},                              # 键 = 列键；千分位
        {"产品线": "软件", "Q1 目标（万元）": "300 万", "Q2 目标（万元）": "—"},         # 键 = 列名；按列标题单位换算；空值词留空
        ["服务", 300, "12%"],                                                       # 数组按位置；百分数
        {"A": "培训", "B": "约 400", "C": "５００"},                                  # 列字母；全角数字
        {"1": "运维", "2": 500, "3": 600},                                           # 位置序号
        {"cells": ["渠道", "１００", "200"]},                                         # cells 包一层
        {"line": "其他", "q1": "视情况", "q2": 1, "备注": "多余"},                    # 数字列里的文字保留；多出的键去掉
        "不是对象", ["", None, None], {"line": "只有名称", "q1": "（待填）"},
        {"line": "测试", "q1": "=B3*2"},                                            # 公式原样保留
    ]
    rows = X.coerce_rows(raw, COLS1, "第1张表.rows", fx)
    assert rows == [
        {"line": "一体机", "q1": 1200, "q2": 1500}, {"line": "软件", "q1": 300},
        {"line": "服务", "q1": 300, "q2": 0.12}, {"line": "培训", "q1": 400, "q2": 500},
        {"line": "运维", "q1": 500, "q2": 600}, {"line": "渠道", "q1": 100, "q2": 200},
        {"line": "其他", "q1": "视情况", "q2": 1}, {"line": "只有名称"}, {"line": "测试", "q1": "=B3*2"}]
    assert [s.replace(FIXED, "") for s in fx.issues if s.startswith(FIXED)] == [
        "第1张表.rows第2行的「Q1 目标（万元）」带「万 / 亿」的写法已按列标题的单位换算",
        "第1张表.rows第3行的「Q2 目标（万元）」带 % 的写法已按小数录入",
        "第1张表.rows第7行的键「备注」不是本表的列，已去掉",
        "第1张表.rows第7行的「Q1 目标（万元）」是文字「视情况」，数字列里保留了文字"]
    assert [s for s in fx.issues if s.startswith(REWORK)] == [f"{REWORK}第1张表.rows第8行不是对象（收到 str）"]
    fx = X._Fx()
    assert X.coerce_rows("一堆文字", COLS1, "r", fx) == [] and fx.issues == [f"{REWORK}r不是数组（收到 str）"]
    assert X.coerce_rows(None, COLS1, "r", fx) == [] and X.coerce_rows("", COLS1, "r", fx) == []
    assert X.coerce_rows({"一体机": {"q1": 1, "q2": 2}, "软件": {"q1": 3, "q2": 4}}, COLS1, "r", fx) == [
        {"q1": 1, "q2": 2}, {"q1": 3, "q2": 4}] and fx.issues[-1] == f"{FIXED}r是对象，已按字段顺序转成数组"
    big = X.coerce_rows([{"line": f"行{k}", "q1": k} for k in range(85)], COLS1, "r", fx)
    assert len(big) == 80 and fx.issues[-1] == f"{FIXED}r有 85 行，超过上限 80，已截掉 5 行"
    assert Xp._rows_of({"data": [{"line": "甲"}], "todo": ["缺一个数"]}) == ([{"line": "甲"}], ["缺一个数"])
    assert Xp._rows_of([{"line": "乙"}]) == ([{"line": "乙"}], []) and Xp._rows_of({"rows": "不行"}) == ([], [])


# ============================ 规划与成稿规格 ============================


def test_coerce_xlsx_plan_fixes_what_it_can_and_flags_what_it_cannot():
    plan = xlsx_plan_dict()
    plan["sheets"] = [
        {**plan["sheets"][0], "name": "目标/分解:2027",
         "columns": ["产品线", {"key": "q1", "title": "Q1 目标（万元）", "type": "number"},
                     {"key": "q2", "title": "Q2 目标（万元）", "type": "float", "fmt": "0.0;;;"},
                     {"title": "合计（万元）", "type": "金额"}],
         "formulas": [{"col": "合计（万元）", "formula": "=SUM({col:q1}{row}:{col:q2}{row})"}, {"key": "nope", "formula": "=1"}],
         "totals": [{"label": "合计", "sum": ["Q1 目标（万元）", "q2", "不在的列"]}],
         "chart": {"type": "柱状", "title": "各产品线全年目标", "categories": "产品线", "series": "合计（万元）", "anchor": "H 3!"}},
        {**plan["sheets"][1], "name": "目标分解2027",
         "chart": {"type": "pie", "title": "占比", "categories": "没有这列", "series": ["share"]}},
        {"name": "别的表", "row_spec": "沿用上一版", "points": ["沿用上一版"], "todo": [], "keep": "占比"},   # 沿用上一版：不写列也合法
        {"name": "只有一列", "columns": ["产品线"], "row_spec": "x", "points": ["〔用户〕事实"]},
    ]
    obj, issues = X.coerce_xlsx_plan(plan)
    assert isinstance(obj, X.XlsxPlan) and [x.replace(REWORK, "") for x in rework_issues(issues)] == ["第4张表只有 1 列，少于下限 2"]
    assert [x.replace(FIXED, "") for x in issues if x.startswith(FIXED)] == [
        "第1张表第1列没给列键，已按 c1",
        "第1张表第3列的数字格式「0.0;;;」不合规，已回默认 #,##0.##",
        "第1张表第4列没给列键，已按 c4",
        "第1张表的行公式列「nope」不是本表的列，已去掉",
        "第2张表：工作表名与前面的表重名，已改为 目标分解2027_2",
        "第2张表.chart的分类列或数据列不是本表的列，已去掉图表"]
    s = X.xlsx_spec_dict(obj)["sheets"]
    assert [x["name"] for x in s] == ["目标分解2027", "目标分解2027_2", "别的表"]
    assert [(c["key"], c["type"], c["fmt"]) for c in s[0]["columns"]] == [
        ("c1", "text", ""), ("q1", "number", "#,##0.##"), ("q2", "number", "#,##0.##"), ("c4", "number", "#,##0.##")]
    assert s[0]["formulas"] == {"c4": "=SUM({col:q1}{row}:{col:q2}{row})"} and s[0]["totals"] == [{"label": "合计", "sum": ["q1", "q2"], "cells": {}}]
    assert s[0]["chart"] == {"type": "bar", "title": "各产品线全年目标", "categories": "c1", "series": ["c4"], "anchor": "H3"}
    assert s[0]["row_spec"] == "5 条产品线各一行" and s[0]["points"][0] == "〔用户〕一体机 Q1 100 万" and s[0]["note"] == "口径：签约额，含税"
    assert s[1]["chart"] is None and s[1]["name"] == "目标分解2027_2"
    assert s[2]["columns"] == [] and s[2]["keep"] == "占比" and list(s[2])[-2:] == ["todo", "keep"]
    assert X.XlsxPlan.model_validate(X.xlsx_spec_dict(obj))                  # 修完之后严格合法（含只写 keep 的那张表）
    bare = X.coerce_xlsx_plan({"title": "甲", "sheets": [{"name": "沿用", "keep": "上一版那张表"}]})   # 没有列也没有 keep：回炉；有 keep：合法
    assert bare[1] == [] and bare[0].sheets[0].keep == "上一版那张表" and bare[0].sheets[0].columns == []
    no_cols = X.coerce_xlsx_plan({"title": "甲", "sheets": [{"name": "没有列", "row_spec": "x"}]})[1]   # 没给列也没写 keep：回炉
    assert no_cols[0] == f"{REWORK}第1张表缺少列定义（columns）" and no_cols == rework_issues(no_cols)
    with pytest.raises(pydantic.ValidationError):                             # 严格模型自己拦：没写 keep 却没有列
        X.SheetPlan.model_validate({"name": "甲", "columns": [], "row_spec": "x"})
    bad = xlsx_plan_dict()
    bad.update(title="", sheets="两张表")
    _o, iss = X.coerce_xlsx_plan(bad)
    assert {f"{REWORK}缺少工作表列表（sheets）", f"{REWORK}title缺失（必填）"} <= set(rework_issues(iss))
    many = xlsx_plan_dict()
    many["sheets"] = [{**plan, "name": f"表{k}"} for k, plan in enumerate(xlsx_plan_dict()["sheets"] * 5, 1)]
    _o, iss = X.coerce_xlsx_plan(many)
    assert len(_o.sheets) == 8 and any("工作表有 10 张，超过上限 8，已截掉 2 张" in s for s in iss)


def test_final_workbook_spec_is_strictly_valid_ordered_and_counted():
    obj, issues = X.coerce_xlsx(xlsx_dict())
    assert isinstance(obj, X.XlsxSpec) and issues == []
    d = X.xlsx_spec_dict(obj)
    assert X.XlsxSpec.model_validate(d) and list(d) == ["version", "kind", "title", "subtitle", "meta", "assumptions", "sheets", "todo", "sources"]
    assert list(d["sheets"][0]) == ["name", "purpose", "columns", "rows", "totals", "chart", "note"]
    assert list(d["sheets"][0]["columns"][0]) == ["key", "title", "type", "fmt", "width"]
    assert X.xlsx_stats(d) == {"sheets": 2, "rows": 10, "formulas": 14, "charts": 1, "numbers": 10, "totals_rows": 2, "columns": 6}
    raw = xlsx_dict()
    raw["sheets"][1]["name"] = "目标分解"                             # 与第一张重名
    raw["sheets"][0]["rows"] = [{"line": f"行{k}", "q1": k, "多余": 1} for k in range(85)]
    obj, issues = X.coerce_xlsx(raw)
    assert not rework_issues(issues) and obj.sheets[1].name == "目标分解_2" and len(obj.sheets[0].rows) == 80
    assert any("第2张表：工作表名与前面的表重名，已改为 目标分解_2" in s for s in issues)
    assert any("第1张表.rows有 85 行，超过上限 80，已截掉 5 行" in s for s in issues)
    assert sum("不是本表的列，已去掉" in s for s in issues) == 80 and "多余" not in obj.sheets[0].rows[0]
    assert X.XlsxSpec.model_validate(X.xlsx_spec_dict(obj))
    with pytest.raises(pydantic.ValidationError):                     # 严格模型自己拦：合计行引用了不存在的列、工作表名重复
        X.SheetSpec.model_validate({**xlsx_dict()["sheets"][0], "totals": [{"label": "合计", "sum": ["nope"]}]})
    with pytest.raises(pydantic.ValidationError):
        X.XlsxSpec.model_validate({**xlsx_dict(), "sheets": [xlsx_dict()["sheets"][0], xlsx_dict()["sheets"][0]]})


# ============================ 公式 ============================


def test_formula_placeholders_resolve_to_real_addresses():
    cols = {"line": 1, "q1": 2, "q2": 3, "total": 4}
    assert fm.resolve_formula("=SUM({col:q1}{row}:{col:q2}{row})+{col:total}{row}/{totalrow}*{first}{last}",
                              cols=cols, row=5, first=3, last=7, totals_row=8) == ("=SUM(B5:C5)+D5/8*37", [])
    assert fm.resolve_formula("{row}", cols=cols, row=4) == ("=4", [])
    assert fm.resolve_formula("={col:q9}{row} {bogus}", cols=cols, row=4) == ("={col:q9}4 {bogus}", ["{col:q9}", "{bogus}"])
    assert fm.resolve_formula("{row}+{totalrow}", cols=cols) == ("={row}+{totalrow}", ["{row}", "{totalrow}"])   # 没给行号 / 合计行：换不了
    book = fm.build_book(xlsx_dict())
    assert fm.resolve_formula("={col:share}{row}/{total:目标分解.total}+{sum:目标分解.q1}", cols={"line": 1, "share": 2}, row=3,
                              book=book) == ("=B3/'目标分解'!D8+SUM('目标分解'!B3:B7)", [])
    assert fm.resolve_formula("={total:没有的表.q1}", cols=cols, book=book) == ("={total:没有的表.q1}", ["{total:没有的表.q1}"])
    assert fm.col_letter(26) == "Z" and fm.col_letter(27) == "AA" and fm.col_index("AB") == 28 and fm.col_index("C") == 3
    assert fm.is_formula("=A1") and not fm.is_formula("A1") and not fm.is_formula("=") and not fm.is_formula(5)
    assert fm.parse_refs('=SUM(B3:C5)+\'目标分解\'!$D$8+占比!B3+"A1"+A1') == [
        (None, 2, 3, 3, 5), ("目标分解", 4, 8, None, None), ("占比", 2, 3, None, None), (None, 1, 1, None, None)]
    assert fm.parse_refs("={col:q1}{row}/{total:目标分解.total}") == []       # 没换掉的占位符不是单元格地址
    assert fm.check_formula("={col:q1}3+1", "S", book) == (["占位符 {col:q1} 没有换成单元格地址"], False)
    assert fm.build_book(xlsx_dict())["sheets"]["目标分解"]["totals_rows"] == [8]
    assert fm.build_book(xlsx_dict())["sheets"]["目标分解"]["cells"][(4, 8)] == "=SUM(D3:D7)"     # 合计行的 SUM 按版面约定现生成


def _calc_book():
    return fm.build_book({"sheets": [{"name": "S", "columns": [{"key": "a"}, {"key": "b"}, {"key": "c"}], "rows": [
        {"a": 1, "b": 2, "c": 3}, {"a": 4, "b": "", "c": 5}, {"a": 6, "c": 7}, {"a": "文字", "c": 9},
        {"a": 8, "b": 2, "c": '=IF(B7=0,"",B7*2)'}, {"a": 0, "b": 0, "c": '=IF(B8=0,"",B8+A8)'},
        {"a": 2, "c": "=A9*2^3+10%"}, {"a": 1, "c": "=C11"}, {"a": 1, "c": "=C10"}]}]})


def test_small_calculator_evaluates_common_formulas_and_names_what_is_wrong():
    book = _calc_book()
    assert fm.evaluate("=SUM(A3:C5)", "S", book) == (28.0, []) and fm.evaluate("=SUM(A3:C4)+COUNT(A3:A9)", "S", book) == (21.0, [])
    assert fm.evaluate("=A3*2^3", "S", book) == (8.0, []) and fm.evaluate("=A9*2^3+10%", "S", book) == (16.1, [])
    assert fm.evaluate("=ROUND(AVERAGE(A3:A5),1)", "S", book) == (3.7, []) and fm.evaluate("=MAX(A3:A5)-MIN(A3:A5)", "S", book) == (5.0, [])
    assert fm.evaluate('=IF(B7=0,"",B7*2)', "S", book) == (4.0, []) and fm.evaluate('=IF(A3>2,"大","小")', "S", book) == (None, [])
    assert fm.evaluate('=IF(B8=0,"",B8+A8)', "S", book) == (None, [])          # 结果是空串：算过了，没有毛病
    assert fm.evaluate('=IF(A6="文字",1,0)', "S", book) == (None, ["引用了文字单元格 A6：「文字」"])   # 拿文字格做比较：点名（宁可严）
    assert fm.evaluate('=IF(A6>1,1,0)', "S", book) == (None, ["引用了文字单元格 A6：「文字」"])
    assert fm.evaluate('=IF(C9>=16,1,0)+IF(C7=4,1,0)', "S", book) == (2.0, [])
    assert fm.evaluate("=C7+1", "S", book) == (5.0, [])
    assert fm.evaluate('=IF(A3=1,"x","y")+1', "S", book) == (None, ["检算不了（TypeError）"])   # 文字进了算式：检算不了，不算错（不崩）
    assert fm.evaluate("=A6+1", "S", book) == (None, ["引用了文字单元格 A6：「文字」"])
    assert fm.evaluate("=B4+1", "S", book) == (None, ["引用了空单元格 B4"])
    assert fm.evaluate("=1/0", "S", book) == (None, ["除数为 0"])
    assert fm.evaluate("=C10", "S", book)[1] == ["C10 里的公式有问题：C11 里的公式有问题：C10 循环引用"]   # 转一圈回到自己
    assert fm.evaluate("=C12", "S", book) == (None, ["引用 C12 超出「S」的表格范围"])
    assert fm.evaluate("=别的表!A1", "S", book) == (None, ["引用了不存在的工作表「别的表」"])
    assert fm.evaluate("=VLOOKUP(1,A3:B4,2)", "S", book) == (None, ["检算不了（不认识的名称 VLOOKUP）"])
    assert fm.evaluate("=(A3+B3", "S", book) == (None, ["括号不配对"]) and fm.evaluate("=A3+", "S", book) == (None, ["检算不了（公式不完整）"])
    assert fm.evaluate('=IF(B3=1,"未闭合)', "S", book) == (None, ["检算不了（字符串没有闭合）"])
    assert fm.evaluate("={col:q1}3+1", "S", book) == (None, ["占位符 {col:q1} 没有换成单元格地址"])
    assert fm.check_formula("=SUM(A3:C5)", "S", book) == ([], False)
    assert fm.check_formula("=VLOOKUP(1,A3:B4,2)", "S", book) == (["检算不了（不认识的名称 VLOOKUP）"], True)
    assert fm.check_formula("=A20+A20", "S", book) == (["引用 A20 超出「S」的表格范围（共 3 列、到第 11 行）"], False)
    assert fm.check_formula("=别的表!A1*2", "S", book) == (["引用了不存在的工作表「别的表」"], False)
    circular = fm.check_formula("=C10+C11", "S", book)[0]
    assert circular == ["C10 里的公式有问题：C11 里的公式有问题：C10 循环引用"]   # 算到第一处毛病就停，报那一处


def test_finalize_sheets_applies_row_formulas_and_resolves_cross_sheet_placeholders():
    sheets, formulas_by = _design(PLAN, ANSWERS)
    fin, issues = X.finalize_sheets(sheets, formulas_by)
    assert issues == [] and [s["rows"] for s in fin] == [s["rows"] for s in xlsx_dict()["sheets"]]
    assert fin[0]["rows"][0] == {"line": "一体机", "q1": 100, "q2": 120, "total": "=SUM(B3:C3)"}
    assert fin[1]["rows"][0] == {"line": "一体机", "share": "='目标分解'!D3/'目标分解'!D8"}
    assert sheets[0]["rows"][0] == {"line": "一体机", "q1": 100, "q2": 120}            # 不改传进来的行
    fin, issues = X.finalize_sheets(sheets, {"目标分解": {"total": "={col:nope}{row}+{sum:没有的表.q1}"}})
    assert fin[0]["rows"][0]["total"] == "={col:nope}3+{sum:没有的表.q1}" and len(issues) == 5
    assert issues[0] == f"{FIXED}「目标分解」第 3 行 total 列的公式有换不掉的占位符 {{col:nope}}，已原样保留"
    empty, fb = _design(PLAN, [([], []), (xlsx_rows_plan(2)["rows"], [])])
    fin, issues = X.finalize_sheets(empty, fb)
    assert fin[0]["totals"] == [] and issues[0] == f"{FIXED}「目标分解」没有数据行，合计行没有出"
    assert fin[1]["rows"][0]["share"] == "='目标分解'!D3/{total:目标分解.total}" and len(issues) == 6   # 没有合计行：跨表占位符换不掉，记下来
    assert issues[1] == f"{FIXED}「占比」第 3 行 share 列的公式有换不掉的占位符 {{total:目标分解.total}}，已原样保留"
    model_rows, by = _design(PLAN, [([{"line": "一体机", "q1": 100, "q2": 120, "total": 999}], []), ANSWERS[1]])
    fin, _issues = X.finalize_sheets(model_rows, by)
    assert fin[0]["rows"][0]["total"] == "=SUM(B3:C3)"                                # 模型自己填了公式列的值：平台套的公式为准
    own, _by = _design(PLAN, [([{"line": "一体机", "q1": "=B3*2", "q2": "={col:q2}{row}+1", "total": "{col:q2}{row}"}], []), ANSWERS[1]])
    fin, _issues = X.finalize_sheets(own, _by)
    assert fin[0]["rows"][0] == {"line": "一体机", "q1": "=B3*2", "q2": "=C3+1", "total": "=SUM(B3:C3)"}
    assert fin[0]["rows"][0]["q1"] == "=B3*2"                                  # 模型自己写的公式原样保留


def test_review_xlsx_passes_a_good_workbook_and_names_what_is_wrong():
    rep = review_xlsx(xlsx_dict())
    assert rep.passed is True and (rep.sheets, rep.rows, rep.columns, rep.formulas, rep.charts, rep.totals_rows) == (2, 10, 6, 14, 1, 2)
    assert rep.sheet_lines == ["目标分解：5 行 × 4 列，公式 8 个，合计 1 行，图表 1 张", "占比：5 行 × 2 列，公式 6 个，合计 1 行"]
    assert rep.formula_problems == [] and rep.no_totals == [] and rep.text_in_number == [] and rep.unverifiable == 0
    assert all(line.startswith("[达标]") for line in rep.score_hints) and rep.score_hints[-1] == "[达标] 自动修过：无；待填 1 条"
    bad = xlsx_dict(totals_everywhere=False)                           # 「占比」没有合计行
    bad["sheets"][0]["rows"][0]["q1"] = "视情况"                        # 数字列里的文字
    bad["sheets"][0]["rows"][1]["q2"] = "=B4/0"                         # 除数为 0（D4、D8 跟着有问题）
    bad["sheets"][0]["rows"][2]["total"] = '=IF(B5=0,"",B5+C5)'
    bad["sheets"][1]["rows"][0]["share"] = "='目标分解'!D3/'目标分解'!D99"    # 越出表格范围
    bad["sheets"][1]["rows"][1]["share"] = "=VLOOKUP(1,B3:B4,2)"             # 小算式器不认识：只计数
    for row in bad["sheets"][1]["rows"][2:]:
        row["share"] = 0.2                                                  # 其余行写死数字：不让它们跟着第一张表的问题扩散
    rep = review_xlsx(bad, issues=[f"{FIXED}第2张表：工作表名与前面的表重名，已改为 汇总_2", f"{FIXED}第1张表.rows第1行的键「备注」不是本表的列，已去掉"])
    assert rep.passed is False and rep.no_totals == ["占比"] and rep.unverifiable == 1 and rep.formulas == 11
    assert rep.text_in_number == ["目标分解 第 3 行「Q1 目标（万元）」：视情况"]
    assert "目标分解!C4（=B4/0）：除数为 0" in rep.formula_problems
    assert "目标分解!D4（=SUM(B4:C4)）：C4 里的公式有问题：除数为 0" in rep.formula_problems
    assert "目标分解!C8（=SUM(C3:C7)）：C4 里的公式有问题：除数为 0" in rep.formula_problems
    assert "目标分解!D8（=SUM(D3:D7)）：D4 里的公式有问题：C4 里的公式有问题：除数为 0" in rep.formula_problems   # 毛病沿引用链传上来
    assert "占比!B3（='目标分解'!D3/'目标分解'!D99）：引用 D99 超出「目标分解」的表格范围（共 4 列、到第 8 行）" in rep.formula_problems
    assert len(rep.formula_problems) == 5 and (rep.name_fixes, rep.row_fixes) == (1, 1)   # 检算不了的那个只计数，不算问题
    assert rep.score_hints[1] == "[未达标] 合计行 1 行；缺合计行的表：占比"
    assert rep.score_hints[2] == "[未达标] 公式 11 个，有问题 5 处（另有 1 个用了检算器不支持的写法，未核对）"
    assert rep.score_hints[4] == "[未达标] 数字列里的文字 1 处：目标分解 第 3 行「Q1 目标（万元）」：视情况"
    assert rep.score_hints[5] == "[达标] 自动修过：工作表名 1 处、行数据 1 处；待填 1 条"
    assert XlsxReview().as_dict()["passed"] is False


# ============================ 规划 / 填表 ============================


def test_plan_xlsx_repairs_a_rejected_design_once_then_raises(monkeypatch):
    fake = Fake([J(xlsx_plan_dict())])
    monkeypatch.setattr(llm_client, "complete", fake)
    st = new_stats()
    got, issues = run_async(Xp.plan_xlsx("按产品线做一张销售目标表", chain_complex=CHAIN, stats=st,
                                         attach_text="附件：去年完成 1,200 万"))
    assert got["sheets"][0]["formulas"] == {"total": "=SUM({col:q1}{row}:{col:q2}{row})"} and issues == []
    assert [c["stage"] for c in st["calls"]] == ["规划"] and fake.calls[0]["max_tokens"] == Xp.PLAN_MAX_TOKENS
    assert fake.calls[0]["system"] == P.XLSX_PLAN_SYSTEM
    user = fake.calls[0]["user"]
    assert "【任务】把下面的需求设计成一个 Excel 工作簿" in user and "{total:表名.列键}" in user and "【骨架】" in user
    assert "【附件文字】" in user and "去年完成 1,200 万" in user and "【上一版规格】" not in user and "【重出规则】" not in user
    bad = xlsx_plan_dict()
    bad["sheets"][0]["columns"] = ["产品线"]                              # 只有一列：回炉
    fake = Fake([J(bad), J({"plan": xlsx_plan_dict()})])                  # 修复轮；模型把规划包在 plan 里也认
    monkeypatch.setattr(llm_client, "complete", fake)
    got, issues = run_async(Xp.plan_xlsx("需求", chain_complex=CHAIN, stats=new_stats()))
    assert issues == [f"{FIXED}第一稿规划有 1 条需回炉，已按错误清单重做"] and len(got["sheets"]) == 2
    assert fake.calls[1]["system"] == P.XLSX_PLAN_SYSTEM
    assert "你上一稿工作簿设计没有通过平台校验" in fake.calls[1]["user"]
    assert "【错误清单】\n- 需回炉：第1张表只有 1 列，少于下限 2" in fake.calls[1]["user"] and "【原始要求】" in fake.calls[1]["user"]
    monkeypatch.setattr(llm_client, "complete", Fake([J(bad), J(bad)]))
    with pytest.raises(DocgenError, match="规划未通过校验：第1张表只有 1 列") as e:
        run_async(Xp.plan_xlsx("需求", chain_complex=CHAIN, stats=new_stats()))
    assert e.value.stage == "plan" and [c["stage"] for c in e.value.stats["calls"]] == ["规划", "规划修复"]
    fake = Fake(["不是 JSON"] * 3)
    monkeypatch.setattr(llm_client, "complete", fake)
    with pytest.raises(DocgenError, match="模型三次都没有返回可解析的 JSON") as e:
        run_async(Xp.plan_xlsx("需求", chain_complex=CHAIN, stats=new_stats()))
    assert e.value.stage == "plan" and fake.n == 3
    with pytest.raises(DocgenError, match="没有可用的模型端点"):
        run_async(Xp.plan_xlsx("需求", chain_complex=[], stats=new_stats()))


def test_write_sheet_uses_a_good_first_draft_and_tells_the_model_what_not_to_fill(monkeypatch):
    rows, todo, issues, st, fake = _fill(monkeypatch, _sheet(1), [xlsx_rows_plan(1)])
    assert rows == xlsx_rows_plan(1)["rows"] and todo == [] and issues == []
    assert st["sheets"] == [{"index": 1, "name": "目标分解", "rows": 5, "kept": False, "repair": False, "todo": 0}]
    user = fake.calls[0]["user"]
    assert fake.calls[0]["max_tokens"] == Xp.WRITE_MAX_TOKENS and fake.calls[0]["system"] == P.WRITE_XLSX_SYSTEM
    assert "【工作簿】《全书》（第 1 / 3 张表）" in user and "【要有哪些行】\n5 条产品线各一行" in user
    assert "- total：合计（万元）（【公式列，不用填】，显示格式 #,##0）" in user and "- q1：Q1 目标（万元）（数字，显示格式 #,##0）" in user
    assert "【合计行】由平台生成，不要写进 rows：合计（对 q1、q2、total 求和）" in user and "【用户需求】\n需求" in user
    rows, todo, issues, st, fake = _fill(monkeypatch, _sheet(2), [xlsx_rows_plan(2)], index=2)
    assert rows == [{"line": n} for n in LINES] and todo == ["上一年度实际完成额"] and issues == []
    assert "- share：占比（【公式列，不用填】，显示格式 0.0%）" in fake.calls[0]["user"]
    assert "【合计行】由平台生成，不要写进 rows：合计（对 share 求和）" in fake.calls[0]["user"]
    assert st["sheets"] == [{"index": 2, "name": "占比", "rows": 5, "kept": False, "repair": False, "todo": 1}]


def test_write_sheet_refills_once_when_rows_are_missing_or_text_sits_in_a_number_column(monkeypatch):
    text = {"rows": [{"line": "一体机", "q1": "视情况", "q2": 100}], "todo": ["Q1 目标待核实"]}
    rows, todo, issues, st, fake = _fill(monkeypatch, _sheet(1), [text, xlsx_rows_plan(1)])
    assert fake.n == 2 and rows == xlsx_rows_plan(1)["rows"] and todo == ["Q1 目标待核实"]      # 重填稿没给 todo：留第一稿的
    fix = fake.calls[1]["user"]
    assert "你上一稿没有通过平台校验" in fix and "【问题】\n- 数字列里放了文字" in fix and "「Q1 目标（万元）」是文字「视情况」" in fix
    assert "【上一稿】" in fix and "【要有哪些行】" in fix
    assert issues == [f"{FIXED}第1张表首轮{TEXT_PROBLEM}，重填后已解决"]
    assert st["events"] == [f"撰写第1张表：{TEXT_PROBLEM}，带着问题清单让撰写模型重填一次"]
    assert st["sheets"] == [{"index": 1, "name": "目标分解", "rows": 5, "kept": False, "repair": True, "todo": 1}]
    rows, todo, issues, st, fake = _fill(monkeypatch, _sheet(1), [{"rows": []}, {"rows": []}])
    assert fake.n == 2 and rows == [] and todo == [] and issues == []
    assert "没有输出任何数据行" in fake.calls[1]["user"] and st["events"] == ["撰写第1张表：没有输出任何数据行，带着问题清单让撰写模型重填一次"]
    assert st["sheets"][0]["repair"] is True and st["sheets"][0]["rows"] == 0
    rows, todo, issues, st, fake = _fill(monkeypatch, _sheet(1), [text, text])
    assert fake.n == 2 and rows == text["rows"]                    # 重填没有更好：用第一稿（文字留着，审校会点名）
    assert issues == [f"{FIXED}第1张表.rows第1行的「Q1 目标（万元）」是文字「视情况」，数字列里保留了文字"] and st["sheets"][0]["repair"] is True


def test_write_sheet_returns_a_kept_sheet_without_the_model(monkeypatch):
    prev = xlsx_dict()["sheets"][0]
    rows, todo, issues, st, fake = _fill(monkeypatch, {"name": "目标分解", "keep_sheet": prev}, [], index=2)
    assert rows == prev["rows"] and todo == [] and issues == [] and fake.n == 0
    assert st["sheets"] == [{"index": 2, "name": "目标分解", "rows": 5, "kept": True, "repair": False, "todo": 0}]


# ============================ build：端到端 ============================

class XlsxRouter(Fake):
    """按提示词分流：规划 / 规划修复 → 规划 JSON；公式修正 → formula_fix（是异常 = 修正调用失败）；填表 → xlsx_rows_plan(第几张)。
    answer(idx, fixing) 可自定义填表输出。"""

    def __init__(self, plan, delay=0.03, formula_fix=None):
        super().__init__(handler=self.route)
        self.plan, self.delay, self.formula_fix = plan, delay, formula_fix
        self.on_write = self.answer = None

    async def route(self, messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system == P.XLSX_PLAN_SYSTEM:
            if "请只修正这张表的公式设计" in user:
                self.calls[-1]["stage"] = "formulafix"
                if isinstance(self.formula_fix, Exception):
                    raise self.formula_fix
                return J(self.formula_fix)
            self.calls[-1]["stage"] = "planfix" if "你上一稿工作簿设计没有通过平台校验" in user else "plan"
            return J(self.plan)
        assert system == P.WRITE_XLSX_SYSTEM, system[:40]
        idx = int(re.search(r"（第 (\d+) / \d+ 张表）", user).group(1))
        fixing = "你上一稿没有通过平台校验" in user
        self.calls[-1]["stage"] = f"write{idx}" + ("fix" if fixing else "")
        self.live += 1
        self.max_live = max(self.max_live, self.live)
        try:
            if self.on_write is not None:
                self.on_write()
            await asyncio.sleep(self.delay)
        finally:
            self.live -= 1
        return J(self.answer(idx, fixing) if self.answer else xlsx_rows_plan(idx))


def test_build_designs_then_fills_sheets_in_parallel_then_applies_formulas(monkeypatch):
    registry(monkeypatch, ("A", "B"))
    settings(monkeypatch, {"complex": "A", "fast": "B", "pipeline": True})
    router = XlsxRouter(xlsx_plan_dict(), delay=0.05)
    monkeypatch.setattr(llm_client, "complete", router)
    seen = []
    res = run_async(pipeline.build("按产品线、按季度做一张 2027 年销售目标测算表", kind="excel", username="u", progress=seen.append))
    assert [c["stage"] for c in router.calls] == ["plan", "write1", "write2"] and router.max_live == 2
    assert res.stats["models"] == {"complex": "A", "fast": "B"} and res.stats["stages"]["write"]["max_concurrency"] == 2
    assert res.stats["stages"]["write"]["calls"] == 2 and res.stats["stages"]["plan"]["calls"] == 1
    assert seen == ["设计工作簿（A）", "工作簿设计：2 张表", "填写第 1/2 张表：目标分解", "填写第 2/2 张表：占比", "套公式与检算"]
    assert res.spec["kind"] == "xlsx" and X.XlsxSpec.model_validate(res.spec)
    assert list(res.spec) == ["version", "kind", "title", "subtitle", "meta", "assumptions", "sheets", "todo", "sources"]
    s0, s1 = res.spec["sheets"]
    assert s0["rows"][0] == {"line": "一体机", "q1": 100, "q2": 120, "total": "=SUM(B3:C3)"} and s0["rows"][-1]["total"] == "=SUM(B7:C7)"
    assert s0["totals"] == [{"label": "合计", "sum": ["q1", "q2", "total"], "cells": {}}]
    assert (s0["chart"]["type"], s0["chart"]["series"], s0["note"]) == ("bar", ["total"], "口径：签约额，含税")
    assert s1["rows"][0] == {"line": "一体机", "share": "='目标分解'!D3/'目标分解'!D8"}
    assert s1["totals"] == [{"label": "合计", "sum": ["share"], "cells": {}}]
    assert res.spec["todo"] == ["上一年度实际完成额"] and res.spec["assumptions"] == ["季度占比 40% / 60%（测算）"]
    assert res.review.passed is True and res.stats["passed"] is True and res.issues == []
    assert (res.stats["rows"], res.stats["formulas"], res.stats["charts"]) == (10, 14, 1)
    assert res.stats["sheets"] == [{"index": 1, "name": "目标分解", "rows": 5, "kept": False, "repair": False, "todo": 0},
                                   {"index": 2, "name": "占比", "rows": 5, "kept": False, "repair": False, "todo": 1}]
    assert res.plan["sheets"][1]["formulas"]["share"] == SHARE_TPL      # 规划里仍是占位符写法；成稿里已换成地址
    assert res.stats["events"] == ["规划：2 张表"]


def test_build_asks_the_planner_to_fix_formulas_the_checker_rejects(monkeypatch):
    registry(monkeypatch)
    settings(monkeypatch)
    plan = xlsx_plan_dict()
    plan["sheets"][1]["formulas"]["share"] = BAD_SHARE_TPL
    good = {"formulas": {"share": SHARE_TPL}, "totals": [{"label": "合计", "sum": ["share"]}]}
    router = XlsxRouter(plan, formula_fix=good)
    monkeypatch.setattr(llm_client, "complete", router)
    seen = []
    res = run_async(pipeline.build("需求", kind="xlsx", username="u", progress=seen.append))
    assert [c["stage"] for c in router.calls] == ["plan", "write1", "write2", "formulafix"]
    assert seen[-2:] == ["套公式与检算", "修正「占比」的公式"] and router.calls[-1]["max_tokens"] == 4000
    fix = router.calls[-1]["user"]
    assert "【这张表】占比" in fix and "【问题】\n- 占比!B3（" in fix and "：占位符 {col:q1} 没有换成单元格地址" in fix
    assert '{"share": "' + BAD_SHARE_TPL + '"}' in fix                    # 当前设计原样给模型看
    assert "公式仍然用占位符写" in fix and "【输出】一个 JSON 对象" in fix
    assert res.spec["sheets"][1]["rows"][0]["share"] == "='目标分解'!D3/'目标分解'!D8" and res.review.passed is True
    assert res.stats["events"][1] == "公式检算发现 6 处问题，让规划模型修正 1 张表的公式设计"
    assert sum("换不掉的占位符 {col:q1}" in s for s in res.issues) == 5          # 第一稿套公式时的记录留着

    router = XlsxRouter(plan, formula_fix=RuntimeError("端点挂了"))
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("需求", kind="xlsx", username="u"))
    assert [c["stage"] for c in router.calls] == ["plan", "write1", "write2", "formulafix"]
    assert res.review.passed is False and len(res.review.formula_problems) == 6
    assert res.stats["events"][-1] == "公式修正没有成功：模型调用失败：端点挂了"
    assert res.spec["sheets"][1]["rows"][0]["share"] == "='目标分解'!D8/{col:q1}3"       # 换得掉的占位符换了，换不掉的留着，照原样出稿

    router = XlsxRouter(plan, formula_fix={"formulas": {}, "totals": []})
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("需求", kind="xlsx", username="u"))
    assert res.review.passed is False and res.stats["events"][-1] == "公式检算发现 6 处问题，让规划模型修正 1 张表的公式设计"
    assert res.spec["sheets"][1]["totals"] == [{"label": "合计", "sum": ["share"], "cells": {}}]   # 修正轮什么都没给：合计行照旧
    router = XlsxRouter(plan, formula_fix={"formulas": {"share": "={col:q1}{row}/0"}, "totals": [{"label": "总计", "sum": ["share"]}]})
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("需求", kind="xlsx", username="u"))
    assert res.review.passed is False and res.stats["events"][-1] == "公式修正后仍有 6 处问题，照原样出稿"
    assert res.spec["sheets"][1]["totals"] == [{"label": "总计", "sum": ["share"], "cells": {}}]   # 修正后更糟：也如实出稿（检算报告跟着）


def test_build_carries_a_kept_sheet_wholesale_from_the_previous_version(monkeypatch):
    registry(monkeypatch)
    settings(monkeypatch)
    plan = xlsx_plan_dict()
    plan["sheets"][1] = {"name": "占比", "row_spec": "沿用上一版", "points": ["沿用上一版"], "todo": [], "keep": "占比"}   # 按重出规则只写 keep
    router = XlsxRouter(plan)
    monkeypatch.setattr(llm_client, "complete", router)
    previous = xlsx_dict()
    previous["sheets"][1]["rows"][0]["share"] = "=0.5"                # 上一版里一眼认得出的数
    seen = []
    res = run_async(pipeline.build("第二张表加一列同比", kind="xlsx", username="u", previous=previous,
                                   feedback="第二张表加一列同比", progress=seen.append))
    assert [c["stage"] for c in router.calls] == ["plan", "write1"]
    prompt = router.calls[0]["user"]
    assert "【上一版规格】" in prompt and "表「占比」：5 行｜列：产品线、占比｜各产品线占全年目标的比例" in prompt
    assert "【用户意见】\n第二张表加一列同比" in prompt and "【重出规则】" in prompt
    assert "填写第 1/2 张表：目标分解" in seen and not [s for s in seen if s.startswith("填写第 2/")]
    s1 = res.spec["sheets"][1]
    assert s1["rows"][0] == {"line": "一体机", "share": "=0.5"} and s1["totals"] == [{"label": "合计", "sum": ["share"], "cells": {}}]
    assert [c["key"] for c in s1["columns"]] == ["line", "share"] and s1["purpose"] == "各产品线占全年目标的比例"
    assert res.issues == [f"{FIXED}「占比」按意见重出时沿用上一版整张表"] and res.review.passed is True
    assert res.stats["sheets"][1] == {"index": 2, "name": "占比", "rows": 5, "kept": True, "repair": False, "todo": 0}

    plan = xlsx_plan_dict()
    plan["sheets"][1]["keep"] = "不存在的表"                          # 对不上上一版：规划里有列，照常重做
    router = XlsxRouter(plan)
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("再出一版", kind="xlsx", username="u", previous=previous, feedback="再出一版"))
    assert [c["stage"] for c in router.calls] == ["plan", "write1", "write2"]
    assert any("keep=「不存在的表」对不上上一版的表，改为重做" in s for s in res.issues) and res.spec["sheets"][1]["rows"][0]["share"] != "=0.5"
    plan = xlsx_plan_dict()
    plan["sheets"][1] = {"name": "占比", "row_spec": "沿用上一版", "points": ["沿用上一版"], "todo": [], "keep": "不存在的表"}
    router = XlsxRouter(plan)                                          # 对不上、又没给列：这张表不出，如实记下来（不整份失败）
    monkeypatch.setattr(llm_client, "complete", router)
    res = run_async(pipeline.build("再出一版", kind="xlsx", username="u", previous=previous, feedback="再出一版"))
    assert [c["stage"] for c in router.calls] == ["plan", "write1"] and len(res.spec["sheets"]) == 1
    assert res.issues == [f"{FIXED}规划里 keep=「不存在的表」对不上上一版的表，规划里也没给这张表的列，这张表没有出"]
    assert res.plan["sheets"][0]["name"] == "目标分解" and res.review.passed is True


def test_build_failures_raise_docgen_error_and_cancel_leaves_nothing_hanging(monkeypatch):
    registry(monkeypatch)
    settings(monkeypatch, {"complex": "", "fast": "", "pipeline": False})

    async def off():
        with pytest.raises(DocgenError, match="已关闭") as e:
            await pipeline.build("需求", kind="xlsx", username="u")
        assert e.value.stage == "config"
    run_async(off())
    registry(monkeypatch, ())                                             # 名单里一个对话模型都没有
    settings(monkeypatch, {"complex": "", "fast": "", "pipeline": True})

    async def no_model():
        with pytest.raises(DocgenError, match="规划阶段没有可用的模型") as e:
            await pipeline.build("需求", kind="xlsx", username="u")
        assert e.value.stage == "config"
    run_async(no_model())
    registry(monkeypatch)
    settings(monkeypatch)
    fake = Fake(["不是 JSON"] * 3)
    monkeypatch.setattr(llm_client, "complete", fake)

    async def parse():
        with pytest.raises(DocgenError) as e:
            await pipeline.build("需求", kind="xlsx", username="u")
        assert e.value.stage == "plan" and len(e.value.stats["calls"]) == 3
    run_async(parse())

    def boom(*a, **k):
        raise RuntimeError("流水线自己的 bug")
    real_plan = Xp.plan_xlsx
    monkeypatch.setattr(Xp, "plan_xlsx", boom)

    async def internal():
        with pytest.raises(DocgenError, match="流水线异常：RuntimeError: 流水线自己的 bug") as e:
            await pipeline.build("需求", kind="xlsx", username="u")
        assert e.value.stage == "internal" and isinstance(e.value.__cause__, RuntimeError)
    run_async(internal())
    monkeypatch.setattr(Xp, "plan_xlsx", real_plan)                       # 接着测取消
    router = XlsxRouter(xlsx_plan_dict(), delay=0.2)
    monkeypatch.setattr(llm_client, "complete", router)
    seen = []

    async def prog(text: str) -> None:
        seen.append(text)

    async def scenario():
        ev = asyncio.Event()
        ev.set()
        with pytest.raises(asyncio.CancelledError):
            await pipeline.build("需求", kind="xlsx", username="u", progress=prog, cancel=ev)
        assert seen == [] and router.n == 0                              # 开工前就取消：不调模型
        ev2 = asyncio.Event()
        router.on_write = ev2.set
        with pytest.raises(asyncio.CancelledError):
            await pipeline.build("需求", kind="xlsx", username="u", progress=prog, cancel=ev2)
        assert seen[-1].startswith("填写第") and router.live == 0 and 1 <= router.n <= 4
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    run_async(scenario())


def test_build_survives_a_checker_crash(monkeypatch):
    registry(monkeypatch)
    settings(monkeypatch)
    router = XlsxRouter(xlsx_plan_dict())
    monkeypatch.setattr(llm_client, "complete", router)

    def boom(*a, **k):
        raise RuntimeError("检算炸了")
    monkeypatch.setattr(Xp, "review_xlsx", boom)
    res = run_async(pipeline.build("需求", kind="xlsx", username="u"))
    assert isinstance(res.review, XlsxReview) and res.review.passed is False and res.stats["passed"] is False
    assert res.review.score_hints == ["[提示] 检算没有跑完，下面只是规格统计", "工作表 2 张 · 数据 10 行 · 公式 14 个"]
    assert res.stats["events"][-1] == "检算没有跑完（成稿不受影响）：RuntimeError: 检算炸了" and X.XlsxSpec.model_validate(res.spec)
