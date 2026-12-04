# -*- coding: utf-8 -*-
"""知识库可见性（2026-12-03）：谁能看到哪个库——所有权 / 好友共享 / 团队授权 / 发布范围，以及收回之后立刻不可见。

全部走进程内接口（鉴权 → 可见性 → 落库），账号与库建在临时 SQLite 上；检索经真实的 /api/retrieval。
每个库放一个独一无二的检索词，用「这个词有没有被搜到」判断检索有没有越过可见性——所以每条「搜不到」
的断言，都有同库同词的「库主 / 被授权人搜得到」作对照，不会因为检索本身失灵而空真。

钉住的行为（与 docs/business-logic.md §4「库级授权」、retrieval.visible_kbs 的现行实现一致）：
  - 个人库：只有库主看得见；
  - 好友共享：被共享人看得见、搜得到，但只读；撤销共享或解除好友关系后立刻不可见；
  - 团队授权：授权团队的成员与组长看得见（can_edit 决定能不能写）；收回授权、移出成员后立刻不可见；
  - 发布：审核中的库对别人不可见；发布到组织的只有该组织成员看得见；全局公开的人人可见；
    撤回发布后立刻退回私有；解散团队时发布到该组的库退回私有；
  - 角色：业务三角色（user / data / scene）规则完全相同，看的是归属不是角色；保密管理员只在组织页
    看得到库列表（且只有全局公开库），条目打不开、检索不了；审计员与系统管理员连列表接口也进不去（403）；
  - 六个入口口径一致：列表 /api/kb/spaces、条目 /api/kb/documents、切片、库内测试、导出、检索 /api/retrieval
    （限库与全库两种）——列表里有的，有读菜单的角色处处打得开、搜得到；列表里没有的，处处进不去。
  - 团队授权的边界（2026-12-03 主线定，对应 business-logic §4「个人库仅本人」）：个人库仅本人——库主没共享给好友、
    也没发布过的个人库，保密管理员不能替他授权给团队（POST /api/org/kb-grants 回 400 并说明原因）；审核中、被驳回的
    同样算没发布。无主的部门库（scope=dept，本来就只能靠授权可见）不受影响。

知识库生命周期接口的菜单闸门（建库 / 删库 / 共享 / 发布对三员、对被关掉「知识库」菜单的账号一律 403；库清单只认
知识库菜单、另放行保密管理员）在 test_permission_matrix.py 里钉，这里不重复。"""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import hh_client
from hanhai_server import config as cfg
from hanhai_server import db, speccache
from hanhai_server.main import app
from hh_client import call, run, wipe_kb_rows

P = "kbv"
_PEOPLE = (("owner", "user"), ("friend", "user"), ("mate", "user"), ("data2", "data"), ("leader", "scene"),
           ("outsider", "user"), ("data1", "data"), ("sec1", "sec"), ("audit1", "audit"), ("sys1", "sys"))
ACCOUNTS = [(f"{P}_{n}", r) for n, r in _PEOPLE]
U = {n: f"{P}_{n}" for n, _r in _PEOPLE}       # 简称 → 账号名


@pytest.fixture
def world(clean_db):
    """十个账号（见 _PEOPLE）+ 应用。开头结尾各清一次本文件会写到的表。"""
    wipe_kb_rows()
    yield SimpleNamespace(app=app, u=run(hh_client.seed_accounts(ACCOUNTS)))
    wipe_kb_rows()


# ---------- 造数据 ----------
def mk_kb(name, owner="", scope="personal", pub="private", org_id=0):
    """直接建一行库；返回库 id。"""
    async def go():
        async with db.async_session() as s:
            k = db.KbSpace(name=name, scope=scope, owner=owner, pub_status=pub, org_id=org_id, embed_model="")
            s.add(k)
            await s.flush()
            kid = k.id
            await s.commit()
            return kid
    return run(go())


def mk_doc(kb_id, title):
    """往库里放一篇带独一无二检索词的文档（伪向量，与没配向量化模型时的入库结果同口径）。返回 (检索词, 文档 id)。"""
    from hanhai_server.seed import pseudo_vec
    marker = f"青梧{kb_id}号卷宗"
    content = f"{marker}：本条例规定第{kb_id}号设备的巡检周期为每季度一次，{marker} 的复核由专人负责。"

    async def go():
        async with db.async_session() as s:
            d = db.Document(kb_id=kb_id, title=title, version=1, enabled=True, updated_at="", kind="doc", meta={})
            s.add(d)
            await s.flush()
            s.add(db.Chunk(doc_id=d.id, chunk_no=1, content=content, page_no=1, embedding=pseudo_vec(content)))
            await s.commit()
            return d.id
    return marker, run(go())


def mk_friend(a, b):
    """已确认的好友关系。"""
    async def go():
        async with db.async_session() as s:
            s.add(db.Friendship(requester=U[a], addressee=U[b], status="accepted", ts="t"))
            await s.commit()
    run(go())


def mk_team(w, name, owner, members=()):
    """保密管理员建团队（组长 owner）并加成员；返回团队 id。"""
    sec = w.u[U["sec1"]].token
    r = call(w.app, "POST", "/api/org/teams", sec, json_body={"name": name, "owner": U[owner]})
    assert r.status == 200, r.text
    tid = r.json["id"]
    if members:
        r = call(w.app, "POST", f"/api/org/teams/{tid}/members", sec,
                 json_body={"usernames": [U[m] for m in members]})
        assert r.status == 200 and r.json["added"], r.text
    return tid


def grant(w, kb_id, team_id, can_edit):
    return call(w.app, "POST", "/api/org/kb-grants", w.u[U["sec1"]].token,
                json_body={"kb_id": kb_id, "team_id": team_id, "can_edit": can_edit})


def share(w, owner, kb_id, to):
    return call(w.app, "POST", f"/api/kb/spaces/{kb_id}/share", w.u[U[owner]].token, json_body={"username": U[to]})


# ---------- 探针 ----------
def listed(w, who):
    """/api/kb/spaces 里的 {库 id: 条目}；该角色进不了列表接口（403）返回 None。"""
    r = call(w.app, "GET", "/api/kb/spaces", w.u[U[who]].token)
    if r.status == 403:
        return None
    assert r.status == 200, r.text
    return {k["id"]: k for k in r.json}


def found(w, who, marker, kb_ids):
    """检索词 marker 搜没搜到；检索接口进不去（403）返回 None。kb_ids=None = 在全部可见库里搜。"""
    r = call(w.app, "POST", "/api/retrieval", w.u[U[who]].token,
             json_body={"query": marker, "top_k": 10, "kb_ids": kb_ids})
    if r.status == 403:
        return None
    assert r.status == 200, r.text
    return any(marker in rec["content"] for rec in r.json["records"])


def _can(w, who):
    """该角色进得去哪些入口（读内容的入口要 kb 菜单；检索要 kb 或 chat 菜单）——按现行菜单表算，不另抄一份。"""
    menus = set(cfg.effective_menus(w.u[U[who]].role))
    return "kb" in menus, bool({"kb", "chat"} & menus)


def assert_same_across_entry_points(w, who, kb_id, doc_id, marker):
    """列表与各内容入口口径一致。可见：有读菜单的入口都 200、能检索的都搜得到；
    不可见：条目 / 切片 / 库内测试 / 导出一律 403，搜不到。
    三员没有读菜单——即便列表里可见（保密管理员的组织页），内容入口也是 403（不碰业务内容）。"""
    can_read, can_retr = _can(w, who)
    vis = listed(w, who)
    visible = vis is not None and kb_id in vis
    tok = w.u[U[who]].token
    codes = {
        "条目列表 /api/kb/documents": call(w.app, "GET", "/api/kb/documents", tok, params={"kb_id": kb_id}).status,
        "切片 /api/kb/documents/{id}/chunks": call(w.app, "GET", f"/api/kb/documents/{doc_id}/chunks", tok).status,
        "库内测试 /api/kb/spaces/{id}/test": call(w.app, "POST", f"/api/kb/spaces/{kb_id}/test", tok,
                                                   json_body={"query": marker}).status,
        "导出 /api/kb/export": call(w.app, "POST", "/api/kb/export", tok, json_body={"doc_ids": [doc_id]}).status,
    }
    got = {"限库检索": found(w, who, marker, [kb_id]), "全库检索": found(w, who, marker, None)}
    bad = [f"{name} 返回 {code}（应为 {200 if (visible and can_read) else 403}）"
           for name, code in codes.items() if code != (200 if (visible and can_read) else 403)]
    want_hit = True if (visible and can_retr) else (None if not can_retr else False)
    bad += [f"{name} 结果 {hit}（应为 {want_hit}）" for name, hit in got.items() if hit is not want_hit]
    assert not bad, (f"{who}（{w.u[U[who]].role}）对库 {kb_id}：列表{'可见' if visible else '不可见'}，"
                     "但入口口径不一致——" + "；".join(bad))


# ---------- ① 谁看得见哪个库：一张写死的期望表 ----------
EXPECT = {                                   # 简称: 应可见的库（键名见 libs 夹具）；依据 = retrieval.visible_kbs 的四条规则
    "owner":    {"own", "shared", "global"},                           # 库主（两库）+ 全局公开
    "friend":   {"shared", "global"},                                # 好友共享 + 全局公开
    "mate":     {"team", "team_edit", "foreign", "org", "global"},    # 团队授权（使用 / 编辑）+ 组织内发布 + 全局公开
    "data2":    {"team", "team_edit", "foreign", "org", "global"},    # 数据角色在同一团队里：与普通用户成员看到的完全一样
    "leader":   {"team", "team_edit", "foreign", "org", "pending", "global"},   # 组长：本团队被授权的三个部门库 + 自己待审的库 + 本团队发布到组织的库 + 全局公开
    "outsider": {"own_out", "global"},                               # 只有自己的库 + 全局公开
    "data1":    {"global"},                                          # 没有任何归属关系：只有全局公开
    "sec1":     {"global"},                                          # 保密管理员：组织页看得到列表，但只有全局公开库
    "audit1": set(),                                                 # 审计员：列表接口 403
    "sys1": set(),                                                   # 系统管理员：列表接口 403
}


@pytest.fixture
def libs(world):
    """九个库 + 一支团队，覆盖所有权 / 共享 / 团队授权（使用、编辑）/ 组织发布 / 全局公开 / 待审 / 外人私有。
    被授权给团队的三个是无主的部门库（scope=dept）——个人库要库主先共享或发布过才能被授权（见 ⑦）。"""
    w = world
    team = mk_team(w, "可见性测试组", "leader", members=["mate", "data2"])
    k = {"own": mk_kb("库主的私有库", U["owner"]),
         "shared": mk_kb("共享给好友的库", U["owner"]),
         "foreign": mk_kb("别的部门授权过来的库", "", scope="dept"),   # 无主的部门库：没有团队授权时谁也看不到
         "team": mk_kb("授权给团队使用的部门库", "", scope="dept"),
         "team_edit": mk_kb("授权可维护的部门库", "", scope="dept"),
         "pending": mk_kb("待审的全局库", U["leader"], scope="global", pub="pending_sec"),
         "org": mk_kb("发布到组织的库", U["leader"], pub="published", org_id=team),
         "global": mk_kb("全局公开库", "", scope="global", pub="published"),
         "own_out": mk_kb("外人的私有库", U["outsider"])}
    mk_friend("owner", "friend")
    assert share(w, "owner", k["shared"], "friend").status == 200
    for key, can_edit in (("team", False), ("team_edit", True), ("foreign", False)):
        assert grant(w, k[key], team, can_edit).status == 200
    docs = {key: mk_doc(kb, f"档案·{key}") for key, kb in k.items()}
    return SimpleNamespace(w=w, team=team, k=k, docs=docs)


def test_who_sees_which_library(libs):
    """期望表逐人逐库对列表接口。"""
    problems = []
    for who, want_keys in EXPECT.items():
        got = listed(libs.w, who)
        got_ids = set(got or {})
        want_ids = {libs.k[key] for key in want_keys}
        if got_ids != want_ids:
            names = {i: (got or {}).get(i, {}).get("name", "（接口 403，未取到）") for i in got_ids ^ want_ids}
            problems.append(f"{who}（{libs.w.u[U[who]].role}）：列表里是 {sorted(got_ids)}，应为 {sorted(want_ids)}；"
                            f"多出 / 缺少的库：{names}")
    assert not problems, "可见库与期望表不符：\n  " + "\n  ".join(problems)


def test_every_entry_point_agrees_with_the_list(libs):
    """列表 ↔ 条目 / 切片 / 库内测试 / 导出 / 检索（限库、全库）：十个人 × 九个库逐格核对。"""
    problems = []
    for who in EXPECT:
        for key, kb_id in libs.k.items():
            marker, doc_id = libs.docs[key]
            try:
                assert_same_across_entry_points(libs.w, who, kb_id, doc_id, marker)
            except AssertionError as e:
                problems.append(f"{e.args[0]}")
    assert not problems, "有格子的入口口径不一致（列表能看到 / 搜到不该看的库，或反过来）：\n  " + "\n  ".join(problems)


def test_list_entry_flags_tell_ownership_sharing_and_edit_rights(libs):
    """列表条目上的 mine / shared_to_me / writable / grants 与实际关系一致。"""
    w = libs.w
    own = listed(w, "owner")[libs.k["own"]]
    assert own["mine"] is True and own["writable"] is True and own["shared_to_me"] is False and own["grants"] == []
    sh = listed(w, "friend")[libs.k["shared"]]
    assert sh["mine"] is False and sh["shared_to_me"] is True and sh["writable"] is False, sh
    use = listed(w, "mate")[libs.k["team"]]
    assert use["mine"] is False and use["shared_to_me"] is False and use["writable"] is False, use
    assert use["grants"] == [{"team": "可见性测试组", "can_edit": False}], use["grants"]
    edit = listed(w, "mate")[libs.k["team_edit"]]
    assert edit["writable"] is True and edit["grants"] == [{"team": "可见性测试组", "can_edit": True}], edit
    org = listed(w, "mate")[libs.k["org"]]
    assert org["writable"] is False and org["pub_status"] == "published" and org["org_id"] == libs.team, org
    pend = listed(w, "leader")[libs.k["pending"]]
    assert pend["mine"] is True and pend["writable"] is False, pend         # 审核中：库主也只读


# ---------- ② 共享：给出去看得见搜得到但只读，收回来立刻不可见 ----------
def test_share_gives_read_only_access_and_taking_it_back_is_immediate(world):
    w = world
    kb = mk_kb("要共享的库", U["owner"])
    marker, doc_id = mk_doc(kb, "共享档案")
    mk_friend("owner", "friend")
    assert kb not in listed(w, "friend") and found(w, "friend", marker, None) is False      # 共享前

    r = share(w, "owner", kb, "friend")
    assert r.status == 200, r.text
    assert_same_across_entry_points(w, "friend", kb, doc_id, marker)
    it = listed(w, "friend")[kb]
    assert it["shared_to_me"] is True and it["writable"] is False and it["owner"] == U["owner"]
    r = call(w.app, "POST", "/api/kb/documents", w.u[U["friend"]].token,
             json_body={"kb_id": kb, "title": "好友想写", "content": "只读共享，写不进来"})
    assert r.status == 403 and "只读" in r.json["detail"], r.text                         # 搜得到 ≠ 写得进
    # 不是好友的人不能共享；不是库主的人不能共享、也看不到共享名单
    assert share(w, "owner", kb, "outsider").status == 400
    assert share(w, "friend", kb, "outsider").status == 404
    assert call(w.app, "GET", f"/api/kb/spaces/{kb}/shares", w.u[U["friend"]].token).status == 404

    r = call(w.app, "DELETE", f"/api/kb/spaces/{kb}/share/{U['friend']}", w.u[U["owner"]].token)
    assert r.status == 200, r.text
    assert kb not in listed(w, "friend"), "撤销共享后列表里还在"
    assert_same_across_entry_points(w, "friend", kb, doc_id, marker)                        # 立刻：处处进不去

    assert share(w, "owner", kb, "friend").status == 200
    assert kb in listed(w, "friend")
    r = call(w.app, "DELETE", f"/api/friends/{U['friend']}", w.u[U["owner"]].token)        # 解除好友：共享随之撤销
    assert r.status == 200, r.text
    assert kb not in listed(w, "friend") and found(w, "friend", marker, None) is False
    assert kb in listed(w, "owner") and found(w, "owner", marker, None) is True             # 对照：库主不受影响


# ---------- ③ 团队授权：成员与组长看得见，收回授权 / 移出成员立刻不可见 ----------
def test_team_grant_grants_access_and_revocation_or_leaving_is_immediate(world):
    w = world
    team = mk_team(w, "授权测试组", "leader", members=["mate"])
    kb = mk_kb("授权给团队的部门库", "", scope="dept")       # 无主的部门库：只能靠团队授权可见
    marker, doc_id = mk_doc(kb, "授权档案")
    assert kb not in listed(w, "leader") and kb not in listed(w, "mate")

    assert grant(w, kb, team, False).status == 200
    for who in ("leader", "mate"):                          # 组长（不在成员表里）与成员都看得到、搜得到
        assert_same_across_entry_points(w, who, kb, doc_id, marker)
        assert listed(w, who)[kb]["writable"] is False
    assert kb not in listed(w, "outsider")
    assert kb not in listed(w, "sec1"), "授权人（保密管理员）自己不在团队里，不应看到业务库"
    assert grant(w, kb, team, True).status == 200           # 重复授权 = 调整维度
    assert listed(w, "mate")[kb]["writable"] is True
    r = call(w.app, "POST", "/api/kb/documents", w.u[U["mate"]].token,
             json_body={"kb_id": kb, "title": "成员维护", "content": "有编辑授权的团队成员可以入库"})
    assert r.status == 200, r.text

    r = call(w.app, "DELETE", f"/api/org/teams/{team}/members/{U['mate']}", w.u[U["sec1"]].token)
    assert r.status == 200, r.text
    assert kb not in listed(w, "mate") and found(w, "mate", marker, None) is False      # 移出成员：立刻不可见
    assert kb in listed(w, "leader")                                                      # 对照：组长仍在

    r = call(w.app, "DELETE", "/api/org/kb-grants", w.u[U["sec1"]].token,
             params={"kb_id": kb, "team_id": team})
    assert r.status == 200, r.text
    assert kb not in listed(w, "leader") and found(w, "leader", marker, None) is False   # 收回授权：立刻不可见
    assert_same_across_entry_points(w, "leader", kb, doc_id, marker)
    assert grant(w, kb, team, False).status == 200 and kb in listed(w, "leader")         # 对照：库还在，重新授权又看得到


# ---------- ④ 发布：审核中对别人不可见，通过后按范围可见，撤回 / 解散团队立刻退回私有 ----------
def _verdict(w, kb, approve, approver="sec1", note=""):
    """对这个库当前待审的发布单投票（GET /api/approvals 只回待审单）。"""
    pend = [a for a in call(w.app, "GET", "/api/approvals", w.u[U[approver]].token).json
            if a["kind"] == "kbspace_pub" and f"kb_id={kb};" in a["note"]]
    assert len(pend) == 1, pend
    r = call(w.app, "POST", "/api/approvals/verdict", w.u[U[approver]].token,
             json_body={"id": pend[0]["id"], "approve": approve, "note": note})
    assert r.status == 200, r.text


def _approve(w, kb, approver="sec1"):
    _verdict(w, kb, True, approver)


def test_publish_makes_a_library_visible_to_its_audience_and_withdrawal_is_immediate(world):
    w = world
    team = mk_team(w, "发布测试组", "leader", members=["mate"])
    kb = mk_kb("要发布的库", U["leader"])
    marker, doc_id = mk_doc(kb, "发布档案")
    r = call(w.app, "POST", f"/api/kb/spaces/{kb}/publish", w.u[U["leader"]].token,
             json_body={"target": "org", "org_id": team})
    assert r.status == 200 and r.json["status"] == "pending_sec", r.text      # 组长本人发布：跳过内容审直达保密审
    assert listed(w, "leader")[kb]["writable"] is False                        # 审核中：库主也只读
    assert kb not in listed(w, "mate") and found(w, "mate", marker, None) is False

    _approve(w, kb)
    for who in ("leader", "mate"):
        assert_same_across_entry_points(w, who, kb, doc_id, marker)
    assert kb not in listed(w, "outsider") and found(w, "outsider", marker, None) is False
    assert listed(w, "mate")[kb]["org_id"] == team and listed(w, "mate")[kb]["writable"] is False

    r = call(w.app, "POST", f"/api/kb/spaces/{kb}/unpublish", w.u[U["leader"]].token)
    assert r.status == 200, r.text
    assert kb not in listed(w, "mate") and found(w, "mate", marker, None) is False       # 撤回：立刻退回私有
    assert kb not in listed(w, "outsider")
    assert listed(w, "leader")[kb]["writable"] is True                                  # 撤回后库主又能改了

    # 重新发布到组织，然后保密管理员解散团队：发布到该组的库退回私有
    assert call(w.app, "POST", f"/api/kb/spaces/{kb}/publish", w.u[U["leader"]].token,
                json_body={"target": "org", "org_id": team}).status == 200
    _approve(w, kb)
    assert kb in listed(w, "mate")
    assert call(w.app, "DELETE", f"/api/org/teams/{team}", w.u[U["sec1"]].token).status == 200
    assert kb not in listed(w, "mate") and found(w, "mate", marker, None) is False
    assert listed(w, "leader")[kb]["pub_status"] == "private"

    glob = mk_kb("要全局公开的库", U["leader"])
    g_marker, g_doc = mk_doc(glob, "全局档案")
    assert call(w.app, "POST", f"/api/kb/spaces/{glob}/publish", w.u[U["leader"]].token,
                json_body={"target": "global"}).status == 200
    assert glob not in listed(w, "outsider")
    _approve(w, glob)
    for who in ("mate", "outsider", "data1", "friend"):                                 # 全局公开：人人可见
        assert_same_across_entry_points(w, who, glob, g_doc, g_marker)
    assert glob in listed(w, "sec1")                                                     # 保密管理员的组织页列表里也有
    assert call(w.app, "POST", f"/api/kb/spaces/{glob}/unpublish", w.u[U["leader"]].token).status == 200
    assert glob not in listed(w, "outsider") and found(w, "outsider", g_marker, None) is False


# ---------- ⑤ 删除：所有看得到的人同时看不到；别人删不掉 ----------
def test_deleting_a_library_removes_it_for_everyone_who_could_see_it(world):
    w = world
    team = mk_team(w, "删除测试组", "leader", members=["mate"])
    kb = mk_kb("要删的库", U["owner"])
    marker, doc_id = mk_doc(kb, "删除档案")
    mk_friend("owner", "friend")
    assert share(w, "owner", kb, "friend").status == 200 and grant(w, kb, team, False).status == 200
    for who in ("owner", "friend", "leader", "mate"):
        assert kb in listed(w, who) and found(w, who, marker, None) is True
    assert call(w.app, "DELETE", f"/api/kb/spaces/{kb}", w.u[U["friend"]].token).status == 404     # 别人删不掉

    assert call(w.app, "DELETE", f"/api/kb/spaces/{kb}", w.u[U["owner"]].token).status == 200
    for who in ("owner", "friend", "leader", "mate"):
        assert kb not in listed(w, who), f"删库后 {who} 的列表里还在"
        assert found(w, who, marker, None) is False, f"删库后 {who} 还能搜到"
        assert call(w.app, "GET", "/api/kb/documents", w.u[U[who]].token, params={"kb_id": kb}).status == 403


def test_a_new_personal_library_is_private_and_writable_for_its_creator_only(world):
    w = world
    r = call(w.app, "POST", "/api/kb/spaces", w.u[U["owner"]].token, json_body={"name": "刚建的库"})
    assert r.status == 200, r.text
    kb = r.json["id"]
    it = listed(w, "owner")[kb]
    assert it["mine"] is True and it["writable"] is True and it["scope"] == "personal" and it["pub_status"] == "private"
    for who in ("friend", "mate", "leader", "outsider", "data1", "sec1"):
        assert kb not in (listed(w, who) or {}), f"{who} 不该看到别人刚建的个人库"


# ---------- ⑥ 投机检索缓存：可见库一变，旧结果即作废 ----------
def test_speculative_retrieval_cache_is_invalidated_when_visible_libraries_change():
    speccache._cache.clear()
    speccache.put("甲", "问题", {"records": [1]}, visible_ids=[1, 2])
    assert speccache.get("甲", "问题", [2, 1]) == {"records": [1]}          # 同人同问同可见库：命中
    assert speccache.get("乙", "问题", [1, 2]) is None                      # 键带账号：甲的结果不发给乙
    assert speccache.get("甲", "问题", [1]) is None                         # 授权被收回：作废
    assert speccache.get("甲", "问题", [1, 2, 3]) is None                   # 多了一个库：同样作废
    speccache._cache.clear()


# ---------- ⑦ 个人库仅本人：私有库不能被保密管理员授权给团队，库主共享 / 发布过之后才可以 ----------
def test_private_library_cannot_be_granted_to_a_team_until_the_owner_shares_or_publishes(world):
    """business-logic §4「个人库仅本人」（2026-12-03 修；此前 grant_add 只校验库存在，别人私有库一授权团队成员就能读）：
    私有个人库 → 400 并说明原因，团队成员看不到、搜不到；审核中、被驳回的同样算没发布；
    库主先共享给好友 → 可以授权；授权成立后不随库主撤回共享而失效，存量授权照旧可调整维度（收回是保密管理员的事）；
    发布通过的个人库、无主的部门库不受影响。"""
    w = world
    team = mk_team(w, "越权授权测试组", "leader", members=["mate"])
    kb = mk_kb("他人的私有库", U["owner"])
    marker, doc_id = mk_doc(kb, "私有档案")
    owner = w.u[U["owner"]].token

    r = grant(w, kb, team, True)
    assert r.status == 400 and "私有" in r.json["detail"] and "共享" in r.json["detail"], r.text
    assert kb not in listed(w, "mate") and found(w, "mate", marker, None) is False
    assert kb in listed(w, "owner") and found(w, "owner", marker, None) is True             # 对照：库主照常

    assert call(w.app, "POST", f"/api/kb/spaces/{kb}/publish", owner, json_body={"target": "global"}).status == 200
    assert listed(w, "owner")[kb]["pub_status"] == "pending_sec"
    assert grant(w, kb, team, True).status == 400, "审核中的库同样不能授权"
    _verdict(w, kb, False, note="内容不宜公开")
    assert listed(w, "owner")[kb]["pub_status"] == "rejected"
    assert grant(w, kb, team, True).status == 400, "被驳回的库同样不能授权"
    assert kb not in listed(w, "mate") and found(w, "mate", marker, None) is False

    mk_friend("owner", "friend")
    assert share(w, "owner", kb, "friend").status == 200                                   # 库主先共享：愿意外传
    assert grant(w, kb, team, True).status == 200
    for who in ("leader", "mate"):
        assert_same_across_entry_points(w, who, kb, doc_id, marker)
    assert listed(w, "mate")[kb]["writable"] is True
    assert call(w.app, "DELETE", f"/api/kb/spaces/{kb}/share/{U['friend']}", owner).status == 200
    assert grant(w, kb, team, False).status == 200 and kb in listed(w, "mate")             # 存量授权照旧：可调整维度
    assert listed(w, "mate")[kb]["writable"] is False

    dept = mk_kb("财务制度库", "", scope="dept")
    assert grant(w, dept, team, False).status == 200 and dept in listed(w, "mate")         # 无主的部门库不需要谁来共享
    pub = mk_kb("发布到本组的库", U["leader"], pub="published", org_id=team)
    other = mk_team(w, "另一测试组", "data2")
    assert grant(w, pub, other, False).status == 200 and pub in listed(w, "data2")         # 发布通过的个人库可以再授权


def test_library_lifecycle_is_closed_to_the_three_admins(world):
    """知识库生命周期接口的菜单闸门（social.py）：三员账号即使名下有库，建库 / 删库 / 共享 / 发布 / 撤回 / 看共享名单
    一律 403「未开通该功能菜单」，库不受影响。矩阵里也有这些格子，这里连着「库还在、状态没变」一起钉。"""
    w = world
    for who in ("sec1", "audit1", "sys1"):
        tok = w.u[U[who]].token
        kb = mk_kb(f"{who} 名下的库", U[who])
        calls = [("POST", "/api/kb/spaces", {"name": "三员想建库"}), ("DELETE", f"/api/kb/spaces/{kb}", None),
                 ("GET", f"/api/kb/spaces/{kb}/shares", None), ("POST", f"/api/kb/spaces/{kb}/share", {"username": U["friend"]}),
                 ("POST", f"/api/kb/spaces/{kb}/publish", {"target": "global"}), ("POST", f"/api/kb/spaces/{kb}/unpublish", None)]
        for m, p, body in calls:
            r = call(w.app, m, p, tok, json_body=body)
            assert r.status == 403 and "菜单" in r.json["detail"], f"{who} {m} {p}：{r.status} {r.text[:120]}"

    async def still_there():
        async with db.async_session() as s:
            rows = (await s.execute(select(db.KbSpace).where(db.KbSpace.name.like("%名下的库%")))).scalars().all()
            return sorted((r.owner, r.pub_status, r.scope) for r in rows)
    assert run(still_there()) == sorted((U[who], "private", "personal") for who in ("audit1", "sec1", "sys1"))
    assert "三员想建库" not in [k["name"] for k in listed(w, "owner")]                     # 谁也没建成


# ---------- ⑧ 团队清单按可见性收口（2026-12-04，独立打分 5-8）----------
def test_team_list_is_scoped_for_business_roles(world):
    """/api/org/teams：业务角色只回本人所在（组长或成员）的团队；别的团队、其成员名单与
    库授权一概不下发（此前对所有业务角色返回全部团队、全部成员与每个团队被授权的全部库名）。
    保密管理员照旧全量——组织页要建组、授权、管成员。响应结构不变，前端零改动。"""
    w = world
    t1 = mk_team(w, "甲组", "owner", members=("mate",))
    t2 = mk_team(w, "乙组", "data2")
    kb_dept = mk_kb("部门库", "", scope="dept")
    kb_glob = mk_kb("公开库", scope="global", pub="published")
    assert grant(w, kb_dept, t1, False).status == 200                      # 甲组授权部门库
    assert grant(w, kb_glob, t2, True).status == 200                       # 乙组授权全局公开库

    def listing(who):
        r = call(w.app, "GET", "/api/org/teams", w.u[U[who]].token)
        assert r.status == 200, r.text
        return {t["name"]: t for t in r.json}

    boss = listing("owner")                                                # 组长：只看到自己的团队
    assert set(boss) == {"甲组"}
    assert [g["kb_name"] for g in boss["甲组"]["grants"]] == ["部门库"]
    assert boss["甲组"]["members"] == [U["mate"]]                          # 组长在 owner 字段，不重复进成员表
    mate = listing("mate")                                                 # 成员：所在团队照常可见（组长增减成员要用成员名单）
    assert set(mate) == {"甲组"} and U["mate"] in mate["甲组"]["members"]
    d2 = listing("data2")                                                  # 别人的团队不下发：甲组及其授权对 data2 不可见
    assert set(d2) == {"乙组"} and [g["kb_name"] for g in d2["乙组"]["grants"]] == ["公开库"]
    assert listing("outsider") == {}                                       # 不在任何团队的业务账号：空
    everything = listing("sec1")                                           # 保密管理员：全量（组织页授权、管成员）
    assert set(everything) == {"甲组", "乙组"}
    assert {g["kb_name"] for g in everything["甲组"]["grants"]} == {"部门库"}
    assert {g["kb_name"] for g in everything["乙组"]["grants"]} == {"公开库"}
