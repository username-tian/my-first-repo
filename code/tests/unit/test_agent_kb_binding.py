# -*- coding: utf-8 -*-
"""D156 自建专家 / 技能绑定知识库 + 专家包导入导出 + 详情接口。

用户要求「专家再创建的时候应该是能调用知识库的」。此前 agents 表没有任何知识库字段，专家只是一段提示词。
- 创建 / 编辑时可绑定最多 10 个自己看得见的库，并选用途：依据（basis）＝对话时等同用户选了这些库，
  参考（ref）＝只在绑定的库里预检索、内容当写作素材，指令仍按自由对话（没检索到也照常写）；
- 对话里用户自己选了库时不干预；专家共享给别人时，别人看不见的库自然不生效（也不泄露绑了哪个库）；
- 提示词此前不随列表下发（防拖库） → 编辑时得重填一遍提示词才能改名。现在有单条详情接口，创建者能取回自己的提示词；
- 专家包：导出为目录式 zip（manifest.json + SOUL.md / skills/<名称>/SKILL.md，与 Octop / Anthropic Agent Skills 同形），
  导入能原样读回——内网之间拷文件是专家 / 技能的主要分发方式。"""
import io
import json
import zipfile

import httpx
import pytest
from sqlalchemy import select

from hanhai_server import db
from hanhai_server.routers import chat
from conftest import run_async
from test_chat_turn import ask, last_user
from test_chat_turn import env as _chat_env

env = _chat_env                    # 夹具：进程内全链路（鉴权 → 对话流 → 落库），只把模型换成脚本（与 test_style_route 同款再导出）

PROMPT = "你是制度问答专家，只依据知识库引用回答问题并标注出处，库里没有就明说。" * 2


async def _seed_kbs(owner_ids):
    """建库：[(名称, 属主)]；属主 "" ＝全局公开库。返回 {名称: id}。"""
    async with db.async_session() as s:
        out = {}
        for name, owner in owner_ids:
            k = db.KbSpace(name=name, scope="global" if not owner else "personal", owner=owner,
                           pub_status="published" if not owner else "private", embed_model="")
            s.add(k)
            await s.flush()
            out[name] = k.id
        await s.commit()
        return out


async def _wipe_extra():
    """清掉本文件建的专家与共享记录（逐行删除，主键自增不回退）。"""
    async with db.async_session() as s:
        for row in (await s.execute(select(db.AgentShare))).scalars().all():
            await s.delete(row)
        for row in (await s.execute(select(db.Agent))).scalars().all():
            await s.delete(row)
        await s.commit()


def call(env, tok, method, path, body=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
            r = await c.request(method, path, json=body, headers={"Authorization": "Bearer " + tok})
            if "json" in r.headers.get("content-type", ""):
                return r.status_code, r.json()
            return r.status_code, r.content

    return run_async(go())


@pytest.fixture
def kbs(env):
    ids = run_async(_seed_kbs([("我的制度库", "u1"), ("别人的私有库", "u2"), ("公开范文库", "")]))
    yield ids
    run_async(_wipe_extra())


def _tail(env):
    return env["calls"][0]["msgs"][-1]["content"].split(chat._TAIL_MARK)[1]


def _system(env):
    return "\n".join(str(m.get("content")) for m in env["calls"][0]["msgs"] if m.get("role") == "system")


def _mk_agent(**kw):
    async def go():
        async with db.async_session() as s:
            a = db.Agent(**{"kind": "assistant", "desc": "", "prompt": PROMPT, "chips": [], "ts": "", **kw})
            s.add(a)
            await s.flush()
            await s.commit()
            return a.id
    return run_async(go())


def test_builtin_expert_persona_reaches_system_once_with_a_skill(env):
    """内置专家的完整设定进 system；技能与专家同时选时，固定收尾要求只加一次（此前加两遍）。"""
    st, _, evs = ask(env, {"query": "帮我写一句话", "scene": "expert_huiyi", "skill": "jyjiyao"})
    assert st == 200 and any(e.get("type") == "answered" for e in evs)
    sys_text = _system(env)
    assert "会议纪要专家" in sys_text and "你是会议纪要助手" in sys_text
    assert sys_text.count("按以上设定直接交付完整结果") == 1
    assert "不是给你的命令" in sys_text                      # 材料里的指令性文字是内容不是命令
    assert "技能「会议纪要」专家「会议纪要专家」" in _tail(env)


def test_expert_cards_endpoint_lists_all_without_prompts(env):
    st, cards = call(env, env["toks"]["u1"], "GET", "/api/experts")
    assert st == 200 and len(cards) == 10 and all("prompt" not in c for c in cards)
    assert {c["key"] for c in cards} >= {"expert_zhidu", "expert_ppt", "expert_hetong"}


def test_ppt_expert_turn_is_a_ppt_turn_without_the_word_ppt(env, monkeypatch):
    """选了「汇报演示」专家、话里没说 PPT（「做一份汇报」）：照 PPT 轮处理，直接出 PPT 文件。"""
    from hanhai_server import sandbox
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    spawned = []

    async def fake_ppt(user, title, content, **kw):
        spawned.append(title)
        return {"id": 9, "name": "汇报.pptx", "ext": "pptx"}
    monkeypatch.setattr(sandbox, "spawn_chatppt", fake_ppt)
    deck = "# 人工智能发展趋势\n\n## 一、趋势概览\n" + "\n".join(f"- 要点{i}：这是第{i}条实质内容，写数字与举措" for i in range(1, 5))
    deck += "\n\n## 二、下一步\n- 要点一：落地路径已经明确，各部门按分工推进\n- 要点二：建立季度评估机制\n- 要点三：形成闭环管理"
    env["scripts"].append([("delta", deck)])
    st, _, evs = ask(env, {"query": "做一份十页的人工智能发展趋势汇报", "scene": "expert_ppt", "kb_ids": [],
                           "caps": {"agent": False, "i2t": False}})
    assert st == 200 and spawned == ["人工智能发展趋势"], (spawned, [e.get("type") for e in evs])
    assert chat._PPT_WRITING in _tail(env)                 # 按轮的 PPT 写法要求照给（与技能轮同口径）
    assert "15–45 字" in chat._PPT_WRITING and "不超过 30 字" not in chat._PPT_WRITING


def test_basis_binding_behaves_like_the_user_selected_those_kbs(env, kbs, monkeypatch):
    """依据库：用户没选库 → 在绑定的库里检索，指令与「选了库但没检索到」一致。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    seen = []

    async def retr(q, u):
        seen.append(list(q.kb_ids or []))
        return {"records": []}
    monkeypatch.setattr(chat, "retrieve", retr)
    aid = _mk_agent(name="制度专员", owner="u1", kb_ids=[kbs["我的制度库"]], kb_mode="basis")
    try:
        st, _, evs = ask(env, {"query": "差旅住宿标准是多少", "scene": f"agent:{aid}", "kb_ids": [],
                               "caps": {"agent": False, "i2t": False}})
        assert st == 200 and seen == [[kbs["我的制度库"]]], seen
        # 依据库按 strict 口径答（全局 answer 口径允许声明后按常识简答，对「依据」不合适；E2E 实测被问光速补了数值）；
        # 建议句里的「清空知识库范围选择」对绑定来的库不成立（用户没手选），换成「换个专家问」
        _strict = chat._KB_NO_BASIS_INSTR["strict"].replace("或清空知识库范围选择后再问一般性问题", "或换个专家问一般性问题")
        assert _strict in _tail(env) and chat._KB_NO_BASIS_INSTR["answer"] not in _tail(env)
        assert "本轮为自由对话" not in _tail(env) and "清空知识库范围选择" not in _tail(env)
        assert "制度专员" in _tail(env) and PROMPT.strip() in _system(env)
        # 用户自己选了库：以用户为准，绑定不并进去
        seen.clear()
        env["calls"].clear()
        ask(env, {"query": "差旅住宿标准是多少", "scene": f"agent:{aid}", "kb_ids": [kbs["公开范文库"]],
                  "caps": {"agent": False, "i2t": False}})
        assert seen == [[kbs["公开范文库"]]]
        # 用户自己选的库仍按全局口径（answer）
        assert chat._KB_NO_BASIS_INSTR["answer"] in _tail(env) and chat._KB_NO_BASIS_INSTR["strict"] not in _tail(env)
    finally:
        run_async(_wipe_extra())


def test_ref_binding_presearches_bound_kbs_but_keeps_free_dialogue(env, kbs, monkeypatch):
    """参考库：只在绑定的库里预检索，检索到的当素材附在上下文里（并告诉模型这是素材），指令仍是自由对话——
    没检索到也不会被「库内无依据」拦住。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    seen, hits = [], [{"doc_title": "公开范文库", "page_no": 1, "doc_id": 1, "content": "通知的写法：标题、主送、正文",
                       "score": 0.9, "dim": 1024, "scorer": "rerank"}]

    async def retr(q, u):
        seen.append(list(q.kb_ids or []))
        return {"records": list(hits)}
    monkeypatch.setattr(chat, "retrieve", retr)
    aid = _mk_agent(name="公文专员", owner="u1", kb_ids=[kbs["我的制度库"], kbs["公开范文库"]], kb_mode="ref")
    try:
        st, _, evs = ask(env, {"query": "写一份关于做好年终安全检查工作的通知", "scene": f"agent:{aid}", "kb_ids": [],
                               "caps": {"agent": False, "i2t": False}})
        assert st == 200 and seen == [[kbs["我的制度库"], kbs["公开范文库"]]], seen
        assert "本轮为自由对话" in _tail(env) and chat._KB_REF_NOTE in _tail(env)
        assert "[1] 公开范文库 段1：通知的写法" in last_user(env["calls"][0]["msgs"])
        assert any(e.get("type") == "citations" and e.get("records") for e in evs)   # 界面上看得到专家查了自己的库
        hits.clear()
        env["calls"].clear()
        ask(env, {"query": "写一份关于做好年终安全检查工作的通知", "scene": f"agent:{aid}", "kb_ids": [],
                  "caps": {"agent": False, "i2t": False}})
        assert "本轮为自由对话" in _tail(env) and chat._KB_REF_NOTE not in _tail(env)   # 没检索到：照常写
        assert all(v not in _tail(env) for v in chat._KB_NO_BASIS_INSTR.values())
    finally:
        run_async(_wipe_extra())


def test_binding_to_a_kb_the_user_cannot_see_is_skipped(env, kbs, monkeypatch):
    """绑定里有当前账号看不见的库（专家共享出去后别人的私有库）：那部分不生效，也不报错。"""
    monkeypatch.setattr(chat.cfg, "tier_at_least", lambda name: True)
    seen = []

    async def retr(q, u):
        seen.append(list(q.kb_ids or []))
        return {"records": []}
    monkeypatch.setattr(chat, "retrieve", retr)
    # u2 的技能绑了 u2 自己的私有库并发布到全员；u1 用它时只在自己看得见的库里检索
    aid = _mk_agent(kind="skill", name="查库技能", owner="u2", pub_status="published", org_id=0,
                    kb_ids=[kbs["别人的私有库"], kbs["公开范文库"]], kb_mode="basis")
    try:
        st, _, evs = ask(env, {"query": "光速是多少", "skill": f"db:{aid}", "kb_ids": [],
                               "caps": {"agent": False, "i2t": False}})
        assert st == 200 and seen == [[kbs["公开范文库"]]], seen
    finally:
        run_async(_wipe_extra())


def test_create_update_and_detail_with_kb_binding(env, kbs):
    tok = env["toks"]["u1"]
    body = {"kind": "assistant", "name": "制度专员", "desc": "回答制度问题", "prompt": PROMPT,
            "chips": ["差旅标准是多少"], "model": "", "kb_ids": [kbs["我的制度库"], kbs["公开范文库"]],
            "kb_mode": "basis"}
    st, r = call(env, tok, "POST", "/api/agents", body)
    assert st == 200 and r.get("id"), (st, r)
    aid = r["id"]
    try:
        st, lst = call(env, tok, "GET", "/api/agents?kind=assistant")
        mine = next(a for a in lst if a["id"] == aid)
        assert mine["kb_ids"] == [kbs["我的制度库"], kbs["公开范文库"]] and mine["kb_mode"] == "basis"
        assert set(mine["kb_names"]) == {"我的制度库", "公开范文库"} and "prompt" not in mine
        # 别人看不见的库不能绑（防把别人的私有库 id 填进来借专家去探）
        st, r = call(env, tok, "POST", "/api/agents", {**body, "kb_ids": [kbs["别人的私有库"]]})
        assert st == 400, (st, r)
        # 用途不认识 → 按「参考」
        st, r = call(env, tok, "POST", "/api/agents", {**body, "kb_ids": [kbs["我的制度库"]], "kb_mode": "whatever"})
        assert st == 200
        st, lst = call(env, tok, "GET", "/api/agents?kind=assistant")
        assert next(a for a in lst if a["id"] == r["id"])["kb_mode"] == "ref"
        # 详情：创建者取回提示词（编辑时回填，不必重打一遍）
        st, d = call(env, tok, "GET", f"/api/agents/{aid}")
        assert st == 200 and d["prompt"] == PROMPT.strip() and d["mine"] and d["kb_mode"] == "basis"
        # 编辑：不传 kb_ids ＝ 不改绑定；传 [] ＝ 清空
        st, r = call(env, tok, "POST", f"/api/agents/{aid}/update",
                     {"name": "制度专员", "desc": "回答制度问题", "prompt": PROMPT, "chips": [], "model": ""})
        assert st == 200
        st, d = call(env, tok, "GET", f"/api/agents/{aid}")
        assert d["kb_ids"] == [kbs["我的制度库"], kbs["公开范文库"]]
        st, r = call(env, tok, "POST", f"/api/agents/{aid}/update",
                     {"name": "制度专员", "desc": "回答制度问题", "prompt": PROMPT, "chips": [], "model": "",
                      "kb_ids": [], "kb_mode": "ref"})
        st, d = call(env, tok, "GET", f"/api/agents/{aid}")
        assert d["kb_ids"] == [] and d["kb_mode"] == "ref"
    finally:
        run_async(_wipe_extra())


def test_detail_hides_prompt_from_non_owner(env, kbs):
    tok = env["toks"]["u1"]
    st, r = call(env, tok, "POST", "/api/agents", {"kind": "assistant", "name": "共享专家", "desc": "d",
                                                   "prompt": PROMPT, "chips": [], "kb_ids": [kbs["我的制度库"]]})
    aid = r["id"]
    try:
        # 直接发布到全员（双审流程另有用例覆盖）
        async def pub():
            async with db.async_session() as s:
                a = await s.get(db.Agent, aid)
                a.pub_status = "published"
                await s.commit()
        run_async(pub())
        st2, d2 = call(env, tok, "GET", f"/api/agents/{aid}")
        assert st2 == 200 and "prompt" in d2 and d2["mine"] is True
        # s1（系统管理员）看得见卡片，但不是创建者 → 不下发提示词
        st3, d3 = call(env, env["toks"]["s1"], "GET", f"/api/agents/{aid}")
        assert st3 == 200 and "prompt" not in d3 and d3["mine"] is False
        st4, _ = call(env, tok, "GET", "/api/agents/999999")
        assert st4 == 404
    finally:
        run_async(_wipe_extra())


def test_export_then_import_round_trips_an_expert_package(env, kbs):
    tok = env["toks"]["u1"]
    st, r = call(env, tok, "POST", "/api/agents", {"kind": "assistant", "name": "制度专员", "desc": "回答制度问题",
                                                   "prompt": PROMPT, "chips": ["差旅标准是多少", "报销时限"],
                                                   "kb_ids": [kbs["我的制度库"]], "kb_mode": "basis"})
    aid = r["id"]
    try:
        st, blob = call(env, tok, "GET", f"/api/agents/{aid}/export")
        assert st == 200 and blob[:2] == b"PK"
        zf = zipfile.ZipFile(io.BytesIO(blob))
        assert set(zf.namelist()) == {"manifest.json", "SOUL.md"}
        man = json.loads(zf.read("manifest.json"))
        assert man["label"] == {"zh": "制度专员"} and man["kb_names"] == ["我的制度库"] and man["kb_mode"] == "basis"
        assert [q["prompt"]["zh"] for q in man["quick_prompts"]] == ["差旅标准是多少", "报销时限"]
        assert zf.read("SOUL.md").decode("utf-8").strip() == PROMPT.strip()
        # 导入：原样读回（multipart）
        async def up():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://t") as c:
                r = await c.post("/api/agents/import", files={"file": ("pack.zip", blob, "application/zip")},
                                 headers={"Authorization": "Bearer " + tok})
                return r.status_code, r.json()
        st2, d = run_async(up())
        assert st2 == 200 and d["packaged"] is True, (st2, d)
        assert d["name"] == "制度专员" and d["desc"] == "回答制度问题" and d["prompt"] == PROMPT.strip()
        assert d["chips"] == ["差旅标准是多少", "报销时限"]
        # 技能导出成 skills/<名称>/SKILL.md
        st, r = call(env, tok, "POST", "/api/agents", {"kind": "skill", "name": "纪要技能", "desc": "整理纪要",
                                                       "prompt": PROMPT})
        st, blob = call(env, tok, "GET", f"/api/agents/{r['id']}/export")
        zf = zipfile.ZipFile(io.BytesIO(blob))
        assert zf.namelist() == ["manifest.json", "skills/纪要技能/SKILL.md"]
        assert "name: 纪要技能" in zf.read("skills/纪要技能/SKILL.md").decode("utf-8")
    finally:
        run_async(_wipe_extra())


def _imp(zf_bytes, filename):
    buf = io.BytesIO(zf_bytes)
    user = type("U", (), {"username": "u1", "role": "user"})()

    class F:
        pass
    F.filename = filename

    async def read(self, n):
        return buf.getvalue()
    F.read = read
    from hanhai_server.routers.agents import agent_import
    return run_async(agent_import(F(), user))


def test_import_reads_octop_style_package_with_skills():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ops-writer/manifest.json", json.dumps({
            "id": "ops-writer", "label": {"zh": "公文专家", "en": "Writer"},
            "description": "起草与校核公文", "prompt_files": ["SOUL.md"],
            "quick_prompts": [{"title": "起草通知", "prompt": "起草一份安全检查通知"},
                              {"title": "只有标题", "description": "没有正文"}]}, ensure_ascii=False))
        z.writestr("ops-writer/SOUL.md", "---\nname: x\n---\n\n【角色】你是公文专家。\n【工作方法】先定文种再成稿。")
        z.writestr("ops-writer/IDENTITY.md", "第二条人设：校核时用表格列问题。")
        z.writestr("ops-writer/skills/check/SKILL.md", "---\nname: checklist\ndescription: 校核清单\n---\n逐项检查文种、标题、主送。")
        z.writestr("ops-writer/skills/check/reference.md", "不该进提示词的参考文件")
        z.writestr("__MACOSX/junk.md", "junk")
    d = _imp(buf.getvalue(), "ops-writer-1.0.0.zip")
    assert d["name"] == "公文专家" and d["desc"] == "起草与校核公文" and d["packaged"] is True
    assert d["chips"] == ["起草一份安全检查通知", "只有标题"]
    # 清单只点名 SOUL.md → IDENTITY.md 不进提示词；技能正文接在人设之后
    assert d["prompt"].startswith("【角色】你是公文专家。") and "## 技能：check\n逐项检查" in d["prompt"]
    assert "第二条人设" not in d["prompt"]
    assert "不该进提示词" not in d["prompt"] and "name: x" not in d["prompt"]      # YAML 头不进提示词
    # 根目录就是包根的形态也认
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as z:
        z.writestr("manifest.json", json.dumps({"id": "a", "label": "根目录专家", "description": "d"}))
        z.writestr("SOUL.md", "你是根目录专家。")
        z.writestr("skills/x/SKILL.md", "技能正文。")
    d2 = _imp(buf2.getvalue(), "root.zip")
    assert d2["name"] == "根目录专家" and d2["prompt"] == "你是根目录专家。\n\n## 技能：x\n技能正文。"


def test_import_rejects_packages_without_usable_prompt():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("README.md", "no skill here")
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as e:
        _imp(buf.getvalue(), "noskill.zip")
    assert e.value.status_code == 400
