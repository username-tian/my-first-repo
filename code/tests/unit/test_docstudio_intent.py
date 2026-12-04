# -*- coding: utf-8 -*-
"""出稿意图判定（D164）的单测与回归表：显式操作 → 确定性预判 → 模型分类 → 反问。

回归表 REGRESSION 是真值来源：60 条真实说法（含验收点名的 11 条），每条写明期望的动作 / 格式 / 模板与判定来源。
- by="rule"  的条目必须由规则层判出，且不许调模型（钉住「确定性预判不花调用」）；
- by="model" 的条目由替身模型返回 model 字段那一行 JSON；
- by="ask"   的条目模型定不下来（输出 ask / 不合法 / 与上下文矛盾），必须反问、不许猜；
- by="explicit" 是界面操作直接带来的参数，原样返回。
每一张固定说法表都要有回归表钉住（test_every_rule_is_pinned）；反问给出的每个选项再送回来必须能被规则层认出
（test_ask_options_round_trip）。模型分类那一步在单测里一律用替身，不连库、不调模型。
真实模型上的准确率评测：code/tests/docstudio_intent_eval.py（读本文件的回归表）。"""
import asyncio
import json
import re

import pytest

from hanhai_server.docstudio import intent, prompts
from hanhai_server.docstudio.intent import Intent

PPT = {"query": "做一份新能源行业介绍", "format": "pptx", "template": "business-clean", "title": "新能源行业介绍",
       "source_kind": "docstudio"}                      # 上一份是新路径的产物
DOC = {"query": "写一份差旅制度", "format": "docx", "template": "zhidu", "title": "差旅制度", "source_kind": "docstudio"}
PREV = {"ppt": PPT, "doc": DOC, "none": None}


def C(text, action, *, fmt="", tpl="", prev="ppt", by="model", model=None, explicit=None, rule="", fb=None):
    """回归表的一条。model 是替身模型对这句话的输出（一行 JSON 或别的什么）；rule 是期望命中的规则名。
    改 / 换类的动作格式跟着上一份产物走（prev 非空时 fmt 默认取它的格式）。"""
    if not fmt and prev != "none" and action in ("restyle", "revise"):
        fmt = PREV[prev]["format"]
    return {"text": text, "action": action, "fmt": fmt, "tpl": tpl, "prev": prev, "by": by, "model": model,
            "explicit": explicit, "rule": rule, "fb": fb}


def M(action, fmt="", tpl="", **kw):
    return json.dumps({"action": action, "format": fmt, "template": tpl, "feedback": "", **kw}, ensure_ascii=False)


REGRESSION = [
    # ---------- 固定说法（只要文字 / 继续 / 道谢）----------
    C("不用出文件，直接回答", "text_only", by="rule", rule="只要文字"),
    C("只要文字", "text_only", prev="doc", by="rule", rule="只要文字"),
    C("不用生成文件", "text_only", prev="none", by="rule", rule="只要文字"),
    C("继续输出", "continue", by="rule", rule="继续输出"),
    C("继续", "continue", prev="doc", by="rule", rule="继续输出"),
    C("接着写", "continue", by="rule", rule="继续输出"),
    C("谢谢", "none", prev="none", by="rule", rule="道谢"),
    C("只是问问", "none", by="rule", rule="道谢"),
    # ---------- 导出（要有上一份产物）----------
    C("导出成 Word", "export", fmt="docx", by="rule", rule="导出"),
    C("转成 PDF", "export", fmt="pdf", prev="doc", by="rule", rule="导出"),
    C("导出为 Excel", "export", fmt="xlsx", prev="doc", by="rule", rule="导出"),
    C("把这份文档导出成 PDF", "export", fmt="pdf", prev="doc", by="rule", rule="导出"),
    C("转成10页ppt", "export", fmt="pptx", prev="doc", by="rule", rule="导出"),
    C("这份 Word 给我来一份 PDF 版", "export", fmt="pdf", prev="doc", by="rule", rule="导出"),
    C("麻烦帮我把这份文档导出成 PDF，谢谢", "export", fmt="pdf", prev="doc", by="rule", rule="导出"),
    # ---------- 换模板（要有上一份产物；点名了模板就带上）----------
    C("换种风格呢", "restyle", by="rule", rule="换模板"),
    C("美化一下", "restyle", by="rule", rule="换模板"),
    C("换个模板", "restyle", by="rule", rule="换模板"),
    C("把第二页美化一下", "restyle", by="rule", rule="换模板"),
    C("不好看", "restyle", fmt="docx", prev="doc", by="rule", rule="换模板"),
    C("这份文件太素了", "restyle", fmt="docx", prev="doc", by="rule", rule="换模板"),
    C("做得好看点", "restyle", fmt="docx", prev="doc", by="rule", rule="换模板"),
    C("换成炫彩科技", "restyle", tpl="tech-dark", by="rule", rule="换成炫彩科技"),
    C("把这份文件换成公文红头", "restyle", tpl="gov-red", by="rule", rule="换成公文红头"),
    C("用科技蓝重新出一版", "restyle", tpl="tech-blue", by="rule", rule="换成科技蓝"),
    C("太单调了", "restyle", tpl="tech-dark", by="rule", rule="换模板"),
    # ---------- 新稿（点名了格式、文种或模板）----------
    C("写一份科技蓝风格的 PPT", "new", fmt="pptx", tpl="tech-blue", prev="none", by="rule"),
    C("写一份炫彩科技风格的 PPT", "new", fmt="pptx", tpl="tech-dark", prev="none", by="rule"),
    C("写一份会议通知", "new", prev="none", by="rule"),
    C("帮我写个差旅制度", "new", prev="none", by="rule"),
    C("起草一份调研报告", "new", prev="none", by="rule"),
    C("做一份PPT", "new", fmt="pptx", prev="none", by="rule"),
    C("用炫彩科技新做一份", "new", tpl="tech-dark", prev="none", by="rule"),
    C("另做一份", "new", by="rule", rule="另做一份"),
    C("重新生成一份", "new", by="rule", rule="另做一份"),
    C("修改内容", "revise", prev="doc", by="rule", rule="修改内容", fb=""),
    # ---------- 模型分类（验收点名的几条真说法都在这里）----------
    C("把第二页美化一下并补一条数据", "revise", fmt="pptx", model=M("revise", "pptx"), fb="把第二页美化一下并补一条数据"),
    C("这份 PPT 风格不错，再补一页竞品对比", "revise", fmt="pptx", model=M("revise", "pptx")),
    C("商务风格的公司有哪些", "none", prev="none", by="rule", rule="问模板"),
    C("商务差旅标准是多少", "none", prev="doc", model=M("none")),
    C("红头文件怎么写", "none", prev="none", by="rule", rule="问做法"),
    C("这份 PPT 做得不错", "none", model=M("none")),
    C("极简黑白的是什么效果", "none", by="rule", rule="问模板"),
    C("有没有适合汇报的模板", "none", by="rule", rule="问模板"),
    C("风格能再正式一点吗", "restyle", model=M("restyle", "pptx")),                      # 问句形式的要求不算「只是问问」；说的是风格 → 换模板
    C("写详细一点", "revise", fmt="docx", prev="doc", model=M("revise", "docx")),
    C("第三页那个数字改成 12%", "revise", fmt="pptx", model=M("revise", "pptx")),
    C("精简一半", "revise", prev="doc", model=M("revise", "docx")),
    C("整体再正式一点", "revise", prev="doc", model=M("revise", "docx")),
    C("删掉第二章", "revise", prev="doc", model=M("revise", "docx")),
    C("加上一页风险分析", "revise", fmt="pptx", model=M("revise", "pptx")),
    C("字体小一点", "restyle", fmt="pptx", model=M("restyle", "pptx")),                    # 字号是外观，不是内容
    C("做成PPT", "new", fmt="pptx", prev="none", by="rule", rule="新稿（点名了格式、文种或模板）"),
    C("把刚才的内容做一个总结", "none", prev="none", model=M("none")),
    # ---------- 定不下来：必须反问 ----------
    C("换种风格呢", "none", prev="none", by="ask", model=M("restyle", "pptx")),           # 没有上一份产物，不能换
    C("这个呢", "none", prev="none", by="rule", rule="没有实质内容"),
    C("帮我弄一下", "none", prev="none", by="ask", model=M("ask")),
    C("帮我看看这段话怎么改", "none", prev="none", by="ask", model="我不太确定你想做什么"),
    C("那份文件导出", "none", by="ask", model=M("export", "")),                           # 没说要导出成什么
    C("这份能导出吗", "none", by="ask", model=M("export", "pptx")),                        # 导出成上一份本身的格式：说不通，不猜
    C("可以吗", "none", prev="doc", by="rule", rule="没有实质内容"),
    C("换成炫彩科技", "none", prev="none", by="ask", model="```\n不是 JSON\n```"),
    # ---------- 界面操作（显式参数，原样返回；与上一轮无关）----------
    C("（产物卡上的按钮，不带文本）", "restyle", fmt="pptx", tpl="tech-dark", prev="none", by="explicit",
      explicit={"action": "restyle", "template": "tech-dark", "format": "pptx"}),
    C("（产物卡上的「修改」）", "revise", prev="none", by="explicit", explicit={"action": "revise", "feedback": "再正式一点"}, fb="再正式一点"),
    C("（产物卡上的「导出为 PDF」）", "export", fmt="pdf", prev="none", by="explicit", explicit={"action": "export", "format": "pdf"}),
]


class FakeModel:
    """替身模型：按这句话返回给定输出；记下调用次数与收到的提示词。"""

    def __init__(self, outputs: dict, default="ask"):
        self.outputs, self.default, self.calls = outputs, default, []

    async def __call__(self, chain, messages, *, max_tokens=None, stats=None, **kw):
        self.calls.append({"chain": chain, "messages": messages, "max_tokens": max_tokens, "kw": kw})
        text = messages[-1]["content"].rsplit("这一句：", 1)[-1].split("\n", 1)[0].strip()
        return self.outputs.get(text, self.default)


def run_async(coro):
    return asyncio.run(coro)                 # 本文件自己带一份：评测脚本要直接导入本模块取回归表，不能依赖 conftest


async def classify_async(text, prev, model=None, chain=None, explicit=None):
    fake = FakeModel({c["text"]: c["model"] for c in REGRESSION if c["model"] is not None} if model is None else model)
    res = await intent.classify(text, prev=PREV[prev] if isinstance(prev, str) else prev, complete=fake,
                                chain=chain if chain is not None else [("fake",)], explicit=explicit)
    return res, fake


# ============================ 回归表 ============================

@pytest.mark.parametrize("case", REGRESSION, ids=[c["text"] for c in REGRESSION])
def test_regression_table(case):
    res, fake = run_async(classify_async(case["text"], case["prev"], explicit=case["explicit"]))
    assert res.action is Intent(case["action"]), (res.to_dict(), fake.calls)
    assert res.format == case["fmt"] and res.template == case["tpl"], res.to_dict()
    assert res.by == case["by"], res.to_dict()
    if case["rule"]:
        assert res.meta.get("rule") == case["rule"], res.meta
    if case["action"] == "revise":
        assert res.feedback == (case["fb"] if case["fb"] is not None else case["text"])
    if case["by"] == "rule":
        assert fake.calls == [], "确定性预判不许调模型"
    if case["by"] == "ask":
        assert res.ask and len(res.options) == 3, res.to_dict()
    if case["by"] == "model":
        assert len(fake.calls) == 1 and res.meta.get("attempts") == 1


def test_table_covers_the_named_acceptance_lines():
    named = {"换种风格呢": "restyle", "美化一下": "restyle", "把第二页美化一下并补一条数据": "revise", "商务风格的公司有哪些": "none",
             "写一份科技蓝风格的 PPT": "new", "换成炫彩科技": "restyle", "不用出文件，直接回答": "text_only", "继续输出": "continue",
             "这份 PPT 风格不错，再补一页竞品对比": "revise", "换个模板": "restyle", "导出成 Word": "export"}
    table = {c["text"]: c["action"] for c in REGRESSION if c["by"] != "ask"}     # 同一句话在别的上下文下可以要反问
    assert all(table.get(t) == a for t, a in named.items())
    assert len(REGRESSION) >= 40 and len({(c["text"], c["prev"]) for c in REGRESSION if c["by"] != "explicit"}) >= 40


def test_every_rule_is_pinned():
    """每张固定说法表、每条命令规则都至少有一条回归表钉住；固定说法表保持「极小」。"""
    assert len(intent._FIXED) <= 6
    pinned = {c["rule"] for c in REGRESSION if c["by"] == "rule"}
    for _name, label, _rx in intent._FIXED:
        assert label in pinned, f"固定说法「{label}」没有回归表钉住"
    assert {"导出", "换模板", "另做一份", "问模板", "没有实质内容"} <= pinned
    assert any(c["rule"].startswith("换成") and c["tpl"] for c in REGRESSION if c["by"] == "rule")


def test_prompt_examples_are_not_regression_entries():
    """提示词里的例句不能取自回归表：否则真实模型评测的准确率是背出来的。"""
    shown = re.findall(r"这一句：(.+?) →", prompts.INTENT_SYSTEM)
    assert len(shown) >= 5 and not set(shown) & {c["text"] for c in REGRESSION}


def test_model_saying_ask_is_final():
    """模型自己说 ask：不再追问它一次（省一次调用，也免得它改口去猜）。"""
    text = "这份 PPT 风格不错，再补一点东西"
    res, fake = run_async(classify_async(text, "ppt", model={text: M("ask")}))
    assert res.by == "ask" and len(res.options) == 3 and len(fake.calls) == 1 and res.meta["attempts"] == 1
    assert res.meta.get("model_said_ask") is True and "raw_out" not in res.meta
    res, fake = run_async(classify_async("换种风格呢", "none", model={"换种风格呢": M("restyle", "pptx")}))
    assert len(fake.calls) == 2 and "现在没有上一份文件" in fake.calls[1]["messages"][-1]["content"]   # 重试时说明原因


def test_substanceless_followups_are_not_operations():
    """只有「这个呢 / 可以吗 / 是不是」这类话：没有实质内容，按与出稿无关处理，也不调模型。"""
    for text, prev in (("这个呢", "ppt"), ("可以吗", "doc"), ("是不是", "ppt"), ("然后呢", "none"), ("能不能", "doc")):
        res, fake = run_async(classify_async(text, prev, model={}))
        assert res.action is Intent.NONE and res.by == "rule" and res.meta["rule"] == "没有实质内容" and fake.calls == [], text
    res, fake = run_async(classify_async("要好一点", "doc", model={"要好一点": M("revise", "docx")}))
    assert res.action is Intent.REVISE and len(fake.calls) == 1                         # 带实质要求的不算


def test_export_to_the_same_format_is_not_trusted():
    """导出成上一份本身的格式说不通（多半是没说清要什么）：规则层不判、模型的回答也不采信，重试一次说明原因后反问。"""
    res, fake = run_async(classify_async("这份导出成 PPT 格式", "ppt", model={"这份导出成 PPT 格式": M("export", "pptx")}))
    assert res.by == "ask" and len(fake.calls) == 2 and "导出的格式与上一份文件相同" in fake.calls[1]["messages"][-1]["content"]
    assert res.ask == "要把上一份PPT导出成 PDF 吗？"


def test_pure_questions_never_trigger_a_file_operation():
    """打听信息的话（「看看有什么问题」「有没有错别字」）：模型判成操作也不采信，先问清楚；带改法的问句不受影响。"""
    text = "看看这份文件有什么问题"
    outs = iter([M("revise", "docx"), M("none")])

    class seq:
        calls = 0

        async def __call__(self, chain, messages, **kw):
            self.calls += 1
            return next(outs)
    model = seq()
    res = run_async(intent.classify(text, prev=PREV["doc"], complete=model, chain=[("x",)]))
    assert res.action is Intent.NONE and model.calls == 2
    ask = "这份 Word 能给我一份 PDF 吗"
    res, fake = run_async(classify_async(ask, "doc", model={ask: M("export", "pdf")}))
    assert res.action is Intent.EXPORT and res.format == "pdf" and len(fake.calls) == 1     # 带请求意思、点名了格式的不受影响
    res, fake = run_async(classify_async("能帮我导出吗", "doc", model={"能帮我导出吗": M("export", "pdf")}))
    assert res.by == "ask" and res.ask == "要把上一份Word导出成 PDF 吗？" and len(fake.calls) == 2   # 没点名格式：模型填的不算


def test_change_request_without_a_product_cannot_become_a_new_document():
    """没有上一份产物时说「换成炫彩科技」：模型先答换模板、被驳回后改口答「新做一份」，也不采信——仍然反问。"""
    outs = iter([M("restyle", "pptx", "炫彩科技"), M("new", "pptx", "炫彩科技")])

    class seq:
        calls = 0

        async def __call__(self, chain, messages, **kw):
            self.calls += 1
            return next(outs)
    model = seq()
    res = run_async(intent.classify("换成炫彩科技", prev=None, complete=model, chain=[("x",)]))
    assert res.by == "ask" and res.action is Intent.NONE and res.template == "" and model.calls == 2
    assert res.options[0] == "用炫彩科技新做一份"


def test_rules_need_a_previous_product():
    """改 / 换 / 导出类命令没有上一份产物时不触发规则，也不许模型猜着做。"""
    res, fake = run_async(classify_async("导出成 Word", "none", model={}))
    assert res.by == "ask" and res.action is Intent.NONE and 1 <= len(fake.calls) <= intent.MAX_ATTEMPTS
    assert res.options == ["写一份Word", "只用文字回答", "只是问问"]
    res, _ = run_async(classify_async("修改内容", "none", model={}))
    assert res.by == "ask"
    res, _ = run_async(classify_async("美化一下", "none", model={"美化一下": "好的"}))
    assert res.by == "ask" and res.options


# ============================ 判定顺序 ============================

def test_explicit_wins_and_skips_text_parsing():
    calls = []

    async def spy(chain, messages, **kw):
        calls.append(1)
        return "x"

    res = run_async(intent.classify("随便什么乱码 ((((", prev=PPT, complete=spy, explicit={"action": "restyle", "template": "tech-dark"}))
    assert res.action is Intent.RESTYLE and res.template == "tech-dark" and res.format == "" and res.by == "explicit"
    assert calls == []                                                 # 不经过任何文本解析，也不调模型
    with pytest.raises(ValueError):
        intent._from_explicit({"action": "explode"})                  # 动作名不认识是调用方的编程错误


def test_model_step_gets_context_and_hints():
    """模型分类的输入带上了上一句、这一句、上一份产物的格式与模板，以及规则层认出的格式 / 模板。"""
    res, fake = run_async(classify_async("这份 PPT 风格不错，再补一页竞品对比", "ppt"))
    user = fake.calls[0]["messages"][-1]["content"]
    system = fake.calls[0]["messages"][0]["content"]
    assert "用户上一句：做一份新能源行业介绍" in user and "这一句：这份 PPT 风格不错，再补一页竞品对比" in user
    assert "上一份文件：pptx" in user and "business-clean" in user
    assert "只输出一行 JSON" in system and '"action"' in system
    assert fake.calls[0]["max_tokens"] <= 400


def test_deterministic_slots_override_model_output():
    """规则层认出的格式 / 模板优先于模型填的；改内容时格式跟着上一份产物走。"""
    res, _ = run_async(classify_async("写一份科技蓝风格的 PPT", "none", model={"写一份科技蓝风格的 PPT": M("new", "docx", "minimal-bw")}))
    assert res.action is Intent.NEW and res.format == "pptx" and res.template == "tech-blue"   # 规则先命中，模型没被调
    res, _ = run_async(classify_async("第三页那个数字改成 12%", "ppt", model={"第三页那个数字改成 12%": M("revise", "pdf")}))
    assert res.action is Intent.REVISE and res.format == "pptx"


# ============================ 模型不可用 / 输出不合法 → 反问 ============================

def test_invalid_model_output_falls_back_to_ask():
    res, fake = run_async(classify_async("这份 PPT 风格不错，再补一页竞品对比", "ppt", model={"这份 PPT 风格不错，再补一页竞品对比": "我觉得是要改"}))
    assert res.by == "ask" and res.action is Intent.NONE and res.ask and len(res.options) == 3
    assert len(fake.calls) == 2 and res.meta["attempts"] == 2          # 解析失败重试一次，仍失败才反问
    assert "只输出一行 JSON" in fake.calls[1]["messages"][-1]["content"]


def test_model_unavailable_or_failing_asks_instead_of_guessing():
    res = run_async(intent.classify("这份 PPT 风格不错，再补一页竞品对比", prev=PPT))        # chain 与 complete 都不给
    assert res.by == "ask" and res.ask

    async def boom(chain, messages, **kw):
        raise RuntimeError("端点连不上")

    res = run_async(intent.classify("这份 PPT 风格不错，再补一页竞品对比", prev=PPT, complete=boom, chain=[("x",)]))
    assert res.by == "ask" and res.meta["error"] == "RuntimeError"
    assert "端点" not in json.dumps(res.to_dict(), ensure_ascii=False) and "PPT 风格不错" not in res.ask


def test_model_saying_ask_or_unknown_action_is_ask():
    text = "这份 PPT 风格不错，再补一点东西"
    for out in (M("ask"), M("teleport"), "{\"action\":\"\", \"format\":\"pptx\"}", "[]", ""):
        res, _ = run_async(classify_async(text, "ppt", model={text: out}))
        assert res.by == "ask" and res.ask and len(res.options) == 3, out


def test_ask_text_names_the_choices():
    res, _ = run_async(classify_async("帮我弄一下", "ppt", model={}))
    assert "换模板" in res.ask and "改内容" in res.ask and res.options == ["换个模板", "修改内容", "另做一份"]
    res, _ = run_async(classify_async("帮我弄一下", "none", model={}))
    assert res.options == ["写一份Word文档", "做一份PPT", "只用文字回答"]
    res, _ = run_async(classify_async("换成炫彩科技", "none", model={"换成炫彩科技": "不是 JSON"}))
    assert res.template == "" and res.meta["tpl_hint"] == "tech-dark" and res.options[0] == "用炫彩科技新做一份"
    assert res.meta["attempts"] == 2 and "raw_out" not in res.meta
    res, fake = run_async(classify_async("那份文件导出", "ppt", model={"那份文件导出": M("export", "")}))
    assert res.ask == "要把上一份PPT导出成 PDF 吗？" and res.options == ["导出成PDF", "修改内容", "只是问问"]
    assert len(fake.calls) == 2 and "没说要导出成哪种格式" in fake.calls[1]["messages"][-1]["content"]   # 重试时说明原因


def test_ask_options_round_trip():
    """反问给的每个选项，用户点了再送回来，不调模型就能得到对应的明确意图；每个反问都给三个选项。"""
    want = {"换个模板": "restyle", "修改内容": "revise", "另做一份": "new", "写一份Word文档": "new", "做一份PPT": "new",
            "只用文字回答": "text_only", "只是问问": "none", "换成炫彩科技": "restyle", "用炫彩科技新做一份": "new",
            "写一份PPT": "new", "写一份Word": "new", "导出成PDF": "export"}
    seen = set()
    for text, prev in (("帮我弄一下", "ppt"), ("帮我弄一下", "none"), ("我想要炫彩科技的", "ppt"), ("这份PPT呢", "ppt"), ("PPT?", "none"),
                       ("这份能导出吗", "ppt"), ("能做Word吗", "none")):
        res, _ = run_async(classify_async(text, prev, model={}))
        assert res.by == "ask" and len(res.options) == 3, (text, res.to_dict())
        for opt in res.options:
            seen.add(opt)
            back, fake = run_async(classify_async(opt, prev, model={}))
            assert back.by == "rule" and back.action is Intent(want[opt]), (opt, back.to_dict())
            assert fake.calls == []
    assert seen == set(want)


# ============================ 模板目录与模型调用 ============================

def test_template_catalog_and_resolution():
    ids = [i for i, _ in intent.catalog("pptx")]
    assert ids[:3] == ["business-clean", "tech-dark", "gov-red"] and len(ids) == 6
    assert {i for i, _ in intent.catalog("docx")} == {"gongwen", "zhidu", "baogao", "shouce"}
    assert intent.resolve_template("科技蓝", "pptx") == ("tech-blue", "科技蓝")
    assert intent.resolve_template("炫彩科技", "")[0] == "tech-dark"
    assert intent.resolve_template("随便编的", "pptx") == ("", "")


def test_sync_and_async_complete_both_work():
    res = run_async(intent.classify("这份 PPT 风格不错，再补一页竞品对比", prev=PPT,
                                    complete=lambda chain, messages, **kw: M("revise", "pptx"), chain=[("s",)]))
    assert res.action is Intent.REVISE and res.by == "model"


def test_intent_does_not_depend_on_routers():
    """护栏（设计稿 §2 第 3 条、验收 6）：意图模块不得 import routers，chat.py 的那些词表不再在这里复活。"""
    import inspect
    src = inspect.getsource(intent)
    assert "routers" not in src and "import chat" not in src
