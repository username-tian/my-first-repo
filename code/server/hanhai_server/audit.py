"""审计：只增 + 哈希链（防并发分叉：全局锁串行写；ts 含日期并纳入 hash，防改时间）。
B1（D99）：PG 下叠加 pg_advisory_xact_lock——多实例部署时链头读取与插入跨进程串行
（xact 锁随事务提交自动释放；SQLite 单实例仍靠进程内 _wlock）。"""
import asyncio
import datetime as dt
import hashlib

from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .db import AuditLog, IS_PG

# 全局写锁：SELECT 末条 → 算 hash → INSERT 必须原子化，否则并发下链分叉
_wlock = asyncio.Lock()

_B1_KEY = 97001      # B1 审计链 advisory 锁键（pg_advisory_xact_lock）


def _hash(prev: str, payload: str) -> str:
    return hashlib.sha256((prev + payload).encode()).hexdigest()


def _now() -> str:
    """审计时间戳：必须含日期（保密测评要求），格式固定参与 hash。"""
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _payload(user: str, action: str, obj: str, detail: dict, ts: str) -> str:
    return f"{ts}|{user}|{action}|{obj}|{detail or {}}"


async def write(s: AsyncSession, user: str, action: str, obj: str,
                detail: dict | None = None) -> None:
    """写一条审计记录并提交。commit 必须在锁内——否则下一个写者看不到未提交行，
    会取到相同 prev_hash 导致链分叉（SQLite 各连接互不可见未提交数据）。

    注意：锁段＝调用方**整个事务**的提交（含调用方在 s 上的其他写入）。治理类
    动作（审批/授权/密级变更）需要这种"动作+审计"同事务原子性，用本函数；
    高频事件（登录/顶替/计量类）请用 write_bg——独立短事务，锁段只剩本条审计
    行的提交（D83：登录风暴 200 并发被主事务提交串行在链锁上，实测 16s 墙）。"""
    async with _wlock:
        if IS_PG:      # B1（D99）：跨实例链锁——锁段=本事务提交
            await s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _B1_KEY})
        last = (await s.execute(
            select(AuditLog).order_by(desc(AuditLog.id)).limit(1))).scalar_one_or_none()
        prev = last.hash if last else ""
        ts = _now()
        s.add(AuditLog(ts=ts, user=user, action=action, object=obj,
                       detail=detail or {}, prev_hash=prev,
                       hash=_hash(prev, _payload(user, action, obj,
                                                 detail or {}, ts))))
        await s.commit()  # 调用方随后的 commit 为空操作，无害


async def write_bg(user: str, action: str, obj: str,
                   detail: dict | None = None) -> None:
    """高频事件审计：独立短事务落链（锁段≈单行 commit，PG 实测 ~1ms）。
    链序与持久性与 write() 完全一致；代价是不与调用方事务原子（事件记录允许
    微秒级先行/后行，ts 参与哈希保序可验）。"""
    from .db import async_session
    async with _wlock:
        async with async_session() as sa:
            if IS_PG:  # B1（D99）：跨实例链锁（与 write() 同键同语义）
                await sa.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _B1_KEY})
            last = (await sa.execute(
                select(AuditLog).order_by(desc(AuditLog.id)).limit(1))).scalar_one_or_none()
            prev = last.hash if last else ""
            ts = _now()
            sa.add(AuditLog(ts=ts, user=user, action=action, object=obj,
                            detail=detail or {}, prev_hash=prev,
                            hash=_hash(prev, _payload(user, action, obj,
                                                      detail or {}, ts))))
            await sa.commit()


async def verify_chain(s: AsyncSession) -> dict:
    rows = (await s.execute(
        select(AuditLog).order_by(AuditLog.id))).scalars().all()
    prev, broken = "", 0
    for r in rows:
        payload = _payload(r.user, r.action, r.object, r.detail or {}, r.ts)
        if r.prev_hash != prev or r.hash != _hash(prev, payload):
            broken += 1          # 断链 = 删除/乱序，或内容/时间被改但哈希未重算
        prev = r.hash
    return {"total": len(rows), "broken": broken, "ok": broken == 0}
