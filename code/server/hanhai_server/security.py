"""安全加固：PBKDF2 密码哈希 + 登录失败锁定（落库，多 worker 正确）+ 改密（吊销旧会话）。

登录防爆破（2026-12-03 起，不改表结构）：
- 硬锁定按「用户名 + 来源 IP」计。login_fails.username 是 varchar(64)，键写成 `用户名|摘要`，摘要 =
  sha1("用户名|IP") 的前 16 位十六进制，用户名截到 47 位（47 + 1 + 16 = 64）。同一来源连错 5 次只锁
  这一对 10 分钟——此前主键只有用户名，任何人知道用户名、连输 5 次就能把别人的账号锁掉（拒绝服务）。
- 旧键行（username 是不带「|」的纯用户名）不再被读取，失败落库时顺手清掉。
- 分布式爆破：同一用户名 15 分钟内有 ≥3 个不同来源 IP 失败 → 该用户名进入 60 秒软节流（每次登录先
  延迟 2 秒再校验，不硬锁），给该用户发一条站内通知并写审计。节流状态是 login_fails 里的一行合成键
  `用户名|~dist`（lock_until = 节流截止秒；count = 最近一次发通知的秒，冷却 15 分钟）；「不同来源数」
  按 rate_hits（scope=login_fail，key 与失败计数同一把键）近 15 分钟的去重行数算。
"""
import asyncio
import datetime as dt
import hashlib
import hmac
import os
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import case, delete, func, or_, select, update

from .auth import RESET_STATUS, current_user
from .audit import write
from .db import IS_PG, LoginFail, Notification, RateHit, User, async_session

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


# ---------- 登录失败锁定（落库：多 worker / 重启后仍正确）----------
MAX_FAILS, LOCK_SEC = 5, 600
# 分布式爆破：窗口内失败的不同来源 IP 数达到阈值 → 该用户名进入软节流（每次失败续期），
# 节流期内它的每次登录先延迟再校验；通知与事件审计按冷却期去重（不打扰、不刷审计链）
DIST_IPS, DIST_WINDOW_SEC = 3, 900
DIST_THROTTLE_SEC, DIST_DELAY_SEC = 60, 2.0
DIST_NOTIFY_COOLDOWN = 900
_DIST_SUFFIX = "~dist"    # 用户名级节流行的键后缀：不是 16 位十六进制，不会与「用户名|IP」行撞键


def _upsert():
    """按方言取 upsert 语句构造器（PG 与 SQLite 的 on_conflict 写法不同）。"""
    if IS_PG:
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert


def lock_key(username: str, ip: str) -> str:
    """硬锁定计数键：`用户名|sha1(用户名|IP) 前 16 位`。login_fails.username 是 varchar(64)——
    用户名只截可见段到 47 位（47 + 1 + 16 = 64），摘要仍按完整用户名算，不同用户名不会落到同一把键。
    键里保留用户名是为了运维（按前缀查某账号的锁定行）与删号时连带回收。"""
    name = (username or "")[:64]
    digest = hashlib.sha1(f"{name}|{ip or ''}".encode("utf-8", "replace")).hexdigest()[:16]
    return f"{name[:47]}|{digest}"


def dist_key(username: str) -> str:
    """用户名级软节流行的键（login_fails 里的一行合成键，见模块头注释）。"""
    return f"{(username or '')[:64][:47]}|{_DIST_SUFFIX}"


async def check_lock(username: str, ip: str = "") -> None:
    """登录前检查：「用户名 + 来源 IP」在硬锁期内 → 429；该用户名在软节流期内 → 先延迟再校验（不硬锁）。"""
    key = lock_key(username, ip)
    now = time.time()
    async with async_session() as s:
        rows = (await s.execute(
            select(LoginFail).where(LoginFail.username.in_((key, dist_key(username)))))).scalars().all()
    for r in rows:
        if r.lock_until <= now:
            continue
        if r.username == key:
            until = time.strftime("%H:%M:%S", time.localtime(r.lock_until))
            raise HTTPException(429, f"失败次数过多，锁定至 {until}")
        await asyncio.sleep(DIST_DELAY_SEC)    # 延迟放在会话之外：睡着的请求不占数据库连接


async def _dist_arm(s, name: str, now: int) -> int:
    """分布式爆破判定 + 软节流续期（与失败计数同一事务）。返回近 15 分钟失败的不同来源数；
    本次没达到阈值、或达到但处于通知冷却期 → 0（调用方据此决定是否写事件审计——通知在这里落库）。"""
    n = (await s.execute(
        select(func.count(func.distinct(RateHit.key)))
        .where(RateHit.scope == "login_fail",
               RateHit.key.startswith(f"{name[:47]}|", autoescape=True),
               RateHit.ts_ms >= (now - DIST_WINDOW_SEC) * 1000))).scalar() or 0
    if n < DIST_IPS:
        return 0
    # 通知认领走两步、同一事务（2026-12-04 修缺陷：此前用 upsert 的 returning 当「本次刚发」
    # 标记——count 既表示「上次发通知的时刻」又是标记，同一秒内第二次调用时 now 相等，
    # 冷却判定 count+900<=now 为假，返回值却等于 now 被误判成刚发，同一秒的第 4 个来源
    # 又发一条「N 个不同来源」，单测实红过一次）：
    #   ① upsert 只保证行存在并续期节流（冲突时不动 count）；
    #   ② 条件 UPDATE 认领：冷却期满（或首次 count=0）才把 count 改成本次时刻，
    #      rowcount == 1 才算「本次刚发」。
    # 同一行的条件更新由库串行化——同秒并发、多进程下也只有一次认领，不会重复打扰。
    stmt = (_upsert()(LoginFail).values(username=dist_key(name), count=0,
                                        lock_until=now + DIST_THROTTLE_SEC)
            .on_conflict_do_update(
                index_elements=[LoginFail.username],
                set_={"lock_until": now + DIST_THROTTLE_SEC}))
    await s.execute(stmt)
    claimed = (await s.execute(
        update(LoginFail).where(LoginFail.username == dist_key(name),
                                LoginFail.count + DIST_NOTIFY_COOLDOWN <= now)
        .values(count=now))).rowcount
    if claimed != 1:
        return 0
    if (await s.execute(select(User.id).where(User.username == name))).first():
        s.add(Notification(username=name, title="账号疑似遭到口令爆破",
                           body=f"15 分钟内有 {n} 个不同来源尝试登录您的账号且失败，系统已临时放慢该账号"
                                f"的登录；如非本人操作，请留意账号安全",
                           ts=dt.datetime.now().strftime("%m-%d %H:%M")))
    return n


async def record_fail(username: str, ip: str = "", ua: str = "",
                      reason: str = "") -> bool:
    """记一次登录失败（原子）；返回本次是否触发锁定。

    原实现「先读、内存自增、再写」：并发请求读到同一旧值后互相覆盖，5 次锁定阈值
    可被并发绕过。改为单条 upsert（计数自增、达阈值即锁定并清零），原子性由数据库保证。
    同时补三件事：
    - 失败与锁定事件入审计链（此前审计员看不到暴力尝试）；
    - 每次尝试落一行 rate_hits——F5「1 小时登录失败 ≥100 次」预警的数据源，也是「同一用户名
      15 分钟内有多少不同来源失败」的判定依据（此前查的是 login_fails 上并不存在的 ts 列，异常被吞）；
    - 计数键是「用户名|IP」（见 lock_key）：同一来源连错才锁这一对，别人锁不掉这个账号。"""
    key = lock_key(username, ip)
    name = (username or "")[:64]
    now = int(time.time())
    async with async_session() as s:
        # 先清再记：锁过期满一天的行、以及旧键（不带「|」的纯用户名）行已没有人读，表不能只增不减
        await s.execute(delete(LoginFail).where(or_(
            ~LoginFail.username.contains("|", autoescape=True),
            (LoginFail.lock_until > 0) & (LoginFail.lock_until < now - 86400))))
        hits = LoginFail.count + 1
        stmt = (_upsert()(LoginFail).values(username=key, count=1, lock_until=0)
                .on_conflict_do_update(
                    index_elements=[LoginFail.username],
                    set_={"count": case((hits >= MAX_FAILS, 0), else_=hits),
                          "lock_until": case((hits >= MAX_FAILS, now + LOCK_SEC),
                                             else_=LoginFail.lock_until)})
                .returning(LoginFail.count, LoginFail.lock_until))
        row = (await s.execute(stmt)).first()
        # 失败流水只服务近 1 小时的预警与 15 分钟的多来源判定：顺手清掉 24 小时前的行
        await s.execute(delete(RateHit).where(
            RateHit.scope == "login_fail", RateHit.ts_ms < (now - 86400) * 1000))
        s.add(RateHit(scope="login_fail", key=key, ts_ms=now * 1000))
        dist_ips = await _dist_arm(s, name, now)      # 查询会先 flush 上面这一行流水：本次失败计入来源数
        await s.commit()
    # 「本次触发锁定」＝返回的计数被清零（达阈值即清零；未触发的自增后恒 ≥1）。
    # 不能拿 lock_until 是否在未来来判断：锁定期间后续每次失败都会沿用那个未来时刻
    triggered = bool(row is not None and row[0] == 0)

    async def _aud():
        # 审计写失败不影响登录主流程，也不静默（打分 3-5）：write_quiet 失败只记一行 warning
        from .audit import write_quiet
        await write_quiet(name, "login_locked" if triggered else "login_fail", name,
                          {"ip": ip or "-", "ua": (ua or "")[:60], "reason": reason or "-"})
        if dist_ips:
            await write_quiet(name, "login_dist_bruteforce", name,
                              {"ips": dist_ips, "window_sec": DIST_WINDOW_SEC,
                               "throttle_sec": DIST_THROTTLE_SEC, "delay_sec": DIST_DELAY_SEC})
    from .bgtask import spawn
    spawn(_aud())
    return triggered


async def clear_fail(username: str, ip: str = "") -> None:
    """登录成功：清掉该「用户名 + 来源 IP」的失败计数——只动这一对，别的来源的计数与软节流不受影响。"""
    async with async_session() as s:
        r = (await s.execute(
            select(LoginFail).where(LoginFail.username == lock_key(username, ip)))).scalar_one_or_none()
        if r:
            await s.delete(r)
            await s.commit()


# ---------- 改密 ----------
class PwdChange(BaseModel):
    old_password: str
    new_password: str


@router.post("/me/password")
async def change_pwd(b: PwdChange, u=Depends(current_user)):
    """改口令（任何登录账号）。管理员重置后的账号（status=reset）拿着受限令牌也只能走到这里：
    改成功即回到 active、受限令牌随 pwd_changed_at 失效。新旧口令相同不算改——重置口令是管理员
    定下的，必须换成只有本人知道的。"""
    if len(b.new_password) < 8 or not any(c.isdigit() for c in b.new_password):
        raise HTTPException(400, "新密码至少 8 位且含数字")
    async with async_session() as s:
        r = (await s.execute(
            select(User).where(User.username == u.username))).scalar_one()
        after_reset = r.status == RESET_STATUS
        if after_reset and b.new_password == b.old_password:
            raise HTTPException(400, "新口令不能与管理员重置的口令相同")
        # PBKDF2 纯 CPU ~百毫秒级：放线程池执行，同步跑会卡住整个事件循环（同 auth.login）
        if not await asyncio.to_thread(verify_pwd, b.old_password, r.pwd):
            raise HTTPException(400, "原密码错误")
        r.pwd = await asyncio.to_thread(hash_pwd, b.new_password)
        # 毫秒粒度：秒级会与「同一秒内登录→改密」的旧 token iat 相等而漏吊销
        r.pwd_changed_at = int(time.time() * 1000)
        if after_reset:
            r.status = "active"
        await write(s, u.username, "pwd_change", u.username, {"after_reset": True} if after_reset else None)
        await s.commit()
    return {"ok": True,
            "msg": "口令已设置，请重新登录" if after_reset else "已修改，旧会话已全部失效，请重新登录"}
