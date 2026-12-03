"""JWT 认证 + 角色守卫（改密后旧 token 按 pwd_changed_at 即时吊销）。

D47b 会话与账号策略：
- 并发登录会话上限（挤最旧 + 审计 session_kick）——JWT 无状态，靠 login_sessions 登记表落实；
- 不活跃自动停用（连续 N 天未登录/未使用 → 停用，保密管理员可恢复）。
升级兼容：登记功能上线前签发的旧 token 免登记校验（_FEATURE_TS 分界，不踢升级时在线的用户）。
"""
import asyncio
import datetime as dt
import hashlib
import time

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from . import config as cfg
from .config import JWT_SECRET, JWT_TTL_MIN
from .db import LoginSession, User, async_session

bearer = HTTPBearer(auto_error=False)

# 管理员重置口令后的账号状态（users.status 是 varchar(16) 的自由字符串——不加列、不改表）。reset：口令正确
# 可以登录，但签发的是受限令牌，只放行改口令 / 登出 / 本人信息三个接口，其余一律 403 + 稳定代码
# PWD_MUST_CHANGE，直到本人在改口令接口换成自己的口令（security.change_pwd 把状态改回 active）。
# disabled_reset：待改密的账号被停用——保密员重新启用后仍是 reset，停用一轮不丢「必须改口令」。
RESET_STATUS = "reset"
DISABLED_RESET_STATUS = "disabled_reset"
PWD_MUST_CHANGE = "PWD_MUST_CHANGE"
_PWD_CHANGE_ALLOW = frozenset({"/api/me/password", "/api/auth/logout", "/api/me"})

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
    from .security import (check_lock, clear_fail, hash_pwd, needs_rehash, record_fail,
                           verify_pwd)
    await check_lock(username, ip)
    # D83 登录并发优化（11-14 P0-1 修法③）：凭据校验走短会话——PBKDF2（150-600ms）
    # 期间不再占池连接，200 并发登录在池 96 内波浪通过；写路径单事务收口（此前
    # 每登录 3 次 commit，是 PG fsync 串行的放大器）。
    async with async_session() as s:
        u = (await s.execute(
            select(User).where(User.username == username))).scalar_one_or_none()
        uid, pwd_hash = (u.id, u.pwd) if u else (None, None)
    if not pwd_hash:
        # 防时序侧信道：用户不存在也跑一次同代价的 PBKDF2，无法按耗时枚举用户名
        if not _DUMMY_PWD_HASH:
            _DUMMY_PWD_HASH.append(await asyncio.to_thread(
                hash_pwd, "dummy-timing-equalizer"))
        await asyncio.to_thread(verify_pwd, password, _DUMMY_PWD_HASH[0])
        await record_fail(username, ip, ua, "unknown_user")
        raise HTTPException(401, "用户名或密码错误")
    if not await asyncio.to_thread(verify_pwd, password, pwd_hash):
        await record_fail(username, ip, ua, "wrong_password")
        raise HTTPException(401, "用户名或密码错误")
    # 旧强度的哈希升到当前迭代数。同样放在会话之外算（不占池连接，同上）；只换哈希、
    # 不动 pwd_changed_at——那是旧会话的吊销时间界，重哈希不是改密，在线会话不受影响。
    new_hash = (await asyncio.to_thread(hash_pwd, password)
                if needs_rehash(pwd_hash) else "")
    async with async_session() as s:
        u = await s.get(User, uid)
        if not u:
            raise HTTPException(401, "用户名或密码错误")
        # 管理员重置口令后的账号：口令正确可以登录，但只拿到受限令牌（见 current_user）
        must_change = u.status == RESET_STATUS
        if u.status != "active" and not must_change:
            raise HTTPException(403, "账号已停用（如因长期未使用被自动停用，请联系保密管理员恢复）")
        if new_hash:
            u.pwd = new_hash
        await clear_fail(username, ip)
        now = int(time.time())
        now_ms = int(time.time() * 1000)
        # D47b 不活跃自动停用：验密通过后才判（不向未验密者泄露账号状态）
        # D59：策略经 session_policy() 按请求读库（多 worker 一致），不再读进程内存全局
        pol = await session_policy()
        idle = int(pol.get("inactive_days", 0) or 0)
        if idle and u.last_active and now_ms - u.last_active > idle * 86400_000:
            u.status = DISABLED_RESET_STATUS if must_change else "disabled"
            u.last_active = 0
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
        if must_change:
            # 令牌自带受限标记：账号状态被别的路径改回 active 也不放宽，这只令牌到改口令或过期为止
            payload["pwd_reset"] = True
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
        # D59：顺手清理本用户 7 天前的撤销/过期登记行（每次登录插一行，不清理会无限膨胀）。
        # 年龄下限按 iat 判且须满 7 天：被顶替会话要靠保留的 revoked 行区分 401 文案
        # （「已在别处被顶替」），此前 or_ 写法只给 exp 侧加了年龄条件，撤销行即撤即删，
        # 该专属提示永远不可达。D83：并入同一事务（少一次 commit，行为不变）。
        from sqlalchemy import delete as _del, or_ as _or
        await s.execute(_del(LoginSession).where(
            LoginSession.username == u.username,
            _or(LoginSession.revoked == True,                      # noqa: E712
                LoginSession.exp < now_ms),
            LoginSession.iat < now_ms - 7 * 86400_000))
        await s.commit()
    # D57：登录/顶替入审计链（含来源 IP/UA——审计员核对登录地点的依据）。
    # D83：改 write_bg 短事务后台落链（bgtask.spawn 持引用，D75 规范）——此前同步
    # 写把调用方主事务的提交锁进链锁（audit.write 语义），200 并发登录（顶替率高，
    # 每单都带 kick 审计）被串行成 16s 墙。事件记录允许与主事务微秒级错序，链序
    # 仍由锁保证。治理类"动作+审计"原子场景不受影响（仍走 write(s)）。
    async def _login_audit():
        try:
            from .audit import write_bg
            await write_bg(u.username, "login", u.display_name or username,
                           {"ip": ip or "-", "ua": (ua or "")[:60], "kicked": kicked})
            if kicked:
                await write_bg(u.username, "session_kick", username,
                               {"kicked": kicked, "max": mx,
                                "reason": "并发上限，挤掉最旧会话"})
        except Exception:
            pass          # 兜底：审计写失败不影响登录本身（登录已生效，响应不该变 500）
    from .bgtask import spawn as _bg_spawn
    _bg_spawn(_login_audit())
    return {"token": token, "user": user_info(u), "kicked": kicked}


def user_info(u: User) -> dict:
    from .config import effective_menus, role_label
    return {"username": u.username, "display_name": u.display_name,
            "dept": u.dept, "role": u.role, "role_label": role_label(u.role),
            "menus": effective_menus(u.role),
            "pwd_must_change": u.status == RESET_STATUS}   # 前端据此直接弹「请设置新口令」


async def current_user(request: Request,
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
    # 令牌寿命上限：只验签名与 exp 时，持有签名密钥者可签发任意远期的令牌——
    # 签发与过期时间之差不得超过 会话 TTL + 5 分钟时钟余量（平台自己签发的令牌恒满足）
    _iat_s, _exp_s = int(payload.get("iat") or 0), int(payload.get("exp") or 0)
    if _iat_s <= 0 or _exp_s <= 0 or _exp_s * 1000 - _iat_s > (JWT_TTL_MIN * 60 + 300) * 1000:
        raise HTTPException(401, "登录已过期")
    async with async_session() as s:
        u = (await s.execute(
            select(User).where(User.username == payload["sub"]))
        ).scalar_one_or_none()
        if not u:
            raise HTTPException(401, "账号不存在")
        if u.status != "active" and u.status != RESET_STATUS:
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
            # 不在登记表的令牌一律失效。此前的升级兼容分支（签发早于进程启动即放行）
            # 是个后门：配合签名密钥泄露即可伪造任意账号令牌，登记表形同虚设
            raise HTTPException(401, "会话已失效，请重新登录")
        if sess.revoked:
            raise HTTPException(401, "登录已在别处被顶替（并发会话上限），请重新登录")
        # 受限令牌（管理员重置口令后）：账号仍在 reset，或令牌签发时带着 pwd_reset 标记——
        # 只放行改口令 / 登出 / 本人信息，其余接口一律 403，detail 带稳定代码 PWD_MUST_CHANGE
        if ((u.status == RESET_STATUS or payload.get("pwd_reset"))
                and request.url.path not in _PWD_CHANGE_ALLOW):
            raise HTTPException(403, {"code": PWD_MUST_CHANGE,
                                      "msg": "管理员已重置了您的口令，请先设置新口令"})
        # D47b 不活跃停用（带 token 的静默挂机也覆盖）：活跃节流刷新（≥1h 才写库）
        idle = int((await session_policy()).get("inactive_days", 0) or 0)
        if idle and u.last_active and now_ms - u.last_active > idle * 86400_000:
            u.status = DISABLED_RESET_STATUS if u.status == RESET_STATUS else "disabled"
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


def require_menu(*keys: str):
    """受控菜单闸门：菜单开关不能只是前端隐藏。保密员在「角色与权限」里关掉的模块，
    其接口必须同样拒绝（此前 bid / memory / agenttasks 等只挂登录校验——藏入口不拦
    请求＝假权限）。与 codelab / research / gen 既有闸门同口径：任一 key 在本角色菜单内即放行。"""
    async def dep(u: User = Depends(current_user)) -> User:
        from .config import effective_menus
        menus = effective_menus(u.role)
        if not any(k in menus for k in keys):
            raise HTTPException(403, "未开通该功能菜单，请联系保密管理员在角色与权限中开放")
        return u
    return dep


async def revoke_token(token: str, by: str = "logout") -> bool:
    """登出：吊销当前令牌的会话登记并入审计链。返回是否确有会话被吊销
    （令牌无效/已吊销按幂等处理返回 False）。此前退出登录只清前端本地存储——
    令牌在到期前（最长 60 分钟）仍然有效，登出动作也不入审计。"""
    async with async_session() as s:
        sess = (await s.execute(
            select(LoginSession).where(
                LoginSession.token_hash == _thash(token)))).scalar_one_or_none()
        if not sess or sess.revoked:
            return False
        sess.revoked, sess.revoked_by = True, by
        username = sess.username
        await s.commit()

    async def _aud():
        try:
            from .audit import write_bg
            await write_bg(username, "logout", username, {"by": by})
        except Exception:
            pass          # 审计写失败不阻断登出（登记行已吊销）
    from .bgtask import spawn
    spawn(_aud())
    return True
