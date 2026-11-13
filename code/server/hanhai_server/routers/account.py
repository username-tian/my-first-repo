"""开户申请：登录页自助提交申请单 → 安全保密管理员（sec）审批开通。

涉密惯例不开放自助注册：申请单只是把“找管理员开号”流程线上化、留痕化。
公开端点仅此一个，带简单 IP 限流（单 worker 部署下进程内计数即可）。
"""
import collections
import datetime as dt
import re
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from ..auth import require_role
from ..audit import write
from ..db import AccountRequest, Notification, User, async_session

router = APIRouter(prefix="/api", tags=["account"])

_REQ_WINDOW_SEC, _REQ_MAX = 3600, 5          # 每 IP 每小时最多 5 单
_req_log: dict[str, collections.deque] = {}


def _rate_ok(ip: str) -> bool:
    q = _req_log.setdefault(ip, collections.deque())
    now = time.time()
    while q and now - q[0] > _REQ_WINDOW_SEC:
        q.popleft()
    if len(q) >= _REQ_MAX:
        return False
    q.append(now)
    return True


class ApplyIn(BaseModel):
    username: str
    display_name: str
    dept: str = ""
    reason: str = ""


@router.post("/account-requests")
async def apply(b: ApplyIn, request: Request):
    if not _rate_ok(request.client.host if request.client else "?"):
        raise HTTPException(429, "申请过于频繁，请稍后再试或联系保密办")
    username = b.username.strip()
    if not re.fullmatch(r"[a-zA-Z0-9_]{3,32}", username):
        raise HTTPException(400, "用户名须为 3-32 位字母/数字/下划线")
    if not b.display_name.strip() or len(b.reason.strip()) > 200:
        raise HTTPException(400, "姓名必填，申请说明不超过 200 字")
    async with async_session() as s:
        u = (await s.execute(
            select(User).where(User.username == username))).scalar_one_or_none()
        if u:
            raise HTTPException(400, "该用户名已是正式账号，请更换")
        dup = (await s.execute(
            select(AccountRequest).where(AccountRequest.username == username,
                                         AccountRequest.status == "pending"))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "该用户名已有待审批的申请")
        s.add(AccountRequest(username=username, display_name=b.display_name.strip(),
                             dept=b.dept.strip()[:64], reason=b.reason.strip()[:200],
                             ts=dt.datetime.now().strftime("%m-%d %H:%M")))
        await write(s, username, "account_request",
                    f"{b.display_name.strip()} {b.dept.strip()[:24]}")
        await s.commit()
        return {"ok": True, "msg": "申请已提交，请等待保密办审批后开通"}


@router.get("/account-requests")
async def list_reqs(u=Depends(require_role("sec"))):
    async with async_session() as s:
        rows = (await s.execute(
            select(AccountRequest).order_by(AccountRequest.id.desc()).limit(50))).scalars().all()
        return [{"id": r.id, "username": r.username, "display_name": r.display_name,
                 "dept": r.dept, "reason": r.reason, "status": r.status,
                 "handled_by": r.handled_by, "ts": r.ts} for r in rows]


class VerdictIn(BaseModel):
    approve: bool
    role: str = "user"          # 开通角色（仅业务岗）
    password: str = ""          # 通过时必填初始密码
    note: str = ""


@router.post("/account-requests/{rid}/verdict")
async def verdict(rid: int, b: VerdictIn, u=Depends(require_role("sec"))):
    async with async_session() as s:
        r = await s.get(AccountRequest, rid)
        if not r or r.status != "pending":
            raise HTTPException(404, "申请不存在或已处理")
        if b.approve:
            from .. import config as cfg
            from ..security import hash_pwd
            if b.role not in ("user", "data", "scene") and b.role not in cfg.CUSTOM_ROLES:
                raise HTTPException(400, "自助开通仅限业务岗位（sys/sec 请走管理员建户）")
            if len(b.password) < 8 or not any(c.isdigit() for c in b.password):
                raise HTTPException(400, "初始密码至少 8 位且含数字")
            exists = (await s.execute(
                select(User).where(User.username == r.username))).scalar_one_or_none()
            if exists:
                raise HTTPException(400, "该用户名已被占用（可能与直建账号冲突）")
            s.add(User(username=r.username, display_name=r.display_name,
                       dept=r.dept, role=b.role,
                       pwd=hash_pwd(b.password)))
            r.status, r.handled_by = "approved", u.username
            r.handled_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            await write(s, u.username, "account_approve",
                        f"{r.username} role={b.role}")
        else:
            r.status, r.handled_by = "rejected", u.username
            r.handled_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            await write(s, u.username, "account_reject",
                        f"{r.username} {b.note.strip()[:48]}")
        await s.commit()
        return {"ok": True, "status": r.status}
