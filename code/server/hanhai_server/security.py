"""安全加固：PBKDF2 密码哈希 + 登录失败锁定（落库，多 worker 正确）+ 改密（吊销旧会话）。"""
import asyncio
import hashlib
import hmac
import os
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import case, delete, select

from .auth import current_user
from .audit import write
from .db import IS_PG, LoginFail, RateHit, User, async_session

router = APIRouter(prefix="/api", tags=["security"])

# ---------- PBKDF2 ----------
# 迭代数按 OWASP Password Storage Cheat Sheet 对 PBKDF2-HMAC-SHA256 的现行建议取 60 万
# （2026-11-26 自 12 万上调）。哈希串自带迭代数、verify 按串里的数算，旧哈希照常可验；
# 登录成功时顺带按当前强度重哈希（needs_rehash → auth.login），每个账号只在升级后的
# 首次登录多付一次哈希的工夫。
_ITER = 600_000


def hash_pwd(pwd: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt, _ITER)
    return f"pbkdf2${_ITER}${salt.hex()}${dk.hex()}"


def needs_rehash(stored: str) -> bool:
    """已存哈希的迭代数是否低于当前强度（只在验密通过后调用，据此决定是否重哈希）。"""
    try:
        return int(stored.split("$")[1]) < _ITER
    except (IndexError, ValueError):
        return False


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


async def record_fail(username: str, ip: str = "", ua: str = "",
                      reason: str = "") -> bool:
    """记一次登录失败（原子）；返回本次是否触发锁定。

    原实现「先读、内存自增、再写」：并发请求读到同一旧值后互相覆盖，5 次锁定阈值
    可被并发绕过。改为单条 upsert（计数自增、达阈值即锁定并清零），原子性由数据库保证。
    同时补两件事：
    - 失败与锁定事件入审计链（此前审计员看不到暴力尝试）；
    - 每次尝试落一行 rate_hits——F5「1 小时登录失败 ≥100 次」预警的数据源
      （此前查的是 login_fails 上并不存在的 ts 列，异常被吞，预警从未生效）。"""
    name = (username or "")[:64]
    now = int(time.time())
    async with async_session() as s:
        if IS_PG:
            from sqlalchemy.dialects.postgresql import insert as _ins
        else:
            from sqlalchemy.dialects.sqlite import insert as _ins
        hits = LoginFail.count + 1
        stmt = (_ins(LoginFail).values(username=name, count=1, lock_until=0)
                .on_conflict_do_update(
                    index_elements=[LoginFail.username],
                    set_={"count": case((hits >= MAX_FAILS, 0), else_=hits),
                          "lock_until": case((hits >= MAX_FAILS, now + LOCK_SEC),
                                             else_=LoginFail.lock_until)})
                .returning(LoginFail.count, LoginFail.lock_until))
        row = (await s.execute(stmt)).first()
        # 失败流水只服务近 1 小时的预警：顺手清掉 24 小时前的行，表不能只增不减
        await s.execute(delete(RateHit).where(
            RateHit.scope == "login_fail", RateHit.ts_ms < (now - 86400) * 1000))
        s.add(RateHit(scope="login_fail", key=name, ts_ms=now * 1000))
        await s.commit()
    # 「本次触发锁定」＝返回的计数被清零（达阈值即清零；未触发的自增后恒 ≥1）。
    # 不能拿 lock_until 是否在未来来判断：锁定期间后续每次失败都会沿用那个未来时刻
    triggered = bool(row is not None and row[0] == 0)

    async def _aud():
        try:
            from .audit import write_bg
            await write_bg(name, "login_locked" if triggered else "login_fail", name,
                           {"ip": ip or "-", "ua": (ua or "")[:60], "reason": reason or "-"})
        except Exception:
            pass          # 审计写失败不影响登录主流程（与登录成功审计同口径）
    from .bgtask import spawn
    spawn(_aud())
    return triggered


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
