# -*- coding: utf-8 -*-
"""PPT 版式引擎（hanhai_server/ppt_layouts.py，D159 二 · 线 A）单测。

引擎把「演示规格 JSON」（docs/docgen-spec.md v1）渲染成 16:9 PPTX。这里用 tests/fixtures_deck 的三套样本钉住：
页数与版式计数、任何形状不出版面且正文不越正文区、每个版式的条目形状数、超长截断进 warnings、
三套主题产物互不相同、check_fit 对边界样本逐条报出；外加中西文字体、水印开关、备注、淡入切换、样式包覆盖、
降级与「按路径加载」（沙箱子进程的加载方式，不进 import 路径）。全部渲染到临时目录，不碰服务进程。"""
import importlib.util
import inspect
import json
import re
import zipfile
from pathlib import Path

import pytest
from hanhai_server import ppt_layouts as L
from pptx import Presentation
from pptx.oxml.ns import qn
from pptx.util import Emu

SERVER = Path(__file__).resolve().parents[2] / "server"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures_deck"
THEMES_REVIEW = ("business-clean", "tech-dark", "gov-red")      # 目检过的三套主题
_CACHE = {}
_ROOT = None


def _spec(name: str) -> dict:
    return json.loads((FIXTURES / f"spec_{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def deck_dir(tmp_path_factory):
    global _ROOT
    _ROOT = tmp_path_factory.mktemp("layouts")
    return _ROOT


def _render(name, **kw):
    """渲染一次并缓存（同样的参数整份测试只渲染一次）。返回 (路径, info)。"""
    key = (name, tuple(sorted((k, json.dumps(v, sort_keys=True, ensure_ascii=False)) for k, v in kw.items())))
    if key not in _CACHE:
        assert _ROOT is not None, "deck_dir fixture 未就绪"
        out = _ROOT / f"{name}_{kw.get('theme', 'business-clean')}_{len(_CACHE)}.pptx"
        _CACHE[key] = (out, L.render_spec(_spec(name), str(out), **kw))
    return _CACHE[key]


def _slides(path):
    return list(Presentation(str(path)).slides)


def _shapes(sl, prefix):
    return [s for s in sl.shapes if s.name == prefix or s.name.startswith(prefix)]


def _one(sl, name):
    hits = [s for s in sl.shapes if s.name == name]
    assert len(hits) == 1, f"形状「{name}」应有且只有一个，实际 {len(hits)}"
    return hits[0]


def _text(sl, name) -> str:
    return _one(sl, name).text_frame.text


def _find(prs_slides, title) -> int:
    """按标题文字找页，返回 1 起的页码（不依赖页序）。"""
    for no, sl in enumerate(prs_slides, 1):
        if any(s.name == "title" and s.text_frame.text == title for s in sl.shapes if s.has_text_frame):
            return no
    raise AssertionError(f"没找到标题为「{title}」的页")


def _item_no(name: str, layout: str):
    m = re.fullmatch(rf"item:{layout}:(\d+)(?::(.+))?", name)
    return (int(m.group(1)), m.group(2) or "") if m else None


def _box(sh):
    return (Emu(sh.left).pt, Emu(sh.top).pt, Emu(sh.left + sh.width).pt, Emu(sh.top + sh.height).pt)


def _runs(sl):
    """页面上所有文字 run：普通形状 + 表格单元格。"""
    for sh in sl.shapes:
        if getattr(sh, "has_table", False) and sh.has_table:
            for row in sh.table.rows:
                for cell in row.cells:
                    for p in cell.text_frame.paragraphs:
                        yield from p.runs
        elif sh.has_text_frame:
            for p in sh.text_frame.paragraphs:
                yield from p.runs


def _font_of(run):
    rPr = run._r.find(qn("a:rPr"))
    if rPr is None:
        return None, None
    lat, ea = rPr.find(qn("a:latin")), rPr.find(qn("a:ea"))
    return (lat.get("typeface") if lat is not None else None, ea.get("typeface") if ea is not None else None)


# =============================== 公开接口 ===============================
def test_public_surface():
    assert L.__all__ == ["THEMES", "LAYOUTS", "render_spec", "check_fit", "audit_deck"]
    assert set(L.THEMES) == {"business-clean", "tech-blue", "business-navy", "minimal-bw", "tech-dark", "gov-red"}
    assert L.THEMES["tech-dark"]["dark"] is True and L.THEMES["gov-red"]["en"] is False
    for key, t in L.THEMES.items():
        assert re.fullmatch(r"[0-9A-F]{6}", t["accent"]), key
        assert t["font"], key
    assert len(L.LAYOUTS) == 12 and len(set(L.LAYOUTS)) == 12
    sig = inspect.signature(L.render_spec)
    names = list(sig.parameters)
    assert names == ["spec", "out_path", "theme", "style_params", "owner", "wm", "animate", "font"]
    kinds = [p.kind for p in sig.parameters.values()]
    assert kinds[0:2] == [inspect.Parameter.POSITIONAL_OR_KEYWORD] * 2
    assert kinds[2:] == [inspect.Parameter.KEYWORD_ONLY] * 6
    assert [p.default for p in list(sig.parameters.values())[2:]] == ["business-clean", None, "", True, False, ""]


def test_engine_imports_nothing_from_platform():
    """沙箱子进程按路径加载本文件：它只能依赖标准库 + python-pptx。"""
    src = (SERVER / "hanhai_server" / "ppt_layouts.py").read_text(encoding="utf-8")
    mods = re.findall(r"^\s*(?:from|import)\s+([\w.]+)", src, re.MULTILINE)
    tops = {m.split(".")[0] for m in mods}
    assert not tops & {"hanhai_server", "sqlalchemy", "fastapi", "pptxgenjs", "xlsxwriter", "matplotlib"}, tops


def test_loads_by_file_path_like_sandbox(tmp_path):
    spec = importlib.util.spec_from_file_location("ppt_layouts_by_path", SERVER / "hanhai_server" / "ppt_layouts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    info = mod.render_spec(_spec("minimal"), str(tmp_path / "by_path.pptx"), owner="路径加载")
    assert info["pages"] == 6 and info["warnings"] == []
    assert mod.__file__ and mod.__file__.endswith("ppt_layouts.py")


# =============================== 页数与版式计数 ===============================
def test_sales_plan_pages_and_layouts(deck_dir):
    _, info = _render("sales_plan", theme="business-clean")
    assert info["pages"] == 20
    assert info["layouts"] == {
        "cover": 1, "toc": 1, "summary": 1, "divider": 3,
        "steps": 1, "composition": 1, "timeline": 1, "kpi": 1, "bullets": 1,
        "compare": 1, "table": 1, "cards": 1, "roles": 1, "funnel": 1, "distribution": 1, "pairs": 1,
        "todo": 1, "closing": 1,
    }
    assert set(info["layouts"]) >= set(L.LAYOUTS)                  # 12 种内容版式全用到
    assert sum(info["layouts"].values()) == info["pages"]
    assert info["warnings"] == []


def test_minimal_pages_and_layouts(deck_dir):
    _, info = _render("minimal", theme="business-clean")
    assert info["pages"] == 6
    assert info["layouts"] == {"cover": 1, "toc": 1, "divider": 1, "bullets": 1, "cards": 1, "closing": 1}
    assert info["warnings"] == []


def test_edge_pages_and_layouts(deck_dir):
    _, info = _render("edge", theme="business-clean")
    assert info["pages"] == 23
    assert info["layouts"]["table"] == 2 and info["layouts"]["bullets"] == 2      # 降级页计入 bullets
    assert sum(info["layouts"].values()) == 23
    assert info["warnings"], "边界样本应带告警"


@pytest.mark.parametrize("name", ["sales_plan", "minimal", "edge"])
def test_kicker_page_number_and_footer(name, deck_dir):
    """标准内容页左上角章号小字 + 页脚页码；封面与收尾不带页码，封面 / 章节页 / 收尾没有标准页头。"""
    path, info = _render(name)
    slides = _slides(path)
    assert len(slides) == info["pages"] >= 6
    for no, sl in enumerate(slides, 1):
        full_bleed = no in (1, info["pages"]) or any(s.name == "panel" for s in sl.shapes)
        kick = [s for s in sl.shapes if s.name == "kicker"]                # 精确匹配：别把 kicker-dot 算进来
        if full_bleed:
            assert not kick and not [s for s in sl.shapes if s.name == "rule"]    # 只有标题下的强调短线，没有横向细线
        else:
            assert len(kick) == 1 and kick[0].text_frame.text.strip()
            assert re.match(r"^(CONTENTS|篇章结构|附录|\d{2} )", kick[0].text_frame.text), kick[0].text_frame.text
            assert _text(sl, "page-no") == f"{no:02d} / {info['pages']:02d}"
            assert _shapes(sl, "brand") and _shapes(sl, "foot-rule")
    assert not _shapes(slides[0], "page-no") and not _shapes(slides[-1], "page-no")
    assert _text(slides[4], "kicker").startswith("01 ")               # 第一章的第一张内容页：章号 + 章名


# =============================== 版面：不出版、不越正文区 ===============================
@pytest.mark.parametrize("theme", THEMES_REVIEW)
@pytest.mark.parametrize("name", ["sales_plan", "minimal", "edge"])
def test_every_shape_on_page_and_in_body_zone(name, theme, deck_dir):
    """画布 13.333×7.5 英寸；每个形状都在页面内；标准内容页的正文形状在标题细线之下、正文区下沿之上。"""
    path, _ = _render(name, theme=theme)
    prs = Presentation(str(path))
    assert prs.slide_width == 12192000 and prs.slide_height == 6858000
    for no, sl in enumerate(prs.slides, 1):
        names = {s.name for s in sl.shapes}
        zoned = "foot-rule" in names and "panel" not in names
        for sh in sl.shapes:
            if sh.left is None or sh.width is None:
                continue
            x, y, r, b = _box(sh)
            assert x >= -0.5 and y >= -0.5 and r <= 960.5 and b <= 540.5, (no, sh.name, (x, y, r, b))
            if zoned and not sh.name.startswith(("kicker", "title", "subtitle", "rule", "band", "page-no", "brand", "mark", "foot-rule")):
                assert b <= 476.5 + 6, (no, sh.name, "正文越过正文区下沿 476pt", b)
                assert y >= 108, (no, sh.name, "正文伸进标题区", y)


@pytest.mark.parametrize("theme", THEMES_REVIEW)
@pytest.mark.parametrize("name", ["sales_plan", "minimal", "edge"])
def test_audit_deck_is_clean(name, theme, deck_dir):
    """引擎自检：文字按保守度量放得下自己的框（含表格格子）、形状不出页、正文不越区。"""
    path, _ = _render(name, theme=theme)
    assert L.audit_deck(str(path)) == []


def test_regression_funnel_and_composition_legend(deck_dir):
    """目检修过的两处：漏斗块高曾漏加行间距而压到页脚；占比图例多段放不下时数值与说明曾重叠。"""
    path, _ = _render("edge")
    slides = _slides(path)
    no = _find(slides, "漏斗七条超上限，说明正好五十字")
    sl = slides[no - 1]
    bottoms = [ _box(s)[3] for s in _shapes(sl, "item:funnel:")]
    assert len({n for n, _ in filter(None, (_item_no(s.name, "funnel") for s in sl.shapes))}) == 6
    assert max(bottoms) <= 476.5, max(bottoms)

    no = _find(slides, "占比六条超上限，其中一条不是数字")
    sl = slides[no - 1]
    for i in range(1, 6):
        label, value, text = (_one(sl, f"item:composition:{i}:{p}") for p in ("label", "value", "text"))
        assert _box(value)[1] >= _box(label)[3] - 0.5, i                 # 数值在标签之下
        assert _box(text)[1] >= _box(value)[3] + 4, i                   # 说明在数值之下，留间隙
    assert _one(sl, "item:composition:4:value").text_frame.text == "0%"     # 非数字按 0 排


# =============================== 每个版式的条目形状数 ===============================
REQUIRED = {                                       # 版式 → (样本里的页标题, 条数, 每条必须有的部件)
    "steps": ("3000 万对应 20 单，有效人力人均 1090 万", 4, ("bg", "head", "text")),
    "composition": ("目标按「涉军 75% + 科研 20%」分解到客户层", 4, ("seg", "chip", "label", "text")),
    "timeline": ("2027 是国产算力强制替代的收官窗口", 4, ("bg", "head", "text", "time", "dot", "tick")),
    "kpi": ("四个数字定全年：3000 万、20 单、300 条线索", 4, ("bg", "rule", "value", "label", "text")),
    "bullets": ("公开意向显示单项目 18–400 万，主流 98–300 万", 4, ("bg", "divider", "head", "dot1", "dot2", "point1", "point2")),
    "cards": ("整包交付要过四关：资质、适配、样机、资金", 4, ("bg", "head", "text")),
    "roles": ("两名销售按客户分层，第三人 Q2 到岗补标书产能", 4, ("bg", "avatar", "letter", "head", "text", "tag")),
    "funnel": ("300 条线索进、20 单出，漏斗按季度复盘", 4, ("band", "chip", "head", "num", "text")),
    "pairs": ("四项风险已有应对，需管理层批准 5 项资源", 4, ("left", "head", "arrow", "right", "stripe", "text")),
}


@pytest.mark.parametrize("layout", sorted(REQUIRED))
def test_item_shapes_per_layout(layout, deck_dir):
    path, _ = _render("sales_plan")
    slides = _slides(path)
    title, n, parts = REQUIRED[layout]
    sl = slides[_find(slides, title) - 1]
    got = {}
    for s in sl.shapes:
        hit = _item_no(s.name, layout)
        if hit:
            got.setdefault(hit[0], set()).add(hit[1])
    assert sorted(got) == list(range(1, n + 1)), got
    for i in range(1, n + 1):
        assert set(parts) <= got[i], (i, parts, got[i])


def test_item_counts_for_table_compare_chart_and_lists(deck_dir):
    path, _ = _render("sales_plan")
    slides = _slides(path)
    cmp_ = _one(slides[_find(slides, "两条 GPU 路线按客户合规口径分工，不按偏好选型") - 1], "compare")
    assert cmp_.has_table and len(cmp_.table.rows) == 6 and len(cmp_.table.columns) == 3      # 表头 + 5 行
    assert cmp_.table.cell(1, 0).text == "生态与迁移"
    tbl = _one(slides[_find(slides, "五条产品线里，一体机扛 45%，软件与租赁扛毛利") - 1], "table")
    assert tbl.has_table and len(tbl.table.rows) == 6 and len(tbl.table.columns) == 6
    chart = _one(slides[_find(slides, "线索获取前重后轻：Q1 要拿到全年的 40%") - 1], "chart")
    assert chart.has_chart and list(chart.chart.plots[0].categories) == ["Q1", "Q2", "Q3", "Q4"]
    assert len(chart.chart.plots[0].series) == 1 and list(chart.chart.plots[0].series[0].values) == [120, 80, 60, 40]
    # 自动页：摘要 4 点、目录 3 章、待补数据 6 条
    for page, layout, n, parts in ((3, "summary", 4, ("bg", "title", "text")), (2, "toc", 3, ("bg", "title", "range")),
                                   (19, "todo", 6, ("box", "text", "rule"))):
        got = {}
        for s in slides[page - 1].shapes:
            hit = _item_no(s.name, layout)
            if hit:
                got.setdefault(hit[0], set()).add(hit[1])
        assert sorted(got) == list(range(1, n + 1)), (layout, got)
        assert all(set(parts) <= v for v in got.values()), layout


def test_edge_clamps_item_counts(deck_dir):
    """条数超上限只排前 N 条：对比 / 表格截列截行，其余版式截到上限。"""
    path, info = _render("edge")
    slides = _slides(path)
    expect = {"cards": ("卡片页：五条超上限，文字正好七十字测测测测测测测测测测测测测", 4),
              "steps": ("步骤页六条超上限，来源一行小字", 5),
              "timeline": ("时间轴七条超上限，时间正好十二字", 6), "kpi": ("关键数字五条超上限，数值正好十字", 4),
              "composition": ("占比六条超上限，其中一条不是数字", 5), "roles": ("分工五条超上限，正文正好八十字", 4),
              "funnel": ("漏斗七条超上限，说明正好五十字", 6), "pairs": ("配对六条超上限，问题与应对正好十六、六十字", 5)}
    for layout, (title, n) in expect.items():
        sl = slides[_find(slides, title) - 1]
        idx = {hit[0] for hit in filter(None, (_item_no(s.name, layout) for s in sl.shapes))}
        assert idx == set(range(1, n + 1)), (layout, idx)
        assert any(f"第 {_find(slides, title)} 页" in w and "条数越界" in w for w in info["warnings"]), layout
    cmp_ = _one(slides[_find(slides, "对比矩阵：四列七行都超限，还有一行格数不齐") - 1], "compare")
    assert len(cmp_.table.rows) == 7 and len(cmp_.table.columns) == 3           # 表头 + 6 行，3 列
    tbl = _one(slides[_find(slides, "表格：七列十二行超限，单元格写到四十五字") - 1], "table")
    assert len(tbl.table.rows) == 11 and len(tbl.table.columns) == 6
    chart = _one(slides[_find(slides, "分布九条超上限，说明正好六十字") - 1], "chart")
    assert len(list(chart.chart.plots[0].categories)) == 8
    assert any(w.startswith("todo 条数越界：14") for w in info["warnings"])
    assert any(w.startswith("sources 条数越界：12") for w in info["warnings"])
    assert "共 12 项" in _text(slides[20], "subtitle") and "共 10 条" in _text(slides[21], "subtitle")


# =============================== 超长截断 → warnings ===============================
def test_truncation_is_reported(deck_dir):
    path, info = _render("edge")
    slides = _slides(path)
    warns = info["warnings"]

    def has(*parts):
        return any(all(p in w for p in parts) for w in warns)

    assert has("第 21 页（待补数据）第 3 条", "截断")
    assert has("第 14 页（关键数字）第 3 条 label", "截断")
    assert any(re.search(r"第 20 页（表格）：\d+ 个格子放不下", w) for w in warns)     # 表格格子告警聚合成每页一条
    assert has("第 7 页（对比）列数越界：4 列")
    assert has("第 12 页：不认识的版式「xxx」，已降级为要点页")
    assert has("第 15 页（占比）第 4 条 value 不是数字")
    # 截断后的文字确实变短且带省略号收口，原文字不出现
    long_todo = _spec("edge")["todo"][2]
    drawn = _text(slides[20], "item:todo:3:text")
    assert len(long_todo) == 233 and len(drawn) < 233 and drawn.endswith("…")
    assert drawn.startswith(long_todo[:20])
    label = _text(slides[13], "item:kpi:3:label")
    assert len(_spec("edge")["chapters"][2]["pages"][0]["items"][2]["label"]) == 20 and label.endswith("…") and len(label) < 20
    # 降级页：不认识的版式按整句要点排出来
    sl = slides[11]
    assert sl.shapes and any(_item_no(s.name, "bullets") for s in sl.shapes)
    assert _text(sl, "kicker").startswith("02 ")
    # 没有超长的样本零告警
    assert _render("sales_plan")[1]["warnings"] == []


def test_check_fit_reports_edge_sample():
    """check_fit 不渲染；页码 = 渲染后的页码。"""
    assert L.check_fit(_spec("sales_plan")) == []
    assert L.check_fit(_spec("minimal")) == ["chapters 条数越界：1（应为 3–5）"]      # summary 缺省不报
    got = L.check_fit(_spec("edge"))
    for want in (
        "结论摘要 headline 超长：36/30 字", "结论摘要 points 条数越界：5（应为 3–4）", "收尾 closing.text 超长：30/24 字",
        "todo 条数越界：14/12", "todo[3] 超长：233/40 字", "sources 条数越界：12/10", "sources[5] 超长：213/40 字",
        "第 1 章「边界一样例章节测测测测测」页数 条数越界：6（应为 2–5）",
        "第 5 页 cards items 条数越界：5（应为 2–4）", "第 5 页 cards 第 5 条 text 超长：160/70 字",
        "第 6 页 steps 第 2 条 head 超长：20/16 字", "第 7 页 compare columns 数量越界：4（应为 ≤3）",
        "第 7 页 compare rows 条数越界：7（应为 3–6）", "第 7 页 compare 第 5 行行列数不对应：2 格 / 4 列",
        "第 8 页 table columns 数量越界：7（应为 ≤6）", "第 8 页 table rows 条数越界：12（应为 2–10）",
        "第 9 页 timeline 第 2 条 time 超长：15/12 字", "第 10 页 bullets 第 1 条 points 条数越界：5（应为 ≤3）",
        "第 10 页 bullets 第 2 条 points[1] 超长：45/40 字", "第 12 页 xxx：版式不认识",
        "第 14 页 kpi 第 3 条 label 超长：20/12 字", "第 15 页 composition 第 4 条 value 不是数字：'约四成'",
        "第 17 页 roles 第 2 条 tag 超长：12/8 字", "第 20 页 title 超长：39/30 字", "第 20 页 kicker 超长：38/24 字",
    ):
        assert want in got, want
    assert not [w for w in got if w.endswith("items 条数越界：0（应为 3–6）")]      # 对比 / 表格按行数计，不误报 items


def test_check_fit_matches_rendered_page_numbers(deck_dir):
    """check_fit 报的页码与渲染页序一致：对照「哪一页」的告警落在同一张幻灯片上。"""
    path, _ = _render("edge")
    slides = _slides(path)
    assert _text(slides[11], "title") == "不认识的版式会降级成要点页"          # 第 12 页
    assert _text(slides[13], "title") == "关键数字五条超上限，数值正好十字"          # 第 14 页
    assert _text(slides[19], "title").startswith("这一页的标题故意写到四十字")   # 第 20 页


# =============================== 保守字宽模型 ===============================
@pytest.mark.parametrize(
    "text, pt, width, theme", [
        ("2.75 人年", 34, 166.7, "gov-red"),                  # 回退成 Arial Black + 中西文间距：166.7pt，框 166.4pt，曾因此折行压字
        ("3,000 万", 34, 155.4, "gov-red"),
        ("四个数字定全年：3000 万、20 单、300 条线索", 24, 549.2, "gov-red"),
        ("2.75 人年", 34, 158.7, "business-clean"),
    ])
def test_width_estimate_covers_real_rendering(text, pt, width, theme):
    """估算宽度必须是真实渲染宽度的上界：数值取自 LibreOffice 实际转出的 PDF（中西文相接处查看端自动加
    约 0.24em，Noto Sans SC 缺席时粗体西文回退成 Arial Black）。"""
    assert L._w_em(text) * pt >= width, (L._w_em(text) * pt, width)


def test_wrap_counts_cjk_latin_spacing_on_the_same_line():
    assert L._wrap("2.75 人年", 166.4 / 34) == 2              # 34pt 放不下一行
    assert L._wrap("2.75 人年", 166.4 / 28) == 1              # 缩一档即可
    assert L._w_em("2人") - L._cw("2") - L._cw("人") == pytest.approx(0.25)   # 中西文相接多 0.25em
    assert L._w_em("2 人") - L._w_em("2人") == pytest.approx(0.35, abs=1e-6)   # 空格照算，间距不因空格而免
    assert L._w_em("2026") == pytest.approx(2.8)               # 数字按 Arial Black 的 0.667em 取上界
    assert L._w_em("h") > L._w_em("i")                         # 宽窄小写分开计


# =============================== 主题与样式 ===============================
def test_three_themes_produce_different_files(deck_dir):
    blobs = {}
    for theme in THEMES_REVIEW:
        path, _ = _render("sales_plan", theme=theme)
        with zipfile.ZipFile(path) as z:
            blobs[theme] = {n: z.read(n) for n in z.namelist() if n.startswith("ppt/slides/slide")}
        assert len(blobs[theme]) == 20
        sl = _slides(path)[0]
        assert str(sl.background.fill.fore_color.rgb) == L.THEMES[theme]["bg"]
    for a in THEMES_REVIEW:
        for b in THEMES_REVIEW:
            if a != b:
                assert blobs[a]["ppt/slides/slide5.xml"] != blobs[b]["ppt/slides/slide5.xml"]
    dark = _slides(_render("sales_plan", theme="tech-dark")[0])[5]
    assert str(_one(dark, "title").text_frame.paragraphs[0].runs[0].font.color.rgb) == "FFFFFF"


def test_every_run_has_latin_and_east_asian_font(deck_dir):
    path, _ = _render("sales_plan")
    for no, sl in enumerate(_slides(path), 1):
        runs = [r for r in _runs(sl) if r.text.strip()]
        assert runs, no
        for r in runs:
            lat, ea = _font_of(r)
            assert lat == ea == L.THEMES["business-clean"]["font"], (no, r.text)
            assert r.font.size is not None and r.font.size.pt >= 8, (no, r.text)


def test_font_override_and_style_params(deck_dir):
    path, _ = _render("minimal", font="SimSun")
    for sl in _slides(path):
        for r in _runs(sl):
            if r.text.strip():
                assert _font_of(r) == ("SimSun", "SimSun"), r.text
    path, info = _render("minimal", theme="gov-red", style_params={"ppt": {"accent": "1F5AA8", "title": "123456", "font": "KaiTi"}})
    assert info["warnings"] == []
    sl = _slides(path)[3]
    assert str(_one(sl, "title").text_frame.paragraphs[0].runs[0].font.color.rgb) == "123456"
    assert str(_one(sl, "kicker-dot").fill.fore_color.rgb) == "1F5AA8"
    assert _font_of(_one(sl, "title").text_frame.paragraphs[0].runs[0]) == ("KaiTi", "KaiTi")
    assert str(_one(sl, "page-no").text_frame.paragraphs[0].runs[0].font.color.rgb) == "1F5AA8"      # 页码等强调件跟着走


def test_unknown_theme_and_bad_spec(tmp_path):
    out = tmp_path / "t.pptx"
    info = L.render_spec(_spec("minimal"), str(out), theme="no-such-theme")
    assert info["pages"] == 6 and info["warnings"] == ["未知主题「no-such-theme」，已按 business-clean 渲染"]
    assert str(_slides(out)[0].background.fill.fore_color.rgb) == "FFFFFF"
    info = L.render_spec("not a dict", str(out))
    assert info == {"pages": 3, "layouts": {"cover": 1, "toc": 1, "closing": 1},
                    "warnings": ["规格不是对象，按空规格渲染（只有封面 / 目录 / 收尾）"]}
    assert L.render_spec("x", str(out))["warnings"] == ["规格不是对象，按空规格渲染（只有封面 / 目录 / 收尾）"]
    assert L.check_fit("x") == ["chapters 条数越界：0（应为 3–5）"]


# =============================== 水印 / 备注 / 切换 ===============================
def test_watermark_toggle(deck_dir):
    path, _ = _render("minimal", owner="张三", wm=True)
    for sl in _slides(path):
        mark = _text(sl, "mark")
        assert mark.startswith("内部 · 张三 · ") and mark.endswith(" · 瀚海明微")
        assert re.search(r"\d{4}-\d{2}-\d{2}", mark)
    path, _ = _render("minimal", owner="张三", wm=False)
    for sl in _slides(path):
        assert not _shapes(sl, "mark")
    content = _slides(path)[3]                                                  # 页码与品牌仍在
    assert _text(content, "page-no") == "04 / 06" and _text(content, "brand").startswith("瀚海明微")


def test_notes(deck_dir):
    path, _ = _render("sales_plan")
    slides = _slides(path)
    sl = slides[_find(slides, "3000 万对应 20 单，有效人力人均 1090 万") - 1]
    assert sl.notes_slide.notes_text_frame.text.startswith("这一页只讲一件事")
    assert not slides[1].has_notes_slide                                        # 没写 notes 的页不建备注


def test_fade_transition(deck_dir):
    path, _ = _render("minimal", animate=True)
    for sl in _slides(path):
        xml = sl._element.xml
        assert "<p:fade/>" in xml and "AlternateContent" in xml
        assert xml.index("clrMapOvr") < xml.index("<p:fade/>")                  # 转场节点在 clrMapOvr 之后
    path, _ = _render("minimal", animate=False)
    assert not any("<p:fade/>" in sl._element.xml for sl in _slides(path))
