# -*- coding: utf-8 -*-
"""新加单测的公共件（2026-12-03）：进程内调接口、六角色账号、真实路由表展开、收尾清理。

不是测试文件（不匹配 test_*.py），只被 test_kb_visibility / test_permission_matrix / test_docs_consistency 引用。
口径：
- 只连 conftest 指定的临时 SQLite（conftest 的保险丝先于本模块生效）；
- 账号不经登录接口：直接签发令牌并把哈希登记进 login_sessions（等价于已登录），口令字段是随机串——
  不是任何可验证的哈希，测试文件里不出现可用的凭据字面量；
- 请求用 httpx.ASGITransport 直接打到 app（不起服务、不占端口、不跑 lifespan）。
"""
import asyncio
import secrets
import time
from types import SimpleNamespace

import httpx
import jwt
from sqlalchemy import select

from hanhai_server import db
from hanhai_server.auth import JWT_SECRET, _thash

ROLES = ("user", "data", "scene", "sec", "audit", "sys")


def run(coro):
    """同步跑一个协程（与 conftest.run_async 同义；本模块自带一份是为了被非 pytest 场景复用）。"""
    return asyncio.run(coro)


async def seed_accounts(pairs):
    """按 [(账号名, 角色), …] 建账号。返回 {账号名: SimpleNamespace(username, token, role)}。"""
    now_ms = int(time.time() * 1000)
    out = {}
    async with db.async_session() as s:
        for name, role in pairs:
            s.add(db.User(username=name, display_name=name, role=role, status="active",
                          pwd="!" + secrets.token_hex(16)))          # 随机串：无法用来登录
            tok = jwt.encode({"sub": name, "role": role, "iat": now_ms, "exp": now_ms // 1000 + 3600,
                              "jti": secrets.token_hex(4)}, JWT_SECRET, algorithm="HS256")
            s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now_ms,
                                  exp=(now_ms // 1000 + 3600) * 1000,
                                  ts=time.strftime("%Y-%m-%d %H:%M:%S")))
            out[name] = SimpleNamespace(username=name, token=tok, role=role)
        await s.commit()
    return out


async def seed_users(prefix, roles=ROLES):
    """每个角色建一个账号 <prefix>_<role>。返回 {角色: SimpleNamespace(username, token, role)}。"""
    out = await seed_accounts([(f"{prefix}_{role}", role) for role in roles])
    return {role: out[f"{prefix}_{role}"] for role in roles}


def call(app, method, path, token=None, json_body=None, params=None):
    """打一次接口，返回 SimpleNamespace(status, json, headers, text)。非 JSON 响应体 json 为 None。"""
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.request(method, path, json=json_body, params=params,
                                headers={"Authorization": "Bearer " + token} if token else {})
            body = None
            if "json" in r.headers.get("content-type", ""):
                body = r.json()
            return SimpleNamespace(status=r.status_code, json=body, headers=r.headers, text=r.text)
    return run(go())


async def purge(*models):
    """清空这几张表（逐行 ORM 删除，按给定顺序——先子后父）。返回删除的行数。"""
    n = 0
    async with db.async_session() as s:
        for model in models:
            for row in (await s.execute(select(model))).scalars().all():
                await s.delete(row)
                n += 1
        await s.commit()
    return n


# 本模块两个测试文件会写到的表：按「先子后父」排好，开头与结尾各清一次
# （conftest.clean_db 只清固定几张，团队 / 好友 / 共享 / 授权 / 会话登记 / 审批这些得自己收尾，
#  否则会留给后面的用例——那些用例按「空表」播种）
KB_TOUCHED = (
    db.Message, db.Conversation, db.SchedRun, db.SchedTask, db.AgentTask, db.SandboxJob, db.DocJob,
    db.FileUpload, db.Notification, db.ChunkTerm, db.Chunk, db.Document, db.KbIngestJob,
    db.AgentShare, db.Agent, db.KbShare, db.KbGrant, db.Friendship, db.Approval, db.TeamMember, db.Team,
    db.Memory, db.LoginSession, db.LoginFail, db.AuditLog, db.KbSpace, db.User,
)


def wipe_kb_rows():
    return run(purge(*KB_TOUCHED))


def iter_routes(app):
    """应用的真实路由表 [(方法, 路径, 路由对象)]，跳过 HEAD / OPTIONS。

    FastAPI 0.162 起 include_router 是惰性的：app.routes 里放的是 _IncludedRouter，要点开 original_router
    才看得到端点（旧版 FastAPI 里端点直接在 app.routes）。两种形态都走一遍，不依赖版本。"""
    def walk(routes, prefix=""):
        for r in routes:
            if hasattr(r, "methods"):                       # APIRoute / starlette Route
                for m in sorted(r.methods):
                    if m not in ("HEAD", "OPTIONS"):
                        yield m, prefix + r.path, r
                continue
            if type(r).__name__ == "_IncludedRouter" and hasattr(r, "original_router"):
                sub = getattr(getattr(r, "include_context", None), "prefix", "") or ""
                yield from walk(r.original_router.routes, prefix + sub)
                continue
            sub = getattr(r, "routes", None)                # Mount / Router
            if sub is not None:
                yield from walk(sub, prefix + getattr(r, "path", ""))
    return list(walk(app.routes))


def path_matches(doc_path, route_path):
    """文档里的路径与路由按段比对：文档路径是路由的前缀（允许省略尾部参数段），
    两侧的 {参数} 段都当作通配（文档写 {id}、路由写 {aid} 是常事）。"""
    ds, rs = doc_path.strip("/").split("/"), route_path.strip("/").split("/")
    if len(ds) > len(rs):
        return False
    return all(a.startswith("{") or b.startswith("{") or a == b for a, b in zip(ds, rs))


def route_guards(app):
    """每条路由的守卫链（2026-12-04 打分整改 4-2，供 test_route_guards 自检用）。

    递归展开 Depends：require_menu / require_role 闭包（qualname 定名，closure 里取键）、
    _menu_user（codelab / research 的函数内菜单闸门）一路追到 current_user；路由级
    dependencies 与端点签名默认值都走一遍。返回 [(方法, 路径, 描述)]，描述形如：
      "current_user + menu(kb,chat)" / "current_user + role(sec)" / "PUBLIC"
    login = 描述含 "current_user"；公开 = "PUBLIC"。"""
    import inspect

    def chain(fn, seen):
        found = []
        if fn in seen or not callable(fn):
            return found
        seen.add(fn)
        base = getattr(fn, "__qualname__", "?").split(".")[0]
        cells = []
        for c in (getattr(fn, "__closure__", None) or ()):
            try:
                cells.append(c.cell_contents)
            except ValueError:
                pass
        if base == "current_user":
            found.append("current_user")
        elif base == "_menu_user":
            found.append("menu_user_fn")       # 函数体内判菜单，链上仍有 current_user
        elif base == "require_menu":
            found.append("menu(" + ",".join(str(x) for x in cells) + ")")
        elif base == "require_role":
            found.append("role(" + ",".join(str(x) for x in cells) + ")")
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return found
        for v in sig.parameters.values():
            f = getattr(v.default, "dependency", None)
            if f is not None:
                found.extend(chain(f, seen))
        return found

    out = []
    for m, p, r in iter_routes(app):
        if not p.startswith("/api/"):
            continue
        deps: list[str] = []
        for dd in (getattr(r, "dependencies", None) or []):
            f = getattr(dd, "dependency", None)
            if f is not None:
                deps.extend(chain(f, set()))
        ep = getattr(r, "endpoint", None)
        if ep is not None:
            try:
                sig = inspect.signature(ep)
            except (TypeError, ValueError):
                sig = None
            if sig:
                for v in sig.parameters.values():
                    f = getattr(v.default, "dependency", None)
                    if f is not None:
                        deps.extend(chain(f, set()))
        out.append((m, p, " + ".join(sorted(set(deps))) or "PUBLIC"))
    return out
