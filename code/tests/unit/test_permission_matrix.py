# -*- coding: utf-8 -*-
"""角色 × 接口 权限矩阵（2026-12-03）：六种角色（user / data / scene / sec / audit / sys，见 db.User.role 与
config.ROLE_MENUS）各建一个账号，对 47 个代表性接口逐格断言 200 / 403，表格驱动，一行一个 (角色, 方法, 路径, 预期)。

预期的依据写在 ENDPOINTS 每行的「闸门 + 出处」里，共四类：
  login         只挂 current_user（登录即可）                         → 六个角色都 200
  role:A,B      require_role(...)（auth.py，403「当前角色无权访问该模块」） → 名单内 200，名单外 403
  menu:A,B      require_menu(...)（auth.py，403「未开通该功能菜单」；含 router 级 dependencies）
                与函数体内自写的同款判断                                  → 角色现行菜单（cfg.effective_menus）含任一键 200，否则 403
  admin         函数体内自写的「仅管理账号」判断（u.role in ADMIN_ROLES）     → 三员 200，业务角色 403
菜单类预期一律现算 cfg.effective_menus(role)，管理账号名单现算 cfg.ADMIN_ROLES，
不把菜单表再抄一份进断言——保密员改了默认菜单，这里跟着变。

覆盖面：知识库全生命周期（清单、建库、删库、入库、检索、共享名单、共享、撤回共享、发布、撤回发布）、对话历史、
出稿样式、助手、记忆、智能任务、定时任务、生成类能力（受控开关）、标书 / 代码工坊 / 科研（受控开关）、好友、
组织与团队、库授权、角色矩阵、会话策略、用户管理（查 / 建）、审批、审计（查询 / 链校验）、数据大屏、模型配置 / 清单、
系统状态 / 沙箱 / 导航 / MCP / 内置提示词、通知、授权状态、技能与专家卡片。

两处口径（2026-12-03 主线定，此前是缺口）：
  - 知识库生命周期接口（social.py 的建库 / 删库 / 共享名单 / 共享 / 撤回共享 / 发布 / 撤回发布）补了 require_menu("kb")
    ——此前只挂登录校验，三员账号、被保密员关掉「知识库」菜单的账号都能经接口直接操作。矩阵里这些格子对三员用的是
    他们自己名下的库（夹具给每个角色都建了库）：拦在菜单闸门（403），不是「库不存在」（404）。
  - 库清单接口只认「知识库」菜单（此前还认 chat / bid / research / sched / org，其中 org / sched 是业务角色的恒有菜单，
    关了知识库菜单照样列得出库名）；另放行保密管理员——它没有业务菜单，但组织页给团队授权前要在这里选库。"""
import secrets
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import hh_client
from hanhai_server import config as cfg
from hanhai_server import db
from hanhai_server.main import app
from hh_client import ROLES, call, run, wipe_kb_rows

FRIEND, PAL = "pm_friend", "pm_pal"     # 每个角色账号各有一位「已确认好友」：FRIEND 还没共享过（共享用），PAL 已共享（撤回用）


ENDPOINTS = [
    # (方法, 路径, 请求体（None 或 (ctx, role) → dict）, 闸门, 依据)；路径里的 {own} {pub} {pal} 按角色替换成他自己的库 / 好友
    # —— 知识库：清单与生命周期（同一道菜单闸门）——
    ("GET", "/api/kb/spaces", None, "menu:kb,roleperm",
     "routers/kb.py spaces：require_menu('kb','roleperm')——知识库菜单；roleperm 是保密管理员专有的治理菜单"
     "（组织与团队页给团队授权前要在这里选库）"),
    ("POST", "/api/kb/spaces", lambda c, r: {"name": f"矩阵库-{r}"}, "menu:kb",
     "routers/social.py kb_create：require_menu('kb')（2026-12-03 补，此前只挂登录校验）"),
    ("DELETE", "/api/kb/spaces/{own}", None, "menu:kb",
     "routers/social.py kb_delete：require_menu('kb')（库主删自己的私有库）"),
    ("GET", "/api/kb/spaces/{own}/shares", None, "menu:kb", "routers/social.py share_list：require_menu('kb')"),
    ("POST", "/api/kb/spaces/{own}/share", lambda c, r: {"username": FRIEND}, "menu:kb",
     "routers/social.py share_add：require_menu('kb')（共享给已确认好友）"),
    ("DELETE", "/api/kb/spaces/{own}/share/{pal}", None, "menu:kb",
     "routers/social.py share_del：require_menu('kb')（撤回给好友的共享）"),
    ("POST", "/api/kb/spaces/{own}/publish", lambda c, r: {"target": "global"}, "menu:kb",
     "routers/social.py kb_publish：require_menu('kb')（私有库申请全局发布 → 待保密审）"),
    ("POST", "/api/kb/spaces/{pub}/unpublish", None, "menu:kb",
     "routers/social.py kb_unpublish：require_menu('kb')（撤回自己已发布的库）"),
    # —— 知识库：条目与检索 ——
    ("GET", "/api/kb/documents", None, "menu:kb", "routers/kb.py documents：require_menu('kb')"),
    ("POST", "/api/kb/documents", lambda c, r: {"kb_id": c.own_kb[r], "title": f"矩阵文档-{r}", "content": "矩阵入库的正文。"},
     "menu:kb", "routers/kb.py add_document：require_menu('kb')（库主本人的私有库可写）"),
    ("POST", "/api/retrieval", lambda c, r: {"query": "矩阵", "top_k": 3}, "menu:kb,chat",
     "routers/kb.py retrieval：require_menu('kb','chat')"),
    # —— 对话 / 出稿 ——
    ("GET", "/api/chat/history", None, "menu:chat", "routers/chat.py history：require_menu('chat')"),
    ("GET", "/api/styles", None, "login", "routers/chat.py styles：Depends(current_user)（样式包清单，不含业务内容）"),
    ("GET", "/api/agents", None, "menu:assistant,chat,sysset",
     "routers/agents.py list：require_menu('assistant','chat','sysset')（系统管理员在系统设置里管技能）"),
    ("GET", "/api/memory", None, "menu:memory", "routers/memory.py：router 级 dependencies=[require_menu('memory')]"),
    # —— 任务 ——
    ("GET", "/api/agent/tasks", None, "menu:agenttasks", "routers/agent_tasks.py：require_menu('agenttasks')"),
    ("GET", "/api/sched", None, "menu:sched", "routers/sched.py：router 级 require_menu('sched')"),
    ("POST", "/api/sched", lambda c, r: {"name": f"矩阵定时-{r}", "query": "今天有什么通知", "kb_id": c.own_kb[r],
                                          "rule": {"kind": "interval", "hours": 1}, "enabled": False},
     "menu:sched", "routers/sched.py create_task：router 级 require_menu('sched')；再校验库可见"),
    # —— 受控开关（默认任何角色都不开）——
    ("POST", "/api/gen/t2i", lambda c, r: {"prompt": "一只猫", "size": "512x512"}, "menu:gent2i",
     "routers/gen.py _submit：函数体内判 effective_menus 含 gent2i，否则 403（D87）"),
    ("GET", "/api/bid/tasks", None, "menu:bid", "routers/bid.py：router 级 require_menu('bid')（D119）"),
    ("GET", "/api/codelab/runtimes", None, "menu:codelab", "routers/codelab.py _menu_user：函数体内判 codelab 菜单（D120）"),
    ("GET", "/api/research/tasks", None, "menu:research", "routers/research.py _menu_user：函数体内判 research 菜单（D123）"),
    # —— 好友 / 组织 / 授权 / 治理 ——
    ("GET", "/api/friends", None, "login", "routers/social.py friends：Depends(current_user)（只回本人的好友关系）"),
    ("POST", "/api/friends/requests", lambda c, r: {"username": c.accounts["audit"].username}, "menu:friends",
     "routers/social.py friend_request：dependencies=[require_menu('friends')]"),
    ("GET", "/api/org/teams", None, "role:sec,user,data,scene",
     "routers/admin.py teams：require_role('sec','user','data','scene')（组织页对业务角色开放）"),
    ("POST", "/api/org/teams", lambda c, r: {"name": f"矩阵组-{secrets.token_hex(3)}", "owner": c.accounts["user"].username},
     "role:sec", "routers/admin.py team_create：require_role('sec')"),
    ("POST", "/api/org/kb-grants", lambda c, r: {"kb_id": c.global_kb, "team_id": c.team, "can_edit": False},
     "role:sec", "routers/admin.py grant_add：require_role('sec')（授权即监督；私有个人库不得授权，见 test_kb_visibility）"),
    ("GET", "/api/roleperm/matrix", None, "role:sec", "routers/admin.py matrix：require_role('sec')"),
    ("GET", "/api/session/policy", None, "role:sec", "routers/admin.py session_policy_get：require_role('sec')"),
    ("GET", "/api/admin/users", None, "role:sec", "routers/admin.py users：require_role('sec')"),
    ("POST", "/api/admin/users", lambda c, r: {"username": f"pm_{secrets.token_hex(4)}", "display_name": "矩阵建号",
                                               "role": "user", "password": secrets.token_urlsafe(10) + "1"},
     "role:sec", "routers/admin.py user_create：require_role('sec')"),
    ("GET", "/api/approvals", None, "login", "routers/admin.py list_approvals：Depends(current_user)（只回轮到本人处理的单）"),
    # —— 审计 / 大屏 ——
    ("GET", "/api/audit/logs", None, "role:audit", "routers/audit.py：require_role('audit')"),
    ("GET", "/api/audit/verify", None, "role:audit", "routers/audit.py：require_role('audit')"),
    ("GET", "/api/screen/metrics", None, "admin",
     "routers/screen.py metrics：函数体内判 u.role in screen.ADMIN_ROLES（403「数据大屏为治理视角，仅管理账号可见」，D17）"),
    # —— 系统设置 / 模型 ——
    ("GET", "/api/llm/config", None, "role:sys", "routers/admin.py：require_role('sys')"),
    ("GET", "/api/sys/status", None, "role:sys", "routers/admin.py sys_status：require_role('sys')"),
    ("GET", "/api/sys/sandbox", None, "role:sys", "routers/sbox.py：require_role('sys')"),
    ("PUT", "/api/nav/sites", lambda c, r: {"sites": []}, "role:sys", "routers/nav.py set_sites：require_role('sys')"),
    ("GET", "/api/mcp/servers", None, "role:sys", "routers/admin.py：require_role('sys')"),
    ("GET", "/api/admin/builtin-prompt", None, "role:sys", "routers/admin.py：require_role('sys')（D146）"),
    ("GET", "/api/llm/models", None, "login", "routers/admin.py：Depends(current_user)（按人过滤后的模型清单）"),
    ("GET", "/api/license", None, "admin",
     "routers/admin.py license_status：函数体内判 u.role in config.ADMIN_ROLES（403「授权状态仅三员可见」，D97）"),
    # —— 全员工具类 ——
    ("GET", "/api/skills", None, "login", "skills.py：Depends(current_user)"),
    ("GET", "/api/experts", None, "login", "experts.py：Depends(current_user)（卡片不含提示词）"),
    ("GET", "/api/notifications", None, "login", "routers/admin.py：Depends(current_user)（只回本人的通知）"),
    ("GET", "/api/sandbox/usage", None, "login", "routers/sbox.py：Depends(current_user)（不含用户名）"),
]


def expected(gate, role):
    """按闸门类型与角色现算预期状态码。"""
    kind, _, arg = gate.partition(":")
    if kind == "login":
        return 200
    if kind == "role":
        return 200 if role in arg.split(",") else 403
    if kind == "admin":
        return 200 if role in cfg.ADMIN_ROLES else 403
    if kind == "menu":
        return 200 if set(arg.split(",")) & set(cfg.effective_menus(role)) else 403
    raise AssertionError(f"未知的闸门类型 {gate!r}")


ROWS = [(role, i) for i in range(len(ENDPOINTS)) for role in ROLES]


@pytest.fixture
def ctx(clean_db):
    """六角色账号（每人：一个私有库、一个已发布的库、两位已确认好友，其中一位已有共享）+ 一个全局公开库 + 一支团队。
    开头结尾各清一次。"""
    wipe_kb_rows()
    accounts = run(hh_client.seed_users("pm"))
    run(hh_client.seed_accounts([(FRIEND, "user"), (PAL, "user")]))

    async def seed():
        async with db.async_session() as s:
            own, pub = {}, {}
            for role in ROLES:
                me = accounts[role].username
                k = db.KbSpace(name=f"私有库-{role}", scope="personal", owner=me, pub_status="private", embed_model="")
                g = db.KbSpace(name=f"已发布库-{role}", scope="global", owner=me, pub_status="published", embed_model="")
                s.add(k)
                s.add(g)
                await s.flush()
                own[role], pub[role] = k.id, g.id
                for pal in (FRIEND, PAL):
                    s.add(db.Friendship(requester=me, addressee=pal, status="accepted", ts="t"))
                s.add(db.KbShare(kb_id=k.id, to_user=PAL, granted_by=me, ts="t"))
            g = db.KbSpace(name="矩阵用的全局库", scope="global", owner="", pub_status="published", embed_model="")
            t = db.Team(name="矩阵测试组", owner=accounts["user"].username)
            s.add(g)
            s.add(t)
            await s.flush()
            gid, tid = g.id, t.id
            await s.commit()
            return own, pub, gid, tid
    own, pub, gid, tid = run(seed())
    yield SimpleNamespace(app=app, accounts=accounts, own_kb=own, pub_kb=pub, global_kb=gid, team=tid)
    wipe_kb_rows()
    run(_drop_setting("nav_sites"))


async def _drop_setting(key):
    async with db.async_session() as s:
        row = await s.get(db.Setting, key)
        if row is not None:
            await s.delete(row)
            await s.commit()


def _row_id(role, i):
    m, path, _b, _g, _why = ENDPOINTS[i]
    return f"{role}-{m}-{path}"


def _go(ctx, role, method, path, body):
    path = path.format(own=ctx.own_kb[role], pub=ctx.pub_kb[role], pal=PAL)
    return call(ctx.app, method, path, ctx.accounts[role].token,
                json_body=body(ctx, role) if callable(body) else body)


@pytest.mark.parametrize(("role", "i"), ROWS, ids=[_row_id(r, i) for r, i in ROWS])
def test_permission_matrix(ctx, role, i):
    method, path, body, gate, basis = ENDPOINTS[i]
    r = _go(ctx, role, method, path, body)
    want = expected(gate, role)
    if r.status != want:
        menus = cfg.effective_menus(role)
        raise AssertionError(f"{role} {method} {path}：预期 {want}，实际 {r.status}。依据：{basis}；"
                             f"{role} 的现行菜单 = {menus}；响应：{r.text[:300]}")
    if want == 200:
        assert "text/html" not in r.headers.get("content-type", ""), f"{method} {path} 200 但回的是页面不是接口数据"


def test_matrix_covers_six_roles_and_the_representative_interfaces(ctx):
    """自检：矩阵别被改空——六种角色、至少 25 个接口，四类闸门都有代表；知识库生命周期七个接口都在表里。"""
    from hanhai_server.routers import screen
    assert len({r for r, _i in ROWS}) == 6 and len(ENDPOINTS) >= 25
    kinds = {g.partition(":")[0] for _m, _p, _b, g, _w in ENDPOINTS}
    assert kinds == {"login", "role", "menu", "admin"}, kinds
    paths = {(m, p) for m, p, _b, _g, _w in ENDPOINTS}
    assert {("POST", "/api/kb/spaces"), ("DELETE", "/api/kb/spaces/{own}"), ("POST", "/api/kb/spaces/{own}/share"),
            ("DELETE", "/api/kb/spaces/{own}/share/{pal}"), ("POST", "/api/kb/spaces/{own}/publish"),
            ("POST", "/api/kb/spaces/{pub}/unpublish")} <= paths
    # 「仅管理账号」的依据：数据大屏自带一份 ADMIN_ROLES，必须与 config 的一致（分叉了 admin 类预期就不成立）
    assert tuple(screen.ADMIN_ROLES) == tuple(cfg.ADMIN_ROLES) == ("sec", "audit", "sys")
    # 未登录一律 401
    assert call(ctx.app, "GET", "/api/kb/spaces", None).status == 401
    assert call(ctx.app, "GET", "/api/sys/status", None).status == 401
    assert call(ctx.app, "GET", "/api/me", None).status == 401


def test_controlled_switches_open_only_after_the_sec_grants_the_menu(ctx, monkeypatch):
    """受控开关（代码工坊 / 标书 / 科研 / 文转图）默认全关；保密员给 user 角色开放后立刻放行，别的角色照旧。"""
    user = ctx.accounts["user"].token
    data = ctx.accounts["data"].token
    gates = [("GET", "/api/codelab/runtimes"), ("GET", "/api/bid/tasks"), ("GET", "/api/research/tasks")]
    for m, p in gates:
        assert call(ctx.app, m, p, user).status == 403, f"默认应关：{p}"
    monkeypatch.setattr(cfg, "ROLE_MENU_OVERRIDES",
                        {"user": ["dash", "codelab", "bid", "research", "gent2i", "genvid"]})
    for m, p in gates:
        assert call(ctx.app, m, p, user).status == 200, f"开放后应放行：{p}"
        assert call(ctx.app, m, p, data).status == 403, f"没给 data 开放：{p}"
    r = call(ctx.app, "POST", "/api/gen/t2i", user, json_body={"prompt": "一只猫", "size": "512x512"})
    assert r.status == 400 and "图像生成" in r.json["detail"], r.text        # 过了菜单闸门，卡在没登记图像生成端点


def test_menu_gate_follows_the_sec_s_matrix_when_menus_are_taken_away(ctx, monkeypatch):
    """保密员把 user 角色的对话 / 知识库菜单关掉：库清单与整个生命周期、条目、检索、对话、助手跟着 403——
    库是自己名下的也一样（拦在菜单闸门）；恒有菜单（组织 / 外观 / 定时任务）关不掉；按角色放行的接口不受菜单影响。"""
    user = ctx.accounts["user"].token
    monkeypatch.setattr(cfg, "ROLE_MENU_OVERRIDES", {"user": ["dash"]})
    assert cfg.effective_menus("user") == ["dash", "org", "appearance", "sched"]
    own = ctx.own_kb["user"]
    closed = [("GET", "/api/kb/spaces", None), ("POST", "/api/kb/spaces", {"name": "关了菜单还想建"}),
              ("DELETE", f"/api/kb/spaces/{own}", None), ("GET", f"/api/kb/spaces/{own}/shares", None),
              ("POST", f"/api/kb/spaces/{own}/share", {"username": FRIEND}),
              ("DELETE", f"/api/kb/spaces/{own}/share/{PAL}", None),
              ("POST", f"/api/kb/spaces/{own}/publish", {"target": "global"}), ("POST", f"/api/kb/spaces/{own}/unpublish", None),
              ("GET", "/api/kb/documents", None), ("POST", "/api/retrieval", {"query": "矩阵", "top_k": 3}),
              ("GET", "/api/chat/history", None), ("GET", "/api/agents", None), ("GET", "/api/memory", None),
              ("GET", "/api/agent/tasks", None)]
    for m, p, body in closed:
        assert call(ctx.app, m, p, user, json_body=body).status == 403, f"关了知识库 / 对话菜单后应 403：{m} {p}"
    assert call(ctx.app, "GET", "/api/sched", user).status == 200                      # 定时任务：业务预设角色的恒有菜单
    assert call(ctx.app, "GET", "/api/org/teams", user).status == 200                  # 按 require_role 放行，不看菜单

    async def state():
        async with db.async_session() as s:
            kb = await s.get(db.KbSpace, own)
            mine = [n for (n,) in (await s.execute(
                select(db.KbSpace.name).where(db.KbSpace.owner == ctx.accounts["user"].username))).all()]
            return kb.pub_status, kb.scope, sorted(mine)
    # 对照：闸门在函数体之前——刚才的删库 / 发布 / 建库一下都没执行
    assert run(state()) == ("private", "personal", ["已发布库-user", "私有库-user"])


def test_library_list_needs_the_kb_menu_except_for_the_sec_who_grants_teams(ctx, monkeypatch):
    """库清单 2026-12-03 起只认「知识库」菜单：对话、定时任务、标书、科研菜单都打不开它（此前 org / sched 是恒有菜单，
    关了知识库菜单照样列得出库名）；保密管理员例外——组织页给团队授权前要选库；审计员、系统管理员照旧 403。"""
    user = ctx.accounts["user"].token
    monkeypatch.setattr(cfg, "ROLE_MENU_OVERRIDES", {"user": ["dash", "chat", "bid", "research"]})
    assert "kb" not in cfg.effective_menus("user") and "org" in cfg.effective_menus("user")
    assert call(ctx.app, "GET", "/api/kb/spaces", user).status == 403, "没有知识库菜单就不该列出库"
    monkeypatch.setattr(cfg, "ROLE_MENU_OVERRIDES", {"user": ["dash", "kb"]})
    assert call(ctx.app, "GET", "/api/kb/spaces", user).status == 200
    assert call(ctx.app, "GET", "/api/kb/spaces", ctx.accounts["sec"].token).status == 200      # 组织页授权选库
    assert call(ctx.app, "GET", "/api/kb/documents", ctx.accounts["sec"].token).status == 403   # 但保密员读不了内容
    for who in ("audit", "sys"):
        assert call(ctx.app, "GET", "/api/kb/spaces", ctx.accounts[who].token).status == 403, who


def test_custom_role_gets_exactly_its_menus_and_no_admin_surfaces(ctx, monkeypatch):
    """自定义角色（保密员经角色矩阵建）：菜单类闸门按它的菜单放行；按角色白名单放行的接口与全部治理面都进不去。"""
    monkeypatch.setitem(cfg.CUSTOM_ROLES, "viewer", "只读访客")
    monkeypatch.setitem(cfg.ROLE_MENU_OVERRIDES, "viewer", ["chat", "kb"])
    tok = run(hh_client.seed_accounts([("pm_viewer", "viewer")]))["pm_viewer"].token
    assert cfg.effective_menus("viewer") == ["chat", "kb"]
    assert call(ctx.app, "GET", "/api/kb/spaces", tok).status == 200
    assert call(ctx.app, "POST", "/api/retrieval", tok, json_body={"query": "矩阵", "top_k": 3}).status == 200
    assert call(ctx.app, "GET", "/api/chat/history", tok).status == 200
    for m, p in (("GET", "/api/org/teams"), ("GET", "/api/admin/users"), ("GET", "/api/roleperm/matrix"),
                 ("GET", "/api/audit/logs"), ("GET", "/api/screen/metrics"), ("GET", "/api/sys/status"),
                 ("GET", "/api/sched"), ("GET", "/api/codelab/runtimes")):
        assert call(ctx.app, m, p, tok).status == 403, f"自定义角色不该进得去：{p}"
