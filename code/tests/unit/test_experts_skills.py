# -*- coding: utf-8 -*-
"""D156 内置专家 / 技能设定的结构约束。

用户反馈「内置的技能和专家太简陋」：此前 3 个专家、8 个技能都是一句话。现在每个都是完整设定——
专家按【角色】【适用】【工作方法】【输出】【知识、依据与边界】【自检】六段写（业界通行的技能描述骨架：
Anthropic Agent Skills / OpenAI GPTs / 扣子 / 文心 / 百炼 / Dify 的综合，D156 调研）；
技能按【做法】【输出 / 格式】【依据 / 边界】【自检】写。这里钉住：
- 专家 / 技能的键名集合（老键不变，历史消息还能回显）、字段齐全、条数、长度上下限；
- 自检一律写明「不写进」（回答会直接排成文件，自检清单不能进正文）；
- PPT 的渲染约定原样保留（# 演示标题 / ## 页标题 / 备注：），没有主题先问一句的规则句在技能与专家里是同一句；
- /api/experts 只下发卡片，不含提示词。"""
import pytest

from hanhai_server import experts, skills
from conftest import run_async

OLD_EXPERTS = {"expert_zhidu", "expert_gongwen", "expert_guzhang"}
OLD_SKILLS = {"gwdraft", "zdwenda", "jyjiyao", "biaoshu", "shuju", "pptmake", "pdfchenggao", "sanfang"}
HEADS = ("【角色】", "【适用】", "【工作方法】", "【输出】", "【知识、依据与边界】", "【自检】")
CARD_FIELDS = {"key", "name", "desc", "example", "chips", "needKb", "home", "ppt"}


def test_experts_keep_old_keys_and_have_full_fields():
    keys = [e["key"] for e in experts.EXPERTS]
    assert len(keys) == len(set(keys)) == 10 and OLD_EXPERTS <= set(keys)
    for e in experts.EXPERTS:
        assert set(e) >= CARD_FIELDS | {"prompt"}, e["key"]
        assert 1 <= len(e["name"]) <= 32 and 10 <= len(e["desc"]) <= 120, e["key"]
        assert e["example"] and 1 <= len(e["chips"]) <= 5 and all(c.strip() for c in e["chips"]), e["key"]
        assert isinstance(e["needKb"], bool) and isinstance(e["home"], bool) and isinstance(e["ppt"], bool)
    assert experts.PERSONAS == {e["key"]: e["prompt"] for e in experts.EXPERTS}
    assert experts.NAMES == {e["key"]: e["name"] for e in experts.EXPERTS}


def test_every_expert_prompt_follows_the_six_part_skeleton():
    for e in experts.EXPERTS:
        p = e["prompt"]
        assert 300 <= len(p) <= 900, (e["key"], len(p))       # 本地 CPU 引擎：每多 500 字冷预填约多 7 秒
        pos = [p.find(h) for h in HEADS]
        assert all(i >= 0 for i in pos) and pos == sorted(pos), (e["key"], pos)   # 六段齐全、顺序固定
        assert "不写进" in p.split("【自检】", 1)[1], e["key"]      # 自检是内部动作，不进正文（回答会直接排成文件）
        # 写作类专家都约定「必须由用户填的信息留 ____」；问答 / 诊断 / 分析 / 审查类没有成稿，不要求
        assert "____" in p or e["key"] in ("expert_zhidu", "expert_guzhang", "expert_shuju", "expert_hetong", "expert_ppt"), e["key"]


def test_ppt_expert_keeps_the_render_contract_and_ask_rule():
    p = experts.PERSONAS["expert_ppt"]
    assert experts.is_ppt_expert("expert_ppt") and not experts.is_ppt_expert("expert_gongwen")
    assert not experts.is_ppt_expert("") and not experts.is_ppt_expert("agent:3")
    assert skills.PPT_ASK_RULE in p                       # 与 pptmake 技能同一句：chat 才能用 PPT_ANY_RULE 换掉
    for must in ("# 演示标题", "## 页标题", "备注："):
        assert must in p, must


def test_expert_cards_hide_prompts():
    cards = experts.cards()
    assert [c["key"] for c in cards] == [e["key"] for e in experts.EXPERTS]
    assert all(set(c) == CARD_FIELDS for c in cards)       # 提示词不下发
    assert sum(1 for c in cards if c["home"]) == 3         # 首页入口仍是最初那三个专家，其余到「专家」页
    assert {c["key"] for c in cards if c["needKb"]} == {"expert_zhidu"}
    assert experts.persona_prompt("expert_huiyi") == experts.PERSONAS["expert_huiyi"]
    assert experts.persona_prompt("nope") == "" and experts.persona_prompt(None) == ""


def test_skills_keep_old_keys_and_are_full_settings():
    keys = [s["key"] for s in skills.SKILLS]
    assert len(keys) == len(set(keys)) == 11 and OLD_SKILLS <= set(keys)
    for s in skills.SKILLS:
        assert set(s) == {"key", "name", "desc", "system"} and 10 <= len(s["desc"]) <= 120, s["key"]
        p = s["system"]
        assert 150 <= len(p) <= 900, (s["key"], len(p))
        assert ("【依据】" in p) or ("【边界】" in p), s["key"]          # 写清哪些只能依据材料 / 知识库
        assert "____" in p or s["key"] in ("zdwenda", "biaoshu", "jyjiyao", "shuju", "pptmake"), s["key"]
        if "【自检】" in p:
            assert "不写进" in p.split("【自检】", 1)[1], s["key"]
    assert skills.skill_prompt("nope") == "" and skills.skill_prompt(None) == ""
    assert skills.skill_prompt("zongjie").startswith("你是工作总结写作助手")


def test_ppt_skill_keeps_the_render_contract():
    p = skills.skill_prompt("pptmake")
    assert skills.PPT_ASK_RULE in p                      # 技能文本里是同一句：chat 才能用 PPT_ANY_RULE 换掉它
    for must in ("# 演示标题", "## 页标题", "备注：", "15–45 字"):
        assert must in p, must
    assert "不超过 30 字" not in p                        # D156：要点放宽（渲染器按长度自动缩字号）


@pytest.mark.parametrize("path", ["/api/experts", "/api/skills"])
def test_card_endpoints_do_not_leak_prompts(path):
    import httpx

    from hanhai_server.main import app

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get(path)
            return r.status_code, r.json()

    st, body = run_async(go())
    assert st == 401                                     # 要登录：卡片接口不对外匿名开放
