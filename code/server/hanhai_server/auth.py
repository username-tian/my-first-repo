import asyncio
"""JWT 认证 + 角色守卫（改密后旧 token 按 pwd_changed_at 即时吊销）。"""
import datetime as dt
import time

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from .config import JWT_SECRET, JWT_TTL_MIN
from .db import User, async_session

bearer = HTTPBearer(auto_error=False)


async def login(username: str, password: str) -> dict:
    from .security import (check_lock, clear_fail, hash_pwd, record_fail,
                           verify_pwd)
    await check_lock(username)
    async with async_session() as s:
        u = (await s.execute(
            select(User).where(User.username == username))).scalar_one_or_none()
        if not u:
            # 防时序侧信道：用户不存在也跑一次同代价的 PBKDF2，无法按耗时枚举用户名
            await asyncio.to_thread(verify_pwd, password,
                                     await asyncio.to_thread(hash_pwd, "dummy-timing-equalizer"))
            await record_fail(username)
            raise HTTPException(401, "用户名或密码错误")
        if not await asyncio.to_thread(verify_pwd, password, u.pwd):
            await record_fail(username)
            raise HTTPException(401, "用户名或密码错误")
        if u.status != "active":
            raise HTTPException(403, "账号已停用")
        await clear_fail(username)
        now = int(time.time())
        # iat 真毫秒，与 pwd_changed_at 同粒度（整秒*1000 会小于同秒内的真毫秒被误杀）
        payload = {"sub": u.username, "role": u.role, "iat": int(time.time() * 1000),
                   "exp": now + JWT_TTL_MIN * 60}
        token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")
        return {"token": token, "user": user_info(u)}


def user_info(u: User) -> dict:
    from .config import effective_menus, role_label
    return {"username": u.username, "display_name": u.display_name,
            "dept": u.dept, "role": u.role, "role_label": role_label(u.role),
            "menus": effective_menus(u.role)}


async def current_user(
        cred: HTTPAuthorizationCredentials = Depends(bearer)) -> User:
    if not cred:
        raise HTTPException(401, "未登录")
    try:
        # iat 为毫秒粒度自定义字段（与 pwd_changed_at 同粒度比较），关闭 PyJWT 的秒级 iat 校验
        payload = jwt.decode(cred.credentials, JWT_SECRET, algorithms=["HS256"],
                             options={"verify_iat": False})
    except jwt.PyJWTError:
        raise HTTPException(401, "登录已过期")
    async with async_session() as s:
        u = (await s.execute(
            select(User).where(User.username == payload["sub"]))
        ).scalar_one_or_none()
        if not u:
            raise HTTPException(401, "账号不存在")
        if u.status != "active":
            raise HTTPException(403, "账号已停用，会话即时失效")
        # 改密吊销：token 签发时间早于改密时间 → 拒绝（覆盖密级下调等敏感变更后旧 token）
        iat = int(payload.get("iat") or 0)
        if u.pwd_changed_at and iat and iat < u.pwd_changed_at:
            raise HTTPException(401, "密码已变更，请重新登录")
        return u


def require_role(*roles: str):
    async def dep(u: User = Depends(current_user)) -> User:
        if u.role not in roles:
            raise HTTPException(403, "当前角色无权访问该模块")
        return u
    return dep
