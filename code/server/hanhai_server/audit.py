"""审计：只增 + 哈希链（防并发分叉：全局锁串行写；ts 含日期并纳入 hash，防改时间）。"""
import asyncio
import datetime as dt
import hashlib

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import AuditLog

# 全局写锁：SELECT 末条 → 算 hash → INSERT 必须原子化，否则并发下链分叉
_wlock = asyncio.Lock()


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
    会取到相同 prev_hash 导致链分叉（SQLite 各连接互不可见未提交数据）。"""
    async with _wlock:
        last = (await s.execute(
            select(AuditLog).order_by(desc(AuditLog.id)).limit(1))).scalar_one_or_none()
        prev = last.hash if last else ""
        ts = _now()
        s.add(AuditLog(ts=ts, user=user, action=action, object=obj,
                       detail=detail or {}, prev_hash=prev,
                       hash=_hash(prev, _payload(user, action, obj,
                                                 detail or {}, ts))))
        await s.commit()  # 调用方随后的 commit 为空操作，无害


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
