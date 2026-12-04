# -*- coding: utf-8 -*-
"""出稿流水线（文档 / 表格线）单测共用的样例：成稿规格、规划 JSON、模型输出。不含测试。

供 test_docgen_docpipe / test_docgen_xlsxpipe / test_docgen_doc_layouts / test_docgen_chatspec / test_docgen_spec_turn
取用；样例按 docs/docgen-spec.md §2 / §3 的契约写，成稿规格都过得了各自的严格模型。
这里只造数据，不 import 业务包。"""

PARA = "围绕年度经营目标逐项核对已有数据与缺口，把做法、责任人和时间节点写清楚，便于后续跟踪落实到位。"
TOPS = ("现状盘点", "目标设定", "重点举措", "节奏安排", "保障措施", "风险与应对")
PER_TOP = 7                      # 每个一级标题 7 段 × 51 字 = 357 字
TARGETS = (650, 350, 350, 350, 350, 350)   # 各一级标题的字数目标：与 written_part 的实写对得上（审校线 ±30% 内 → passed）
TABLE = {"type": "table", "caption": "各产品线目标", "columns": ["产品线", "2026 年", "2027 年"],
         "rows": [["一体机", "1,800 万（待填）", "3,600 万（目标）"], ["软件", "900 万（待填）", "1,800 万（目标）"]],
         "note": "数据来源：销售部测算"}


def sec(level, heading, blocks=None, **kw):
    d = {"level": level, "heading": heading, "blocks": list(blocks or [])}
    d.update(kw)
    return d


def paras(n):
    return [{"type": "para", "text": f"第{k}段，{PARA}"} for k in range(1, n + 1)]


def doc_dict(kind="docx", top=6):
    """成稿文档规格：top 个一级标题（默认 6 个）；第一个下面带二、三级；第二个里放一张表。"""
    sections = []
    for i, name in enumerate(TOPS[:top], 1):
        sections.append(sec(1, name, paras(PER_TOP), target_chars=TARGETS[i - 1]))
        if i == 1:
            sections.append(sec(2, "人员现状", paras(2)))
            sections.append(sec(3, "岗位职责", paras(2)))
            sections.append(sec(2, "经费保障", [{"type": "callout", "kind": "key", "title": "结论", "text": "经费按项目单独列支。"},
                                                {"type": "kpi", "items": [{"value": "6,000 万", "label": "全年签约目标", "text": "同比 +50%（测算）"},
                                                                         {"value": "12 人", "label": "销售编制", "text": ""}]}]))
        if i == 2:
            sections[-1]["blocks"] = [TABLE] + paras(PER_TOP - 1)
    out = {"version": 1, "kind": kind, "title": "2027 年度销售规划", "subtitle": "人工智能大模型一体机 · 山东市场",
           "meta": {"author": "销售负责人", "org": "瀚海明微", "date": "2026 年 12 月"},
           "style": "plan", "toc": True,
           "summary": {"headline": "目标可达成，前提是 Q1 补齐资质", "points": ["国产化替代是准入门槛", "三条产品线撑起增量"]},
           "sections": sections, "todo": ["2026 年各产品线实际完成金额"], "sources": ["用户提供的经营情况"]}
    if kind == "pdf":
        out["pdf"] = True
    return out


def doc_plan_dict(top=6):
    """规划模型的输出（DocPlan 的 dict 形态）：平铺标题 + 每个标题的要写的事实；一级标题带字数目标。"""
    sections = []
    for i, name in enumerate(TOPS[:top], 1):
        pts = [f"〔用户〕{name}的事实{k}" for k in range(1, 4)]
        sections.append({"level": 1, "heading": name, "target_chars": TARGETS[i - 1], "points": pts, "todo": []})
        if i == 1:
            sections.append({"level": 2, "heading": "人员现状", "points": pts[:2], "todo": []})
            sections.append({"level": 3, "heading": "岗位职责", "points": pts[:2], "todo": []})
            sections.append({"level": 2, "heading": "经费保障", "points": pts[:2] + ["【指标卡】全年签约目标"], "todo": []})
        if i == 2:
            sections[-1]["points"].append("【表】各产品线目标")
    return {"version": 1, "kind": "docx", "title": "2027 年度销售规划", "subtitle": "人工智能大模型一体机 · 山东市场",
            "meta": {"author": "销售负责人", "org": "瀚海明微", "date": "2026 年 12 月"}, "style": "plan", "toc": True,
            "summary": {"headline": "目标可达成", "points": ["国产化替代是准入门槛", "三条产品线撑起增量"]},
            "sections": sections, "todo": ["2026 年各产品线实际完成金额"], "sources": ["用户提供的经营情况"]}


CALLOUT = {"type": "callout", "kind": "key", "title": "结论", "text": "经费按项目单独列支。"}
KPI = [{"value": "6,000 万", "label": "全年签约目标", "text": "同比 +50%（测算）"}, {"value": "12 人", "label": "销售编制", "text": ""}]


def written_part(part, thin=False, bad=""):
    """撰写模型对一个部分的输出：按规划里的标题逐个给内容块（thin = 每个标题只给一小段，触发「太薄重写」）。
    bad = "kpi"：指标卡只给 1 张（不足 2 张，这个块不能用）。"""
    out = []
    for s in part.get("sections") or []:
        lv = s.get("level")
        cnt = {"1": PER_TOP, 1: PER_TOP, 2: 2, 3: 2}.get(lv, 2)
        pts = [str(p) for p in (s.get("points") or [])]
        if lv == 1 and any("【表】" in p for p in pts):
            blocks = [TABLE] + paras(1 if thin else PER_TOP - 1)
        elif lv == 2 and any("【指标卡】" in p for p in pts):
            blocks = [CALLOUT, {"type": "kpi", "items": KPI[:1] if bad == "kpi" else KPI}]
        else:
            blocks = paras(1 if thin else cnt)
        out.append({"level": lv, "heading": s.get("heading"), "blocks": blocks})
    return {"sections": out}


LINES = ("一体机", "软件", "服务", "培训", "运维")


def xlsx_dict(totals_everywhere=True):
    """成稿表格规格：两张表（行公式已换成真实地址；第二张跨表引用第一张的合计行），各带合计行，第一张带图表。"""
    rows = [{"line": name, "q1": 100 * k, "q2": 120 * k, "total": f"=SUM(B{2 + k}:C{2 + k})"} for k, name in enumerate(LINES, 1)]
    rows2 = [{"line": name, "share": f"='目标分解'!D{2 + k}/'目标分解'!D8"} for k, name in enumerate(LINES, 1)]
    second = {"name": "占比", "purpose": "各产品线占全年目标的比例", "columns": [
        {"key": "line", "title": "产品线", "type": "text", "fmt": "", "width": 14},
        {"key": "share", "title": "占比", "type": "number", "fmt": "0.0%", "width": 12}], "rows": rows2, "totals": [], "note": ""}
    if totals_everywhere:
        second["totals"] = [{"label": "合计", "sum": ["share"]}]
    return {"version": 1, "kind": "xlsx", "title": "2027 年销售目标测算", "subtitle": "按产品线、按季度拆分",
            "meta": {"author": "销售负责人", "org": "瀚海明微", "date": "2026 年 12 月"},
            "assumptions": ["季度占比 40% / 60%（测算）"],
            "sheets": [
                {"name": "目标分解", "purpose": "按产品线拆到季度，含合计", "columns": [
                    {"key": "line", "title": "产品线", "type": "text", "fmt": "", "width": 14},
                    {"key": "q1", "title": "Q1 目标（万元）", "type": "number", "fmt": "#,##0", "width": 12},
                    {"key": "q2", "title": "Q2 目标（万元）", "type": "number", "fmt": "#,##0", "width": 12},
                    {"key": "total", "title": "合计（万元）", "type": "number", "fmt": "#,##0", "width": 12}],
                 "rows": rows, "totals": [{"label": "合计", "sum": ["q1", "q2", "total"]}],
                 "chart": {"type": "bar", "title": "各产品线全年目标", "categories": "line", "series": ["total"], "anchor": ""},
                 "note": "口径：签约额，含税"},
                second],
            "todo": ["2026 年各产品线实际完成额"], "sources": ["用户提供的经营情况"]}


def xlsx_plan_dict():
    """规划模型的工作簿设计（XlsxPlan 的 dict 形态）：列 / 行要求 / 行公式模板（占位符写法）/ 合计 / 图表。"""
    return {"version": 1, "kind": "xlsx", "title": "2027 年销售目标测算", "subtitle": "按产品线、按季度拆分",
            "meta": {"author": "销售负责人", "org": "瀚海明微", "date": "2026 年 12 月"},
            "assumptions": ["季度占比 40% / 60%（测算）"],
            "sheets": [
                {"name": "目标分解", "purpose": "按产品线拆到季度，含合计", "row_spec": "5 条产品线各一行",
                 "points": ["〔用户〕一体机 Q1 100 万", "〔用户〕软件 Q1 200 万"], "todo": [],
                 "columns": [{"key": "line", "title": "产品线", "type": "text"},
                             {"key": "q1", "title": "Q1 目标（万元）", "type": "number", "fmt": "#,##0"},
                             {"key": "q2", "title": "Q2 目标（万元）", "type": "number", "fmt": "#,##0"},
                             {"key": "total", "title": "合计（万元）", "type": "number", "fmt": "#,##0"}],
                 "formulas": {"total": "=SUM({col:q1}{row}:{col:q2}{row})"},
                 "totals": [{"label": "合计", "sum": ["q1", "q2", "total"]}],
                 "chart": {"type": "bar", "title": "各产品线全年目标", "categories": "line", "series": ["total"], "anchor": ""},
                 "note": "口径：签约额，含税"},
                {"name": "占比", "purpose": "各产品线占全年目标的比例", "row_spec": "5 条产品线各一行",
                 "points": ["〔算式〕各产品线合计 ÷ 总合计"], "todo": [],
                 "columns": [{"key": "line", "title": "产品线", "type": "text"},
                             {"key": "share", "title": "占比", "type": "number", "fmt": "0.0%"}],
                 "formulas": {"share": "='目标分解'!D{row}/{total:目标分解.total}"},
                 "totals": [{"label": "合计", "sum": ["share"]}], "chart": None}],
            "todo": [], "sources": ["用户提供的经营情况"]}


def xlsx_rows_plan(index):
    """撰写模型对第 index 张表的输出：只填数据行（公式列由平台套，不填）。"""
    if index == 1:
        return {"rows": [{"line": name, "q1": 100 * k, "q2": 120 * k} for k, name in enumerate(LINES, 1)]}
    return {"rows": [{"line": name} for name in LINES], "todo": ["上一年度实际完成额"]}
