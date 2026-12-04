# -*- coding: utf-8 -*-
"""管理员重置口令的策略（routers/admin.user_reset_pwd + auth.login / current_user + security.change_pwd）。

2026-12-03 加固。此前保密管理员（sec）重置业务用户口令后，对方拿着管理员定的口令就能照常使用。
进程内经 httpx 走完整接口链路（ASGITransport：路由 → 依赖注入 → current_user），
不连引擎、不起服务。钉住：
- 重置口令归保密管理员（账号生命周期归 sec，business-logic §10）：sys 调用 403 且账号不动；
  sec 重置 → status=reset + 审计行（must_change）；
- reset 状态登录：口令正确拿到的是受限令牌——业务接口 403 且 detail.code=PWD_MUST_CHANGE，
  改口令 / 本人信息 / 登出可用；
- 改口令成功 → 状态回 active、写审计、受限令牌随 pwd_changed_at 失效，新口令可正常登录使用；
- 令牌自带的受限标记不因账号状态被改回 active 而放宽；
- 停用账号重置后仍停用；保密员启停不丢「必须改口令」。"""
import asyncio
import secrets
import time

import httpx
import jwt
import pytest
from conftest import run_async
from sqlalchemy import select

from hanhai_server import audit, bgtask, security
from hanhai_server.auth import JWT_SECRET
from hanhai_server.db import (AuditLog, LoginFail, LoginSession, Notification, RateHit, User,
                              async_session)

APP = None
TABLES = (LoginFail, RateHit, Notification, LoginSession, AuditLog, User)
BIZ_API = "/api/notifications"          # 样本业务接口：任何登录账号可用（只挂 current_user）


async def _drain():
    todo = [t for t in list(bgtask._bg) if not t.done()]
    if todo:
        await asyncio.wait(todo, timeout=10)


def run(coro):
    """同步跑一个协程；审计写锁每次换新的（争用过后会绑定旧事件循环），退出前等后台审计写完。"""
    async def inner():
        audit._wlock = asyncio.Lock()
        try:
            return await coro
        finally:
            await _drain()
    return run_async(inner())


async def _wipe():
    async with async_session() as s:
        for model in TABLES:
            for row in (await s.execute(select(model))).scalars().all():
                await s.delete(row)
        await s.commit()


def new_pwd():
    """随机口令（≥8 位、含数字）：测试里不写可用的凭据字面量。"""
    return "Rz" + secrets.token_urlsafe(10) + "5b"


@pytest.fixture
def env(monkeypatch, clean_db):
    """sysr（系统管理员）/ secr（保密管理员）/ biz（业务账号）三个在用账号；哈希降强度（策略与迭代数无关）。"""
    global APP
    from hanhai_server.main import app
    APP = app
    monkeypatch.setattr(security, "_ITER", 1000)
    run(_wipe())
    pwd = {}
    for name, role in (("sysr", "sys"), ("secr", "sec"), ("biz", "user")):
        pwd[name] = new_pwd()

        async def go(name=name, role=role, pwd=pwd[name]):
            async with async_session() as s:
                s.add(User(username=name, display_name=name, role=role,
                           pwd=security.hash_pwd(pwd), status="active"))
                await s.commit()
        run(go())
    yield pwd
    run(_wipe())


def call(method, path, tok=None, body=None):
    """→ (状态码, 响应 JSON)"""
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url="http://t") as c:
            headers = {"Authorization": "Bearer " + tok} if tok else {}
            r = await c.request(method, path, json=body, headers=headers)
            return r.status_code, r.json()
    return run(go())


def login(name, pwd):
    """→ (状态码, 令牌, user)"""
    st, r = call("POST", "/api/auth/login", body={"username": name, "password": pwd})
    return st, r.get("token"), r.get("user") or {}


def reset(tok, username, new_password):
    return call("POST", "/api/admin/users/reset_pwd", tok,
                {"username": username, "new_password": new_password})


def reset_to_new(env, sec_tok):
    """sec 重置 biz 的口令，返回这次设置的口令。"""
    p1 = new_pwd()
    assert reset(sec_tok, "biz", p1)[0] == 200
    return p1


def status_of(name):
    async def go():
        async with async_session() as s:
            return [r for r in (await s.execute(
                select(User.status).where(User.username == name))).scalars().all()]
    return run(go())[0]


def set_status(name, value):
    async def go():
        async with async_session() as s:
            for r in (await s.execute(select(User).where(User.username == name))).scalars().all():
                r.status = value
            await s.commit()
    run(go())


def audit_rows():
    """audit_logs（按入链顺序）：[(user, action, object, detail)]"""
    async def go():
        async with async_session() as s:
            return [(r.user, r.action, r.object, r.detail or {})
                    for r in (await s.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all()]
    return run(go())


def pwd_audits():
    return [r for r in audit_rows() if r[1] in ("pwd_reset", "pwd_change")]


def pass_iat(tok):
    """等时钟越过这只令牌的签发毫秒：之后落的 pwd_changed_at 一定大于 iat（同毫秒不构成「早于」）。"""
    iat_ms = int(jwt.decode(tok, JWT_SECRET, algorithms=["HS256"], options={"verify_iat": False})["iat"])
    while int(time.time() * 1000) <= iat_ms:
        time.sleep(0.002)


def must_be_reset(tok):
    """受限令牌访问业务接口：预期 403 + 稳定代码。"""
    st, r = call("GET", BIZ_API, tok)
    assert st == 403 and r["detail"]["code"] == "PWD_MUST_CHANGE", (st, r)
    assert "口令" in r["detail"]["msg"]


# ---------- 谁能重置 ----------
def test_sys_cannot_reset_and_nothing_changes(env):
    st, sys_tok, _ = login("sysr", env["sysr"])
    assert st == 200
    st, r = reset(sys_tok, "biz", new_pwd())
    assert st == 403                                                  # 系统管理员不掌管账号：调不了重置
    assert status_of("biz") == "active" and not pwd_audits()
    assert login("biz", env["biz"])[0] == 200                        # 口令没被动过
    st, btok, _ = login("biz", env["biz"])
    assert reset(btok, "biz", new_pwd())[0] == 403                   # 业务账号自己更不行
    assert reset(None, "biz", new_pwd())[0] == 401                   # 未登录
    assert status_of("biz") == "active" and not pwd_audits()


def test_sec_reset_marks_reset_and_audits(env):
    st, sec_tok, _ = login("secr", env["secr"])
    assert st == 200
    st, old_tok, _ = login("biz", env["biz"])
    assert st == 200
    pass_iat(old_tok)
    p1 = new_pwd()
    st, r = reset(sec_tok, "biz", p1)
    assert st == 200 and r["ok"] and "新口令" in r["msg"]
    assert status_of("biz") == "reset"
    rows = [x for x in pwd_audits() if x[1] == "pwd_reset"]
    assert rows == [("secr", "pwd_reset", "biz", {"must_change": True})]   # 谁重置了谁、须改口令，入链
    assert call("GET", "/api/me", old_tok)[0] == 401                  # 重置前的会话即时失效
    assert login("biz", env["biz"])[0] == 401                         # 旧口令作废


def test_reset_refuses_admin_targets_self_and_bad_requests(env):
    st, sec_tok, _ = login("secr", env["secr"])
    assert st == 200
    assert reset(sec_tok, "secr", new_pwd())[0] == 403               # 红线：保密管理员不能操作自己
    assert reset(sec_tok, "sysr", new_pwd())[0] == 403               # D93：三员账号不由界面重置（能重置 sys＝变相接管）
    assert reset(sec_tok, "no_such_user", new_pwd())[0] == 404
    assert reset(sec_tok, "biz", "short1")[0] == 400                 # 至少 8 位
    assert reset(sec_tok, "biz", "longpassword")[0] == 400           # 须含数字
    set_status("biz", "pending")                                       # 不认识的状态不动：重置会顺带恢复登录
    assert reset(sec_tok, "biz", new_pwd())[0] == 409
    assert status_of("biz") == "pending" and status_of("secr") == "active" and not pwd_audits()


# ---------- 受限令牌 ----------
def test_reset_login_yields_restricted_token(env):
    st, sec_tok, _ = login("secr", env["secr"])
    assert st == 200
    p1 = reset_to_new(env, sec_tok)
    st, tok, _ = login("biz", new_pwd())                             # 口令错误照常 401
    assert st == 401 and tok is None
    st, tok, user = login("biz", p1)
    assert st == 200 and user["pwd_must_change"] is True              # 登录响应直接告知前端
    must_be_reset(tok)                                                # 业务接口：403 + PWD_MUST_CHANGE
    st, r = call("GET", "/api/me", tok)
    assert st == 200 and r["username"] == "biz" and r["pwd_must_change"] is True   # 本人信息可用
    st, r = call("POST", "/api/me/password", tok, {"old_password": p1, "new_password": p1})
    assert st == 400 and status_of("biz") == "reset"                  # 受限令牌能走到改口令；换成同一个不算改
    assert call("POST", "/api/me/password", tok, {"old_password": "wrong-pass-1", "new_password": new_pwd()})[0] == 400
    assert call("POST", "/api/auth/logout", tok)[0] == 200            # 登出可用
    assert call("GET", "/api/me", tok)[0] == 401                      # 登出后令牌失效


def test_change_password_restores_active_and_revokes_restricted_token(env):
    st, sec_tok, _ = login("secr", env["secr"])
    p1 = reset_to_new(env, sec_tok)
    st, tok, _ = login("biz", p1)
    assert st == 200
    pass_iat(tok)
    p2 = new_pwd()
    st, r = call("POST", "/api/me/password", tok, {"old_password": p1, "new_password": p2})
    assert st == 200 and r["ok"]
    assert status_of("biz") == "active"                               # 改口令成功 → 回 active
    assert pwd_audits()[-1] == ("biz", "pwd_change", "biz", {"after_reset": True})   # 有审计
    assert call("GET", "/api/me", tok)[0] == 401                      # 受限令牌随 pwd_changed_at 失效
    assert call("GET", BIZ_API, tok)[0] == 401
    assert login("biz", p1)[0] == 401                                 # 管理员定的那个口令已作废
    st, tok2, user = login("biz", p2)
    assert st == 200 and user["pwd_must_change"] is False
    assert call("GET", BIZ_API, tok2)[0] == 200                       # 新口令正常使用业务功能
    assert call("GET", "/api/me", tok2)[1]["pwd_must_change"] is False


def test_restricted_mark_travels_with_the_token(env):
    """令牌自带受限标记：账号状态被别的路径改回 active，这只令牌仍然受限（到改口令或过期为止）。"""
    st, sec_tok, _ = login("secr", env["secr"])
    p1 = reset_to_new(env, sec_tok)
    st, tok, _ = login("biz", p1)
    assert st == 200
    pass_iat(tok)
    set_status("biz", "active")                                       # 模拟别的路径洗掉状态（不动 pwd_changed_at）
    must_be_reset(tok)
    st, fresh, user = login("biz", p1)                                # 重新登录的令牌不带标记，按 active 账号对待
    assert st == 200 and user["pwd_must_change"] is False and call("GET", BIZ_API, fresh)[0] == 200


# ---------- 停用与启停 ----------
def test_disabled_account_stays_disabled_after_reset(env):
    st, sec_tok, _ = login("secr", env["secr"])
    assert call("POST", "/api/admin/users/patch", sec_tok, {"username": "biz", "active": False})[0] == 200
    assert status_of("biz") == "disabled"
    p1 = new_pwd()
    assert reset(sec_tok, "biz", p1)[0] == 200
    assert status_of("biz") == "disabled_reset"                       # 重置不恢复登录
    assert login("biz", p1)[0] == 403
    st, r = call("POST", "/api/admin/users/patch", sec_tok, {"username": "biz", "active": True})
    assert st == 200 and r["status"] == "reset"                       # 启用后仍是「待改密」
    st, tok, user = login("biz", p1)
    assert st == 200 and user["pwd_must_change"] is True
    must_be_reset(tok)


def test_disable_then_enable_keeps_must_change(env):
    st, sec_tok, _ = login("secr", env["secr"])
    p1 = reset_to_new(env, sec_tok)
    st, r = call("POST", "/api/admin/users/patch", sec_tok, {"username": "biz", "active": True})
    assert r["status"] == "reset"                                     # 对 reset 账号再点一次启用，不会被洗成 active
    assert call("POST", "/api/admin/users/patch", sec_tok, {"username": "biz", "active": False})[1]["status"] == "disabled_reset"
    assert login("biz", p1)[0] == 403                                 # 停用期间登不了
    assert call("POST", "/api/admin/users/patch", sec_tok, {"username": "biz", "active": True})[1]["status"] == "reset"
    st, tok, user = login("biz", p1)
    assert st == 200 and user["pwd_must_change"] is True
    must_be_reset(tok)                                                # 启停一轮后仍须先改口令


def test_sys_has_no_account_management(env):
    """账号管理（列表 / 启停 / 重置）整体归保密管理员；系统管理员照旧进不了用户管理。"""
    st, sys_tok, _ = login("sysr", env["sysr"])
    assert st == 200
    assert call("GET", "/api/admin/users", sys_tok)[0] == 403
    assert call("POST", "/api/admin/users/patch", sys_tok, {"username": "biz", "active": False})[0] == 403
    assert reset(sys_tok, "biz", new_pwd())[0] == 403
    assert status_of("biz") == "active" and not pwd_audits()


# ---------- 建号 / 开户审批同口径（2026-12-04，独立打分 5-2）----------
# 此前强制改口令只挂在「重置」上：保密员建号（/api/admin/users）与开户审批
# （/api/account-requests/{id}/verdict）建出的账号直接 active——对方拿着管理员定的
# 口令就能照常使用。现在两条路径建出的账号都置 reset：登录只拿受限令牌，先改口令再用。
def test_created_account_requires_pwd_change(env):
    sec_tok = login("secr", env["secr"])[1]
    p1 = new_pwd()
    st, r = call("POST", "/api/admin/users", sec_tok,
                 {"username": "fresh1", "display_name": "新账号", "dept": "综合",
                  "role": "user", "password": p1})
    assert st == 200 and "设置新口令" in r.get("msg", ""), (st, r)     # 提示写明下次登录须先改口令
    assert status_of("fresh1") == "reset"                              # 建出来即待改密，不是 active
    st, tok, info = login("fresh1", p1)
    assert st == 200 and info["pwd_must_change"] is True
    must_be_reset(tok)                                                 # 初始口令只拿受限令牌
    # 换成自己的口令后回 active（受限令牌随 pwd_changed_at 失效，业务接口恢复正常）
    st, r = call("POST", "/api/me/password", tok, {"old_password": p1, "new_password": new_pwd()})
    assert st == 200 and status_of("fresh1") == "active"


def test_account_approval_requires_pwd_change(env):
    sec_tok = login("secr", env["secr"])[1]
    uname = "apply1"
    st, _ = call("POST", "/api/account-requests", None,
                 {"username": uname, "display_name": "申请开户", "dept": "综合", "reason": "入职"})
    assert st == 200
    st, rows = call("GET", "/api/account-requests", sec_tok)
    assert st == 200 and rows and rows[0]["username"] == uname
    p1 = new_pwd()
    st, r = call("POST", f"/api/account-requests/{rows[0]['id']}/verdict", sec_tok,
                 {"approve": True, "role": "user", "password": p1})
    assert st == 200 and "设置新口令" in r.get("msg", ""), (st, r)
    assert status_of(uname) == "reset"                                 # 审批建号与界面建号同口径
    st, tok, info = login(uname, p1)
    assert st == 200 and info["pwd_must_change"] is True
    must_be_reset(tok)
