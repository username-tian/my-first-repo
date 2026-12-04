# -*- coding: utf-8 -*-
"""内容生产（D164 composer）的单测：用假模型 + 真校验器（mdcheck，外加一个「见到哨兵就报错」的壳）钉住流程与红线。

覆盖：短文一次成稿；长文「大纲 → 分章 → 拼装」的顺序与并行上限（≤ 3 路）；校验失败触发定点补写（只补不达标的那一节）；
骨架命中不足时补缺的章；auto 下校验通过不进重型路径、weak 一开始就进（规划与首章各出 2 份）、strong 不转入；调用总上限；
取消不留悬挂协程；返回的稿子非空（出不来就抛 ComposerError，绝不返回空稿）；异常与统计里不带需求原文与正文；
改内容时没点到的部分逐字不变；提示词资源（写法说明 / 范例 / 骨架库 / 各场景模板）的关键约束。单测不连库、不调模型。"""
import asyncio
import json
import re

import pytest

from hanhai_server.docstudio import composer, mdcheck, prompts
from hanhai_server.docstudio.composer import ComposerError
from hanhai_server.docstudio.prompts import skeletons as sk

BAD = "【坏】"                     # 哨兵：假校验器见到它就多报一条错误（模拟「表格列结构对不上」这类修不了的错）
H = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
PLAN, WRITE = [("plan-model",)], [("write-model",)]
SHORT_HEADS = [(2, "一、通知缘由", ""), (2, "二、通知事项", ""), (2, "三、工作要求", "")]


def run_async(coro):
    return asyncio.run(coro)


def para(n, seed=0):
    """一段约 n 字的正文（凑字数用）。"""
    out, i = [], 0
    while len("".join(out)) < n:
        out.append(f"这是第{seed}部分第{i}项内容的说明，围绕主题交代背景、依据与做法，写成完整的句子。")
        i += 1
    return "".join(out)


def gen(heads, chars=500, fault=None, ppt=False):
    """按标题清单生成规范 Markdown：文稿每个标题下一段；演示每页版式标记 + 要点（章下不写正文）。fault 是要埋哨兵的标题开头。"""
    out = []
    for i, (lv, title, marker) in enumerate(heads):
        out += ["#" * lv + " " + title, ""]
        if ppt and lv == 3:
            rows = 1 if marker in ("closing", "todo") else 3
            out += ([f"::: {marker}"] if marker else []) + [f"- 要点{j}：{para(18, i * 7 + j)}" for j in range(rows)] + [""]
        elif not ppt:
            out += [para(chars, i) + (BAD if fault and title.startswith(fault) else ""), ""]
    return "\n".join(out).strip()


def heads_of(block):
    """一段 Markdown 里的标题：(层级, 标题)。"""
    return [(len(m.group(1)), m.group(2)) for ln in block.splitlines() if (m := H.match(ln.strip()))]


def part_heads(user):
    """撰写提示里「本次撰写的部分」的标题与版式：[(层级, 标题, 版式或空串)]。版式行写在所属标题的下面（「版式：::: kpi」）。"""
    block = user.split("【本次撰写的部分】", 1)[1].split("\n\n【", 1)[0]
    out = []
    for ln in block.splitlines():
        if ":::" in ln and out and not ln.startswith("#"):
            m = re.search(r":::\s*([a-zA-Z-]+)", ln)                  # 平台页的版式行后面还带一句说明
            if m:
                out[-1] = (out[-1][0], out[-1][1], m.group(1))
        elif (m := H.match(ln.strip())):
            out.append((len(m.group(1)), m.group(2).strip(), ""))
    return out


def md_heads(block):
    """一段 Markdown 里的标题与各自的版式标记：[(层级, 标题, 版式或空串)]（标记写在标题下面）。"""
    out = []
    for ln in block.splitlines():
        if (m := H.match(ln.strip())):
            out.append([len(m.group(1)), m.group(2).strip(), ""])
        elif out and ln.strip().startswith(":::") and (m := re.match(r":::\s*([a-zA-Z-]+)", ln.strip())):
            out[-1][2] = m.group(1)
    return [tuple(x) for x in out]


def part_title(user):
    return part_heads(user)[0][1]


class Checker:
    """真校验器 + 哨兵。接口同 mdcheck：check / title_of / outline。"""

    def check(self, markdown, format="docx"):
        res = mdcheck.check(markdown, format=format)
        if BAD in (markdown or ""):
            res.errors = list(res.errors) + ["表格列结构对不上：第 1 行 3 列、第 2 行 2 列"]
        return res

    title_of = staticmethod(mdcheck.title_of)
    outline = staticmethod(mdcheck.outline)


@pytest.fixture(autouse=True)
def _checker(monkeypatch):
    monkeypatch.setattr(composer, "_CHECKER", Checker())


class FakeModel:
    """按提示词形态给固定回复的假模型。记下每次调用与并发峰值；delay 用来制造并行；on_call 用来在中途做副作用；
    fault 让某个标题开头的部分带上哨兵，fault_once 只让它的第一份带上（考「两份选优」）；answers 按「修改意见」或阶段名给回复。"""

    def __init__(self, *, outline="", chars=500, fault=(), fault_once=(), fix_chars=450, delay=0.0, on_call=None, empty=(),
                 empty_parts=(), answers=None, doc=""):
        self.outline, self.chars, self.fault, self.fault_once = outline, chars, set(fault), set(fault_once)
        self.fix_chars, self.delay, self.on_call, self.empty = fix_chars, delay, on_call, set(empty)
        self.empty_parts, self.answers, self.doc = set(empty_parts), answers or {}, doc
        self.calls, self.active, self.peak, self.entered = [], 0, 0, 0

    @staticmethod
    def stage(system, user):
        if system.startswith("你是文稿总编") or system.startswith("你是演示文稿的策划"):
            return "plan"
        if "按给定的大纲写出指定部分的正文" in system:
            return "write"
        if "按需求一次写出整篇文稿" in system:
            return "rewrite" if "【上一稿】" in user else "write"
        if system.startswith("你是补写员"):
            return "rewrite" if "【上一稿】" in user else "fix"         # 整篇重写 / 分节的补写（带不带范例由温度区分，见 __call__）
        if system.startswith("你是审稿人"):
            return "judge"
        if system.startswith("你要判断用户对一份文稿的修改意见"):
            return "select"
        if system.startswith("你是文稿修改人"):
            return "revise"
        if system.startswith("你是文稿撰写人。在文稿中新增"):
            return "add"
        return "?"

    def _fault_for(self, title):
        hit = next((f for f in self.fault | self.fault_once if title.startswith(f)), None)
        if hit in self.fault_once:
            self.fault_once.discard(hit)
        return hit

    def answer(self, stage, system, user):
        if stage == "plan":
            return self.outline
        if stage == "write":
            if self.doc and "【本次撰写的部分】" not in user:
                return self.doc                                        # 指定整篇短文的成稿（考篇幅判断）
            if "【本次撰写的部分】" in user:
                heads = part_heads(user)
                if any(heads[0][1].startswith(p) for p in self.empty_parts):
                    return ""
                return gen(heads, self.chars, self._fault_for(heads[0][1]), ppt=":::" in system)
            return gen(SHORT_HEADS, self.chars, self._fault_for(SHORT_HEADS[0][1]))
        if stage in ("rewrite", "fix"):
            whole = "【上一稿】" in user
            block = user.split("【上一稿】", 1)[1].split("\n\n【", 1)[0] if whole else \
                user.split("【现在的内容】", 1)[1].split("\n\n【没写到位的地方】", 1)[0]
            if not whole and ":::" in system and "版式" in system:     # 演示的一页：照原来的版式标记重写
                return gen(md_heads(block), self.fix_chars, ppt=True)
            return gen([(lv, t, "") for lv, t in heads_of(block)], self.chars if whole else self.fix_chars)
        if stage == "judge":
            return "A"
        ans = self.answers.get(user.split("【修改意见】", 1)[-1].split("\n\n", 1)[0].strip() if stage == "select" else stage, "")
        return ans(user) if callable(ans) else ans

    async def __call__(self, chain, messages, *, max_tokens=None, stats=None, **kw):
        system, user = messages[0]["content"], messages[-1]["content"]
        stage = self.stage(system, user)
        if stage == "fix" and kw.get("temperature") == 0.3:
            stage = "rewrite"                                      # 同一个提示词模板：带范例分节重写用温度 0.3，定点补写用 0.2
        self.active += 1
        self.entered += 1
        self.peak = max(self.peak, self.active)
        try:
            if self.on_call:
                self.on_call(self, stage, self.entered - 1)       # idx：这是第几次进入模型调用（含还没返回的）
            if self.delay:
                await asyncio.sleep(self.delay)
            out = "" if stage in self.empty else self.answer(stage, system, user)
            self.calls.append({"stage": stage, "chain": chain, "user": user, "system": system, "max_tokens": max_tokens,
                               "temperature": kw.get("temperature")})
            stats.update({"model": (chain[0][0] if chain else ""), "usage": {"prompt_tokens": 100, "completion_tokens": 200}})
            return out
        finally:
            self.active -= 1

    def stages(self):
        return [c["stage"] for c in self.calls]


OUTLINE5 = ("# 测试管理制度\n\n## 一、总则\n要点：目的、适用范围。\n\n### （一）目的\n要点：为什么制定。\n\n### （二）适用范围\n要点：管谁。\n\n"
            "## 二、职责分工\n要点：各部门职责。\n\n## 三、管理要求与标准\n要点：标准表。\n\n## 四、监督与考核\n要点：检查与问责。\n\n"
            "## 五、审批与流程\n要点：审批步骤。\n\n## 六、附则\n要点：解释与施行。\n")
OUTLINE_GAP = "# 测试制度\n\n## 一、总则\n要点：目的。\n\n## 二、其他说明\n要点：补充。\n\n## 三、附则\n要点：施行。\n"
DECK = ("# 节能改造汇报\n\n## 一、现状\n要点：用电偏高。\n\n### 当前用电水平偏高\n要点：三组数字。\n版式：::: kpi\n\n"
        "### 空调和照明占大头\n要点：构成。\n版式：::: composition\n\n## 二、目标与思路\n要点：改造目标。\n\n"
        "### 五个月完成改造，节电一成半\n要点：四条措施。\n版式：::: bullets\n\n### 投资三年内收回\n要点：测算。\n版式：::: funnel\n\n"
        "## 三、实施安排\n要点：分三个阶段。\n\n### 分三个阶段推进\n要点：时间线。\n版式：::: timeline\n\n### 各阶段分工明确\n要点：表格。\n版式：::: table\n")


def draft(fake, brief="写一份测试管理制度", fmt="docx", options=None, level="auto", **kw):
    return run_async(composer.draft(brief, format=fmt, options=options or {}, plan_chain=PLAN, write_chain=WRITE,
                                    level=level, complete=fake, **kw))


# ============================ 短文 ============================

def test_short_doc_is_written_in_one_call_when_valid():
    fake = FakeModel(chars=300)
    res = draft(fake, "写一份会议通知，600字", options={})
    assert fake.stages() == ["write"] and res.stats["calls"] == 1
    assert res.stats["heavy"] == {"used": False, "reasons": []} and res.stats["path"] == "short"
    assert res.markdown.startswith("# 会议通知") and "## 二、通知事项" in res.markdown and res.markdown.strip()
    assert res.stats["check"]["errors"] == 0 and res.warnings == []
    assert res.stats["models"] == {"plan": "plan-model", "write": "write-model"}
    assert set(res.stats["stages"]) == {"write"} and res.stats["stages"]["write"]["calls"] == 1


def test_short_doc_auto_enters_heavy_when_check_fails():
    fake = FakeModel(chars=300, fault=("一、",))
    res = draft(fake, "写一份会议通知，600字", options={})
    assert fake.stages() == ["write", "fix"]                           # 个别节出错：不整篇重写，带着范例与校验器的原话定点补写那一节
    assert res.stats["heavy"] == {"used": True, "reasons": ["errors"]} and res.stats["calls"] == res.stats["max_calls"] == 2
    fix = fake.calls[1]
    assert "【范例】" in fix["user"] and "表格列结构对不上" in fix["user"]            # 小模型对策：补写也带着范例与校验器的原话
    assert "【要补写的部分】\n一、通知缘由" in fix["user"] and "二、通知事项" not in fix["user"].split("【现在的内容】")[1].split("【没写到位")[0]
    assert BAD not in res.markdown
    fake = FakeModel(doc="# 会议通知\n\n" + gen(SHORT_HEADS, 10))           # 三节各一句话：篇幅不够
    res = draft(fake, "写一份会议通知，600字", options={})
    assert fake.stages() == ["write", "rewrite"] and res.stats["heavy"]["reasons"] == ["length"]   # 篇幅不够才整篇重写


def test_weak_level_goes_heavy_from_the_first_call():
    fake = FakeModel(chars=300, fault=("一、",))
    res = draft(fake, "写一份会议通知，600字", options={}, level="weak")
    first = fake.calls[0]
    assert fake.stages() == ["write", "fix"] and res.stats["max_calls"] == 2
    assert "【范例】" in first["user"] and "必备章节清单" in first["user"]     # 第一次就带骨架与范例
    assert res.stats["heavy"] == {"used": True, "reasons": ["weak"]}
    assert BAD not in res.markdown                                   # 定点补写把不达标的那一节换掉了


def test_strong_level_never_enters_heavy():
    fake = FakeModel(chars=300, fault=("一、",))
    res = draft(fake, "写一份会议通知，600字", options={}, level="strong")
    assert fake.stages() == ["write", "fix"] and res.stats["heavy"] == {"used": False, "reasons": []}
    assert "【范例】" not in fake.calls[1]["user"]                   # 强模型：只做一次带着错误清单的补写，不给范例
    assert BAD not in res.markdown


def test_never_returns_an_empty_draft():
    with pytest.raises(ComposerError) as e:
        draft(FakeModel(empty=("write",)), "写一份会议通知，600字", options={})
    assert e.value.status == 503 and "模型没有返回" in e.value.message and "会议通知" not in e.value.message
    fake = FakeModel(outline=OUTLINE5, chars=300, empty_parts=("三、", "六、"))    # 有两章模型没写出来，额度也不够补
    res = draft(fake, "写一份测试管理制度", options={"words_hint": 3000}, extras={"call_budget": 7})
    assert "## 三、管理要求与标准\n\n（这一部分的内容没能生成" in res.markdown and res.markdown.count("没能生成") == 2
    assert sum("没能生成" in w for w in res.warnings) == 2                         # 留说明、如实提示，不出空稿也不丢整份
    assert res.markdown.index("## 一、总则") < res.markdown.index("## 二、职责分工") < res.markdown.index("## 四、监督与考核")
    assert res.stats["heavy"] == {"used": True, "reasons": ["errors"]}           # 占位说明按「没有内容」算，走加强流程
    fake = FakeModel(outline=OUTLINE5, chars=300, empty_parts=("三、", "六、"))    # 额度够：补写把没写出来的两章补上
    res = draft(fake, "写一份测试管理制度", options={"words_hint": 3000})
    assert "没能生成" not in res.markdown and not any("没能生成" in w for w in res.warnings)
    assert [c["stage"] for c in fake.calls if c["stage"] != "write"] == ["plan", "rewrite", "rewrite"]
    assert all("这一部分没有写出内容" in c["user"] and "【范例】" in c["user"] for c in fake.calls if c["stage"] == "rewrite")


# ============================ 长文：大纲 → 分章 → 拼装 ============================

def test_long_doc_plans_then_writes_chapters_in_parallel_up_to_three():
    fake = FakeModel(outline=OUTLINE5, chars=520, delay=0.03)
    res = draft(fake, "写一份测试管理制度", options={"words_hint": 3000})
    assert fake.stages() == ["plan"] + ["write"] * 6 and fake.peak == 3 and fake.peak <= composer.PARALLEL
    assert fake.calls[0]["chain"] == PLAN and all(c["chain"] == WRITE for c in fake.calls[1:])
    assert res.stats["path"] == "long" and res.stats["max_calls"] == 14 and res.stats["heavy"]["used"] is False
    heads = composer._headings(res.markdown)
    assert heads[0] == (1, "测试管理制度")
    assert [t for lv, t in heads if lv == 2] == ["一、总则", "二、职责分工", "三、管理要求与标准", "四、监督与考核", "五、审批与流程", "六、附则"]
    assert res.stats["check"]["skeleton_hit"] == 1.0 and res.stats["check"]["chars"] > 3000
    assert "正文约 3000 字" in fake.calls[0]["user"] and "建议章节" in fake.calls[0]["user"]    # 规划提示带篇幅与骨架清单


def test_fix_only_rewrites_the_section_that_failed():
    fake = FakeModel(outline=OUTLINE5, chars=520, fault=("三、",))
    res = draft(fake, "写一份测试管理制度", options={"words_hint": 3000})
    assert fake.stages() == ["plan"] + ["write"] * 6 + ["rewrite"]
    assert res.stats["heavy"]["reasons"] == ["errors"] and BAD not in res.markdown
    fix = fake.calls[-1]["user"]
    assert "【要补写的部分】\n三、管理要求与标准" in fix and "表格列结构对不上" in fix   # 只带着出错的那一节与校验器的原话
    assert "【范例】" in fix                                                             # 带范例分节重写
    now = fix.split("【现在的内容】")[1].split("【没写到位")[0]
    assert "三、管理要求与标准" in now and "一、总则" not in now and "六、附则" not in now
    fixed = next(p for p in res.stats["parts"] if p["id"] == "S3")
    assert fixed["fixed"] == 1 and fixed["errors"] == 0


def test_skeleton_gap_triggers_patching_missing_chapters():
    fake = FakeModel(outline=OUTLINE_GAP, chars=520)
    res = draft(fake, "写一份测试管理制度", options={"words_hint": 1800})
    titles = [t for lv, t in composer._headings(res.markdown) if lv == 2]
    assert titles == ["一、总则", "二、职责分工", "三、管理要求与标准", "四、审批与流程", "五、监督与考核", "六、其他说明", "七、附则"]
    assert res.stats["heavy"]["reasons"] == ["skeleton"] and res.stats["check"]["skeleton_hit"] == 1.0
    assert fake.stages() == ["plan"] + ["write"] * 7 and res.stats["calls"] <= res.stats["max_calls"]
    assert any("套骨架：补了 4 个缺失章节" in e for e in res.stats["events"])
    patched = fake.calls[4]["user"]
    assert "职责分工" in patched.split("【本次撰写的部分】")[1].split("【篇幅】")[0] and "【范例】" in patched


def test_weak_long_doc_makes_two_plans_and_two_first_chapters():
    fake = FakeModel(outline=OUTLINE5, chars=520, fault_once=("一、",))
    res = draft(fake, "写一份测试管理制度", options={"words_hint": 3000}, level="weak")
    stages = fake.stages()
    assert stages.count("plan") == 2 and stages[:3] == ["plan", "plan", "write"]
    first = [c for c in fake.calls if c["stage"] == "write" and part_title(c["user"]) == "一、总则"]
    assert len(first) == 2                                                           # 首章写了两份
    assert any("两份大纲已按骨架命中率选优" in e for e in res.stats["events"])
    assert all("【范例】" in c["user"] for c in fake.calls if c["stage"] == "write")    # weak：撰写一开始就带范例
    assert res.stats["heavy"] == {"used": True, "reasons": ["weak"]} and res.stats["calls"] <= res.stats["max_calls"]
    assert BAD not in res.markdown                                                     # 两份里干净的那份被留下


def test_call_budget_is_twice_the_first_draft():
    fake = FakeModel(outline=OUTLINE5, chars=520, fault=("一、", "二、", "三、", "四、", "五、", "六、"), fix_chars=1)
    res = draft(fake, "写一份测试管理制度", options={"words_hint": 3000})
    assert res.stats["max_calls"] == 14 and res.stats["calls"] <= 14                   # 首稿 1 + 6 次 → 上限 14 次
    assert any("调用总上限已到" in e for e in res.stats["events"])
    res = draft(FakeModel(outline=OUTLINE5, chars=520), "写一份测试管理制度", options={"words_hint": 3000}, extras={"call_budget": 6})
    assert res.stats["max_calls"] == 6


def test_pptx_follows_the_page_budget_and_platform_pages():
    fake = FakeModel(outline=DECK, chars=100, delay=0.01)
    res = draft(fake, "做一份节能改造方案汇报，14页", fmt="pptx", options={})
    assert fake.stages() == ["plan"] + ["write"] * 3 and res.stats["heavy"]["used"] is False
    assert res.stats["check"]["pages"] == 8 and res.stats["check"]["target_pages"] == 8     # 6 个内容页 + 结论摘要 + 收尾
    pages = [t for lv, t in composer._headings(res.markdown) if lv == 3]
    assert len(pages) == 8 and pages[-2:] == ["一句话结论", "一句主张"]
    assert "::: summary" in res.markdown and "::: closing" in res.markdown
    assert "内容页共约 6 页" in fake.calls[0]["user"] and "写 3 章" in fake.calls[0]["user"]
    assert "::: summary" in fake.calls[3]["user"]                                            # 平台页写进了最后一章的大纲
    assert composer.deck_budget(14, 3) == (6, 2) and composer.deck_budget(0, 4) == (10, 2) and composer.deck_budget(10, 3) == (6, 1)
    assert composer.deck_budget(20, 4) == (11, 2)                                            # 1 + 1 + 4 + 11 + 2（+ 待填 1）= 20
    assert composer._cn(1) == "一" and composer._cn(10) == "十" and composer._cn(12) == "十二" and composer._cn(21) == "二十一"


# ============================ 红线 ============================

def test_cancel_stops_at_once_and_leaves_no_pending_tasks():
    async def scenario():
        cancel = asyncio.Event()

        def on_call(model, stage, idx):
            if idx == 2:
                cancel.set()
        fake = FakeModel(outline=OUTLINE5, chars=520, delay=0.05, on_call=on_call)
        with pytest.raises(asyncio.CancelledError):
            await composer.draft("写一份测试管理制度", format="docx", options={"words_hint": 3000}, plan_chain=PLAN,
                                 write_chain=WRITE, complete=fake, cancel=cancel)
        assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []   # 没有悬挂协程（含监听取消的那个）
        assert fake.active == 0
    run_async(scenario())
    run_async(scenario())


def test_progress_callback_errors_do_not_break_drafting():
    def bad_progress(text):
        raise RuntimeError("界面已经关了")
    res = draft(FakeModel(chars=300), "写一份会议通知，600字", options={}, progress=bad_progress)
    assert res.markdown.strip()
    seen = []

    async def slow_progress(text):
        await asyncio.sleep(0)
        seen.append(text)
    draft(FakeModel(chars=300), "写一份会议通知，600字", options={}, progress=slow_progress)
    assert seen == ["正在撰写", "已完成"] and all("会议通知" not in s for s in seen)     # 进度文字不带需求原文


def test_errors_and_stats_never_carry_the_brief_or_the_draft():
    brief = "写一份会议通知，内部暗号是青龙七位数"
    with pytest.raises(ComposerError) as e:
        draft(FakeModel(empty=("write",)), brief, options={})
    dumped = json.dumps(e.value.stats, ensure_ascii=False) + e.value.message + e.value.reason
    assert "青龙七位数" not in dumped and "会议通知" not in e.value.message
    res = draft(FakeModel(chars=300), brief, options={})
    text = json.dumps(res.stats, ensure_ascii=False) + "".join(res.warnings)
    assert "青龙" not in text and para(30, 0)[:14] not in text                       # stats 里只有条数、字数、阶段名、模型名
    assert set(res.stats) >= {"calls", "max_calls", "stages", "heavy", "check", "models", "seconds", "prompt_tokens",
                              "completion_tokens", "events"}


def test_every_model_call_has_a_max_tokens_cap():
    fake = FakeModel(outline=OUTLINE5, chars=520, fault=("一、",), fix_chars=1)
    draft(fake, "写一份测试管理制度", options={"words_hint": 3000})
    assert fake.calls and all(isinstance(c["max_tokens"], int) and 0 < c["max_tokens"] <= composer.MAX_TOKENS["short"] for c in fake.calls)
    small = [("m", "http://127.0.0.1:8081/v1", "", {"context_len": 4096})]          # 假装是个 4096 窗口的小模型
    msgs = prompts.part_messages("docx", "写一份制度", title="测试制度", outline_lines="- 一、总则", part_outline="## 一、总则",
                                 example="# 范例\n\n" + para(3000, 1), material=para(400, 2))
    fitted, cap = composer._fit(msgs, 2600, small)
    assert "【范例】" not in fitted[-1]["content"] and "【资料】" in fitted[-1]["content"] and cap == 2600     # 放不下先去范例
    msgs = prompts.part_messages("docx", "写一份制度", title="测试制度", outline_lines="- 一、总则", part_outline="## 一、总则",
                                 example="# 范例\n\n" + para(3000, 1), material=para(4000, 2))
    fitted, cap = composer._fit(msgs, 2600, small)
    assert "已截断" in fitted[-1]["content"] and cap < 2600                        # 还放不下：截资料、再收输出上限
    assert composer.est_tokens(json.dumps(fitted, ensure_ascii=False)) + cap <= 4096 - composer.CTX_MARGIN + 1 or cap == composer.MIN_TOKENS


def test_bad_inputs_are_rejected_before_any_call():
    with pytest.raises(ComposerError) as e:
        draft(FakeModel(), "写一份制度", fmt="xlsx")
    assert e.value.status == 400
    with pytest.raises(ComposerError):
        draft(FakeModel(), "   ")
    with pytest.raises(ComposerError):
        run_async(composer.revise("", "改一下", format="docx", options={}, complete=FakeModel(), chain=WRITE))


def test_plan_output_that_is_not_an_outline_falls_back_to_single_pass():
    fake = FakeModel(outline="好的，我马上为您写一份完整的文稿。", chars=300)
    res = draft(fake, "写一份会议通知，600字", options={"words_hint": 3000})
    assert res.stats["path"] == "short" and res.markdown.strip() and any("改为一次写成" in e for e in res.stats["events"])
    assert fake.stages()[:2] == ["plan", "plan"] and "没有找到" in fake.calls[1]["user"]   # 重试时告诉它上一次错在哪


# ============================ 修改：没点到的部分逐字不变 ============================

def doc_source(titles=("一、总则", "二、管理要求与标准", "三、附则")):
    return "# 测试制度\n\n" + gen([(2, t, "") for t in titles], 320) + "\n"


def split_chapters(text):
    parts = re.split(r"(?m)^(?=## )", text)
    return parts[0], parts[1:]


def plan_json(sections, instructions, adds="[]", length="keep"):
    return json.dumps({"sections": sections, "add": json.loads(adds), "remove": [], "instructions": instructions, "length": length},
                      ensure_ascii=False)


def revise(src, feedback, fake, fmt="docx", options=None, **kw):
    return run_async(composer.revise(src, feedback, format=fmt, options=options or {}, complete=fake, chain=WRITE, **kw))


def test_revise_only_touches_the_named_section():
    src = doc_source()
    fake = FakeModel(answers={"第二部分的表格加上一列": plan_json(["S2"], {"S2": "补充一条说明"}),
                              "revise": "## 二、管理要求与标准\n\n" + para(345, 9) + "\n"})
    new, warns = revise(src, "第二部分的表格加上一列", fake, options={"words_hint": 1000})
    head, old = split_chapters(src)
    head2, got = split_chapters(new)
    assert fake.stages() == ["select", "revise"] and got[0] == old[0] and got[2] == old[2] and got[1] != old[1]
    assert got[1].startswith("## 二、管理要求与标准\n") and warns == []
    assert "S2 二、管理要求与标准" in fake.calls[0]["user"] and "【修改意见】\n第二部分的表格加上一列" in fake.calls[0]["user"]
    now = fake.calls[1]["user"].split("【现在的内容】")[1].split("【修改要求】")[0]
    assert "二、管理要求与标准" in now and "一、总则" not in now and "三、附则" not in now
    assert new.startswith("# 测试制度\n\n## 一、总则\n\n" + para(320, 0))                 # 标题与没点到的章逐字未变


def test_revise_title_change_is_deterministic():
    src = doc_source()
    fake = FakeModel(answers={"标题改成《年度工作安排》": plan_json([], {})})
    new, warns = revise(src, "标题改成《年度工作安排》", fake)
    assert new.splitlines()[0] == "# 年度工作安排" and split_chapters(new)[1] == split_chapters(src)[1]
    assert fake.stages() == ["select"] and any("标题" in w for w in warns)
    fake = FakeModel()                                                    # 模型定不下来：只有标题改名落地，不扩大到全文
    new, _ = revise(src, "标题改成《年度工作安排》", fake)
    assert new.splitlines()[0] == "# 年度工作安排" and split_chapters(new)[1] == split_chapters(src)[1]
    assert fake.stages() == ["select", "select"]


def test_revise_rejects_rewrites_that_break_the_rules():
    src = doc_source()
    feedback = "第二部分改一下"
    fake = FakeModel(answers={feedback: plan_json(["S2"], {"S2": "改一下"}), "revise": "## 二、管理要求与标准\n\n" + para(3000, 5) + "\n"})
    with pytest.raises(ComposerError) as e:
        revise(src, feedback, fake)
    assert e.value.status == 422 and fake.stages().count("revise") == 2              # 重试一次仍超出篇幅带 → 不采用
    feedback = "第一部分加一句话，第二部分改一下"
    fake = FakeModel(answers={feedback: plan_json(["S1", "S2"], {"S1": "加一句", "S2": "改一下"})})
    fake.answers["revise"] = lambda user: ("## 一、总则\n\n" + para(345, 3) + "\n") if "【要改的部分】\n一、总则" in user \
        else "## 二、管理要求与标准\n\n" + para(3000, 5) + "\n"
    new, warns = revise(src, feedback, fake)
    _, got = split_chapters(new)
    old = split_chapters(src)[1]
    assert got[0] != old[0] and got[1] == old[1] and got[2] == old[2] and any("没有被采用" in w for w in warns)


def test_revise_on_a_pptx_page_keeps_other_pages_and_adds_one():
    p1 = "### 用电偏高\n::: kpi\n- 每月一万度：人均用电：偏高\n- 七成五：空调照明占比：大头\n- 五年：设备年限：偏长\n\n"
    p2 = "### 构成集中\n::: composition\n- 空调：45%：年限长\n- 照明：30%：传统灯\n- 其他：25%：杂项\n\n"
    p3 = "### 节电一成半\n::: bullets\n- 换灯具：公共区域感应\n- 换主机：分区温控\n- 加计量：按楼层通报\n\n"
    src = "# 汇报\n\n## 一、现状\n\n" + p1 + p2 + "## 二、目标\n\n" + p3
    feedback = "第二页再补一条，最后加一页投资回收"
    fake = FakeModel(answers={feedback: plan_json(["P2"], {"P2": "补一条"}, '[{"after": "P3", "title": "投资三年收回", "instruction": "写一页漏斗"}]', "more")})
    fake.answers["revise"] = p2 + "- 办公设备：20%：待机偏多\n\n"
    fake.answers["add"] = "### 投资三年收回\n::: funnel\n- 六十万：改造投资：测算\n- 二十一万：年节约电费：测算\n- 三年：回本周期：测算\n"
    new, warns = revise(src, feedback, fake, fmt="pptx", options={"pages_hint": 6})
    assert fake.stages()[0] == "select" and sorted(fake.stages()[1:]) == ["add", "revise"]   # 改写与新增并行，先后不定
    assert p1 in new and p3 in new
    assert "::: funnel" in new and "::: summary" not in new
    assert sum(1 for ln in new.splitlines() if ln.startswith("### ")) == 4
    assert new.index("::: funnel") > new.index("### 节电一成半")                        # 新页加在最后一页之后
    assert new.startswith("# 汇报\n\n## 一、现状\n\n" + p1)
    assert any("4 页" in w for w in warns)                                               # 页数由 3 页变为 4 页


def test_revise_length_requests_update_options():
    assert composer._length_asks("扩写到 20 页") == ("more", 0, 20) and composer._length_asks("精简到 500 字以内") == ("less", 500, 0)
    assert composer._length_asks("控制在 5 页以内") == ("less", 0, 5) and composer._length_asks("不少于 2000 字") == ("keep", 2200, 0)
    assert composer._length_asks("写一份五千字的制度") == ("keep", 5000, 0) and composer._length_asks("1.5万字左右") == ("keep", 15000, 0)
    assert composer._length_asks("第二页再补一条，最后加一页") == ("more", 0, 0) and composer._length_asks("做成 10 页的 PPT，不超过 12 页")[2] == 11
    opts = {"pages_hint": 4}
    fake = FakeModel(answers={"扩写到 20 页": plan_json(["ALL"], {"ALL": "写长一些"}, length="more")})
    with pytest.raises(ComposerError) as e:                      # 模型没改出东西：不采用，如实报错
        revise(doc_source(), "扩写到 20 页", fake, fmt="pptx", options=opts)
    assert e.value.status == 422 and opts["pages_hint"] == 20     # 意见里点名的页数写回 options（沿用口径的依据）


def test_revise_falls_back_to_located_section_then_whole_doc():
    src = doc_source()
    fake = FakeModel(answers={"select": "我觉得应该改第二部分", "revise": "## 二、管理要求与标准\n\n" + para(345, 9) + "\n"})
    new, warns = revise(src, "第二部分补一句", fake)
    assert fake.stages() == ["select", "select", "revise"] and split_chapters(new)[1][0] == split_chapters(src)[1][0]
    assert split_chapters(new)[1][1] != split_chapters(src)[1][1] and split_chapters(new)[1][2] == split_chapters(src)[1][2]
    fake = FakeModel(answers={"select": "不知道", "revise": "## 二、管理要求与标准\n\n" + para(345, 9) + "\n"})
    new, warns = revise(src, "整体润色一下", fake)
    assert len([c for c in fake.calls if c["stage"] == "revise"]) == 3 and any("按全文修改" in w for w in warns)


def test_short_doc_on_target_does_not_flag_small_sections():
    """全文达标就不按单元挑篇幅：小节本来就短，旧口径（每节至少 250 字）会把一份达标的稿子报成「节节偏短」。"""
    text = "# 测试制度\n\n" + gen([(2, "一、目的", ""), (2, "二、范围", ""), (2, "三、职责", ""), (2, "四、要求", ""), (2, "五、附则", "")], 150)
    res = draft(FakeModel(doc=text), "写一份测试制度，600字", options={})
    assert res.stats["heavy"]["used"] is False and res.warnings == [] and res.stats["check"]["chars"] >= 600
    fake = FakeModel(doc=text)
    res = draft(fake, "写一份测试制度，1400字", options={})
    assert res.stats["heavy"]["reasons"] == ["length"] and fake.stages() == ["write", "rewrite"]       # 全文不足才进加强流程


def test_revise_adds_a_chapter_numbered_like_its_neighbors():
    src = doc_source(("一、总则", "二、管理要求与标准", "三、附则"))
    fake = FakeModel(answers={"加一章监督与考核": plan_json([], {}, '[{"after": "S3", "title": "监督与考核", "instruction": "写检查与问责"}]'),
                              "add": "## 监督与考核\n\n" + para(300, 4) + "\n"})
    new, _ = revise(src, "加一章监督与考核", fake)
    assert new.endswith("## 四、监督与考核\n\n" + para(300, 4) + "\n") and new.startswith(src.rstrip("\n"))   # 原有三章逐字不变
    assert composer._number_like("第一章 总则", "附则") == "第二章 附则" and composer._number_like("总则", "附则") == "附则"
    assert composer._number_like("三、附则", "五、监督") == "五、监督" and composer._number_like("3. 附则", "监督") == "4.监督"


def nested_source():
    """带节的制度稿：三章，前两章各有导语与两节。"""
    return ("# 测试制度\n\n## 一、总则\n\n总则导语。\n\n### （一）目的\n\n" + para(120, 1) + "\n\n### （二）范围\n\n" + para(120, 2)
            + "\n\n## 二、管理要求\n\n要求导语。\n\n### （一）标准\n\n" + para(120, 3) + "\n\n### （二）审批\n\n" + para(120, 4)
            + "\n\n## 三、附则\n\n" + para(120, 5) + "\n")


def test_real_model_quirks_are_normalized():
    """真模型冒烟里见过的四种毛病，各有确定性的处理。"""
    # ① 单独校验一个小节时，套上外框的「正文过短」是整篇门槛，不算这一节的错；真的没有正文才算
    doc = composer._Document("# 制度\n\n## 一、总则\n\n### （一）解释\n\n本办法由办公室负责解释，自印发之日起施行。\n", "docx")
    leaf = doc.leaves()[0]
    assert composer._unit_errors(composer._checker(), doc, leaf, leaf.text(doc.src), "docx") == []
    bare = composer._Document("# 制度\n\n## 一、总则\n\n### （一）解释\n\n## 二、附则\n\n正文。\n", "docx")
    assert any("没有正文" in e for e in composer._unit_errors(composer._checker(), bare, bare.leaves()[0], bare.leaves()[0].text(bare.src), "docx"))
    # ② 模型自己补的闭合「:::」去掉；「### 一句话结论 / ::: summary」后面内容另起一页的，标记挪到那一页下面
    text = ("### 一句话结论\n::: summary\n\n### 三步走\n- 甲：一\n- 乙：二\n- 丙：三\n\n:::\n\n### 一句主张\n::: closing\n\n"
            "### 现在就动手\n一行补充说明\n\n:::\n")
    out = composer._clean_output(text)
    assert ":::\n" not in out and out.count(":::") == 2
    assert [t for _, t in composer._headings(out)] == ["三步走", "现在就动手"]
    assert out.startswith("### 三步走\n\n::: summary\n\n- 甲：一") and "### 现在就动手\n\n::: closing\n\n一行补充说明" in out
    # ③ 模型输出先带了文稿标题：从这一单元自己的标题行起，不能截成只有标题
    src = nested_source()
    doc = composer._Document(src, "docx")
    part = doc.parts[0]
    got = composer._normalize_unit("# 测试制度\n\n## 一、总则\n\n新的导语。\n\n### （一）目的\n\n新的目的。\n", part, doc)
    assert got.startswith("## 一、总则\n\n新的导语。\n\n### （一）目的\n\n新的目的。") and "测试制度" not in got
    got = composer._normalize_unit("### 适用范围说明\n\n写的是范围。\n", doc.parts[0].subs[1], doc)     # 标题被润色、序号没了
    assert got == "### （二）范围\n\n写的是范围。"
    got = composer._normalize_unit("只有正文，没有标题。\n", doc.parts[0].subs[0], doc)
    assert got == "### （一）目的\n\n只有正文，没有标题。"
    # ④ 规划的章标题有的带序号有的不带：按带了的那种式样统一
    nodes = composer._parse_outline("# 制度\n\n## 一、总则\n要点：a\n\n### （一）目的\n要点：b\n\n## 职责分工\n要点：c\n\n### 财务部门\n要点：d\n"
                                    "### 业务部门\n要点：e\n\n## 附则\n要点：f\n")[1]
    assert [ch.title for ch in composer._unify_numbering(nodes)] == ["一、总则", "二、职责分工", "三、附则"]
    assert [[c.title for c in ch.children] for ch in nodes] == [["（一）目的"], ["（一）财务部门", "（二）业务部门"], []]
    plain = composer._parse_outline(DECK)[1]
    assert [ch.title for ch in composer._unify_numbering(plain)] == [ch.title for ch in plain]       # 都不带序号的不动
    # ⑤ 页标题里误写的版式标记拿出来（标记行另写）
    out = composer._clean_output("### ::: todo 页：待补数据清单\n::: table\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert out.startswith("### 待补数据清单\n::: table")
    # ⑥ 写完之后成稿统一：有的章「第一章」、有的「六、」，节有的带「（一）」有的不带
    mixed = ("# 制度\n\n## 第一章 总则\n\n正文。\n\n### 目的\n\n正文。\n\n### 范围\n\n正文。\n\n## 第二章 职责\n\n### （一）甲\n\n正文。\n\n"
             "## 六、附则\n\n正文。\n")
    got = composer._unify_doc_numbering(mixed)
    assert [t for lv, t in composer._headings(got) if lv == 2] == ["第一章 总则", "第二章 职责", "第三章 附则"]
    assert [t for lv, t in composer._headings(got) if lv == 3] == ["（一）目的", "（二）范围", "（一）甲"]
    same = "# 题\n\n## 甲\n\n正文。\n\n## 乙\n\n正文。\n"
    assert composer._unify_doc_numbering(same) == same                                          # 都不带序号的不动


def test_deck_chapter_page_count_tolerates_one_extra_page():
    """章的页数比分配多 1 页、总页数仍在预算内：不算问题，不为它花补写的调用。"""
    outline = ("# 汇报\n\n## 一、现状\n要点：a\n\n### 页一\n要点：三组数字。\n版式：::: kpi\n\n### 页二\n要点：构成。\n版式：::: composition\n\n"
               "## 二、目标\n要点：b\n\n### 页三\n要点：四条措施。\n版式：::: bullets\n\n### 页四\n要点：测算。\n版式：::: funnel\n\n"
               "## 三、安排\n要点：c\n\n### 页五\n要点：时间线。\n版式：::: timeline\n\n### 页六\n要点：表格。\n版式：::: table\n\n"
               "### 页七\n要点：补充。\n版式：::: cards\n")
    fake = FakeModel(outline=outline, chars=100)
    res = draft(fake, "做一份汇报，10页", fmt="pptx", options={})
    assert res.stats["heavy"]["used"] is False and fake.stages() == ["plan"] + ["write"] * 3
    assert res.stats["check"]["pages"] == 8 and not any("少于" in w for w in res.warnings)


def test_deck_page_with_too_few_rows_triggers_a_targeted_fix():
    """演示的页要点条数不够（版式行数不合规范）：转入定点补写，只补那一页。"""
    class Thin(FakeModel):
        def answer(self, stage, system, user):
            out = super().answer(stage, system, user)
            if stage == "write" and "::: kpi" in out:               # 第一页的 kpi 只写了 1 行（kpi 至少 3 行）
                out = out.replace("- 要点1：", "").replace("- 要点2：", "")
            return out
    fake = Thin(outline=DECK, chars=100)
    res = draft(fake, "做一份节能改造方案汇报，14页", fmt="pptx", options={})
    assert res.stats["heavy"]["reasons"] == ["layout"] and fake.stages()[4:5] == ["rewrite"]      # 规划 1 次 + 撰写 3 次之后才是补写
    fixed = next(p for p in res.stats["parts"] if p["id"] == "P1")
    assert fixed["errors"] == 0 and fixed["fixed"] == 1 and res.stats["check"]["pages"] == 8
    assert any("要点不足" in c["user"] and "::: kpi" in c["user"] for c in fake.calls[4:])       # 告诉它少了多少行


def test_revise_appending_after_the_last_page_keeps_the_checker_fixes():
    """在最后一页之后加一页：原稿末尾没有空行、新稿里这一页后面多了空行，不算「未改动部分被触动」。"""
    p1 = "### 用电偏高\n\n::: kpi\n\n- 每月一万度：人均用电：偏高\n- 七成五：空调照明占比：大头\n- 五年：设备年限：偏长"     # 规范写法，末尾没有空行
    src = "# 汇报\n\n## 一、现状\n\n" + p1 + "\n"
    feedback = "最后加一页投资回收"
    fake = FakeModel(answers={feedback: plan_json([], {}, '[{"after": "P1", "title": "投资三年收回", "instruction": "写一页漏斗"}]'),
                              "add": "### 投资三年收回\n::: funnel\n- 六十万：改造投资：测算\n- 二十一万：年节约电费：测算\n- 三年：回本周期：测算\n"})
    new, warns = revise(src, feedback, fake, fmt="pptx", options={})
    assert not any("已保留原文" in w for w in warns), warns                   # 校验器给新页补的空行被采纳
    assert new.startswith(src.rstrip("\n")) and "::: funnel" in new and new.index("::: funnel") > new.index("::: kpi")
    assert "::: funnel\n\n- 六十万" in new and "::: kpi\n\n- 每月一万度" in new      # 新页按校验器规整后的写法；原页一字未动


def test_revise_with_an_addition_does_not_force_rewritten_parts_to_grow():
    """有新增 / 删除时，篇幅变化由它们实现：顺带改写的小节不必变长（否则会被篇幅带卡掉、白白弃用）。"""
    src = nested_source()
    fb = "总则里补一句适用范围；再加一章监督与考核"
    add = '[{"after": "S2", "title": "监督与考核", "instruction": "写问责", "level": 2}]'
    same_len = ("## 一、总则\n\n总则导语。本办法适用于本单位各类会议室。\n\n### （一）目的\n\n" + para(120, 1)
                + "\n\n### （二）范围\n\n" + para(120, 2))
    fake = FakeModel(answers={fb: plan_json(["S1"], {"S1": "补一句适用范围"}, add, "more"), "revise": same_len + "\n",
                              "add": "## 监督与考核\n\n" + para(200, 6) + "\n"})
    new, warns = revise(src, fb, fake)
    assert "适用于本单位各类会议室" in new and not any("没有被采用" in w for w in warns)
    assert [t for lv, t in composer._headings(new) if lv == 2][2] == "三、监督与考核"


def test_revise_adds_a_chapter_beside_the_anchor_and_renumbers():
    src = nested_source()
    add = '[{"after": "S2", "title": "监督与考核", "instruction": "写检查与问责", "level": 2}]'
    fake = FakeModel(answers={"在附则前面加一章监督与考核": plan_json([], {}, add), "add": "## 监督与考核\n\n" + para(200, 6) + "\n"})
    new, warns = revise(src, "在附则前面加一章监督与考核", fake)
    heads = [t for lv, t in composer._headings(new) if lv == 2]
    assert heads == ["一、总则", "二、管理要求", "三、监督与考核", "四、附则"]           # 新章与锚点章并列，后面的章序号顺延
    assert new.index("## 三、监督与考核") > new.index(para(120, 4).strip()) and new.index("## 四、附则") > new.index("## 三、监督与考核")
    assert "总则导语。\n\n### （一）目的\n\n" + para(120, 1).strip() in new and "## 四、附则\n\n" + para(120, 5).strip() in new   # 没点到的逐字未变
    assert any("序号已顺延" in w for w in warns)
    assert composer._same_modulo_number("## 三、附则\n\n正文。", "## 四、附则\n\n正文。") and not composer._same_modulo_number(
        "## 三、附则\n\n正文。", "## 四、附则\n\n别的正文。")
    # 模型没说层级：锚在章上、说「加一章」仍是新的一章；说「加一节」才是往这一章里加
    fake = FakeModel(answers={"加一章监督与考核": plan_json([], {}, '[{"after": "S2", "title": "监督与考核", "instruction": "写问责"}]'),
                              "add": "## 监督与考核\n\n" + para(200, 6) + "\n"})
    new, _ = revise(src, "加一章监督与考核", fake)
    assert [t for lv, t in composer._headings(new) if lv == 2][2] == "三、监督与考核"
    fake = FakeModel(answers={"管理要求那章加一节违规处理": plan_json([], {}, '[{"after": "S2", "title": "违规处理", "instruction": "写处理办法"}]'),
                              "add": "### 违规处理\n\n" + para(200, 7) + "\n"})
    new, _ = revise(src, "管理要求那章加一节违规处理", fake)
    assert [t for lv, t in composer._headings(new) if lv == 2] == ["一、总则", "二、管理要求", "三、附则"]
    assert new.index("### （二）审批") < new.index("### 违规处理") < new.index("## 三、附则")
    # 调用方不要顺延序号：保留原序号（会出现两个「三、」）
    fake = FakeModel(answers={"加一章监督与考核": plan_json([], {}, add), "add": "## 监督与考核\n\n" + para(200, 6) + "\n"})
    new, warns = revise(src, "加一章监督与考核", fake, options={"renumber": False})
    assert "## 三、监督与考核" in new and "## 三、附则" in new and not any("序号已顺延" in w for w in warns)


def test_revise_can_be_cancelled_without_leaking_tasks():
    async def scenario():
        cancel = asyncio.Event()

        async def slow(chain, messages, *, max_tokens=None, stats=None, **kw):
            cancel.set()
            await asyncio.sleep(0.05)
            return "{}"
        with pytest.raises(asyncio.CancelledError):
            await composer.revise(doc_source(), "改一下", format="docx", options={}, complete=slow, chain=WRITE, cancel=cancel)
        assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []
    run_async(scenario())


# ============================ 提示词资源 ============================

def test_writing_specs_carry_the_key_constraints():
    doc = prompts.writing_spec("docx")
    for must in ("# 文档标题", "## 一、章名", "### （一）节名", "|---|---|", "$", "（待填）", "「」"):
        assert must in doc, must
    ppt = prompts.writing_spec("pptx")
    for must in ("::: bullets", "::: kpi", "::: timeline", "三级标题 = 一页", "::: todo", "（测算）", "不带「第一章」"):
        assert must in ppt, must
    try:
        from hanhai_server.docstudio.render import pptx as engine
        guide = engine.WRITING_GUIDE
    except Exception:  # noqa: BLE001 —— 引擎或它的可选依赖缺失：退到备用副本
        guide = ""
    if guide:
        assert ppt == guide.strip()                                # PPT 的写法说明以渲染引擎那份为唯一真值
    assert len(prompts.example("pptx")) <= prompts.EXAMPLE_MAX_CHARS and len(prompts.example("docx", "zhidu")) <= prompts.EXAMPLE_MAX_CHARS


@pytest.mark.parametrize("name", ["docx_zhidu.md", "docx_baogao.md", "docx_fangan.md", "docx_peixun.md", "pptx_general.md"])
def test_examples_are_well_formed_generic_markdown(name):
    text = (prompts.HERE / "examples" / name).read_text(encoding="utf-8")
    lines = text.strip().splitlines()
    assert lines[0].startswith("# ") and sum(1 for ln in lines if ln.startswith("# ")) == 1     # 只有一个一级标题，且是第一行
    levels = [len(m.group(1)) for ln in lines if (m := H.match(ln))]
    assert all(b - a <= 1 for a, b in zip(levels, levels[1:])) and 2 in levels                 # 不跳级
    assert not any(w in text for w in ("有限公司", "办公厅", "总经理", "张三", "李四"))            # 不含真实单位、人名
    if name.startswith("pptx"):
        pages = [ln for ln in lines if ln.startswith("### ")]
        assert 8 <= len(pages) <= 12
        markers = [ln.split()[1] for ln in lines if ln.startswith("::: ")]
        assert markers and set(markers) <= set(composer.LAYOUTS) | set(composer.PLATFORM) and len(set(markers)) >= 5
        doc = composer._Document(text, "pptx")
        assert doc.content_pages() == len(pages) - 2 and sum(1 for p in doc.leaves() if doc.is_platform(p)) == 2
    else:
        assert "|---|" in text and levels.count(2) >= 4
    res = mdcheck.check(text, format="pptx" if name.startswith("pptx") else "docx")
    assert res.errors == [] and res.markdown == text.strip()      # 范例本身就是规范 Markdown：校验器不改一字、不报错


def test_scene_templates_carry_their_key_constraints():
    plan = prompts.plan_messages("docx", "写一份制度", target_chars=3000, skeleton_lines="建议章节：\n- 总则")
    assert "只输出大纲本身" in plan[0]["content"] and "## " in plan[0]["content"] and "正文约 3000 字" in plan[1]["content"]
    heavy = prompts.plan_messages("docx", "写一份制度", target_chars=3000, skeleton_lines="建议章节：\n- 总则", heavy=True)
    assert "必备章节清单" in heavy[1]["content"]
    part = prompts.part_messages("pptx", "做一份汇报", title="汇报", outline_lines="- 一、现状", part_outline="## 一、现状\n版式：::: kpi",
                                 target_pages=3, heavy=True, example="# 范例\n\n## 一、x")
    assert "::: bullets" in part[0]["content"] and "这一章写 3 页" in part[1]["content"] and "【范例】" in part[1]["content"]
    assert "::: todo" in part[1]["content"] and "（待填）" not in part[1]["content"]             # 演示不写「（待填）」
    fix = prompts.fix_messages("docx", title="制度", part_title="三、标准", part_text="## 三、标准\n\n短", problems=["篇幅不足"], target_chars=600)
    assert "只输出这一部分" in fix[0]["content"] and "【没写到位的地方】\n1. 篇幅不足" in fix[1]["content"] and "照抄原来的标题行" in fix[1]["content"]
    choose = prompts.choose_messages("docx", title="制度", part_title="三、标准", requirements="写到标准", text_a="A", text_b="B")
    assert "只输出一个字母：A 或 B" in choose[0]["content"]
    select = prompts.select_messages("pptx", title="汇报", structure_lines="S1 一、现状", feedback="第二页补两条", pages_now=6, pages_target=8)
    assert '"sections"' in select[0]["content"] and "只输出一行 JSON" in select[0]["content"] and "总页数变为约 8 页" in select[1]["content"]
    rewrite = prompts.rewrite_messages("docx", title="制度", part_title="三、标准", part_text="原文", instruction="补一条", mode="keep")
    assert "第一行照抄原来的标题行" in rewrite[1]["content"] and "篇幅与现在相当" in rewrite[1]["content"]
    add = prompts.add_messages("docx", title="制度", new_title="四、附则", instruction="写施行日期", after="三、标准")
    assert "只输出新增的这个部分" in add[1]["content"] and "四、附则" in add[1]["content"]
    it = prompts.intent_messages("换种风格呢", has_doc=True, prev_format="pptx", prev_template="商务简约")
    system = it[0]["content"]
    assert all(k in system for k in ("只输出一行 JSON", "new", "revise", "restyle", "export", "text_only", "continue", "none", "ask"))
    assert "上一份文件：pptx（商务简约）" in it[1]["content"] and "这一句：换种风格呢" in it[1]["content"]


def test_skeleton_library_has_enough_kinds_and_matches():
    assert len(sk.LIBRARY) >= 8 and all(len(k.sections) >= 3 for k in sk.LIBRARY)
    assert all(len([s for s in k.sections if s.required]) >= 2 for k in sk.LIBRARY if k.id != "jianghuagao")   # 讲话稿各段都可不单列
    assert sk.match("写一份员工差旅管理制度").id == "zhidu" and sk.match("公司差旅费管理办法").id == "guanlibanfa"
    assert sk.match("做一份培训课件").id == "peixuncailiao" and sk.match("起草一份调研报告").id == "diaoyanbaogao"
    assert sk.match("写一份会议通知").id == "tongzhi" and sk.match("写一份周报") is None
    assert sk.specific("写一份年度工作报告", sk.match("写一份年度工作报告")) and not sk.specific("总结一下这份文件", sk.match("总结一下这份文件"))
    job = sk.get("gongzuobaogao")
    assert sk.coverage(job, ["总体情况", "主要工作与成效", "存在问题"])[0] == 0.75
    assert sk.coverage(job, ["背景", "做法"])[2] == ["总体情况", "主要工作与成效", "存在问题", "下一步安排"]
    assert sk.norm_heading("（一）目的") == "目的" and sk.norm_heading("第一章 总则") == "总则" and sk.norm_heading("2024年工作总结") == "2024年工作总结"
    assert "必备章节清单" in sk.checklist(job, required=True) and "建议章节" in sk.checklist(job)
    assert sk.match("做一份培训计划").id in ("gongzuojihua", "peixuncailiao")


def test_document_splicing_copies_untouched_bytes():
    src = "# 题\n\n## 一、甲\n\n甲的导语。\n\n### （一）甲一\n\n甲一正文。\n\n### （二）甲二\n\n甲二正文。\n\n## 二、乙\n\n乙正文。\n"
    doc = composer._Document(src, "docx")
    assert [p.uid for p in doc.leaves()] == ["S1.1", "S1.2", "S2"] and doc.title == "题"
    out = doc.splice({"S1.2": "### （二）甲二\n\n新的甲二。\n"}, set(), {"S2": ["## 三、丙\n\n丙正文。\n"]})
    assert "## 一、甲\n\n甲的导语。\n\n### （一）甲一\n\n甲一正文。\n\n" in out and "新的甲二。" in out and "## 三、丙" in out
    out = doc.splice({}, {"S1.2": ""})
    assert "甲二正文" not in out and "乙正文。" in out and "### （一）甲一\n\n甲一正文。\n\n## 二、乙" in out
    flat = composer._Document("# 题\n\n只有正文，没有章。\n", "docx")
    assert flat.parts[0].synthetic and flat.splice({flat.parts[0].uid: "换掉的正文。\n"}).strip() == "# 题\n\n换掉的正文。"
    deck = composer._Document(
        "# 汇\n\n## 一、章\n\n### 页一\n::: summary\n- 甲：一\n- 乙：二\n- 丙：三\n\n### 页二\n::: kpi\n- 一：二：三\n- 四：五：六\n- 七：八：九\n",
        "pptx")
    assert [deck.marker_of(p) for p in deck.leaves()] == ["summary", "kpi"] and deck.page_count() == 2 and deck.content_pages() == 1
    assert [p.uid for p in deck.leaves()] == ["P1", "P2"] and deck.is_platform(deck.leaves()[0])


def test_gather_cancel_cancels_everything_on_cancel_or_error():
    async def scenario(fail):
        cancel = asyncio.Event()

        async def worker(i):
            await asyncio.sleep(0.2 if not fail else 0.01 * (i + 1))
            if fail and i == 1:
                raise ValueError("一个出错")
            return i
        asyncio.get_running_loop().call_later(0.02, cancel.set)
        with pytest.raises(asyncio.CancelledError if not fail else ValueError):
            await composer.gather_cancel([worker(i) for i in range(4)], None if fail else cancel)
        await asyncio.sleep(0)
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert others == [] or all(t.done() for t in others)              # 没有悬挂协程（含监听取消的那个）
    run_async(scenario(False))
    run_async(scenario(True))
    assert asyncio.run(composer.gather_cancel([], asyncio.Event())) == []
