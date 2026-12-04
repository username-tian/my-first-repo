# -*- coding: utf-8 -*-
"""/api/sys/status 的登录来源统计（独立打分 5-7 的代码侧）+ 备份 pg_dump 位置解析（打分 2-6）。

登录来源统计：最近 _LOGIN_IP_SAMPLE 条成功登录审计里的来源 IP 去重数。全部相同且样本量够时，
多半是前置了反向代理但没配 HANHAI_TRUSTED_PROXY——所有人的来源都成了同一个地址，登录锁定
退化成按用户名计、审计 IP 失真；前端（SysSet 服务运维区）据此提示。这里钉统计口径本身。

pg_dump 解析：HANHAI_PG_DUMP 环境变量 > PATH > 仓库 tools/pgsql/bin（config.BASE_DIR 往上两级
推仓库根，不写盘符）——此前第三级回落是写死开发机的绝对路径。
"""
import asyncio
import os
import secrets

import httpx
import pytest
from conftest import run_async
from sqlalchemy import select

from hanhai_server import audit, auth, bgtask, security
from hanhai_server.db import (AuditLog, LoginFail, LoginSession, Notification, RateHit, User,
                              async_session)
from hanhai_server.routers import admin

APP = None
TABLES = (LoginFail, RateHit, Notification, LoginSession, AuditLog, User)


async def _drain():
    todo = [t for t in list(bgtask._bg) if not t.done()]
    if todo:
        await asyncio.wait(todo, timeout=10)


def run(coro):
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
    return "Ss" + secrets.token_urlsafe(10) + "3c"


@pytest.fixture
def env(monkeypatch, clean_db):
    global APP
    from hanhai_server.main import app
    APP = app
    run(_wipe())
    pwd = {}
    for name, role in (("stat_sys", "sys"), ("stat_biz", "user")):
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
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url="http://t") as c:
            headers = {"Authorization": "Bearer " + tok} if tok else {}
            r = await c.request(method, path, json=body, headers=headers)
            return r.status_code, r.json()
    return run(go())


# ---------- 登录来源统计 ----------
def test_login_ip_stats_counts_distinct_sources(env):
    """/api/sys/status：最近 100 条成功登录审计的去重来源数。直连登录（不经代理）各自成来源；
    全部相同时要配合条数门槛才提示（防单人单机误报）。"""
    st, r = call("POST", "/api/auth/login",
                 body={"username": "stat_sys", "password": env["stat_sys"]})
    assert st == 200
    sys_tok = r["token"]
    assert run(auth.login("stat_biz", env["stat_biz"], ip="10.1.1.1", ua="pytest"))["token"]
    assert run(auth.login("stat_biz", env["stat_biz"], ip="10.1.1.2", ua="pytest"))["token"]
    st, r = call("GET", "/api/sys/status", sys_tok)
    assert st == 200
    ips = r["login_ips"]
    assert ips["distinct"] == 3, ips                     # 127.0.0.1（接口登录）+ 两个直连来源
    assert ips["logins"] == 3 and ips["window"] == admin._LOGIN_IP_SAMPLE == 100
    assert ips["hint_min"] == admin._LOGIN_IP_HINT_MIN >= 1
    # 提示门槛：只有 logins >= hint_min 且 distinct == 1 才提示——本例 3 条登录 < 10 条门槛，
    # 即使将来所有来源相同也不该提示（前端按同一条件判断，防单人单机误报）
    assert ips["logins"] < ips["hint_min"]


def test_login_ip_stats_ignores_non_login_actions(env):
    """只有成功登录审计参与统计：失败 / 锁定 / 其它动作的行不算（IP 池里的杂音不进这个数）。"""
    st, r = call("POST", "/api/auth/login",
                 body={"username": "stat_sys", "password": env["stat_sys"]})
    assert st == 200
    sys_tok = r["token"]
    for _ in range(2):                                    # 两个来源各失败一次：login_fail 流水，不是 login
        with pytest.raises(Exception):
            run(auth.login("stat_biz", "wrong-pass-1a", ip="10.2.0.1", ua="pytest"))
        with pytest.raises(Exception):
            run(auth.login("stat_biz", "wrong-pass-1a", ip="10.2.0.2", ua="pytest"))
    st, r = call("GET", "/api/sys/status", sys_tok)
    assert st == 200 and r["login_ips"] == {"distinct": 1, "logins": 1,
                                            "window": 100, "hint_min": admin._LOGIN_IP_HINT_MIN}


# ---------- pg_dump 位置解析（打分 2-6：开发机绝对路径不进产品代码）----------
def test_resolve_pg_dump_prefers_env_then_path_then_repo(monkeypatch):
    monkeypatch.setenv("HANHAI_PG_DUMP", r"D:\tools\pg16\pg_dump.exe")
    assert admin._resolve_pg_dump() == r"D:\tools\pg16\pg_dump.exe"       # 环境变量最优先
    monkeypatch.delenv("HANHAI_PG_DUMP", raising=False)
    monkeypatch.setattr(admin.shutil, "which", lambda name: "C:/bin/pg_dump")
    assert admin._resolve_pg_dump() == "C:/bin/pg_dump"                   # PATH 次之
    monkeypatch.setattr(admin.shutil, "which", lambda name: None)
    got = admin._resolve_pg_dump()
    repo = os.path.dirname(os.path.dirname(admin.BASE_DIR))
    cand = os.path.join(repo, "tools", "pgsql", "bin",
                        "pg_dump.exe" if os.name == "nt" else "pg_dump")
    assert got == (cand if os.path.isfile(cand) else "")                  # 最后回落仓库相对探测，不写盘符
