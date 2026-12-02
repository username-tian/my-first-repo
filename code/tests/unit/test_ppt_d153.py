"""D153 PPT 版式与技能 / 专家（用户反馈：多次要改 PPT 格式都没改；调用了技能 / 专家，对话却不读它）。

① 意图：「更炫的科技风」→ 炫彩科技；几种格式同时出现取最后提到的；「格式太单调了」算改版式；
   反问用户的回答不当幻灯片；演示标题取「# 演示标题」；gen_doc 在平台判定为 PPT 时出 pptx。
② 渲染：样式包的 ppt 主题真落到文件（底色 / 标题色 / 强调色）；模型的封面页并进封面；
   配色 / 动画等设计说明不进幻灯片；讲者提示进演讲者备注；年份不当序号删；动效 = 淡入切换。
③ 启动：两个子进程 worker 都按路径执行（-P），不再把源码塞进命令行（Windows 上限 32,767 字符）。"""
import json
import os
import re
import subprocess
import sys
import types
import zipfile

from conftest import run_async
from hanhai_server import sandbox, styles
from hanhai_server.routers import chat

JOB_NAMES = {"chatdoc": "对话生成文档", "chatppt": "对话生成 PPT", "chatxls": "对话生成表格"}
DECK = """演示主旨：回顾人工智能从技术突破到产业落地的演进历程，研判未来趋势与机遇。

## 01 封面：AI发展演进之路
- 副标题：从符号推理到通用智能
- 汇报人：____
- 日期：2026年12月
- 配色建议：深蓝底+金色标题
备注：开场用一句话点题——AI正从工具走向伙伴
备注：建议配合深空蓝黑背景与霓虹光效，粒子流动动画增强科技感

## 02 AI发展三大浪潮
- 符号主义（1950s–1980s）：规则驱动
- 1997：深蓝战胜国际象棋世界冠军
- 2012：AlexNet引爆深度学习
- 动画：节点逐个弹出
备注：一条时间轴讲完
"""
ASKING = ("您好！由于您未提供具体的演讲主题、核心观点，请您补充以下信息：\n1. 演讲主题\n2. 核心内容\n"
          "3. 时长要求\n\n## 页标题：示例\n* 核心业绩：年度总营收 1.2 亿\n\n**请告诉我您的具体演讲主题，我将立即生成。**")


# ---------------- 意图 ----------------
def test_flashy_words_pick_the_dark_theme():
    assert chat._style_from_query("把风格改成更炫的科技风，加动画说明") == "tech-dark"
    assert chat._style_from_query("用炫彩科技重新出一版") == "tech-dark"
    assert chat._style_from_query("做一份科技风的ppt") == "tech-blue"          # 只说「科技」仍是科技蓝
    assert chat._style_from_query("换个样式") == ""
    # 「格式太单调了」没有点名样式：要的是更出彩 → 炫彩科技，而不是轮换到更素的极简黑白
    assert chat._flashy("格式太单调了") and chat._flashy("版式平淡了，不够炫")
    assert not chat._flashy("换个样式") and not chat._flashy("用商务深蓝重新出一版")


def test_explicit_fmt_is_the_last_format_mentioned():
    assert chat._explicit_fmt("把这份PPT的要点写成一份Word总结") == "docx"
    assert chat._explicit_fmt("把这份文档做成PPT") == "pptx"
    assert chat._explicit_fmt("转成10页ppt") == "pptx" and chat._explicit_fmt("美化一下") == ""


def test_ppt_ready_refuses_answers_that_ask_the_user_for_material():
    """conv 3247 第 1 轮：模型没拿到主题，回的是「请您补充以下信息」+ 一个示例页，平台照样转成了 PPT。"""
    assert not chat._ppt_ready(ASKING)
    assert chat._ppt_ready(DECK)
    assert not chat._ppt_ready("好的，马上做。")                                   # 太短
    assert chat._ppt_ready(DECK + "\n备注：请提供汇报人姓名\n")                     # 备注里的「请提供」不算反问
    assert chat._ppt_ready("一、概况\n要点甲：今年完成 trial-A 与 trial-B 两类试验，均按计划节点交付，未发生安全问题\n"
                           "要点乙：外场试验累计 32 天，参试人员 46 人，关键数据已归档\n"
                           "要点丙：下一步重点推进结果分析与报告编制，12 月底前完成初稿")   # 中文序号分页也算有结构
    assert not chat._ppt_ready("这是一段没有任何分页结构的说明文字，只是解释了一下情况，不能当成幻灯片来用。")
    # 成稿结尾的客套反问不算反问（否则稿子写好了却不出文件），且不进幻灯片；「您想要哪一个」式的末页不算成稿
    closed = DECK + "\n请告诉我是否需要换成具体主题，我可以重新生成。"
    assert chat._ppt_ready(closed) and chat._drop_closing_ask(closed) == DECK.rstrip()
    assert not chat._ppt_ready("## 可以做的方向\n- 安全生产培训\n- 设备操作规程\n## 您想要哪一个？\n请告诉我具体主题。")


def test_test_decks_do_not_get_asked_for_a_topic():
    """d86 T7「做一份两页的测试ppt（D86强档）」：用户明说了内容不限，再反问主题就是多余的；
    「给我生成演讲用的 PPT」仍要先问一句（回归实测模型照新规则只回了一句反问、没有产物）。"""
    assert chat._ppt_any("做一份两页的测试ppt（D86强档）") and chat._ppt_any("随便做一份示例 PPT 看看效果")
    assert not chat._ppt_any("给我生成演讲用的ppt") and not chat._ppt_any("把风格改成更炫的科技风")
    assert "不要问" in chat._PPT_HINT_ANY and "只用一句话问清" in chat._PPT_HINT
    from hanhai_server import skills
    assert skills.PPT_ASK_RULE in skills.skill_prompt("pptmake")      # 技能文本里是同一句：chat 才能用 PPT_ANY_RULE 换掉它


def test_deck_title_comes_from_the_answer_heading():
    assert chat._deck_title("# AI 发展历程与趋势\n## 第一页\n- 甲", " fallback") == "AI 发展历程与趋势"
    assert chat._deck_title("## 只有二级标题\n- 甲", "我要去将ai发展") == "我要去将ai发展"
    assert chat._deck_title("# 一、总则\n正文", "差旅制度") == "差旅制度"
    assert "淡入" in chat._ppt_note("tech-dark", True) and chat._ppt_note("tech-blue", False) == ""   # 版式名由前端回显


def test_gen_doc_renders_pptx_when_the_turn_is_a_ppt(monkeypatch):
    """此前出稿工具不认识 pptx：在 PPT 对话里说「补充一页」，模型调工具只会出 docx。"""
    from hanhai_server.tools.doc_tools import gen_doc
    from hanhai_server.tools.registry import openai_schemas
    seen = []

    async def fake_ppt(owner, title, content, style="", charts=None, wm=True, animate=False):
        seen.append((owner, title, style, animate))
        return {"id": 501, "name": title, "ext": "pptx", "queue_pos": 0}

    monkeypatch.setattr(sandbox, "spawn_chatppt", fake_ppt)
    ctx = types.SimpleNamespace(user=types.SimpleNamespace(username="u1"),
                                doc={"fmt": "pptx", "style": "tech-dark", "animate": True, "wm": True})
    out = run_async(gen_doc({"title": "T", "content": "# T\n## A\n- a", "fmt": "docx"}, ctx))
    assert out["artifact"]["ext"] == "pptx" and seen == [("u1", "T", "tech-dark", True)]
    schema = next(s for s in openai_schemas() if s["function"]["name"] == "gen_doc")
    assert "pptx" in schema["function"]["parameters"]["properties"]["fmt"]["enum"]
    assert "tech-dark" in schema["function"]["parameters"]["properties"]["style"]["enum"]


def test_both_workers_are_launched_by_path():
    """Windows 命令行上限 32,767 字符：worker 不能再用 -c 把源码塞进命令行（渲染 worker 长到 4.2 万字符时实测
    WinError 206，所有渲染全挂；单测里旧版 3 万字符没撞上，是隔离实例上跑真任务才炸的）。"""
    from hanhai_server import fileops
    for cmd in (sandbox.worker_command(), fileops._worker_command()):
        assert cmd[:2] == [sys.executable, "-P"] and len(cmd) == 3
        assert cmd[2].endswith("_worker.py") and os.path.isfile(cmd[2])


# ---------------- 渲染 ----------------
def _render(tmp_path, job_id, content, style=None, animate=False, charts=None):
    cmd = sandbox.worker_command()
    p = subprocess.run(cmd, cwd=tmp_path, env=sandbox.worker_env(str(tmp_path)), check=False,
                       input=json.dumps({"job_id": job_id, "job_type": "chatppt", "input_name": "我要去将ai发展给我制作一般科技风",
                                         "owner": "u1", "job_names": JOB_NAMES, "font": "",
                                         "extra": {"content": content, "style": style or {}, "wm": True,
                                                   "animate": animate, "charts": charts or []}}).encode("utf-8"),
                       capture_output=True, timeout=180)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")[-600:]
    return str(tmp_path / p.stdout.decode("utf-8", "replace").strip().splitlines()[-1])


def _parts(path, pattern):
    with zipfile.ZipFile(path) as z:
        return [(n, z.read(n).decode("utf-8")) for n in z.namelist() if re.fullmatch(pattern, n)]


def _slides(path):
    return "".join(x for _, x in sorted(_parts(path, r"ppt/slides/slide\d+\.xml"), key=lambda t: int(re.findall(r"\d+", t[0])[0])))


def _slide_texts(path):
    from pptx import Presentation
    return [[sh.text_frame.text for sh in sl.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
            for sl in Presentation(path).slides]


def test_dark_theme_lands_in_the_file_and_design_notes_stay_out(tmp_path):
    path = _render(tmp_path, 910001, DECK, style=styles.resolve("tech-dark"), animate=True)
    xml = _slides(path)
    texts = _slide_texts(path)
    assert len(texts) == 2, texts                                        # 封面 + 一页正文（「封面页」不再单独成页）
    assert "AI发展演进之路" in " ".join(texts[0]) and "回顾人工智能" in " ".join(texts[0])
    assert "2026年12月" in " ".join(texts[0]) and "____" not in " ".join(texts[0])
    body = "\n".join(" ".join(t) for t in texts)
    assert "配色建议" not in body and "动画：节点" not in body and "深蓝底" not in body
    assert "1997：深蓝战胜国际象棋世界冠军" in body and "符号主义（1950s–1980s）：规则驱动" in body   # 年份不再被当序号删
    assert 'val="0B1020"' in xml and 'val="00C2FF"' in xml                # 深空黑底 + 霓虹青强调
    assert xml.count("<p:transition") == 4 and "p14:dur" in xml           # 动效：每页淡入切换（Choice + Fallback 各一个）
    notes = "".join(x for _, x in _parts(path, r"ppt/notesSlides/notesSlide\d+\.xml"))
    assert "一条时间轴讲完" in notes and "开场用一句话点题" in notes       # 讲者提示进演讲者备注
    assert "霓虹" not in notes                                              # 写成「备注：」的设计建议不算讲者提示（本地 4B 实测）


def test_light_themes_differ_from_each_other(tmp_path):
    blue = _slides(_render(tmp_path, 910002, DECK, style=styles.resolve("tech-blue")))
    navy = _slides(_render(tmp_path, 910003, DECK, style=styles.resolve("business-navy")))
    assert 'val="1F5AA8"' in blue and 'val="F5F8FC"' in blue
    assert 'val="17375E"' in navy and 'val="BF9000"' in navy              # 商务深蓝：深蓝标题条 + 金色短线
    assert 'val="0B1020"' not in blue and 'val="0B1020"' not in navy


def test_design_block_tables_and_chatter(tmp_path):
    content = ("以下按 PPT 结构组织，采用您偏好的深空蓝黑渐变底风格，每页附动画说明。\n\n"
               "**视觉基调（全篇）**\n- 深空蓝/黑渐变底 + 霓虹青/紫点缀\n- 全篇统一：数据粒子背景\n\n"
               "## 03 · 核心技术底座 🧠\n- 三要素：数据、算法、算力\n"
               "| 方案 | 成本 | 周期 |\n|---|---|---|\n| 甲 | 12万 | 3个月 |\n| 乙 | 20万 | 5个月 |\n")
    path = _render(tmp_path, 910004, content)
    texts = _slide_texts(path)
    body = "\n".join(" ".join(t) for t in texts)
    assert "以下按" not in body and "深空蓝" not in body                  # 对用户说的话与设计说明块不进幻灯片
    assert any(t and "核心技术底座" in t[0] for t in texts)              # 去掉「03 · 」与表情
    assert "三要素：数据、算法、算力" in body
    assert "<a:tbl>" in _slides(path) and "12万" in _slides(path)        # 表格块出真表格页
    assert len(texts) == 3, texts


def test_content_without_slides_says_so(tmp_path):
    assert "（无正文内容）" in _slides(_render(tmp_path, 910005, ""))     # 空内容如实写一页，不出「空演示」
    charts = [{"type": "bar", "title": "季度", "categories": ["一", "二"], "series": [{"name": "金额", "values": [1, 2]}]}]
    texts = _slide_texts(_render(tmp_path, 910006, "", charts=charts))
    assert len(texts) == 2 and "（无正文内容）" not in " ".join(" ".join(t) for t in texts)   # 纯图表不出占位页
