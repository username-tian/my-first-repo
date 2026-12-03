# -*- coding: utf-8 -*-
"""出稿流水线（hanhai_server/docgen，D159 二）的单元测试。

覆盖：schema.coerce 的自动修与回炉判定；撰写→修复→降级要点页的三条路径（含「太薄」的补写）；审校各项；
stage_chain 的回退顺序；出稿分工设置的读写；build_deck 的进度回调顺序、并发上限与取消。模型调用全部用假函数
替换 llm_client.complete，不触网、不触库（设置读写那两条用 conftest 的临时 SQLite）。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docgen_pipeline.py -p no:cacheprovider -q -W ignore
"""
import asyncio
import json
import re

import httpx
import pydantic
import pytest

from conftest import run_async
from hanhai_server import config as cfg
from hanhai_server import llm_client
from hanhai_server.docgen import jsoncall, models, pipeline, planner, prompts, review, schema, writer
from hanhai_server.docgen.errors import DocgenError

FIXED, REWORK = schema.FIXED_PREFIX, schema.REWORK_PREFIX
LAYOUTS_TEXT = "bullets / cards / steps / timeline / compare / composition / kpi / roles / funnel / distribution / pairs / table"


@pytest.fixture(autouse=True)
def _no_thin(monkeypatch):
    """样例页都写得短：默认关掉「太薄 → 补写」（阈值 0），只在专门测它的用例里自己设阈值。"""
    monkeypatch.setattr(prompts, "DEFAULT_THIN_CHARS", 0)
    monkeypatch.setattr(prompts, "THIN_CHARS", {})


@pytest.fixture
def clean_settings(clean_db):
    """临时库 + 清空 settings 表（conftest 的 clean_db 收尾不清这张表，这里自己清两头）。"""
    from sqlalchemy import text
    from hanhai_server import db

    async def _clear():
        async with db.engine.begin() as conn:
            await conn.execute(text("DELETE FROM settings"))
    run_async(_clear())
    yield db
    run_async(_clear())


# ============================ 样例 ============================

def P(layout, title, **kw):
    d = {"layout": layout, "title": title, "kicker": "这页在看什么", "notes": "讲者备注。"}
    d.update(kw)
    return d


def bullets(title="要点页", n=3):
    return P("bullets", title, items=[{"head": f"要点{i}", "points": [f"第{i}条说明写满一些字，方便测试字数。", "第二条说明。"]}
                                       for i in range(n)])


def cards(title="卡片页", n=2):
    return P("cards", title, items=[{"head": f"卡片{i}", "text": "这是卡片的说明文字，写长一点。" * 2} for i in range(n)])


def kpi(title="指标页", n=3, text="指标说明文字写长一点，方便测试字数。"):
    return P("kpi", title, items=[{"value": "3,000 万", "label": f"指标{i}", "text": text} for i in range(n)])


def timeline(title="时间轴页", n=3):
    return P("timeline", title, items=[{"time": f"2027Q{i + 1}", "head": f"节点{i}", "text": "节点说明文字，写长一点方便测试。"}
                                       for i in range(n)])


def compare(title="对比页", n=3):
    return P("compare", title, columns=["维度", "我们", "友商"], rows=[[f"维度{i}", "我方做法说明文字", "友商做法说明文字"]
                                                                     for i in range(n)])


def table(title="表格页", n=2):
    return P("table", title, columns=["产品线", "2027 目标"], rows=[[f"产品{i}", "1,000 万（目标）"] for i in range(n)])


def pairs(title="对策页", n=3):
    return P("pairs", title, items=[{"head": f"风险{i}", "text": "应对说明文字写长一点。"} for i in range(n)])


def steps(title="步骤页", n=3):
    return P("steps", title, items=[{"head": f"第{i}步", "text": "步骤说明文字写长一点。", "source": "用户提供"} for i in range(n)])


def funnel(title="漏斗页", n=3):
    return P("funnel", title, items=[{"value": f"{300 - i * 100} 条", "label": f"第{i}级", "text": "层级说明文字。"} for i in range(n)])


def roles(title="分工页", n=2):
    return P("roles", title, items=[{"head": f"角色{i}", "text": "职责说明文字写长一点。", "tag": "销售"} for i in range(n)])


def composition(title="结构页", n=3):
    return P("composition", title, unit="%", items=[{"label": f"产品{i}", "value": 30, "text": "说明文字"} for i in range(n)])


def distribution(title="分布页", n=3):
    return P("distribution", title, unit="万元", items=[{"label": f"Q{i + 1}", "value": 250 * (i + 1)} for i in range(n)],
             note="按季度分布的说明文字。")


LAYOUT_BUILDERS = {"bullets": bullets, "cards": cards, "kpi": kpi, "timeline": timeline, "compare": compare,
                   "table": table, "pairs": pairs, "steps": steps, "funnel": funnel, "roles": roles,
                   "composition": composition, "distribution": distribution}


def ch(title, pages):
    return {"title": title, "pages": pages}


def deck_dict():
    """3 章 × 2 页、6 种版式、有收尾有待填、没摘要（总页数 = 1+1+3+6+1+1 = 13）。"""
    return {"title": "2027 年度销售规划", "chapters": [
        ch("目标与机会", [kpi(), timeline()]), ch("客户打法", [compare(), cards()]), ch("节奏与保障", [table(), pairs()])],
        "closing": {"text": "把国产化门槛做成准入资格", "sub": "需要管理层批准 5 项资源"}, "todo": ["2026 年完成额"]}


def page_plan(layout, title, points=None, **kw):
    d = {"layout": layout, "title": title, "kicker": "", "points": points or ["〔用户〕事实一", "〔用户〕事实二", "〔算式〕1+1=2（测算）"]}
    d.update(kw)
    return d


def plan_dict(chapters=5, per=2):
    """规划样例：每章 per 页，版式轮换（覆盖 ≥6 种）。"""
    cycle = ["kpi", "timeline", "compare", "cards", "table", "pairs", "bullets", "steps", "funnel", "roles"]
    out, k = [], 0
    for c in range(chapters):
        pages = []
        for _ in range(per):
            lay = cycle[k % len(cycle)]
            k += 1
            pages.append(page_plan(lay, f"第{c + 1}章结论式标题之{len(pages) + 1}"))
        out.append(ch(f"第{c + 1}章名", pages))
    return {"title": "全书标题", "subtitle": "副标题", "summary": {"headline": "一句结论", "points": [
        {"title": "要点一", "text": "说明"}, {"title": "要点二", "text": "说明"}, {"title": "要点三", "text": "说明"}]},
        "chapters": out, "closing": {"text": "一句主张", "sub": "一行补充"}, "todo": ["待填一"], "sources": ["用户口述"]}


def chapter_plan(pages=None, index=1, total=3):
    return {"title": "目标与机会", "tagline": "一句话", "pages": pages if pages is not None else [
        page_plan("kpi", "全年签约 3,000 万（目标）", todo=["2026 年完成额"], notes="讲算式"),
        page_plan("cards", "三类客户三种打法"),
        page_plan("timeline", "四季节奏")], "index": index, "total": total, "brief": "用户需求原文"}


GOOD = {"pages": [kpi("全年签约 3,000 万（目标）"), cards("三类客户三种打法"), timeline("四季节奏")]}
CHAIN = [("B", "http://127.0.0.1:9/v1", "k", {})]


class Fake:
    """替换 llm_client.complete：按顺序回预设的输出；记录每次调用；回填 usage 便于核对计量。"""

    def __init__(self, responses=(), handler=None):
        self.responses = list(responses)
        self.handler = handler
        self.calls = []
        self.live = 0
        self.max_live = 0

    async def __call__(self, messages, chain, *, temperature=0.2, think=False, max_tokens=None, stats=None,
                       tools=None, conv_id=None, utility=False):
        self.calls.append({"system": messages[0]["content"], "user": messages[-1]["content"],
                           "temperature": temperature, "max_tokens": max_tokens})
        if stats is not None:
            stats["model"] = chain[0][0]
            stats["usage"] = {"prompt_tokens": 100, "completion_tokens": 50}
            stats["finish_reason"] = "stop"
        assert think is False and utility is True
        if self.handler is not None:
            return await self.handler(messages)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    @property
    def n(self):
        return len(self.calls)


def J(obj):
    return json.dumps(obj, ensure_ascii=False)


def registry(monkeypatch, names=("A", "B"), default="A", allowed=None):
    """注册表桩：names 依次注册为启用的对话模型；allowed = {名字: 允许的账号列表}。"""
    entries = []
    for n in names:
        e = {"name": n, "type": "chat", "enabled": True, "is_default": n == default}
        if allowed and n in allowed:
            e["allowed_users"] = allowed[n]
        entries.append(e)
    monkeypatch.setattr(cfg, "LLM_MODEL_ENTRIES", entries)
    monkeypatch.setattr(cfg, "LLM_MODEL", default)
    monkeypatch.setattr(cfg, "model_blocked_offline", lambda m: False)
    monkeypatch.setattr(cfg, "llm_target", lambda n: ("http://127.0.0.1:9/v1", "k") if n in names else ("", ""))


def settings(monkeypatch, data=None):
    data = dict(data or {"complex": "", "fast": "", "pipeline": True})

    async def _read():
        return dict(data)
    monkeypatch.setattr(models, "read_settings", _read)


# ============================ schema：coerce ============================

def test_coerce_valid_deck_is_strictly_valid_and_round_trips():
    spec, issues = schema.coerce(deck_dict())
    assert not schema.rework_issues(issues)
    assert type(spec) is schema.DeckSpec
    again = schema.DeckSpec.model_validate(json.loads(J(schema.spec_dict(spec))))
    assert again.chapters[0].pages[0].layout == "kpi"
    assert list(schema.spec_dict(spec))[:8] == ["version", "kind", "title", "subtitle", "meta", "summary", "chapters", "closing"]
    assert list(schema.spec_dict(spec)["chapters"][0]["pages"][0])[:3] == ["layout", "title", "kicker"]


def test_coerce_cuts_extra_items_and_truncates_at_sentence_end():
    long_point = "第一句讲结论。第二句讲依据。第三句讲做法。第四句讲结果。第五句讲风险。第六句讲保障。"
    page = bullets("这是一个写得很长很长很长很长很长很长的页标题，肯定超过三十个字", n=7)
    page["items"][0]["points"] = [long_point, "", "短", "多出来的第四条"]
    spec, issues = schema.coerce({**deck_dict(), "chapters": [ch("目标", [page, kpi()])] + deck_dict()["chapters"][1:]})
    assert not schema.rework_issues(issues)
    got = spec.chapters[0].pages[0]
    assert len(got.items) == 6                                   # 7 条截到 6
    assert got.items[0].points[0] == "第一句讲结论。第二句讲依据。第三句讲做法。第四句讲结果。第五句讲风险。"   # 句末优先：40 字内最后一个句号
    assert got.items[0].points[1:] == ["短", "多出来的第四条"]      # 空条目先去掉再按上限截：第 3 条真内容留下
    assert len(got.title) <= 30 and got.title == "这是一个写得很长很长很长很长很长很长的页标题"   # 停在逗号处，逗号不留
    text = "\n".join(issues)
    assert text.count(FIXED) == 3 and "items有 7 条" in text and "points有" not in text and "title超过 30 字" in text


def test_clip_prefers_sentence_end_then_pause_then_hard_cut():
    assert schema.clip_text("这是一句很长的话，里面有逗号。后面还有一句。再来一句。", 20) == "这是一句很长的话，里面有逗号。"
    assert schema.clip_text("前面非常非常非常非常非常长了。然后一句。", 16) == "前面非常非常非常非常非常长了。"
    assert schema.clip_text("没有标点的一句话写到很长很长很长", 12) == "没有标点的一句话写到很…"
    assert schema.clip_text("短句。", 30) == "短句。"


def test_clip_does_not_leave_an_unclosed_bracket():
    """截口落在括号里：退到那个没合上的括号之前；括号里才是正文（退回去丢一半以上）就照原样交出去。"""
    s = "单卡采购成本相对更低，报价空间更大（待填：具体价格与折扣区间，需与厂商确认后补充）"
    assert schema.clip_text(s, 30) == "单卡采购成本相对更低，报价空间更大"
    assert schema.clip_text("报价空间更大（待填）。后面还有很长很长的说明文字，需要截断", 20) == "报价空间更大（待填）。"
    whole = "（这里才是正文的全部内容，而且写得特别长，根本退不回去），后面"
    assert schema.clip_text(whole, 16) == "（这里才是正文的全部内容"              # 退回去只剩空串：半截括号照交
    assert schema.clip_text("他说「我们（客户）都要私有化部署」，然后", 12) == "他说「我们（客户）都要…"
    assert schema._unclosed("（合上了）「也合上了」") == -1 and schema._unclosed("「外（内」") == 0
    # 停在顿号上、后面只带了一小截（「…，负责从立项」）：不成句，退到上一个逗号；带的一大截（成句）照留
    s = "主攻军校与军企客户，聚焦私有化部署大单，牵头整合平台与两条GPU路线的整机方案，负责从立项、需求摸底到签约回款的全流程跟进。"
    n = s.index("、需求") + 1
    assert schema.clip_text(s, n) == "主攻军校与军企客户，聚焦私有化部署大单，牵头整合平台与两条GPU路线的整机方案"
    s2 = "主攻军校与军企客户，聚焦私有化部署大单，牵头整合平台与两条GPU路线的整机方案、服务器存储与算力租赁一起交付、按季度复盘。"
    n2 = s2.index("一起交付、") + len("一起交付、")
    assert schema.clip_text(s2, n2).endswith("一起交付")


def test_coerce_fills_optional_fields_and_converts_wrong_types():
    page = kpi()
    page.pop("kicker"), page.pop("notes")
    page["items"][0]["value"] = 3000
    dist = distribution()
    dist["items"][0]["value"] = "45%"
    deck = deck_dict()
    deck["chapters"][0] = ch("一、目标与机会", [page, dist])
    deck["theme"] = "model-wrote-this"
    spec, issues = schema.coerce(deck)
    assert not schema.rework_issues(issues)
    assert spec.chapters[0].title == "目标与机会"                 # 自带序号去掉（引擎自己排号）
    assert spec.chapters[0].pages[0].kicker == "" and spec.chapters[0].pages[0].notes == ""
    assert spec.chapters[0].pages[0].items[0].value == "3000"    # 数字写成数字 → 文字
    assert spec.chapters[0].pages[1].items[0].value == 45        # "45%" → 45
    assert spec.theme == ""                                      # 样式包由平台填
    assert "由「45%」解析为 45" in "\n".join(issues)


def test_coerce_unknown_layout_is_rework_not_autofix():
    bad = P("chart", "画个图", items=[{"head": "a", "text": "b"}])
    spec, issues = schema.coerce({**deck_dict(), "chapters": [ch("目标", [bad, kpi(), timeline()])] + deck_dict()["chapters"][1:]})
    rework = schema.rework_issues(issues)
    assert len(rework) == 1 and "第1章第1页 layout=「chart」不是可用版式" in rework[0]
    assert [p.layout for p in spec.chapters[0].pages] == ["kpi", "timeline"]    # 那一页没进结果，其余照常


def test_coerce_too_few_items_and_matrix_mismatch_are_rework():
    spec, issues = schema.coerce({**deck_dict(), "chapters": [ch("目标", [cards(n=1), kpi()])] + deck_dict()["chapters"][1:]})
    assert any("items只有 1 条，少于下限 2" in s for s in schema.rework_issues(issues))
    bad = compare()
    bad["rows"][1] = ["只有两格", "对不上"]
    spec, issues = schema.coerce({**deck_dict(), "chapters": [ch("目标", [bad, kpi()])] + deck_dict()["chapters"][1:]})
    assert any("行列数对不上" in s for s in schema.rework_issues(issues))
    assert spec.chapters[0].pages[0].layout == "kpi"


def test_coerce_matrix_autofixes_extra_columns_and_object_rows():
    page = compare()
    page["columns"].append("第四列")
    page["rows"][0] = {"维度": "价格", "我们": "低", "友商": "高", "多余": "x"}
    spec, issues = schema.coerce({**deck_dict(), "chapters": [ch("目标", [page, kpi()])] + deck_dict()["chapters"][1:]})
    assert not schema.rework_issues(issues)
    got = spec.chapters[0].pages[0]
    assert got.columns == ["维度", "我们", "友商"] and got.rows[0] == ["价格", "低", "高"]


def test_coerce_drops_broken_optional_blocks_as_fixed():
    deck = deck_dict()
    deck["summary"] = {"headline": "结论", "points": [{"title": "a", "text": "b"}, {"title": "c", "text": "d"}]}
    deck["todo"] = [f"待填{i}" for i in range(15)]
    spec, issues = schema.coerce(deck)
    assert spec.summary is None and len(spec.todo) == 12
    assert not schema.rework_issues(issues)
    assert any("摘要不合规" in s and s.startswith(FIXED) for s in issues)


def test_coerce_keeps_partial_chapter_and_flags_rework():
    spec, issues = schema.coerce({"title": "x", "chapters": [ch("只有一页", [P("nope", "坏页"), kpi()])]})
    assert len(spec.chapters) == 1 and len(spec.chapters[0].pages) == 1     # 章留着，不因坏一页丢整章
    assert any("第1章.pages只有 1 条" in s for s in schema.rework_issues(issues))
    assert any("chapters只有 1 条，少于下限 3" in s for s in schema.rework_issues(issues))


def test_coerce_pages_detail_reports_each_page():
    per = schema.coerce_pages_detail([kpi(), P("chart", "x"), cards(n=1)], "第2章")
    assert per[0][0] is not None and per[1][0] is None and per[2][0] is None
    assert per[1][1] == [REWORK + f"第2章第2页 layout=「chart」不是可用版式（可用：{LAYOUTS_TEXT}）"]
    pages, issues = schema.coerce_pages([kpi(), P("chart", "x")], "第2章")
    assert len(pages) == 1 and len(issues) == 1


def test_strict_model_alone_rejects_contract_violations():
    bad = kpi()
    bad["items"][0]["label"] = ""
    with pytest.raises(pydantic.ValidationError):
        schema.KpiPage.model_validate(bad)
    with pytest.raises(pydantic.ValidationError):
        schema.DeckSpec.model_validate({**deck_dict(), "chapters": deck_dict()["chapters"][:2]})
    with pytest.raises(pydantic.ValidationError):                      # bullets 带 points 时 head ≤16
        schema.BulletItem.model_validate({"head": "这是一个明显超过十六个字的小标题没问题", "points": ["说明"]})


def test_spec_stats_counts_pages_layouts_and_chars():
    spec, _ = schema.coerce(deck_dict())
    st = schema.spec_stats(spec)
    assert st["chapters"] == 3 and st["content_pages"] == 6 and st["layout_kinds"] == 6
    assert st["pages"] == 1 + 1 + 3 + 6 + 1 + 1 == 13                  # 封面+目录+章节页+内容+待填+收尾（没摘要）
    assert st["avg_chars"] > 0 and st["empty_notes"] == 0
    st2 = schema.spec_stats(plan_dict(5, 2))
    assert st2["pages"] == 1 + 1 + 1 + 5 + 10 + 1 + 1 == 20 and st2["layout_kinds"] >= 6


def test_coerce_plan_validates_layouts_and_page_counts():
    plan = plan_dict(3, 2)
    plan["chapters"][1]["pages"][0]["layout"] = "unknown"
    obj, issues = schema.coerce_plan(plan)
    assert any("不是可用版式" in s for s in schema.rework_issues(issues))
    assert any("第2章.pages只有 1 条" in s for s in schema.rework_issues(issues))
    obj, issues = schema.coerce_plan(plan_dict(3, 7))                 # 每章 7 页 → 截到 5（自动修）
    assert not schema.rework_issues(issues) and all(len(c.pages) == 5 for c in obj.chapters)


# ============================ writer：三条路径 ============================

def test_write_chapter_first_pass_is_used(monkeypatch):
    fake = Fake([J(GOOD)])
    monkeypatch.setattr(llm_client, "complete", fake)
    stats = {"calls": [], "events": []}
    pages, issues = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN, stats=stats))
    assert fake.n == 1 and not schema.rework_issues(issues)
    assert [p["layout"] for p in pages] == ["kpi", "cards", "timeline"]
    assert [p["title"] for p in pages] == ["全年签约 3,000 万（目标）", "三类客户三种打法", "四季节奏"]
    assert "【本章】第 1 章：目标与机会" in fake.calls[0]["user"] and "《全书》" in fake.calls[0]["user"]
    assert "| `kpi` | 关键数字 |" in fake.calls[0]["user"] and "| `compare`" not in fake.calls[0]["user"]   # 只附本章用到的版式表
    assert stats["chapters"][0]["repair"] is False and stats["chapters"][0]["pages"] == 3


def test_write_chapter_repairs_an_invalid_page_once(monkeypatch):
    first = J({"pages": [kpi("全年签约 3,000 万（目标）"), cards("三类客户三种打法", n=1), timeline("四季节奏")]})
    fake = Fake([first, J({"pages": [cards("三类客户三种打法")]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    stats = {"calls": [], "events": []}
    pages, issues = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN, stats=stats))
    assert fake.n == 2
    fix_prompt = fake.calls[1]["user"]
    assert "没通过平台校验的页面" in fix_prompt and "少于下限 2" in fix_prompt and "三类客户三种打法" in fix_prompt
    assert "四季节奏" not in fix_prompt                                   # 只重写坏的那一页
    assert [p["layout"] for p in pages] == ["kpi", "cards", "timeline"] and len(pages[1]["items"]) == 2
    assert not [s for s in issues if "降级" in s]
    assert stats["chapters"][0]["repair"] is True and stats["chapters"][0]["downgraded"] == 0


def test_write_chapter_downgrades_to_bullets_when_repair_fails(monkeypatch):
    bad = {"layout": "chart", "title": "四季节奏", "items": [{"head": "春", "text": "春季跑资质"}, {"head": "夏", "text": "夏季跑样板"}]}
    fake = Fake([J({"pages": [kpi("全年签约 3,000 万（目标）"), cards("三类客户三种打法"), bad]}), J({"pages": [bad]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    stats = {"calls": [], "events": []}
    pages, issues = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN, stats=stats))
    assert fake.n == 2
    assert [p["layout"] for p in pages] == ["kpi", "cards", "bullets"]
    down = pages[2]
    assert down["title"] == "四季节奏" and 3 <= len(down["items"]) <= 6
    heads = [it["head"] for it in down["items"]]
    assert any("春季跑资质" in h for h in heads) and any("事实一" in h for h in heads)   # 原稿文字 + 规划要点平铺
    assert schema.coerce_page(down)[0] is not None
    assert any("第1章第3页" in s and "已降级为要点页" in s and s.startswith(FIXED) for s in issues)
    assert stats["chapters"][0]["downgraded"] == 1 and any("降级" in e for e in stats["events"])


def test_write_chapter_enriches_thin_page_but_never_downgrades_a_valid_one(monkeypatch):
    monkeypatch.setattr(prompts, "THIN_CHARS", {"kpi": 200})            # 这条用例只对 kpi 打开「太薄 → 补写」
    thin = kpi("全年签约 3,000 万（目标）", text="短")
    rich = kpi("全年签约 3,000 万（目标）", text="补写之后的说明文字，明显更长了。" * 4)
    assert schema.page_chars(thin) < 200 < schema.page_chars(rich)
    fake = Fake([J({"pages": [thin, cards("三类客户三种打法"), timeline("四季节奏")]}), J({"pages": [rich]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, _ = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN))
    assert fake.n == 2 and "明显更长" in pages[0]["items"][0]["text"] and "太薄" in fake.calls[1]["user"]
    assert "（共 1 页）" in fake.calls[1]["user"] and "四季节奏" not in fake.calls[1]["user"]   # 只补薄的那一页
    fake = Fake([J({"pages": [thin, cards("三类客户三种打法"), timeline("四季节奏")]}), J({"pages": [thin]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, issues = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN))
    assert fake.n == 2 and pages[0]["layout"] == "kpi" and not any("降级" in s for s in issues)   # 没变厚：留原稿


def test_write_chapter_restores_planned_title_and_layout(monkeypatch):
    swapped = J({"pages": [timeline("被彻底改写的另一个标题"), cards("全年签约 3,000 万（目标）"), cards("三类客户三种打法")]})
    fake = Fake([swapped, J({"pages": [kpi("全年签约 3,000 万（目标）")]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, issues = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN))
    assert fake.n == 2
    assert [p["layout"] for p in pages] == ["kpi", "cards", "timeline"]       # 顺序打乱也按版式 + 标题对回规划
    assert pages[0]["layout"] == "kpi" and pages[2]["title"] == "四季节奏"    # 版式不对的重写；标题被改的按规划恢复
    assert "版式应为 kpi，写成了 cards" in fake.calls[1]["user"]
    assert any("title 与规划不一致，已按规划恢复" in s for s in issues)


def test_write_chapter_carried_pages_skip_the_model(monkeypatch):
    cp = chapter_plan()
    cp["pages"][1] = {"layout": "cards", "title": "沿用页", "keep": "P1.2", "keep_page": cards("沿用页")}
    fake = Fake([J({"pages": [kpi("全年签约 3,000 万（目标）"), timeline("四季节奏")]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, _ = run_async(writer.write_chapter(cp, deck_title="全书", chain_fast=CHAIN))
    assert fake.n == 1 and "沿用页" not in fake.calls[0]["user"]
    assert [p["title"] for p in pages] == ["全年签约 3,000 万（目标）", "沿用页", "四季节奏"]


def test_write_chapter_parse_failure_retries_at_temperature_zero(monkeypatch):
    fake = Fake(["抱歉，我先说明一下思路……", J(GOOD)])
    monkeypatch.setattr(llm_client, "complete", fake)
    stats = {"calls": [], "events": []}
    pages, _ = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN, stats=stats))
    assert fake.n == 2 and fake.calls[0]["temperature"] == 0.3 and fake.calls[1]["temperature"] == 0.0
    assert "只输出 JSON" in fake.calls[1]["user"] and len(pages) == 3
    assert any("不是可解析的 JSON" in e for e in stats["events"])
    fake = Fake(["不是JSON", "还不是JSON", "仍然不是JSON"])                       # 三次都不行 → DocgenError
    monkeypatch.setattr(llm_client, "complete", fake)
    with pytest.raises(DocgenError, match="三次都没有返回可解析的 JSON") as e:
        run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN))
    assert e.value.stage == "write" and "最后一次机会" in fake.calls[2]["user"] and fake.calls[2]["temperature"] == 0.0


def test_rate_limit_backs_off_then_succeeds(monkeypatch):
    def _429():
        req = httpx.Request("POST", "http://x")
        return httpx.HTTPStatusError("HTTP 429", request=req, response=httpx.Response(429, request=req))
    fake = Fake([_429(), _429(), J(GOOD)])
    monkeypatch.setattr(llm_client, "complete", fake)
    monkeypatch.setattr(jsoncall, "PAUSE_429", (0, 0))
    stats = {"calls": [], "events": []}
    pages, _ = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN, stats=stats))
    assert fake.n == 3 and len(pages) == 3
    assert sum(1 for e in stats["events"] if "限流" in e) == 2
    assert [c["error"] for c in stats["calls"]] == ["HTTP 429", "HTTP 429", ""]   # 失败的调用也留痕
    fake = Fake([_429(), _429(), _429(), _429()])                              # 退避两次仍限流 → DocgenError
    monkeypatch.setattr(llm_client, "complete", fake)
    with pytest.raises(DocgenError, match="模型调用失败"):
        run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN))


def test_pages_of_accepts_wrappers():
    assert len(writer.pages_of({"pages": [kpi()]})) == 1
    assert len(writer.pages_of([{"page": kpi()}, cards()])) == 2
    assert len(writer.pages_of({"data": {"pages": [kpi()]}})) == 1
    assert writer.pages_of({"ok": True}) == [] and writer.pages_of("x") == []


# ============================ planner ============================

def test_plan_happy_path(monkeypatch):
    fake = Fake([J(plan_dict(4, 3))])
    monkeypatch.setattr(llm_client, "complete", fake)
    stats = {"calls": [], "events": []}
    plan, issues = run_async(planner.plan("做一份 2027 年销售规划", chain_complex=[("A", "", "", {})], stats=stats,
                                          pages_hint=18, kb_extras=[{"doc_title": "制度", "page_no": 3, "content": "差旅标准"}]))
    assert not schema.rework_issues(issues) and len(plan["chapters"]) == 4
    assert plan["chapters"][0]["pages"][0]["points"] and "keep_page" not in plan["chapters"][0]["pages"][0]
    user = fake.calls[0]["user"]
    assert fake.calls[0]["system"] == prompts.PLAN_SYSTEM and "2027 年销售规划" in user
    assert "《制度》第 3 页：差旅标准" in user and "用户要求 18 页" in user
    for row in prompts.LAYOUT_TABLE_MD.splitlines()[2:]:
        assert row in user                                                  # 版式表原文
    assert "只输出一个 JSON 对象" in fake.calls[0]["system"] and "【重出规则】" not in user
    assert stats["budget"]["chapters"] == 4 and stats["budget"]["content_pages"] == 9


def test_plan_retries_on_non_json_then_repairs_rework_once(monkeypatch):
    good = plan_dict(3, 2)
    bad = plan_dict(2, 2)                                                   # 只有 2 章 → 需回炉
    fake = Fake(["我先想一下：[", J(bad), J(good)])
    monkeypatch.setattr(llm_client, "complete", fake)
    plan, issues = run_async(planner.plan("需求", chain_complex=[("A", "", "", {})]))
    assert fake.n == 3 and len(plan["chapters"]) == 3 and fake.calls[1]["temperature"] == 0.0
    assert issues[0].startswith(FIXED) and "第一稿规划有" in issues[0] and "重规划" in issues[0]
    assert "错误清单" in fake.calls[2]["user"] and "chapters只有 2 条" in fake.calls[2]["user"]
    assert fake.calls[2]["temperature"] == 0.3                               # 修复轮是正常温度
    fake = Fake([J(bad), J(bad)])
    monkeypatch.setattr(llm_client, "complete", fake)
    with pytest.raises(DocgenError) as e:
        run_async(planner.plan("需求", chain_complex=[("A", "", "", {})]))
    assert e.value.stage == "plan" and "规划未通过校验" in str(e.value) and fake.n == 2   # 只修一次


def test_plan_resolves_keep_against_previous_spec(monkeypatch):
    previous = {"title": "上一版", "chapters": [ch("目标与机会", [kpi("上一版第 1 页")])]}   # 第 1 章只有 1 页
    plan_raw = plan_dict(3, 2)
    plan_raw["chapters"][0]["pages"][0] = {"layout": "kpi", "title": "随便写", "keep": "P1.1"}
    plan_raw["chapters"][0]["pages"][1] = {"layout": "cards", "title": "查无此页", "keep": "P9.9", "points": ["〔用户〕有要点就重写"]}
    fake = Fake([J(plan_raw)])
    monkeypatch.setattr(llm_client, "complete", fake)
    plan, issues = run_async(planner.plan("改一下", chain_complex=[("A", "", "", {})], previous=previous,
                                          feedback="第 1 页再具体点"))
    p0, p1 = plan["chapters"][0]["pages"]
    assert p0["keep_page"]["title"] == "上一版第 1 页" and p0["layout"] == "kpi" and p0["title"] == "上一版第 1 页"
    assert "keep_page" not in p1 and "keep" not in p1 and p1["points"]                     # 对不上的引用 → 改为重写
    assert any("对不上上一版，改为重写" in s for s in issues)
    user = fake.calls[0]["user"]
    assert "P1.1 [kpi] 上一版第 1 页" in user and "【用户意见】" in user and "【重出规则】" in user


def test_page_budget_follows_contract_bounds():
    b = prompts.page_budget(None)
    assert (b["chapters"], b["content_pages"], b["split"]) == (4, 10, [3, 3, 2, 2])
    assert prompts.page_budget(16)["total"] in (15, 16) and prompts.page_budget(10)["short"] is True
    assert prompts.page_budget(10)["summary"] is False and prompts.page_budget(12)["total"] == 12
    for n in (14, 15, 16, 18, 20, 22, 25, 30):
        b = prompts.page_budget(n)
        assert 3 <= b["chapters"] <= 5 and all(2 <= x <= 5 for x in b["split"]) and sum(b["split"]) == b["content_pages"]
        assert b["total"] - 1 <= n <= b["total"] + 2, n
    assert "最少 12 页" in prompts.budget_text(prompts.page_budget(10))
    assert planner.parse_page_id("P2.3") == (2, 3) and planner.parse_page_id("x") is None


# ============================ review ============================

def test_review_flags_duplicates_dedupes_todo_and_notes_numbers():
    deck = deck_dict()
    deck["chapters"][0] = ch("目标与机会", [kpi("全年签约 3,000 万"), timeline("节奏")])
    deck["chapters"][1] = ch("目标与机会", [compare("全年签约 3000万"), cards()])
    deck["todo"] = ["2026 年完成额", "2026年完成额", "资质清单"]
    spec, _ = schema.coerce(deck)
    rep = review.review(spec)
    assert ["全年签约3000万", ["第1章第1页", "第2章第1页"]] in rep.duplicate_titles
    assert ["目标与机会", ["第1章", "第2章"]] in rep.duplicate_titles
    assert rep.todo_duplicates == ["2026年完成额"] and spec.todo == ["2026 年完成额", "资质清单"]
    assert len(rep.number_inconsistencies) == 1 and "「3,000万」" in rep.number_inconsistencies[0] and "「3000万」" in rep.number_inconsistencies[0]
    assert rep.notes_appended == 1 and "【审校】数字写法" in spec.chapters[1].pages[0].notes      # 只记在写法不同的后一页
    assert "【审校】" not in spec.chapters[0].pages[0].notes and len(spec.chapters[1].pages[0].notes) <= 200
    assert type(schema.DeckSpec.model_validate(spec.model_dump())).__name__ == "DeckSpec"   # 写了备注之后仍合法
    d = spec.model_dump()
    review.review(d)                                                         # dict 输入：就地改 todo
    assert d["todo"] == spec.todo


def test_review_counts_layouts_chars_notes_and_hint_lines():
    spec, _ = schema.coerce(deck_dict())
    for c in spec.chapters:
        for p in c.pages:
            p.notes = ""
    rep = review.review(spec)
    assert rep.pages == 13 and rep.content_pages == 6 and rep.layout_kinds == 6
    assert rep.empty_notes == ["第1章第1页", "第1章第2页", "第2章第1页", "第2章第2页", "第3章第1页", "第3章第2页"]
    assert rep.avg_chars < 250 and rep.passed is False
    hints = "\n".join(rep.score_hints)
    assert "[未达标] 内容页均字数" in hints and "[达标] 版式 6 种" in hints and "讲者备注：0 页有、6 页为空" in hints
    assert rep.as_dict()["layout_kinds"] == 6


def test_review_passes_when_all_lines_are_met(monkeypatch):
    deck = deck_dict()
    deck["summary"] = {"headline": "结论", "points": [{"title": "a", "text": "b"}, {"title": "c", "text": "d"},
                                                      {"title": "e", "text": "f"}]}
    spec, _ = schema.coerce(deck)
    rep = review.review(spec)                       # 14 页、6 种版式、备注齐全，但均字数不到 250
    assert rep.pages == 14 and rep.passed is False and "[未达标] 内容页均字数" in "\n".join(rep.score_hints)
    monkeypatch.setattr(review, "MIN_AVG_CHARS", 50)
    rep = review.review(spec)
    assert rep.passed is True and "[达标] 内容页均字数" in "\n".join(rep.score_hints)
    assert review.review(deck, pages_hint=16).passed is False          # 用户点名 16 页却出了 14 页：按提示算
    assert review.review(deck, pages_hint=14).passed is True
    rep = review.review(deck, pages_hint=10)                            # 点名 10 页低于契约下限：按下限 12 页算
    assert rep.passed is True and "低于契约下限 12 页" in rep.score_hints[0]


def test_review_on_loose_dict_reports_page_count_violations_and_order():
    deck = deck_dict()
    deck["chapters"][0]["pages"] = [timeline("节奏", n=3)] * 6          # 6 页 → 越界
    f = funnel("漏斗")
    f["items"] = [{"value": "10 条", "label": "a", "text": "t"}, {"value": "300 条", "label": "b", "text": "t"},
                  {"value": "50 条", "label": "c", "text": "t"}]
    deck["chapters"][1]["pages"] = [f, cards()]
    rep = review.review(deck, pages_hint=16)
    assert rep.chapter_pages == ["第1章 6 页（应 2–5）"]
    assert any("funnel 没有自上而下逐级收窄" in s for s in rep.order_notes)
    assert rep.passed is False
    assert review.review({**deck_dict(), "chapters": deck_dict()["chapters"][:2]}).chapter_count == "共 2 章（应 3–5）"


# ============================ models：选链与设置 ============================

def test_stage_chain_fallback_order(monkeypatch):
    registry(monkeypatch, ("A", "B", "C"), default="B")
    # 没配：complex → 账号默认 B；fast → 注册表里该账号可用的第一个 A
    assert models.chain_for("u", "complex")[0][0] == "B" and models.chain_for("u", "fast")[0][0] == "A"
    # 配了且在名单里：用设置值
    assert models.chain_for("u", "complex", "A", {"complex": "C"})[0][0] == "C"
    assert models.chain_for("u", "fast", "A", {"fast": "C"})[0][0] == "C"
    chain = models.chain_for("u", "complex", "A", {"complex": "C"})
    assert chain[0] == ("C", "http://127.0.0.1:9/v1", "k", cfg.model_entry("C"))      # build_chain 形态
    # 设置值、第一个可用、账号默认都调不通时 → fallback（用户手选的模型）；没有 fallback → 空链
    monkeypatch.setattr(cfg, "llm_target", lambda n: ("http://127.0.0.1:9/v1", "k") if n == "C" else ("", ""))
    assert models.chain_for("u", "fast", "C")[0][0] == "C" and models.chain_for("u", "complex", "C")[0][0] == "C"
    assert models.chain_for("u", "complex") == [] and models.chains_from("u")["models"] == {"complex": "", "fast": ""}
    registry(monkeypatch, ("A", "B", "C"), default="B")
    settings(monkeypatch)

    async def scenario():
        return [(await models.stage_chain("u", "complex"))[0][0], (await models.stage_chain("u", "fast", "C"))[0][0]]
    assert run_async(scenario()) == ["B", "A"]           # async 版读库后同口径：没配 → 默认 / 第一个


def test_stage_chain_falls_back_when_setting_not_allowed(monkeypatch):
    registry(monkeypatch, ("A", "B", "C"), default="B", allowed={"C": ["zhang"]})
    assert models.chain_for("u", "complex", "", {"complex": "C"})[0][0] == "B"      # 设置值不在名单 → 账号默认
    assert models.chain_for("u", "fast", "", {"fast": "C"})[0][0] == "A"            # → 注册表里第一个
    assert models.chain_for("u", "complex", "C")[0][0] == "B"                        # fallback 不在名单 → 不用
    assert models.chain_for("zhang", "complex", "", {"complex": "C"})[0][0] == "C"  # 在名单里的账号照用
    monkeypatch.setattr(cfg, "LLM_MODEL_ENTRIES", [])
    assert models.chain_for("u", "complex", "A") == []                                # 一个可用模型都没有 → 空链
    assert models.chains_from("u", "A", {"complex": "", "fast": ""})["models"] == {"complex": "", "fast": ""}
    with pytest.raises(ValueError):
        models.chain_for("u", "slow")


def test_stage_models_settings_round_trip(clean_settings):
    async def scenario():
        assert await models.get_stage_models() == {"complex": "", "fast": ""}
        assert await models.pipeline_enabled() is True                           # 默认开
        out = await models.set_stage_models({"complex": "glm-5.4", "fast": "glm-5.3-flash"}, {"glm-5.4", "glm-5.3-flash"})
        assert out == {"complex": "glm-5.4", "fast": "glm-5.3-flash", "enabled": True}
        assert await models.get_stage_models() == {"complex": "glm-5.4", "fast": "glm-5.3-flash"}
        out = await models.set_stage_models({"fast": "glm-5.3"}, {"glm-5.4", "glm-5.3"})   # 没出现的角色 = 恢复默认
        assert out["complex"] == "" and out["fast"] == "glm-5.3"
        with pytest.raises(ValueError, match="不在可选名单内"):
            await models.set_stage_models({"complex": "nope"}, {"glm-5.4"})
        assert await models.get_stage_models() == {"complex": "", "fast": "glm-5.3"}    # 非法值不落库
        await models.set_pipeline_enabled(False)
        assert await models.pipeline_enabled() is False
        assert (await models.set_stage_models({}, set()))["enabled"] is False
        await models.set_pipeline_enabled(True)
        assert await models.pipeline_enabled() is True and (await models.read_settings())["pipeline"] is True
    run_async(scenario())


def test_read_settings_tolerates_bad_rows(clean_settings):
    from sqlalchemy import text

    async def scenario():
        async with clean_settings.async_session() as s:
            s.add(clean_settings.Setting(key=models.KEY_MODELS, value="{不是 json"))
            s.add(clean_settings.Setting(key=models.KEY_PIPELINE, value="off"))
            await s.commit()
        assert await models.read_settings() == {"complex": "", "fast": "", "pipeline": False}
        async with clean_settings.async_session() as s:
            await s.execute(text("DELETE FROM settings"))
            await s.commit()
    run_async(scenario())


# ============================ pipeline：build_deck ============================

class Router(Fake):
    """按提示词分流：规划提示词 → 规划 JSON；撰写提示词 → 按规划里那一章的页生成合法成稿页。"""

    def __init__(self, plan, delay=0.03):
        super().__init__(handler=self.route)
        self.plan = plan
        self.delay = delay
        self.on_write = None

    async def route(self, messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system == prompts.PLAN_SYSTEM:
            self.calls[-1]["stage"] = "plan"
            return J(self.plan)
        m = re.search(r"【本章】第 (\d+) 章", user)
        self.calls[-1]["stage"] = f"write{m.group(1) if m else '?'}"
        self.live += 1
        self.max_live = max(self.max_live, self.live)
        try:
            if self.on_write is not None:
                self.on_write()
            await asyncio.sleep(self.delay)
        finally:
            self.live -= 1
        pages = self.plan["chapters"][int(m.group(1)) - 1]["pages"]
        return J({"pages": [LAYOUT_BUILDERS[p["layout"]](p["title"]) for p in pages]})


def test_build_deck_progress_order_and_concurrency_cap(monkeypatch):
    registry(monkeypatch, ("A", "B"))
    settings(monkeypatch, {"complex": "A", "fast": "B", "pipeline": True})
    router = Router(plan_dict(5, 2), delay=0.05)
    monkeypatch.setattr(llm_client, "complete", router)
    seen = []

    async def scenario():
        return await pipeline.build_deck("做一份销售规划 PPT", username="u", pinned="A", progress=seen.append)
    res = run_async(scenario())
    assert [c["stage"] for c in router.calls] == ["plan", "write1", "write2", "write3", "write4", "write5"]
    assert 1 <= router.max_live <= 3                                              # 并发上限 3：5 章分两批
    assert res.stats["models"] == {"complex": "A", "fast": "B"}
    assert res.stats["stages"]["plan"]["calls"] == 1 and res.stats["stages"]["write"]["calls"] == 5
    assert res.stats["stages"]["write"]["max_concurrency"] == router.max_live
    assert res.stats["stages"]["plan+write"]["seconds"] >= 0.1
    # 进度顺序：规划 → 规划结果 → 撰写 1..5（进入并发区的顺序）→ 审校
    kinds = [re.match(r"规划大纲|撰写第 (\d)/5 章|审校", s).group(0).split("：")[0] for s in seen]
    assert kinds[0] == "规划大纲" and kinds[1] == "规划大纲" and kinds[-1] == "审校"
    assert [k for k in kinds if k.startswith("撰写第")] == [f"撰写第 {i}/5 章" for i in range(1, 6)]
    assert kinds.index(writes := "撰写第 1/5 章") > 1 and kinds.index("审校") > kinds.index("撰写第 5/5 章")
    # 成稿
    assert not schema.rework_issues(res.issues) and len(res.spec["chapters"]) == 5
    spec = schema.DeckSpec.model_validate(res.spec)                     # 规格可直接送渲染
    assert len(spec.chapters[0].pages) == 2 and spec.meta.date and res.spec["theme"] == ""
    assert res.review.passed is False and res.review.pages == 20 and res.review.layout_kinds >= 6
    assert res.plan["title"] == "全书标题" and res.spec["todo"] == ["待填一"]
    assert router.calls[0]["max_tokens"] == planner.PLAN_MAX_TOKENS and router.calls[1]["max_tokens"] == writer.WRITE_MAX_TOKENS
    assert res.stats["stages"]["plan"]["completion_tokens"] == 50 and res.stats["stages"]["write"]["completion_tokens"] == 250


def test_build_deck_async_progress_and_cancel(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    router = Router(plan_dict(3, 2))
    monkeypatch.setattr(llm_client, "complete", router)
    seen = []

    async def prog(text):                   # 异步进度回调也行
        seen.append(text)
    ev = asyncio.Event()

    async def scenario():
        ev.set()
        with pytest.raises(asyncio.CancelledError):
            await pipeline.build_deck("需求", username="u", progress=prog, cancel=ev)
        assert seen == [] and router.n == 0                        # 开工前就取消：不调模型
        ev2 = asyncio.Event()
        router.on_write = ev2.set                                     # 第一次撰写调用一开始就置位
        with pytest.raises(asyncio.CancelledError):
            await pipeline.build_deck("需求", username="u", progress=prog, cancel=ev2)
        assert seen[-1].startswith("撰写第") and router.live == 0    # 在途的撰写被掐断、没有留悬挂
    run_async(scenario())


def test_build_deck_failures_raise_docgen_error(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch, {"complex": "", "fast": "", "pipeline": False})

    async def off():
        with pytest.raises(DocgenError, match="已关闭") as e:
            await pipeline.build_deck("需求", username="u")
        assert e.value.stage == "config"
    run_async(off())
    settings(monkeypatch, {"complex": "", "fast": "", "pipeline": True})
    monkeypatch.setattr(cfg, "LLM_MODEL_ENTRIES", [])

    async def none():
        with pytest.raises(DocgenError, match="没有可用的模型"):
            await pipeline.build_deck("需求", username="u")
    run_async(none())
    registry(monkeypatch, ("A",))
    monkeypatch.setattr(llm_client, "complete", Fake(["不是 JSON", "还不是 JSON", "仍然不是 JSON"]))

    async def parse():
        with pytest.raises(DocgenError) as e:
            await pipeline.build_deck("需求", username="u")
        assert e.value.stage == "plan" and len(e.value.stats.get("calls") or []) == 3   # 失败也带出已花掉的调用
    run_async(parse())


def test_build_deck_carries_kept_pages_without_writing_them(monkeypatch):
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    plan = plan_dict(3, 2)
    plan["chapters"][0]["pages"][1] = {"layout": "timeline", "title": "随便", "keep": "P1.2"}      # 沿用上一版第 2 页
    previous = {"title": "上一版", "chapters": [ch("第1章名", [kpi("旧页1"), timeline("沿用页")])]}
    router = Router(plan)
    monkeypatch.setattr(llm_client, "complete", router)

    async def scenario():
        return await pipeline.build_deck("需求", username="u", previous=previous, feedback="只改第 1 页")
    res = run_async(scenario())
    assert "沿用页" not in router.calls[1]["user"]                       # 第 1 章只把要写的那一页交给模型
    assert res.spec["chapters"][0]["pages"][1]["title"] == "沿用页" and res.spec["chapters"][0]["pages"][1]["layout"] == "timeline"
    assert len(res.spec["chapters"][0]["pages"]) == 2 and res.stats["chapters"][0]["kept"] == 1
    assert res.stats["stages"]["write"]["calls"] == 3


def test_call_json_records_model_tokens_and_truncation(monkeypatch):
    def truncated():
        return J(plan_dict(3, 2))[:-40]
    fake = Fake([truncated(), J(plan_dict(3, 2))])
    real = fake.__call__

    async def with_length(messages, chain, **kw):
        out = await real(messages, chain, **kw)
        if len(fake.calls) == 1:
            kw["stats"]["finish_reason"] = "length"
        return out
    monkeypatch.setattr(llm_client, "complete", with_length)
    stats = {"calls": [], "events": []}
    data = run_async(jsoncall.call_json([{"role": "user", "content": "x"}], [("A", "", "", {})], max_tokens=100, stats=stats))
    assert isinstance(data, dict) and fake.calls[1]["max_tokens"] == 200 and fake.calls[1]["temperature"] == 0.0
    assert any("截断" in e for e in stats["events"])
    assert jsoncall.stage_totals(stats) == {"calls": 2, "prompt_tokens": 200, "completion_tokens": 100}
    assert stats["calls"][0]["model"] == "A" and stats["calls"][0]["finish"] == "length"
    with pytest.raises(DocgenError):
        run_async(jsoncall.call_json([{"role": "user", "content": "x"}], [], max_tokens=10))


# ============================ 真模型验收暴露的问题（回归） ============================

def _item_limit(page_layout: str, name: str) -> int:
    """某种版式的条目模型里一个文字字段的上限（从严格模型读）。"""
    from typing import get_args

    field = schema.PAGE_MODELS[page_layout].model_fields["items"]
    item = schema._unwrap(get_args(field.annotation)[0])
    f = item.model_fields[name]
    args = get_args(f.annotation)
    return schema._type_max(args[0]) if args else schema._bounds(f)[1]


def test_fullness_table_matches_contract_limits():
    """撰写提示词里的「写满」口径：每处字数的上限 = 契约字段上限；太薄线 = 整页目标；覆盖全部版式。"""
    assert set(prompts.FULLNESS) == set(schema.LAYOUTS) == set(prompts.COUNT_TARGET)
    for lay, (fname, lo, hi, floor, _note) in prompts.FULLNESS.items():
        assert 0 < lo < hi and floor > 0 and lo >= hi * 0.5, lay                  # 每处字数的下限 ≥ 上限的一半
        if lay == "compare":
            limit = max(schema._MATRIX_LIMITS[schema.ComparePage][1:])
        elif lay == "table":
            limit = schema._MATRIX_LIMITS[schema.TablePage][0]
        elif lay == "distribution":
            limit = schema._bounds(schema.DistributionPage.model_fields["note"])[1]
        else:
            limit = _item_limit(lay, fname)
        assert hi == limit, lay
    text = prompts.fullness_text()
    assert text.startswith("【各版式写多满】")
    for lay in schema.LAYOUTS:
        assert f"- {lay}：{prompts.COUNT_TARGET[lay]}" in text, lay


def test_write_prompt_carries_fullness_table_and_page_floor(monkeypatch):
    monkeypatch.setattr(prompts, "THIN_CHARS", {"kpi": 220, "distribution": 95})
    monkeypatch.setattr(writer, "thin_limit", lambda layout: 0)                     # 样例页写得短：这里只看提示词里怎么写
    fake = Fake([J(GOOD)])
    monkeypatch.setattr(llm_client, "complete", fake)
    run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN))
    assert fake.n == 1
    user = fake.calls[0]["user"]
    assert "【各版式写多满】" in user and "- kpi：4 个，text 每处写到 40–48 字（上限 50，不要超过）" in user
    assert "整页正文目标：不少于 220 字" in user and prompts.thin_floor("distribution") == 95 and prompts.thin_floor("x") == 0


def test_write_chapter_thin_line_is_per_layout(monkeypatch):
    """compare 页格子只写几个字 → 按这一版式的整页目标打回补写；补厚了才换。"""
    monkeypatch.setattr(prompts, "THIN_CHARS", {lay: v[3] for lay, v in prompts.FULLNESS.items()})
    short = compare("两家对比", n=6)
    fat = compare("两家对比", n=6)
    fat["rows"] = [[f"维度{i}", "我方做法说明" * 5, "友商做法说明" * 5] for i in range(6)]
    assert schema.page_chars(short) < writer.thin_limit("compare") < schema.page_chars(fat)
    cp = chapter_plan([page_plan("compare", "两家对比"), page_plan("cards", "三类客户三种打法")])
    fake = Fake([J({"pages": [short, cards("三类客户三种打法")]}), J({"pages": [fat]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, issues = run_async(writer.write_chapter(cp, deck_title="全书", chain_fast=CHAIN))
    assert fake.n == 2 and "整页目标不少于 330 字" in fake.calls[1]["user"] and "【各版式写多满】" in fake.calls[1]["user"]
    assert pages[0]["rows"][0][1] == "我方做法说明" * 5 and [p["layout"] for p in pages] == ["compare", "cards"]
    assert not schema.rework_issues(issues) and any("首轮没通过" in s and "太薄" in s and "重写后已解决" in s for s in issues)


def test_write_chapter_never_loses_speaker_notes(monkeypatch):
    """撰写模型偶尔把 notes 留空（真模型出过）：首轮留空就垫规划里的讲者提示；重写稿丢了 notes 就沿用首轮的。"""
    blank = kpi("全年签约 3,000 万（目标）")
    blank["notes"] = ""
    fake = Fake([J({"pages": [blank, cards("三类客户三种打法"), timeline("四季节奏")]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, issues = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN))
    assert pages[0]["notes"] == "讲算式" and any("notes 没写，先用规划里的讲者提示补上" in s for s in issues)
    monkeypatch.setattr(prompts, "THIN_CHARS", {"kpi": 200})
    thin = kpi("全年签约 3,000 万（目标）", text="短")                   # 首轮太薄但备注齐全
    rich = kpi("全年签约 3,000 万（目标）", text="补写之后的说明文字，明显更长了。" * 4)
    rich["notes"] = ""
    fake = Fake([J({"pages": [thin, cards("三类客户三种打法"), timeline("四季节奏")]}), J({"pages": [rich]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, issues = run_async(writer.write_chapter(chapter_plan(), deck_title="全书", chain_fast=CHAIN))
    assert "明显更长" in pages[0]["items"][0]["text"] and pages[0]["notes"] == "讲者备注。"
    assert any("沿用首轮的讲者备注" in s for s in issues)
    # 审校提示里不能再报「有页备注为空」——「0 页为空」那一行是达标行，不算
    hints = review.review({"chapters": [ch("c", pages)]}).score_hints
    assert not any(re.search(r"讲者备注：\d+ 页有、[1-9]\d* 页为空", s) for s in hints), hints


def test_numeric_layout_without_numbers_is_rewritten_then_downgraded(monkeypatch):
    """漏斗页的 value 全是「（待填）」（真模型出过）：数字版式等于没画 → 带着错误清单重写；补上了数就换（哪怕字数没变多）；
    仍没有数 → 降级为要点页。"""
    good = (300, "300 条", "3,000 万", "70%", "０.５ 成")
    bad = ("（待填）", "—", "第 1 步", "0", "0%", "", None, True)
    assert all(schema.is_positive_value(v) for v in good) and not any(schema.is_positive_value(v) for v in bad)
    empty = funnel("全年漏斗")
    for it in empty["items"]:
        it["value"] = "（待填）"
    assert schema.numeric_shortfall(empty) == 3 and schema.numeric_shortfall(cards()) == 0
    assert schema.numeric_shortfall(kpi()) == 0
    cp = chapter_plan([page_plan("funnel", "全年漏斗"), page_plan("cards", "三类客户三种打法")])
    full = funnel("全年漏斗")
    full["items"] = [{"value": f"{300 - i * 100} 条", "label": f"第{i}级", "text": "说明。"} for i in range(3)]   # 字数更少，但有数了
    assert schema.page_chars(full) < schema.page_chars(empty)
    fake = Fake([J({"pages": [empty, cards("三类客户三种打法")]}), J({"pages": [full]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, issues = run_async(writer.write_chapter(cp, deck_title="全书", chain_fast=CHAIN))
    assert fake.n == 2 and "是数字版式，3/3 个条目的 value 不是正数" in fake.calls[1]["user"]
    assert pages[0]["items"][0]["value"] == "300 条" and [p["layout"] for p in pages] == ["funnel", "cards"]
    assert not schema.rework_issues(issues) and any("首轮没通过（是数字版式" in s and "重写后已解决" in s for s in issues)
    fake = Fake([J({"pages": [empty, cards("三类客户三种打法")]}), J({"pages": [empty]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, issues = run_async(writer.write_chapter(cp, deck_title="全书", chain_fast=CHAIN))
    assert pages[0]["layout"] == "bullets" and not schema.rework_issues(issues)
    assert any("已降级为要点页" in s and "是数字版式" in s for s in issues)
    deck = deck_dict()
    deck["chapters"][0] = ch("目标与机会", [empty, kpi()])
    rep = review.review(deck)                                                   # 审校兜底点名
    assert rep.numberless_pages == ["第1章第1页 funnel：3/3 个 value 不是数"]
    assert any("数字版式没有数可画" in s for s in rep.score_hints)


def test_write_chapter_repaired_page_leaves_no_rework_issue(monkeypatch):
    """首轮需回炉的页重写好了：issue 里只留一条「首轮没通过（…），重写后已解决」，不再挂着需回炉。"""
    cp = chapter_plan([page_plan("compare", "两家对比"), page_plan("cards", "三类客户三种打法")])
    bad = compare("两家对比")
    bad["rows"] = [["a", "b"], ["c", "d", "e"]]
    fake = Fake([J({"pages": [bad, cards("三类客户三种打法")]}), J({"pages": [compare("两家对比")]})])
    monkeypatch.setattr(llm_client, "complete", fake)
    pages, issues = run_async(writer.write_chapter(cp, deck_title="全书", chain_fast=CHAIN))
    assert fake.n == 2 and pages[0]["columns"] == ["维度", "我们", "友商"]
    assert not schema.rework_issues(issues)
    mine = [s for s in issues if "第1章第1页" in s]
    assert len(mine) == 1 and mine[0].startswith(FIXED) and "首轮没通过（第1条有 2 格" in mine[0] and "重写后已解决" in mine[0]
    assert not [s for s in issues if "第1章第2页" in s]                  # 没问题的页不留任何 issue


def test_coerce_strips_plan_marks_but_plan_keeps_them_in_points():
    """〔用户〕〔算式〕这类来源记号只该在规划的 points 里；成稿文字里出现就去掉（记已自动修）。"""
    deck = deck_dict()
    deck["sources"] = ["〔用户〕销售负责人需求口述（2026-12）"]
    deck["chapters"][1]["pages"][0]["rows"][0][1] = "〔算式〕单均 150 万 × 20 单 = 3000 万（测算）"
    spec, issues = schema.coerce(deck)
    assert spec.sources == ["销售负责人需求口述（2026-12）"]
    assert spec.chapters[1].pages[0].rows[0][1] == "单均 150 万 × 20 单 = 3000 万（测算）"
    assert any(s.startswith(FIXED) and "来源记号" in s and "来源清单第1条" in s for s in issues)
    plan, issues = schema.coerce_plan(plan_dict(3, 2))
    assert plan.chapters[0].pages[0].points[0] == "〔用户〕事实一" and not any("来源记号" in s for s in issues)


def test_review_timeline_order_handles_quarters_without_year():
    deck = deck_dict()
    t = timeline("节奏", n=3)
    deck["chapters"][0] = ch("目标与机会", [t, kpi()])
    t["items"] = [{"time": x, "head": "节点", "text": "说明"} for x in ("Q3", "Q1", "Q2")]
    assert any("第1章第1页 timeline 的时间没有按先后排列" in s for s in review.review(deck).order_notes)
    t["items"] = [{"time": x, "head": "节点", "text": "说明"} for x in ("Q1", "Q2 下旬", "Q3")]
    assert not review.review(deck).order_notes
    t["items"] = [{"time": x, "head": "节点", "text": "说明"} for x in ("2027Q1", "Q2", "Q3")]     # 带年与不带年混着：不比
    assert not review.review(deck).order_notes
    t["items"] = [{"time": x, "head": "节点", "text": "说明"} for x in ("年初", "年中", "年末")]
    assert not review.review(deck).order_notes
    t["items"] = [{"time": x, "head": "节点", "text": "说明"} for x in ("年末", "年中", "上半年")]
    assert any("timeline 的时间没有按先后排列" in s for s in review.review(deck).order_notes)


def test_dedupe_todo_merges_near_duplicates_keeping_the_fuller_one():
    """协调者从 r01_sales 渲染结果里点出的样例：12 条里有 3 组说的是同一件事。"""
    same = [("历史线索到商机转化率", "历史线索到商机的转化率"),                         # 二元组 Jaccard 0.73、连续公共片段 7 字
            ("海光DCU与昇腾供货价与货期", "海光DCU与昇腾主流型号的2027年供货价与货期"),   # Jaccard 只有 0.5，但有 7 字连续片段
            ("2026年实际完成额与各产品线占比", "2026年实际完成额、单均客单价、人均单量")]  # 连续公共片段「2026年实际完成额」10 字
    for a, b in same:
        assert review.near_duplicate(a, b) and review.near_duplicate(b, a)
    # 说的不是同一件事：不能并（「实际」与「目标」、「完成额」与「单均客单价」）
    for a, b in [("2026年实际完成额", "2027年目标完成额"), ("2026年实际完成额", "单均客单价与人均单量历史数据"),
                 ("海光DCU供货价", "昇腾渠道返点政策")]:
        assert not review.near_duplicate(a, b)
    todo = ["历史线索到商机转化率", "海光DCU与昇腾供货价与货期", "2026年实际完成额与各产品线占比",
            "2026年实际完成额、单均客单价、人均单量", "单均客单价与人均单量历史数据", "主要客户2027年预算与招标时间窗口",
            "2026年平均成交周期（天）", "一体机单均合同额", "各品牌代理等级、返点政策与交付周期",
            "客户群对芯片路线的准入与合规偏好说明", "增聘岗位的到岗时间与薪酬预算", "公司现有涉军相关资质清单",
            "海光DCU与昇腾主流型号的2027年供货价与货期", "历史线索到商机的转化率", "各季度签约额分解数字"]
    kept, dropped = review.dedupe_todo(todo)
    assert kept == ["历史线索到商机的转化率", "海光DCU与昇腾主流型号的2027年供货价与货期",
                    "2026年实际完成额、单均客单价、人均单量", "单均客单价与人均单量历史数据", "主要客户2027年预算与招标时间窗口",
                    "2026年平均成交周期（天）", "一体机单均合同额", "各品牌代理等级、返点政策与交付周期",
                    "客户群对芯片路线的准入与合规偏好说明", "增聘岗位的到岗时间与薪酬预算", "公司现有涉军相关资质清单",
                    "各季度签约额分解数字"]
    assert dropped == ["2026年实际完成额与各产品线占比", "海光DCU与昇腾供货价与货期", "历史线索到商机转化率"]   # 按出现的先后
    # 封顶 10 条：去了重复还超的截掉，并在 issue 里说明
    issues = []
    assert pipeline._merge_todo({"title": "t", "todo": todo}, issues) == kept[:review.TODO_CAP]
    assert len(kept) == 12 and review.TODO_CAP == 10 and len(issues) == 2
    assert "3 条与别的条目是同一件事" in issues[0] and "封顶 10 条，已截掉 2 条" in issues[1]
    assert review.dedupe_todo(["", "  ", "人均单量", "人均单量与人均产值"]) == (["人均单量与人均产值"], ["人均单量"])
    loose = {**deck_dict(), "todo": todo}
    rep = review.review(loose)                                  # 审校用的是同一把尺（dict 输入：就地改 todo）
    assert loose["todo"] == kept and rep.todo_duplicates == dropped


def test_coerce_plan_lifts_written_pages_into_points():
    """规划模型没写 points、直接把页写成了成稿页（真模型 r05 的首稿，10 页里 6 页如此）：把条目提成要点，
    不必整份规划回炉（省一次复杂模型调用）。"""
    raw = plan_dict(3, 2)
    raw["chapters"][0]["pages"][0] = {"layout": "cards", "title": "三类客户三种打法", "kicker": "分客群的价值主张",
                                      "items": [{"head": "军校", "text": "以教学实训与科研算力场景切入，一体机加课程算力方案打包（测算）。"},
                                                {"head": "军队", "text": "强调私有化部署与国产化安全合规。"},
                                                {"head": "军企", "text": "项目制跟进，联合原厂资源打样板工程（目标）。"}],
                                      "todo": [], "notes": "逐卡讲差异化话术。"}
    raw["chapters"][0]["pages"][1] = {"layout": "compare", "title": "双路线并行", "kicker": "对比", "columns": ["维度", "海光DCU", "昇腾"],
                                      "rows": [["生态适配", "类CUDA迁移成本低", "国产生态完善"], ["供货周期", "〔待填〕交期", "〔待填〕交期"],
                                               ["价格区间", "〔待填〕单价", "〔待填〕单价"]], "todo": ["两条路线的交期"], "notes": "讲选型逻辑。"}
    raw["chapters"][1]["pages"][0] = {"layout": "kpi", "title": "三大关键指标", "kicker": "年度目标", "items": [
        {"value": "3,000万", "label": "签约目标", "text": "〔待填〕以2026年基线核定（目标）"},
        {"value": "20单", "label": "成交单数", "text": "〔算式〕3000万 ÷ 单均150万 = 20单（测算）"},
        {"value": "3人", "label": "销售团队", "text": "〔用户〕现2人，计划再招1人"}], "notes": "三个数字讲完年度盘面。"}
    raw["chapters"][1]["pages"][1] = {"layout": "pairs", "title": "什么都没写", "kicker": "风险", "notes": "x"}   # 提不出东西：照常需回炉
    plan, issues = schema.coerce_plan(raw)
    rework = schema.rework_issues(issues)
    assert len(rework) == 2 and "第2章第2页既没有要点事实（points）" in rework[0] and "第2章.pages只有 1 条" in rework[1]
    p = plan.chapters[0].pages
    assert p[0].points == ["军校：以教学实训与科研算力场景切入，一体机加课程算力方案打包（测算）。",
                           "军队：强调私有化部署与国产化安全合规。", "军企：项目制跟进，联合原厂资源打样板工程（目标）。"]
    assert p[1].points[0] == "生态适配：类CUDA迁移成本低｜国产生态完善" and p[1].points[1] == "供货周期：〔待填〕交期｜〔待填〕交期"
    assert plan.chapters[1].pages[0].points[1] == "20单 成交单数：〔算式〕3000万 ÷ 单均150万 = 20单（测算）"     # 来源记号留着给撰写模型
    assert sum("直接写成了成稿页" in s for s in issues) == 3


def test_build_deck_survives_review_crash_and_post_review_rework(monkeypatch):
    """审校只是附加检查：它自己崩了不丢成稿；它把成稿改坏了就交回审校动笔前的规格。"""
    registry(monkeypatch, ("A",))
    settings(monkeypatch)
    router = Router(plan_dict(3, 2))
    monkeypatch.setattr(llm_client, "complete", router)
    real = review.review
    boom = RuntimeError("boom")

    def crash(spec, pages_hint=None):
        raise boom
    monkeypatch.setattr(pipeline, "review", crash)

    async def scenario():
        return await pipeline.build_deck("需求", username="u")
    res = run_async(scenario())
    assert res.review.passed is False and "审校没有跑完" in res.review.score_hints[0]
    assert any("审校没有跑完" in e for e in res.stats["events"])
    assert schema.DeckSpec.model_validate(res.spec) and len(res.spec["chapters"][0]["pages"]) == 2

    def hollow(spec, pages_hint=None):
        rep = real(spec, pages_hint)
        spec.chapters[0].pages = []                  # 审校把一章掏空了
        return rep
    monkeypatch.setattr(pipeline, "review", hollow)
    res = run_async(scenario())
    assert any("审校后复核未通过" in e for e in res.stats["events"])
    assert len(res.spec["chapters"][0]["pages"]) == 2 and schema.DeckSpec.model_validate(res.spec)
    monkeypatch.setattr(pipeline, "review", real)

    def broken(plan, pages_by, issues=None):
        raise boom
    monkeypatch.setattr(pipeline, "assemble", broken)
    with pytest.raises(DocgenError, match="流水线异常") as e:
        run_async(scenario())
    assert e.value.stage == "internal" and e.value.__cause__ is boom
    assert e.value.stats["models"] == {"complex": "A", "fast": "A"} and len(e.value.stats["calls"]) == 4   # 已花掉的调用带出来


def test_extract_json_recovers_when_json_has_stray_text_around_it():
    """规划模型在合法 JSON 后面多写了收尾符号（真模型跑差旅制度时出现过）或前面带了解释：取那个 JSON。
    顶层值自己坏了的不救（真模型跑信息安全培训时出过引号错位）：照常走重试，不拿后面的碎片充数。"""
    assert jsoncall.extract_json('{"a": {"b": [1, 2]}}]}]}') == {"a": {"b": [1, 2]}}
    assert jsoncall.extract_json('好的，下面是结果：\n{"pages": [1, 2]}\n（完）') == {"pages": [1, 2]}
    broken = '{"a": "x "y", "b": 1}, "closing": {"text": "t", "sub": "s"}}'
    assert jsoncall.extract_json(broken) is None
    assert jsoncall.extract_json("") is None and jsoncall.extract_json("完全不是 JSON") is None
    assert jsoncall.extract_json('{"a": 1,') is None                     # 被截断 / 自己就坏了：救不回来
    # 漏写了一个收尾括号（真模型跑信息安全培训时两次都是 `"rows":[[…],[…],"notes":"…"`，整章失败）：
    # 在漏的位置补上，整份能解析才算
    loose = ('{"pages": [{"layout": "table", "title": "日常对照", "columns": ["场景", "安全做法", "危险做法"], '
             '"rows": [["口令", "十二个字符的说明", "a"], ["离位", "b", "c"], ["外发", "d", "e"],"notes": "讲法"}]}')
    assert jsoncall.extract_json(loose) == {"pages": [{
        "layout": "table", "title": "日常对照", "columns": ["场景", "安全做法", "危险做法"],
        "rows": [["口令", "十二个字符的说明", "a"], ["离位", "b", "c"], ["外发", "d", "e"]], "notes": "讲法"}]}
    assert jsoncall.extract_json('{"a": [1, 2 "b": 3}') == {"a": [1, 2], "b": 3}   # 同一种漏法：漏了「],」
    assert jsoncall.extract_json(J(GOOD)[:-30]) is None                   # 错在末尾 = 被截断：不补，走重试


def test_call_json_keeps_model_text_only_when_asked(monkeypatch):
    monkeypatch.setattr(jsoncall, "KEEP_TEXT", False)
    fake = Fake([J(GOOD)])
    monkeypatch.setattr(llm_client, "complete", fake)
    stats = {"calls": [], "events": []}
    msgs, chain = [{"role": "user", "content": "你好"}], [("A", "", "", {})]
    run_async(jsoncall.call_json(msgs, chain, max_tokens=10, stats=stats))
    assert "text" not in stats["calls"][0] and stats["calls"][0]["prompt_chars"] == 2      # 线上：不留正文
    monkeypatch.setattr(jsoncall, "KEEP_TEXT", True)
    fake = Fake([J(GOOD)])
    monkeypatch.setattr(llm_client, "complete", fake)
    run_async(jsoncall.call_json(msgs, chain, max_tokens=10, stats=stats))
    assert stats["calls"][1]["text"] == J(GOOD)                                                    # 排障：原文留在报告里
