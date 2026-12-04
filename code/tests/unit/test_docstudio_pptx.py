# -*- coding: utf-8 -*-
"""出稿子系统（D164）PPT 引擎（docstudio/render/pptx.py）的单测：Markdown（带版式标记）→ 规格 → 版式引擎。

不连库、不调模型。钉住：
- 12 种内容版式 + 3 种平台页的「Markdown → 规格」映射；
- 容错：标题跳级、空页、超长裁剪、表格列数不齐、标记不认识、条数超限拆「（续）」页、
  写不进版式降级要点页、正文不足 3 条照常出、章太多并入相邻章；
- 渲染：同一份 Markdown 六套主题都能出文件，python-pptx 读回的页数与标题对得上；
  引擎出错时收口成 RenderError 且不留文件；水印 / 负责人 / 样式参数透传；
- 沙箱可用性：按路径单独加载（worker 的 -P 环境）也能出稿，且不 import 平台业务模块。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docstudio_pptx.py -p no:cacheprovider -q -W ignore
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from pptx import Presentation

from hanhai_server import sandbox
from hanhai_server.docstudio import DocSource
from hanhai_server.docstudio.render import base
from hanhai_server.docstudio.render import pptx as eng
from hanhai_server.docgen import schema

HERE = Path(__file__).resolve().parent
SAMPLE = (HERE / "docstudio_samples_ppt.md").read_text(encoding="utf-8")
THEMES = ("business-clean", "tech-dark", "gov-red", "tech-blue", "minimal-bw", "business-navy")
NAMES = dict(zip(THEMES, ("商务简约", "炫彩科技", "公文红头", "科技蓝", "极简黑白", "商务深蓝")))
# 引擎允许为空的字段（引擎自己排得下）；除此之外规格必须严格过 schema
PURE = {"hanhai_server", "hanhai_server.ppt_layouts", "hanhai_server.docgen", "hanhai_server.docgen.schema",
        "hanhai_server.docstudio", "hanhai_server.docstudio.render", "hanhai_server.docstudio.render.base",
        "hanhai_server.docstudio.render.pptx"}


def deck(md, **kw):
    return eng.build_deck(md, **kw)


def pages(spec):
    return [p for ch in spec["chapters"] for p in ch["pages"]]


def one(md, **kw):
    """只含一页的 Markdown → (这一页的规格, 告警)。"""
    spec, warns = deck(f"# 测试演示\n\n{md}", **kw)
    ps = pages(spec)
    assert len(ps) == 1, [p["layout"] for p in ps]
    return ps[0], warns


def slide_title(slide):
    return " ".join(sh.text_frame.text for sh in slide.shapes if sh.has_text_frame and sh.name == "title").strip()


def slide_text(slide):
    return " ".join(sh.text_frame.text for sh in slide.shapes if sh.has_text_frame)


# ============================ 每种版式：Markdown → 规格 ============================

def test_bullets_head_points_sentence_and_nested():
    page, _ = one("### 涉军是基本盘\n- 复购率高：客户换供应商成本大；型号一经定型很少更换\n- 涉军收入占比连续三年上升\n"
                  "- 交付是门槛\n  - 交付周期压到 30 天\n  - 长周期物料提前备货\n")
    assert page["layout"] == "bullets"
    assert page["items"] == [
        {"head": "复购率高", "points": ["客户换供应商成本大", "型号一经定型很少更换"]},
        {"head": "涉军收入占比连续三年上升", "points": []},
        {"head": "交付是门槛", "points": ["交付周期压到 30 天", "长周期物料提前备货"]}]


def test_cards():
    page, _ = one("### 并列要点\n::: cards\n- 交付：提前备货，交付周期压缩到 30 天\n- 服务：驻场服务，2 小时响应\n")
    assert page["layout"] == "cards"
    assert page["items"][0] == {"head": "交付", "text": "提前备货，交付周期压缩到 30 天"}


def test_steps_with_source():
    page, _ = one("### 三步走\n::: steps\n1. 盘点现状：摸清各产品线完成额（来源：2025 年复盘）\n"
                  "2. 锁定重点：选出 20 家目标客户\n3. 逐个突破：一户一策\n")
    assert page["layout"] == "steps"
    assert page["items"][0] == {"head": "盘点现状", "text": "摸清各产品线完成额", "source": "2025 年复盘"}
    assert [it["head"] for it in page["items"]] == ["盘点现状", "锁定重点", "逐个突破"]


def test_timeline_three_forms():
    page, _ = one("### 时间轴\n::: timeline\n- 2025 年 Q1：完成首批交付：3 家客户上线\n"
                  "- 2026 年 Q2 签下框架协议，进入合格名录\n- 2027 年：全面推广\n")
    assert page["layout"] == "timeline"
    assert page["items"] == [
        {"time": "2025 年 Q1", "head": "完成首批交付", "text": "3 家客户上线"},
        {"time": "2026 年 Q2", "head": "签下框架协议", "text": "进入合格名录"},
        {"time": "2027 年", "head": "全面推广", "text": ""}]


def test_timeline_arrow_chain():
    page, _ = one("### 先后顺序\n::: timeline\n调研立项 → 方案论证 → 试点交付 → 批产定型\n")
    assert page["layout"] == "timeline"
    assert [(it["time"], it["head"]) for it in page["items"]] == [
        ("阶段一", "调研立项"), ("阶段二", "方案论证"), ("阶段三", "试点交付"), ("阶段四", "批产定型")]


def test_compare_table():
    page, _ = one("### 对比\n::: compare\n| 维度 | 我们 | 友商 |\n|---|---|---|\n| 交付周期 | 3 个月 | 6 个月 |\n"
                  "| 价格 | 高 10% | 低 |\n| 服务 | 驻场 | 远程 |\n")
    assert page["layout"] == "compare"
    assert page["columns"] == ["维度", "我们", "友商"] and page["rows"][0] == ["交付周期", "3 个月", "6 个月"]


def test_composition_infers_unit():
    page, _ = one("### 收入结构\n::: composition\n- 涉军：62%：基本盘\n- 科研：21%\n- 民用 17%：维持现状\n")
    assert page["layout"] == "composition" and page["unit"] == "%"
    assert page["items"] == [{"label": "涉军", "value": 62, "text": "基本盘"}, {"label": "科研", "value": 21, "text": ""},
                             {"label": "民用", "value": 17, "text": "维持现状"}]


def test_kpi_forms():
    page, _ = one("### 关键数字\n::: kpi\n- 3,000 万：营收规模：同比增长 18%\n- 90%：复购率\n- 营收 62% 来自涉军\n")
    assert page["layout"] == "kpi"
    assert page["items"] == [{"value": "3,000 万", "label": "营收规模", "text": "同比增长 18%"},
                             {"value": "90%", "label": "复购率", "text": ""}, {"value": "62%", "label": "营收", "text": "来自涉军"}]


def test_roles_tag():
    page, _ = one("### 分工\n::: roles\n- 销售负责人：统筹重点客户（牵头）\n- 售前：方案与报价\n")
    assert page["layout"] == "roles"
    assert page["items"] == [{"head": "销售负责人", "text": "统筹重点客户", "tag": "牵头"},
                             {"head": "售前", "text": "方案与报价", "tag": ""}]


def test_funnel():
    page, _ = one("### 漏斗\n::: funnel\n- 300 条：销售线索：来自三条渠道\n- 120 条：有效商机\n- 12 单：成交\n")
    assert page["layout"] == "funnel"
    assert page["items"][0] == {"value": "300 条", "label": "销售线索", "text": "来自三条渠道"}
    assert [it["value"] for it in page["items"]] == ["300 条", "120 条", "12 单"]


def test_distribution_with_unit_and_note():
    page, _ = one("### 季度节奏\n::: distribution\n单位：万元\n- Q1：500\n- Q2：650\n- Q3：850\n说明：按在手订单测算\n")
    assert page["layout"] == "distribution" and page["unit"] == "万元" and page["note"] == "按在手订单测算"
    assert page["items"] == [{"label": "Q1", "value": 500}, {"label": "Q2", "value": 650}, {"label": "Q3", "value": 850}]


def test_pairs_colon_and_arrow():
    page, _ = one("### 风险与应对\n::: pairs\n- 交付周期长 → 提前备货\n- 回款慢：分期收款\n- 人手不足 → 先做标杆\n")
    assert page["layout"] == "pairs"
    assert page["items"] == [{"head": "交付周期长", "text": "提前备货"}, {"head": "回款慢", "text": "分期收款"},
                             {"head": "人手不足", "text": "先做标杆"}]


def test_table():
    page, _ = one("### 清单\n::: table\n| 客户 | 诉求 | 打法 |\n|---|---|---|\n| 甲 | 快 | 备货 |\n| 乙 | 稳 | 驻场 |\n")
    assert page["layout"] == "table" and page["columns"] == ["客户", "诉求", "打法"]
    assert page["rows"] == [["甲", "快", "备货"], ["乙", "稳", "驻场"]]


def test_table_body_maps_columns_to_fields():
    """列表类版式里直接写表格：列位依次对应版式字段。"""
    page, _ = one("### 时间轴\n::: timeline\n| 时间 | 事件 | 说明 |\n|---|---|---|\n| 2025 年 Q1 | 首批交付 | 3 家上线 |\n"
                  "| 2026 年 Q1 | 全面推广 | 10 家 |\n| 2027 年 Q1 | 批产 | 30 家 |\n")
    assert page["items"][0] == {"time": "2025 年 Q1", "head": "首批交付", "text": "3 家上线"}


def test_platform_pages_summary_todo_closing():
    spec, _ = deck("# 标题\n\n### 一句话结论\n::: summary\n- 要点一：说明一\n- 要点二：说明二\n- 要点三：说明三\n\n"
                   "## 第一章\n### 页\n- a\n- b\n- c\n\n### 收尾\n::: closing\n补充一行\n\n"
                   "### 待填\n::: todo\n- 2026 年完成额\n- [ ] 渠道返点\n")
    assert spec["summary"] == {"headline": "一句话结论", "points": [
        {"title": "要点一", "text": "说明一"}, {"title": "要点二", "text": "说明二"}, {"title": "要点三", "text": "说明三"}]}
    assert spec["closing"] == {"text": "收尾", "sub": "补充一行"}
    assert spec["todo"] == ["2026 年完成额", "渠道返点"]
    assert [p["layout"] for p in pages(spec)] == ["bullets"]          # 平台页不占章内位置


def test_unmarked_page_is_bullets_or_table():
    page, _ = one("### 要点\n- 一\n- 二\n- 三\n")
    assert page["layout"] == "bullets"
    page, _ = one("### 表\n| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n")
    assert page["layout"] == "table"


def test_notes_inline_marks_and_images():
    page, _ = one("### 页\n备注：这一页强调复购率。\n- **加粗**的要点：说明\n- ![示意图](附件1)\n- 三\n")
    assert page["notes"] == "这一页强调复购率。"
    assert page["items"][0]["head"] == "加粗的要点" and page["items"][1]["head"] == "示意图（附件1）"   # 排不了插图，图注和引用名留着


def test_table_header_is_kept_when_a_table_feeds_a_list_layout():
    page, _ = one("### 分布\n::: distribution\n| 季度 | 营收 |\n|---|---|\n| Q1 | 250 |\n| Q2 | 320 |\n| Q3 | 410 |\n")
    assert page["kicker"] == "季度 ｜ 营收" and [it["value"] for it in page["items"]] == [250, 320, 410]


def test_messy_markdown_keeps_every_piece_of_text():
    """乱写但不超长的稿子：源稿里每个词串都要落进规格（标题 / 条目 / 副题 / 备注都算）。
    只允许三类不进正文：文件头的元数据、版式标记本身、按设计跳过的空页标题与章序号。"""
    md = ("---\ntitle: 元数据\n---\n# 标题甲\r\n\r\n> 副标题乙\n\n## 第一章 章名丙\n> 章说明丁\n\n#### 小节戊\n- 子项己\n- 子项庚\n\n"
          "### 页面辛\n::: 卡片\n- **加粗壬**：说明癸<br>第二行\n\n### 列表页\n- 10:30 开会：讨论交付\n- 第二条：说明文字\n"
          "- 第三条：说明文字\n备注：讲者备注内容\n\n"
          "### 表格页\n::: 时间轴\n| 时间 | 事件 | 说明 |\n|---|---|---|\n| 2025 年 Q1 | 首批交付 | 三家上线 |\n"
          "| 2026 年 Q1 | 全面推广 | 十家上线 |\n| 2027 年 Q1 | 批产定型 | 三十家 |\n\n### 空页标题\n\n"
          "### 关键指标\n::: kpi\n- 3000 万元 营收规模 同比增长\n- 90% 复购率\n- 12 家 科研客户 翻倍\n")
    spec, _ = deck(md)
    dump = json.dumps(spec, ensure_ascii=False)
    design_only = {"title:", "元数据", "卡片", "时间轴", "空页标题", "第一章", "备注", "br"}   # 文件头 / 版式标记 / 空页标题 / 章序号 / 「备注：」标签
    missing = sorted(t for t in set(re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9][A-Za-z0-9:.]+", md))
                     if t not in dump and t not in design_only)
    assert missing == []
    assert [p["layout"] for p in pages(spec)] == ["bullets", "bullets", "bullets", "timeline", "kpi"]


def test_paragraphs_split_into_sentence_items():
    page, _ = one("### 背景\n公司明年启动国产化替代项目。目标是三年内完成核心系统迁移。首批试点已经落地。\n")
    assert [it["head"] for it in page["items"]] == ["公司明年启动国产化替代项目", "目标是三年内完成核心系统迁移", "首批试点已经落地"]


# ============================ 标题层级 ============================

def test_heading_skip_without_chapters():
    spec, warns = deck("# 标题\n\n### 第一页\n- a\n- b\n- c\n\n### 第二页\n- d\n- e\n- f\n")
    assert [c["title"] for c in spec["chapters"]] == ["正文"]
    assert [p["title"] for p in pages(spec)] == ["第一页", "第二页"]
    assert any("只有 1 章" in w for w in warns)


def test_flat_style_h2_is_a_page():
    """全文没有三级标题（旧写法：## 页标题）：二级标题就是页。"""
    spec, _ = deck("# 标题\n\n## 第一页\n- a\n- b\n- c\n\n## 第二页\n> 副题\n- d\n- e\n- f\n")
    assert [c["title"] for c in spec["chapters"]] == ["正文"]
    ps = pages(spec)
    assert [p["title"] for p in ps] == ["第一页", "第二页"] and ps[1]["kicker"] == "副题"


def test_h4_under_chapter_becomes_a_page():
    """章标题下直接写了四级小标题和列表（跳过了三级）：正文不丢，变成这一章的第一页。"""
    spec, _ = deck("# 标题\n\n## 第一章\n#### 市场情况\n- a\n- b\n\n### 页二\n- c\n- d\n- e\n")
    assert [c["title"] for c in spec["chapters"]] == ["第一章"]
    ps = pages(spec)
    assert [p["title"] for p in ps] == ["概述", "页二"]                     # 章名只有序号，页标题用「概述」
    assert ps[0]["items"][0] == {"head": "市场情况", "points": ["a", "b"]}


def test_chapter_tagline_and_numbering():
    spec, _ = deck("# 标题\n\n## 第一章 市场与客户\n> 客户结构决定打法\n### 页一\n- a\n- b\n- c\n\n"
                   "## 第二章\n这一章看节奏。\n### 页二\n- d\n- e\n- f\n")
    assert [(c["title"], c["tagline"]) for c in spec["chapters"]] == [("市场与客户", "客户结构决定打法"), ("第二章", "这一章看节奏。")]


def test_too_many_chapters_are_merged():
    chs = "\n".join(f"## 第{c}章 名{c}\n### 页{c}\n- a\n- b\n- c" for c in range(7))
    spec, warns = deck(f"# 标题\n\n{chs}\n")
    assert len(spec["chapters"]) == 5 and sum(len(c["pages"]) for c in spec["chapters"]) == 7
    assert any("目录页最多排 5 章" in w for w in warns)


def test_title_param_and_missing_title():
    spec, _ = deck("### 页\n- a\n- b\n- c\n", title="外部标题")
    assert spec["title"] == "外部标题"
    spec, warns = deck("### 页\n- a\n- b\n- c\n")
    assert spec["title"] == "未命名演示" and any("未命名演示" in w for w in warns)


def test_decorative_lines_are_ignored():
    spec, _ = deck("---\ntitle: meta\n---\n# 标题\n\n---\n\n## 第一章\n\n### 页\n\n***\n\n- a\n- b\n- c\n")
    assert spec["title"] == "标题" and len(pages(spec)) == 1


# ============================ 空页 / 裁剪 / 列数不齐 ============================

def test_empty_page_is_skipped_with_warning():
    spec, warns = deck("# 标题\n\n## 第一章\n### 只有标题\n\n### 有正文\n- a\n- b\n- c\n")
    assert [p["title"] for p in pages(spec)] == ["有正文"]
    assert any("只有标题" in w and "没有正文" in w for w in warns)


def test_kicker_only_page_keeps_kicker_as_body():
    page, warns = one("### 标题\n> 只有一句副题\n")
    assert page["layout"] == "bullets" and page["items"][0]["head"] == "只有一句副题"
    assert not any("没有正文" in w for w in warns)


def test_nothing_to_render_raises_without_file(tmp_path):
    with pytest.raises(base.RenderError, match="没有可出的页面"):
        base.render("# 只有标题\n", str(tmp_path / "x.pptx"), format="pptx")
    with pytest.raises(base.RenderError, match="没有可渲染的内容"):
        base.render("  \n", str(tmp_path / "y.pptx"), format="pptx")
    assert list(tmp_path.iterdir()) == []


def test_overlong_fields_are_clipped_with_warnings():
    spec, warns = deck(f"# {'标' * 40}\n\n## 第一章\n### {'题' * 40}\n- {'乙' * 20}：{'甲' * 60}\n- 二\n- 三\n")
    assert len(spec["title"]) <= 24
    page = pages(spec)[0]
    assert len(page["title"]) <= 30 and len(page["items"][0]["head"]) <= 16 and len(page["items"][0]["points"][0]) <= 40
    assert sum("已截断" in w for w in warns) >= 3


def test_ragged_table_rows_are_padded_or_merged():
    page, warns = one("### 表\n| a | b | c |\n|---|---|---|\n| 短 | \n| 长 | 2 | 3 | 4 |\n")
    assert page["layout"] == "table"
    assert page["rows"] == [["短", "", ""], ["长", "2", "3；4"]]
    assert any("补空" in w for w in warns) and any("并进最后一格" in w for w in warns)


def test_table_without_separator_row():
    page, _ = one("### 表\n客户 | 诉求\n甲 | 快\n乙 | 稳\n")
    assert page["layout"] == "table" and page["columns"] == ["客户", "诉求"]
    assert page["rows"] == [["甲", "快"], ["乙", "稳"]]


def test_wide_table_falls_back_without_losing_text():
    head = " | ".join(f"列{i}" for i in range(7))
    sep = "|" + "---|" * 7
    page, warns = one(f"### 七列\n::: table\n| {head} |\n{sep}\n| {' | '.join('abcdefg')} |\n"
                      f"| {' | '.join('1234567')} |\n")
    assert page["layout"] == "bullets"
    assert page["items"][0]["head"] == "a ｜ b ｜ c ｜ d ｜ e ｜ f ｜ g"
    assert any("最多 6 列" in w for w in warns)


def test_compare_with_four_columns_becomes_table():
    page, warns = one("### 对比\n::: compare\n| 维度 | 甲 | 乙 | 丙 |\n|---|---|---|---|\n| 交付 | 1 | 2 | 3 |\n"
                      "| 价格 | 4 | 5 | 6 |\n| 服务 | 7 | 8 | 9 |\n")
    assert page["layout"] == "table" and any("已按表格页排" in w for w in warns)


def test_table_with_lead_line_uses_it_as_kicker():
    page, _ = one("### 清单\n共 12 家重点客户\n| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n")
    assert page["layout"] == "table" and page["kicker"] == "共 12 家重点客户"


# ============================ 标记不认识 / 超限 / 降级 ============================

def test_unknown_marker_falls_back_to_bullets():
    page, warns = one("### 页\n::: whatever\n- a\n- b\n- c\n")
    assert page["layout"] == "bullets" and any("不认识" in w for w in warns)


def test_chinese_marker_alias():
    page, _ = one("### 页\n::: 时间轴\n- 2025 年 Q1：首批交付：3 家上线\n- 2026 年 Q1：扩面：10 家\n"
                  "- 2027 年 Q1：全面：30 家\n")
    assert page["layout"] == "timeline"


def test_overflow_is_split_into_continuation_pages():
    items = "\n".join(f"- 2025 年 Q{i + 1}：第 {i + 1} 步：说明文字" for i in range(8))
    spec, _ = deck(f"# 标题\n\n## 第一章\n### 时间轴\n::: timeline\n{items}\n")
    ps = pages(spec)
    assert [len(p["items"]) for p in ps] == [4, 4] and ps[0]["layout"] == ps[1]["layout"] == "timeline"
    assert ps[1]["title"].endswith("（续）")


def test_kpi_overflow_remainder_becomes_bullets():
    items = "\n".join(f"- {i + 1}0%：指标{i + 1}" for i in range(5))
    spec, warns = deck(f"# 标题\n\n## 第一章\n### 指标\n::: kpi\n{items}\n")
    ps = pages(spec)
    assert [p["layout"] for p in ps] == ["kpi", "bullets"] and len(ps[0]["items"]) == 4 and len(ps[1]["items"]) == 1
    assert any("最多 4 条" in w for w in warns)


def test_todo_and_summary_overflow_go_to_content_pages():
    items = "\n".join(f"- 待填第 {i + 1} 项" for i in range(14))
    spec, _ = deck(f"# 标题\n\n### 待填\n::: todo\n{items}\n\n## 第一章\n### 页\n- a\n- b\n- c\n")
    assert len(spec["todo"]) == 12
    assert [p["title"] for p in pages(spec)] == ["需要你补充的数据（续）", "页"] and len(pages(spec)[0]["items"]) == 2
    pts = "\n".join(f"- 要点{i}：说明{i}" for i in range(5))
    spec, _ = deck(f"# 标题\n\n### 结论\n::: summary\n{pts}\n\n## 第一章\n### 页\n- a\n- b\n- c\n")
    assert len(spec["summary"]["points"]) == 4
    assert [p["title"] for p in pages(spec)] == ["结论（续）", "页"]


def test_layout_that_does_not_fit_degrades_to_bullets():
    page, warns = one("### 指标\n::: kpi\n- 没有数字的一条\n- 也没有数字\n- 还是没有\n")
    assert page["layout"] == "bullets"
    assert [it["head"] for it in page["items"]] == ["没有数字的一条", "也没有数字", "还是没有"]
    assert any("排不进关键数字页" in w and "已改排成要点页" in w for w in warns)


def test_inconsistent_units_degrade():
    page, warns = one("### 占比\n::: composition\n- 甲：30%：说明\n- 乙：2000 万元\n- 丙：50%\n")
    assert page["layout"] == "bullets" and any("单位不一致" in w for w in warns)
    assert page["items"][1] == {"head": "乙", "points": ["2000 万元"]}


def test_thin_pages_and_thin_summary_still_render():
    spec, _ = deck("# 标题\n\n## 第一章\n### 两条\n- 一\n- 二\n\n### 一条\n只有一句话。\n")
    ps = pages(spec)
    assert [len(p["items"]) for p in ps] == [2, 1] and all(p["layout"] == "bullets" for p in ps)
    spec, warns = deck("# 标题\n\n### 结论\n::: summary\n- 要点一：说明一\n- 要点二：说明二\n\n## 第一章\n### 页\n- a\n- b\n- c\n")
    assert len(spec["summary"]["points"]) == 2 and any("结论摘要只有 2 条" in w for w in warns)


def test_second_closing_page_goes_into_content():
    spec, warns = deck("# 标题\n\n### 收尾\n::: closing\n补充\n\n### 又一个收尾\n::: closing\n- 一\n- 二\n- 三\n")
    assert spec["closing"] == {"text": "收尾", "sub": "补充"}
    assert [p["title"] for p in pages(spec)] == ["又一个收尾"] and any("收尾页只出一张" in w for w in warns)


# ============================ 渲染 ============================

def test_engine_registered_and_dispatch():
    assert base._REGISTRY["pptx"].endswith(":PptxRenderer")
    assert isinstance(base._engine("pptx"), eng.PptxRenderer) and base._engine("pptx").format == "pptx"


@pytest.mark.parametrize("theme", THEMES)
def test_same_markdown_renders_in_every_theme(tmp_path, theme):
    res = base.render(SAMPLE, str(tmp_path / "deck"), format="pptx", template=theme, options={"wm": False})
    assert res.engine == "ppt_layouts" and res.path.endswith("deck.pptx") and res.pages == 16
    prs = Presentation(res.path)
    assert len(prs.slides) == res.pages
    titles = [slide_title(s) for s in prs.slides]
    expected = [p["title"] for p in pages(deck(SAMPLE)[0])]
    assert [t for t in titles if t in set(expected)] == expected          # 内容页标题依次在成稿里
    assert all(slide_text(s).strip() for s in prs.slides)                  # 没有空白页


def test_themes_are_visibly_different(tmp_path):
    looks = set()
    for theme in THEMES:
        res = base.render(SAMPLE, str(tmp_path / theme), format="pptx", template=theme, options={"wm": False})
        slide = Presentation(res.path).slides[1]
        bg = str(slide.background.fill.fore_color.rgb)
        title = next(sh for sh in slide.shapes if sh.name == "title")
        color = str(title.text_frame.paragraphs[0].runs[0].font.color.rgb)
        assert color != bg, theme                                          # 字与底色不同色
        looks.add((bg, color))
    assert len(looks) == len(THEMES)


def test_engine_failure_is_render_error_and_leaves_no_file(tmp_path, monkeypatch):
    class Boom:
        THEMES = {"business-clean": {}}

        def render_spec(self, spec, out, **kw):
            Path(out).write_bytes(b"PK\x03\x04half")
            raise RuntimeError("disk full")

    class Empty(Boom):
        def render_spec(self, spec, out, **kw):
            return {"pages": 0, "warnings": []}

    out = tmp_path / "x.pptx"
    monkeypatch.setattr(eng, "_engine", lambda: Boom())
    with pytest.raises(base.RenderError) as ei:
        eng.PptxRenderer().render(SAMPLE, str(out))
    assert "没能生成" in ei.value.message and "RuntimeError" in ei.value.reason
    assert list(tmp_path.iterdir()) == []                                  # 半截文件也清掉
    monkeypatch.setattr(eng, "_engine", lambda: Empty())
    with pytest.raises(base.RenderError):
        eng.PptxRenderer().render(SAMPLE, str(out))
    assert list(tmp_path.iterdir()) == []                                  # 不出空文件


def test_options_are_passed_through(tmp_path, monkeypatch):
    real, seen = eng._engine(), {}

    def spy(spec, out, **kw):
        seen.update(kw, spec=spec)
        return real.render_spec(spec, out, **kw)

    monkeypatch.setattr(eng, "_engine", lambda: type("Spy", (), {"THEMES": real.THEMES, "render_spec": staticmethod(spy)}))
    res = base.render(SAMPLE, str(tmp_path / "a.pptx"), format="pptx", template="gov-red",
                      options={"wm": False, "owner": "张三", "animate": True, "meta": {"汇报人": "李四", "date": "2026 年 1 月"},
                               "sources": ["用户口述"], "pages_hint": 30},
                      style_params={"ppt": {"accent": "FF0000"}})
    assert seen["theme"] == "gov-red" and seen["owner"] == "张三" and seen["wm"] is False and seen["animate"] is True
    assert seen["style_params"] == {"ppt": {"accent": "FF0000"}}
    assert seen["spec"]["meta"] == {"presenter": "李四", "date": "2026 年 1 月", "org": ""}
    assert seen["spec"]["sources"] == ["用户口述"]
    assert any("要求约 30 页" in w for w in res.warnings)
    assert base.render(SAMPLE, str(tmp_path / "b.pptx"), format="pptx").path.endswith("b.pptx")


def test_unknown_template_falls_back_with_warning(tmp_path):
    res = base.render(SAMPLE, str(tmp_path / "a"), format="pptx", template="no-such-theme")
    assert any("不认识" in w and "商务简约" in w for w in res.warnings) and res.path.endswith("a.pptx")


def test_docsource_body_and_title(tmp_path):
    src = DocSource(format="pptx", title="自定义标题", markdown=SAMPLE, template="minimal-bw",
                    options={"wm": True, "owner": "王五"})
    res = base.render(src.body, str(tmp_path / "s"), format="pptx", title=src.title, template=src.template,
                      options=src.options)
    prs = Presentation(res.path)
    assert "自定义标题" in slide_text(prs.slides[0]) and "王五" in slide_text(prs.slides[0])     # 标题与水印负责人都进了封面


def test_templates_list_six_themes():
    rows = base.templates("pptx")
    assert [r["id"] for r in rows] == list(THEMES) and {r["name"] for r in rows} == set(NAMES.values())
    assert rows[0]["name"] == "商务简约" and all(set(r) == {"id", "name", "note"} and r["note"] for r in rows)
    assert set(THEMES) == set(eng._engine().THEMES)


# ============================ 与契约对齐 / 样张 / 沙箱 ============================

@pytest.mark.parametrize("lay", eng.LAYOUTS)
def test_ranges_come_from_schema(lay):
    f = schema.PAGE_MODELS[lay].model_fields["rows" if lay in ("compare", "table") else "items"]
    lo = next(getattr(m, "min_length") for m in f.metadata if getattr(m, "min_length", None))
    hi = next(getattr(m, "max_length") for m in f.metadata if getattr(m, "max_length", None))
    assert eng._range(lay) == (lo, hi)


def test_writing_guide_covers_every_layout():
    assert eng.LAYOUTS == tuple(schema.LAYOUTS)
    assert eng.WRITING_GUIDE and eng.WRITING_GUIDE in eng.__doc__
    for lay in eng.LAYOUTS + eng.PLATFORM:
        assert f"::: {lay}" in eng.WRITING_GUIDE, lay


def test_sample_deck_covers_nine_layouts_and_passes_strict_schema():
    spec, warns = deck(SAMPLE)
    assert warns == []
    assert len(pages(spec)) == 9 and len({p["layout"] for p in pages(spec)}) == 9
    assert spec["summary"]["headline"] and spec["closing"]["text"]
    model, issues = schema.coerce(spec)
    assert not schema.rework_issues(issues) and not schema.fixed_issues(issues)
    assert len(model.chapters) == 3


def test_standalone_load_like_sandbox_worker(tmp_path):
    """模拟沙箱 worker：-P 启动、包目录不在 import 路径里，引擎按路径单独加载。"""
    code = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('pptx_engine', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "res = mod.PptxRenderer().render(open(sys.argv[2], encoding='utf-8').read(), sys.argv[3], template='gov-red')\n"
        "bad = sorted(k for k in sys.modules if k.startswith('hanhai_server') and k not in json.loads(sys.argv[4]))\n"
        "print(json.dumps({'pages': res.pages, 'path': res.path, 'bad': bad}))\n")
    p = subprocess.run([sys.executable, "-P", "-c", code, str(Path(eng.__file__)), str(HERE / "docstudio_samples_ppt.md"),
                        str(tmp_path / "out.pptx"), json.dumps(sorted(PURE))],
                       cwd=tmp_path, env=sandbox.worker_env(str(tmp_path)), capture_output=True, timeout=240)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")[-800:]
    data = json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])
    assert data["pages"] == 16 and Path(data["path"]).is_file() and data["bad"] == []
