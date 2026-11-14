import asyncio
"""JWT 认证 + 角色守卫（改密后旧 token 按 pwd_changed_at 即时吊销）。

D47b 会话与账号策略：
- 并发登录会话上限（挤最旧 + 审计 session_kick）——JWT 无状态，靠 login_sessions 登记表落实；
- 不活跃自动停用（连续 N 天未登录/未使用 → 停用，保密管理员可恢复）。
升级兼容：登记功能上线前签发的旧 token 免登记校验（_FEATURE_TS 分界，不踢升级时在线的用户）。
"""
import datetime as dt
import hashlib
import time

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from . import config as cfg
from .config import JWT_SECRET, JWT_TTL_MIN
from .db import LoginSession, User, async_session

bearer = HTTPBearer(auto_error=False)

# 会话登记启用分界（进程启动毫秒）：此前签发的 token 不在登记表，放行（升级不强制全员重登）
_FEATURE_TS = int(time.time() * 1000)

# 防时序枚举用的假哈希（只算一次缓存）：不存在用户也只跑一次 PBKDF2 verify，
# 与真实路径同代价；若每次现算 hash_pwd 再 verify 是双倍耗时，反而能按时长区分用户是否存在
_DUMMY_PWD_HASH: list[str] = []

# 会话策略缓存（D59）：策略真值在 Settings 表——纯内存全局（cfg.SESSION_POLICY）在多 worker
# 生产部署下其他进程永远看不到 sec 的修改；按请求读库 + 30s 进程内缓存兼顾正确性与开销
_policy_cache: dict = {"t": 0.0, "v": None}


async def session_policy() -> dict:
    import time as _t
    now = _t.time()
    if _policy_cache["v"] is not None and now - _policy_cache["t"] < 30:
        return _policy_cache["v"]
    import json as _json
    from .db import Setting
    v = dict(cfg.SESSION_POLICY)
    try:
        async with async_session() as s:
            row = await s.get(Setting, "session_policy")
        if row and row.value:
            p = _json.loads(row.value)
            v = {"max_sessions": int(p.get("max_sessions", v["max_sessions"])),
                 "inactive_days": int(p.get("inactive_days", v["inactive_days"]))}
    except Exception:
        pass          # 库读失败退回进程默认（不阻断登录/鉴权）
    _policy_cache.update(t=now, v=v)
    return v


def invalidate_policy_cache() -> None:
    """sec 保存策略后由 admin 端点调用：本进程立即生效（其他进程 ≤30s 缓存过期同步）"""
    _policy_cache["v"] = None


def _thash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def login(username: str, password: str, ip: str = "", ua: str = "") -> dict:
    from .security import (check_lock, clear_fail, hash_pwd, record_fail,
                           verify_pwd)
    await check_lock(username)
    async with async_session() as s:
        u = (await s.execute(
            select(User).where(User.username == username))).scalar_one_or_none()
        if not u:
            # 防时序侧信道：用户不存在也跑一次同代价的 PBKDF2，无法按耗时枚举用户名
            if not _DUMMY_PWD_HASH:
                _DUMMY_PWD_HASH.append(await asyncio.to_thread(
                    hash_pwd, "dummy-timing-equalizer"))
            await asyncio.to_thread(verify_pwd, password, _DUMMY_PWD_HASH[0])
            await record_fail(username)
            raise HTTPException(401, "用户名或密码错误")
        if not await asyncio.to_thread(verify_pwd, password, u.pwd):
            await record_fail(username)
            raise HTTPException(401, "用户名或密码错误")
        if u.status != "active":
            raise HTTPException(403, "账号已停用（如因长期未使用被自动停用，请联系保密管理员恢复）")
        await clear_fail(username)
        now = int(time.time())
        now_ms = int(time.time() * 1000)
        # D47b 不活跃自动停用：验密通过后才判（不向未验密者泄露账号状态）
        # D59：策略经 session_policy() 按请求读库（多 worker 一致），不再读进程内存全局
        pol = await session_policy()
        idle = int(pol.get("inactive_days", 0) or 0)
        if idle and u.last_active and now_ms - u.last_active > idle * 86400_000:
            u.status = "disabled"
            u.last_active = 0
            await s.commit()
            from .audit import write
            await write(s, "system", "auto_disable", username,
                        {"reason": "inactive", "days": idle})
            await s.commit()
            raise HTTPException(
                403, f"账号已连续 {idle} 天未使用，自动停用；请联系保密管理员恢复")
        # 登录即活跃（D47b）
        u.last_active = now_ms
        # iat 真毫秒，与 pwd_changed_at 同粒度（整秒*1000 会小于同秒内的真毫秒被误杀）
        payload = {"sub": u.username, "role": u.role, "iat": now_ms,
                   "exp": now + JWT_TTL_MIN * 60}
        token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")
        # D47b 会话登记：并发上限超出挤最旧（顶号），被挤会话下次请求即 401
        s.add(LoginSession(username=u.username, token_hash=_thash(token),
                           iat=now_ms, exp=(now + JWT_TTL_MIN * 60) * 1000,
                           ts=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        await s.flush()
        mx = int(pol.get("max_sessions", 0) or 0)
        kicked = 0
        if mx > 0:
            rows = (await s.execute(
                select(LoginSession).where(
                    LoginSession.username == u.username,
                    LoginSession.revoked == False,      # noqa: E712
                    LoginSession.exp > now_ms)
                .order_by(LoginSession.iat.desc(), LoginSession.id.desc()))
            ).scalars().all()
            for old in rows[mx:]:                      # 新会话已 flush 在 rows 首位
                old.revoked = True
                old.revoked_by = "cap"
                kicked += 1
            if kicked:
                from .audit import write
                await write(s, u.username, "session_kick", username,
                            {"kicked": kicked, "max": mx, "reason": "并发上限，挤掉最旧会话"})
        await s.commit()
        # D59：顺手清理本用户 7 天前的撤销/过期登记行（每次登录插一行，不清理会无限膨胀）。
        # 年龄下限按 iat 判且须满 7 天：被顶替会话要靠保留的 revoked 行区分 401 文案
        # （「已在别处被顶替」），此前 or_ 写法只给 exp 侧加了年龄条件，撤销行即撤即删，
        # 该专属提示永远不可达
        from sqlalchemy import delete as _del, or_ as _or
        await s.execute(_del(LoginSession).where(
            LoginSession.username == u.username,
            _or(LoginSession.revoked == True,                      # noqa: E712
                LoginSession.exp < now_ms),
            LoginSession.iat < now_ms - 7 * 86400_000))
        await s.commit()
        # D57：登录入审计链（含来源 IP/UA——审计员核对登录地点的依据；此前从未入链）。
        # 兜底：审计写失败不影响登录本身（登录已生效，响应不该变 500）
        try:
            from .audit import write
            async with async_session() as s2:
                await write(s2, u.username, "login", u.display_name or username,
                            {"ip": ip or "-", "ua": (ua or "")[:60], "kicked": kicked})
        except Exception:
            pass
        return {"token": token, "user": user_info(u), "kicked": kicked}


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
    now_ms = int(time.time() * 1000)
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
        # D47b 会话登记校验：被顶替（revoked）的 token 立即失效；
        # 升级分界前的旧 token 不在登记表，放行（部署不踢在线用户）
        sess = (await s.execute(
            select(LoginSession).where(
                LoginSession.token_hash == _thash(cred.credentials)))
        ).scalar_one_or_none()
        if sess is None:
            if iat >= _FEATURE_TS:
                raise HTTPException(401, "会话已失效，请重新登录")
        elif sess.revoked:
            raise HTTPException(401, "登录已在别处被顶替（并发会话上限），请重新登录")
        # D47b 不活跃停用（带 token 的静默挂机也覆盖）：活跃节流刷新（≥1h 才写库）
        idle = int((await session_policy()).get("inactive_days", 0) or 0)
        if idle and u.last_active and now_ms - u.last_active > idle * 86400_000:
            u.status = "disabled"
            u.last_active = 0
            await s.commit()
            from .audit import write
            await write(s, "system", "auto_disable", u.username,
                        {"reason": "inactive_token", "days": idle})
            await s.commit()
            raise HTTPException(
                403, f"账号已连续 {idle} 天未使用，自动停用；请联系保密管理员恢复")
        if now_ms - (u.last_active or 0) > 3600_000:
            u.last_active = now_ms
            await s.commit()
        return u


def require_role(*roles: str):
    async def dep(u: User = Depends(current_user)) -> User:
        if u.role not in roles:
            raise HTTPException(403, "当前角色无权访问该模块")
        return u
    return dep
