"""审计查询、过滤、导出与哈希链校验（审计员专用；审计员自身操作同样入链）。"""
import datetime as dt
import io
import json

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy import desc, select

from ..auth import require_role
from ..audit import verify_chain, write
from ..db import AuditLog, async_session

router = APIRouter(prefix="/api", tags=["audit"])


def _filtered(username: str, action: str, days: int):
    q = select(AuditLog).order_by(desc(AuditLog.id))
    if username:
        q = q.where(AuditLog.user == username.strip())
    if action:
        q = q.where(AuditLog.action == action.strip())
    if days and days > 0:
        since = (dt.datetime.now() - dt.timedelta(days=days)
                 ).strftime("%Y-%m-%d %H:%M:%S")
        q = q.where(AuditLog.ts >= since)
    return q


@router.get("/audit/logs")
async def logs(limit: int = 100, username: str = "", action: str = "",
               days: int = 0, u=Depends(require_role("audit"))):
    limit = max(1, min(limit, 1000))   # 负数会被 SQLite 当作无上限，夹紧到 1-1000
    async with async_session() as s:
        rows = (await s.execute(
            _filtered(username, action, days).limit(limit))
        ).scalars().all()
        await write(s, u.username, "audit_query",
                    f"limit={limit} user={username or '-'} action={action or '-'} days={days or '全部'}")
        await s.commit()
        return [{"id": r.id, "ts": r.ts, "user": r.user, "action": r.action,
                 "object": r.object, "detail": r.detail,
                 "hash": r.hash[:12] + "…"} for r in rows]


@router.get("/audit/export")
async def export_logs(username: str = "", action: str = "", days: int = 0,
                      u=Depends(require_role("audit"))):
    """审计日志导出 CSV（UTF-8 BOM，Excel 直接打开；导出行为本身入链）。"""
    async with async_session() as s:
        rows = (await s.execute(
            _filtered(username, action, days).limit(10000))).scalars().all()
        await write(s, u.username, "audit_export",
                    f"{len(rows)} 条 user={username or '-'} action={action or '-'} days={days or '全部'}")
        await s.commit()
    def _csv(v: str) -> str:
        """CSV 注入防护：去换行/制表符；= + - @ 开头的公式串加 ' 前缀中和。"""
        s = str(v or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")
        if s[:1] in ("=", "+", "-", "@"):
            s = "'" + s
        return s.replace(",", "，")

    buf = io.StringIO()
    buf.write("\ufeffid,时间,账号,动作,对象,附加信息,哈希\n")
    for r in rows:
        detail = r.detail if isinstance(r.detail, str) else json.dumps(
            r.detail, ensure_ascii=False) if r.detail else ""
        vals = [str(r.id), _csv(r.ts), _csv(r.user), _csv(r.action),
                _csv(r.object), _csv(detail), r.hash]
        buf.write(",".join(vals) + "\n")
    name = "audit-logs-%s.csv" % dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % name})


@router.get("/audit/verify")
async def verify(u=Depends(require_role("audit"))):
    """哈希链校验：{ok, checked, signed_from, first_bad_id, first_bad_reason, total, broken}。
    链被改 / 被删 / 被插、或签名起点标记不可信时，first_bad_* 指到第一条坏记录；
    total / broken 是旧字段，保留给既有调用方。"""
    async with async_session() as s:
        res = await verify_chain(s)
        bad = "" if res["ok"] else f" first_bad=#{res['first_bad_id']}"
        await write(s, u.username, "audit_verify", f"ok={res['ok']} total={res['total']}{bad}")
        await s.commit()
        return res
