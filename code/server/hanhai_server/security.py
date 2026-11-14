"""安全加固：PBKDF2 密码哈希 + 登录失败锁定（落库，多 worker 正确）+ 改密（吊销旧会话）。"""
import asyncio
import hashlib
import hmac
import os
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from .auth import current_user
from .audit import write
from .db import LoginFail, User, async_session

router = APIRouter(prefix="/api", tags=["security"])

# ---------- PBKDF2 ----------
_ITER = 120_000


def hash_pwd(pwd: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt, _ITER)
    return f"pbkdf2${_ITER}${salt.hex()}${dk.hex()}"


def verify_pwd(pwd: str, stored: str) -> bool:
    try:
        _, it, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pwd.encode(),
                                   bytes.fromhex(salt), int(it))
        return hmac.compare_digest(calc.hex(), dk)
    except Exception:
        return False


# ---------- 登录失败锁定（SQLite 落库：多 worker/重启后仍正确）----------
MAX_FAILS, LOCK_SEC = 5, 600


async def check_lock(username: str) -> None:
    async with async_session() as s:
        r = (await s.execute(
            select(LoginFail).where(LoginFail.username == username))).scalar_one_or_none()
        if r and r.lock_until > time.time():
            until = time.strftime("%H:%M:%S", time.localtime(r.lock_until))
            raise HTTPException(429, f"失败次数过多，锁定至 {until}")


async def record_fail(username: str) -> None:
    async with async_session() as s:
        r = (await s.execute(
            select(LoginFail).where(LoginFail.username == username))).scalar_one_or_none()
        if not r:
            r = LoginFail(username=username, count=0, lock_until=0)
            s.add(r)
        r.count += 1
        if r.count >= MAX_FAILS:
            r.lock_until = time.time() + LOCK_SEC
            r.count = 0
        await s.commit()


async def clear_fail(username: str) -> None:
    async with async_session() as s:
        r = (await s.execute(
            select(LoginFail).where(LoginFail.username == username))).scalar_one_or_none()
        if r:
            await s.delete(r)
            await s.commit()


# ---------- 改密 ----------
class PwdChange(BaseModel):
    old_password: str
    new_password: str


@router.post("/me/password")
async def change_pwd(b: PwdChange, u=Depends(current_user)):
    if len(b.new_password) < 8 or not any(c.isdigit() for c in b.new_password):
        raise HTTPException(400, "新密码至少 8 位且含数字")
    async with async_session() as s:
        r = (await s.execute(
            select(User).where(User.username == u.username))).scalar_one()
        # PBKDF2 纯 CPU ~百毫秒级：放线程池执行，同步跑会卡住整个事件循环（同 auth.login）
        if not await asyncio.to_thread(verify_pwd, b.old_password, r.pwd):
            raise HTTPException(400, "原密码错误")
        r.pwd = await asyncio.to_thread(hash_pwd, b.new_password)
        # 毫秒粒度：秒级会与「同一秒内登录→改密」的旧 token iat 相等而漏吊销
        r.pwd_changed_at = int(time.time() * 1000)
        await write(s, u.username, "pwd_change", u.username)
        await s.commit()
    return {"ok": True, "msg": "已修改，旧会话已全部失效，请重新登录"}
