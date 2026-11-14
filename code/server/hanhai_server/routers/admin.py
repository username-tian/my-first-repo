import re
"""治理面 API：审批 / 用户管理 / 组织与团队（DAP 式：建组·归属人·成员·库授权）/ 角色权限矩阵 / 通知。"""
import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from ..auth import current_user, require_role
from ..audit import write
from ..config import ROLE_LABELS, ROLE_MENUS
from ..db import (Approval, KbGrant, KbSpace, Notification, Team, TeamMember,
                  User, async_session)

router = APIRouter(prefix="/api", tags=["gov"])


def _now() -> str:
    return dt.datetime.now().strftime("%m-%d %H:%M")


# ---------- 组织与团队 ----------
# 规则（贴 DAP 形态 + 三员约束）：建组/解散/换归属人仅 sec；组长（归属人）可自行增减本组成员；
# 组长不是账号角色而是团队的归属关系，权力随归属人字段流转。
@router.get("/org/teams")
async def teams(u=Depends(require_role("sec", "user", "data", "scene"))):
    async with async_session() as s:
        rows = (await s.execute(select(Team))).scalars().all()
        grants = (await s.execute(
            select(KbGrant, KbSpace).join(KbSpace, KbGrant.kb_id == KbSpace.id))).all()
        per_team: dict[int, list] = {}
        for g, kb in grants:
            per_team.setdefault(g.team_id, []).append(
                {"kb_id": kb.id, "kb_name": kb.name, "can_edit": g.can_edit})
        out = []
        for t in rows:
            mems = (await s.execute(
                select(TeamMember).where(TeamMember.team_id == t.id))).scalars().all()
            out.append({"id": t.id, "name": t.name, "owner": t.owner,
                        "note": t.note,
                        "members": [m.username for m in mems],
                        "grants": per_team.get(t.id, [])})
        return out


class TeamCreate(BaseModel):
    name: str
    owner: str
    note: str = ""


async def _active_user(s, username: str) -> User:
    r = (await s.execute(
        select(User).where(User.username == username))).scalar_one_or_none()
    if not r or r.status != "active":
        raise HTTPException(404, f"用户 {username} 不存在或已停用")
    return r


@router.post("/org/teams")
async def team_create(b: TeamCreate, u=Depends(require_role("sec"))):
    name = b.name.strip()
    if not (2 <= len(name) <= 36):
        raise HTTPException(400, "团队名称须为 2-36 字")
    async with async_session() as s:
        await _active_user(s, b.owner.strip())
        dup = (await s.execute(
            select(Team).where(Team.name == name).limit(1))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "团队名称已存在")
        t = Team(name=name, owner=b.owner.strip(), note=b.note.strip()[:128])
        s.add(t)
        await write(s, u.username, "team_create", f"{name}（组长 {t.owner}）")
        await s.commit()
        return {"id": t.id, "name": t.name}


class TeamPatch(BaseModel):
    name: str | None = None
    owner: str | None = None
    note: str | None = None


@router.put("/org/teams/{team_id}")
async def team_patch(team_id: int, b: TeamPatch, u=Depends(require_role("sec"))):
    async with async_session() as s:
        t = await s.get(Team, team_id)
        if not t:
            raise HTTPException(404, "团队不存在")
        old_owner = t.owner
        if b.name is not None:
            name = b.name.strip()
            if not (2 <= len(name) <= 36):
                raise HTTPException(400, "团队名称须为 2-36 字")
            t.name = name
        if b.owner is not None and b.owner.strip() != t.owner:
            await _active_user(s, b.owner.strip())
            t.owner = b.owner.strip()          # 换组长 = 改归属人，账号本身不动
        if b.note is not None:
            t.note = b.note.strip()[:128]
        await write(s, u.username, "team_update",
                    f"{t.name}（组长 {old_owner}→{t.owner}）")
        await s.commit()
        return {"ok": True}


@router.delete("/org/teams/{team_id}")
async def team_delete(team_id: int, u=Depends(require_role("sec"))):
    """解散团队：成员与库授权一并回收；发布到该组的库转回私有并通知库主。"""
    async with async_session() as s:
        t = await s.get(Team, team_id)
        if not t:
            raise HTTPException(404, "团队不存在")
        for m in (await s.execute(
                select(TeamMember).where(TeamMember.team_id == team_id))).scalars().all():
            await s.delete(m)
        for g in (await s.execute(
                select(KbGrant).where(KbGrant.team_id == team_id))).scalars().all():
            await s.delete(g)
        for kb in (await s.execute(
                select(KbSpace).where(KbSpace.org_id == team_id))).scalars().all():
            kb.org_id, kb.pub_status = 0, "private"
            if kb.owner:
                s.add(Notification(username=kb.owner, title="所在团队已解散",
                                   body=f"「{kb.name}」的组内发布已收回，库转回私有", ts=_now()))
        await s.flush()
        await s.delete(t)
        await write(s, u.username, "team_delete", t.name)
        await s.commit()
        return {"ok": True}


class MembersIn(BaseModel):
    usernames: list[str]


async def _team_manageable(s, team_id: int, u: User) -> Team:
    """成员管理权：sec 或该团队归属人（组长自行增减本组成员）。"""
    t = await s.get(Team, team_id)
    if not t:
        raise HTTPException(404, "团队不存在")
    if u.role != "sec" and u.username != t.owner:
        raise HTTPException(403, "仅保密管理员或本团队组长可管理成员")
    return t


@router.post("/org/teams/{team_id}/members")
async def members_add(team_id: int, b: MembersIn, u=Depends(current_user)):
    async with async_session() as s:
        t = await _team_manageable(s, team_id, u)
        have = {m.username for m in (await s.execute(
            select(TeamMember).where(TeamMember.team_id == team_id))).scalars().all()}
        added = []
        for name in dict.fromkeys(x.strip() for x in b.usernames if x.strip()):
            if name in have:
                continue
            await _active_user(s, name)
            s.add(TeamMember(team_id=team_id, username=name))
            added.append(name)
        if added:
            await write(s, u.username, "team_member_add",
                        f"{t.name} +{','.join(added)}")
            await s.commit()
        return {"ok": True, "added": added}


@router.delete("/org/teams/{team_id}/members/{username}")
async def members_del(team_id: int, username: str, u=Depends(current_user)):
    async with async_session() as s:
        t = await _team_manageable(s, team_id, u)
        m = (await s.execute(
            select(TeamMember).where(TeamMember.team_id == team_id,
                                     TeamMember.username == username)
            .limit(1))).scalar_one_or_none()
        if not m:
            raise HTTPException(404, "该成员不在团队中")
        await s.delete(m)
        await write(s, u.username, "team_member_del", f"{t.name} -{username}")
        await s.commit()
        return {"ok": True}


# ---------- 知识库 → 团队授权（DAP：使用/编辑两维度；sec 直接授权，授权即监督）----------
class GrantIn(BaseModel):
    kb_id: int
    team_id: int
    can_edit: bool = False


@router.post("/org/kb-grants")
async def grant_add(b: GrantIn, u=Depends(require_role("sec"))):
    async with async_session() as s:
        kb = await s.get(KbSpace, b.kb_id)
        t = await s.get(Team, b.team_id)
        if not kb or not t:
            raise HTTPException(404, "知识库或团队不存在")
        dup = (await s.execute(
            select(KbGrant).where(KbGrant.kb_id == b.kb_id,
                                  KbGrant.team_id == b.team_id).limit(1))).scalar_one_or_none()
        if dup:
            dup.can_edit = b.can_edit      # 重复授权 = 调整维度
        else:
            s.add(KbGrant(kb_id=b.kb_id, team_id=b.team_id, can_edit=b.can_edit,
                          granted_by=u.username, ts=_now()))
        await write(s, u.username, "kb_grant",
                    f"「{kb.name}」{'可维护' if b.can_edit else '可使用'} → {t.name}")
        await s.commit()
        return {"ok": True}


@router.delete("/org/kb-grants")
async def grant_del(kb_id: int, team_id: int, u=Depends(require_role("sec"))):
    async with async_session() as s:
        g = (await s.execute(
            select(KbGrant).where(KbGrant.kb_id == kb_id,
                                  KbGrant.team_id == team_id).limit(1))).scalar_one_or_none()
        if not g:
            raise HTTPException(404, "授权记录不存在")
        kb = await s.get(KbSpace, kb_id)
        t = await s.get(Team, team_id)
        await s.delete(g)
        await write(s, u.username, "kb_grant_revoke",
                    f"「{kb.name if kb else kb_id}」授权收回 · {t.name if t else team_id}")
        await s.commit()
        return {"ok": True}


# ---------- 审批中心（双审：组织发布 stage1=组长内容审 → stage2=sec 保密审）----------
def _actionable(a: Approval, u: User) -> bool:
    """该审批单当前是否轮到 u 处理：指定用户 / 指定角色 / 旧数据默认 sec。"""
    if a.assignee and a.assignee.startswith("role:"):
        return u.role == a.assignee[5:]
    if a.assignee:
        return a.assignee == u.username
    return u.role == "sec"


@router.get("/approvals")
async def list_approvals(u=Depends(current_user)):
    async with async_session() as s:
        rows = (await s.execute(
            select(Approval).where(Approval.status == "pending"))).scalars().all()
        out = []
        for r in rows:
            if not _actionable(r, u):
                continue
            st = r.stage or 1
            if r.kind in ("kbspace_pub", "agent_pub"):
                label = {1: "内容审", 2: "保密审"}.get(st, "审批")
            else:
                label = "审批"
            out.append({"id": r.id, "kind": r.kind, "obj": r.obj,
                        "applicant": r.applicant, "note": r.note, "ts": r.ts,
                        "stage": st, "assignee": r.assignee,
                        "stage_label": label})
        return out


class Verdict(BaseModel):
    id: int
    approve: bool
    note: str = ""


@router.post("/approvals/verdict")
async def verdict(v: Verdict, u=Depends(current_user)):
    import datetime as dt
    from ..db import Agent, KbSpace
    async with async_session() as s:
        a = await s.get(Approval, v.id)
        if not a or a.status != "pending":
            raise HTTPException(404, "审批不存在或已处理")
        if not _actionable(a, u):
            raise HTTPException(403, "该审批不在您的处理范围")
        if a.applicant == u.username:
            raise HTTPException(403, "不得自审自批")
        # 发布类审批（知识库 / 技能助手），同一状态机
        ent = None
        if a.kind in ("kbspace_pub", "agent_pub"):
            ent_id, org_id, target = 0, 0, ""
            for kv in (a.note or "").split(";"):
                if kv.startswith("kb_id=") or kv.startswith("agent_id="):
                    ent_id = int(kv.split("=", 1)[1] or 0)
                elif kv.startswith("org_id="):
                    org_id = int(kv[7:] or 0)
                elif kv.startswith("target="):
                    target = kv[7:]
            if ent_id:
                cls = KbSpace if a.kind == "kbspace_pub" else Agent
                ent = await s.get(cls, ent_id)
        a.status = "approved" if v.approve else "rejected"
        now = dt.datetime.now().strftime("%m-%d %H:%M")
        prefix = "kb_publish" if a.kind == "kbspace_pub" else "agent_publish"
        if (v.approve and ent is not None and (a.stage or 1) == 1
                and a.assignee and not a.assignee.startswith("role:")):
            # 组长内容审通过 → 生成 stage2 保密审（sec）
            s.add(Approval(kind=a.kind, obj=a.obj, applicant=a.applicant,
                           note=a.note, ts=now, stage=2, assignee="role:sec"))
            ent.pub_status = "pending_sec"
            await write(s, u.username, f"{prefix}_leader", f"{a.obj} 内容审通过")
            s.add(Notification(username=a.applicant, title="发布内容审通过",
                               body=f"{a.obj} 组长审通过，进入保密审", ts=now))
        elif ent is not None:
            if v.approve:
                ent.pub_status = "published"
                if a.kind == "kbspace_pub" and ";target=global" in (a.note or ""):
                    ent.scope = "global"              # 全局公开
                else:
                    ent.org_id = org_id               # 组织内可见（agent 全局时 org_id=0）
                await write(s, u.username, f"{prefix}_sec",
                            f"{a.obj} 保密审通过 · 已发布")
                s.add(Notification(username=a.applicant, title="发布通过",
                                   body=f"{a.obj} 双审通过，现已可见", ts=now))
            else:
                ent.pub_status = "rejected"
                # 审计动作按实际环节命名：stage1 组长驳回 = _leader（此前误标 _sec，
                # 审计口径上把组长内容审记成了保密审）
                leader_reject = ((a.stage or 1) == 1 and a.assignee
                                 and not a.assignee.startswith("role:"))
                await write(s, u.username,
                            f"{prefix}_leader" if leader_reject else f"{prefix}_sec",
                            f"{a.obj} {'内容审驳回' if leader_reject else '保密审驳回'}")
                s.add(Notification(username=a.applicant, title="发布申请被驳回",
                                   body=f"{a.obj} {v.note.strip()[:60]}", ts=now))
        elif a.kind == "account":
            # 开户申请（account.py 处理主体流程，此处仅兜底旧数据）
            await write(s, u.username, "approval", f"{a.obj} -> {a.status}")
        else:
            await write(s, u.username, "approval", f"{a.obj} -> {a.status}")
        await s.commit()
        return {"ok": True, "status": a.status}


# ---------- 用户管理 ----------
@router.get("/admin/users")
async def users(u=Depends(require_role("sec"))):
    async with async_session() as s:
        rows = (await s.execute(select(User))).scalars().all()
        return [{"username": r.username, "display_name": r.display_name,
                 "dept": r.dept, "role": r.role,
                 "role_label": cfg.role_label(r.role),   # 自定义角色不在 ROLE_LABELS 里
                 "status": r.status} for r in rows]


class UserPatch(BaseModel):
    username: str
    active: bool | None = None
    role: str | None = None


@router.post("/admin/users/patch")
async def user_patch(p: UserPatch, u=Depends(require_role("sec"))):
    if p.username == u.username:
        raise HTTPException(403, "不能修改自己的状态/角色")
    if p.role is not None and p.role not in (
            "user", "data", "scene", "sec", "audit", "sys", *cfg.CUSTOM_ROLES):
        raise HTTPException(400, "角色取值非法")
    async with async_session() as s:
        r = (await s.execute(
            select(User).where(User.username == p.username))).scalar_one_or_none()
        if not r:
            raise HTTPException(404, "用户不存在")
        old_role = r.role
        if p.role is not None and p.role != r.role:
            r.role = p.role
            await write(s, u.username, "role_change",
                        f"{r.username} {old_role}->{r.role}")
        if p.active is not None:
            r.status = "active" if p.active else "disabled"
            await write(s, u.username, "account_disable" if not p.active else "account_enable",
                        r.username)
        await s.commit()
        return {"ok": True, "status": r.status}


# ---------- 用户生命周期：创建 / 删除 / 重置密码 ----------
class UserCreate(BaseModel):
    username: str
    display_name: str
    dept: str = ""
    role: str
    password: str


@router.post("/admin/users")
async def user_create(p: UserCreate, u=Depends(require_role("sec"))):
    import re
    from ..security import hash_pwd
    if not re.fullmatch(r"[a-zA-Z0-9_]{3,32}", p.username or ""):
        raise HTTPException(400, "用户名须为 3-32 位字母/数字/下划线")
    if p.role not in ("user", "data", "scene", "sec", "audit", "sys",
                      *cfg.CUSTOM_ROLES):
        raise HTTPException(400, "角色取值非法")
    if len(p.password) < 8 or not any(c.isdigit() for c in p.password):
        raise HTTPException(400, "初始密码至少 8 位且含数字")
    if p.username == u.username:
        raise HTTPException(403, "不能创建与自己同名的账号")
    async with async_session() as s:
        exists = (await s.execute(
            select(User).where(User.username == p.username))).scalar_one_or_none()
        if exists:
            raise HTTPException(400, "用户名已存在")
        s.add(User(username=p.username, display_name=p.display_name or p.username,
                   dept=p.dept, role=p.role,
                   pwd=hash_pwd(p.password)))
        await write(s, u.username, "account_create",
                    f"{p.username} role={p.role}")
        await s.commit()
        return {"ok": True, "username": p.username}


@router.delete("/admin/users/{username}")
async def user_delete(username: str, u=Depends(require_role("sec"))):
    """删号即回收（涉密惯例：人员离岗，其名下内容与授权同步回收；审计日志永久保留）。"""
    import os as _os
    if username == u.username:
        raise HTTPException(403, "不能删除自己")
    async with async_session() as s:
        r = (await s.execute(
            select(User).where(User.username == username))).scalar_one_or_none()
        if not r:
            raise HTTPException(404, "用户不存在")
        # 组长守卫：名下有团队先换归属人，防死归属人（发布审批/成员管理失去落点）
        owned = (await s.execute(
            select(Team).where(Team.owner == username))).scalars().all()
        if owned:
            names = "、".join(t.name for t in owned[:3])
            raise HTTPException(400, f"该用户是团队「{names}」的归属人（组长），请先在组织与团队页更换归属人")
        from ..db import (AccountRequest, Agent, AgentShare, Conversation,
                          FileUpload, Friendship, KbShare, Message)
        from ..db import Chunk, Document
        # 1) 名下个人库（含文档/切片/共享授权）整体回收
        kbs = (await s.execute(
            select(KbSpace).where(KbSpace.owner == username))).scalars().all()
        for kb in kbs:
            docs = (await s.execute(
                select(Document).where(Document.kb_id == kb.id))).scalars().all()
            for d in docs:
                for ch in (await s.execute(
                        select(Chunk).where(Chunk.doc_id == d.id))).scalars().all():
                    await s.delete(ch)
                await s.delete(d)
            for sh in (await s.execute(
                    select(KbShare).where(KbShare.kb_id == kb.id))).scalars().all():
                await s.delete(sh)
            await s.flush()      # 子表（chunks/documents/shares）先落库删除
            await s.delete(kb)   # 再删父对象，防 flush 按表名排序颠倒导致 FK 违反
        # 2) 名下自建技能/助手（含共享授权）
        for a in (await s.execute(
                select(Agent).where(Agent.owner == username))).scalars().all():
            for sh in (await s.execute(
                    select(AgentShare).where(AgentShare.agent_id == a.id))).scalars().all():
                await s.delete(sh)
            await s.flush()      # agent_shares 先于 agents 落库
            await s.delete(a)
        # 3) 好友关系与其发起/接收的共享授权
        for f in (await s.execute(
                select(Friendship).where((Friendship.requester == username) |
                                         (Friendship.addressee == username)))).scalars().all():
            await s.delete(f)
        for sh in (await s.execute(
                select(KbShare).where(KbShare.to_user == username))).scalars().all():
            await s.delete(sh)
        # 4) 死单兜底：待审单的申请人/指派审批人是本人 → 改派保密员处理，防永久锁死
        for ap in (await s.execute(
                select(Approval).where(Approval.status == "pending",
                                       (Approval.applicant == username) |
                                       (Approval.assignee == username)))).scalars().all():
            ap.assignee = "role:sec"
        # 5) 会话/消息/附件/通知/待处理开户申请/登录失败计数
        for cv in (await s.execute(
                select(Conversation).where(Conversation.username == username))).scalars().all():
            for m in (await s.execute(
                    select(Message).where(Message.conv_id == cv.id))).scalars().all():
                await s.delete(m)
            await s.flush()      # messages 先落库删除，再删 conversations（表名排序会颠倒）
            await s.delete(cv)
        for fu in (await s.execute(
                select(FileUpload).where(FileUpload.owner == username))).scalars().all():
            try:
                if fu.path and _os.path.isfile(fu.path):
                    _os.remove(fu.path)
            except OSError:
                pass
            await s.delete(fu)
        for n in (await s.execute(
                select(Notification).where(Notification.username == username))).scalars().all():
            await s.delete(n)
        for ar in (await s.execute(select(AccountRequest).where(
                AccountRequest.username == username,
                AccountRequest.status == "pending"))).scalars().all():
            await s.delete(ar)
        from ..db import LoginFail
        for lf in (await s.execute(
                select(LoginFail).where(LoginFail.username == username))).scalars().all():
            await s.delete(lf)
        # 6) 退出其所在团队（组长被删：组长位空缺，发布到该组的单走 sec 兜底）
        for tm in (await s.execute(
                select(TeamMember).where(TeamMember.username == username))).scalars().all():
            await s.delete(tm)
        await s.delete(r)
        await write(s, u.username, "account_delete",
                    f"{username}（名下内容与授权已回收）")
        await s.commit()
        return {"ok": True}


class PwdReset(BaseModel):
    username: str
    new_password: str


@router.post("/admin/users/reset_pwd")
async def user_reset_pwd(p: PwdReset, u=Depends(require_role("sec"))):
    from ..security import hash_pwd
    if len(p.new_password) < 8 or not any(c.isdigit() for c in p.new_password):
        raise HTTPException(400, "重置密码至少 8 位且含数字")
    async with async_session() as s:
        r = (await s.execute(
            select(User).where(User.username == p.username))).scalar_one_or_none()
        if not r:
            raise HTTPException(404, "用户不存在")
        r.pwd = hash_pwd(p.new_password)
        # 毫秒粒度（同 security.change_pwd：避免同秒签发的 token 漏吊销）
        r.pwd_changed_at = int(__import__("time").time() * 1000)  # 该用户全部旧会话即时吊销
        await write(s, u.username, "pwd_reset", p.username)
        await s.commit()
        return {"ok": True, "msg": f"已重置 {p.username} 密码，其全部旧会话已失效"}


# ---------- 角色与权限（预设矩阵；自定义角色 P2）----------
MENU_ROWS = ["dash", "chat", "kb", "assistant",
             "friends", "approval", "org", "usersec", "roleperm",
             "audit", "sysset"]
MENU_NAMES = {"dash": "工作台", "chat": "对话", "kb": "知识库",
              "assistant": "助手与技能",
              "friends": "好友", "approval": "审批中心", "org": "组织与团队",
              "usersec": "用户管理", "roleperm": "角色与权限",
              "audit": "审计中心", "sysset": "系统设置"}


async def _persist_role_settings():
    """角色/菜单配置持久化（Settings 表，重启恢复）。"""
    import json as _json
    from ..db import Setting
    async with async_session() as s:
        for key, val in (("role_menus",
                          _json.dumps(cfg.ROLE_MENU_OVERRIDES, ensure_ascii=False)),
                         ("custom_roles",
                          _json.dumps(cfg.CUSTOM_ROLES, ensure_ascii=False))):
            row = await s.get(Setting, key)
            if row:
                row.value = val
            else:
                s.add(Setting(key=key, value=val))
        await s.commit()


async def load_role_settings() -> None:
    """启动时恢复角色/菜单配置（无记录则用代码内预设）。"""
    import json as _json
    from ..db import Setting
    async with async_session() as s:
        rows = (await s.execute(select(Setting))).scalars().all()
        stored = {r.key: r.value for r in rows}
    if stored.get("role_menus"):
        # 剔除已下线页面的存量 key（如 insight），防止老配置把死菜单带回
        legal = {"dash", *cfg.ASSIGNABLE_MENUS}
        cfg.ROLE_MENU_OVERRIDES = {
            role: [m for m in menus if m in legal]
            for role, menus in _json.loads(stored["role_menus"]).items()}
    if stored.get("custom_roles"):
        cfg.CUSTOM_ROLES = _json.loads(stored["custom_roles"])
    if stored.get("session_policy"):
        # D47b 会话与账号策略：坏值不覆盖默认（防手改库把并发上限改没）
        try:
            p = _json.loads(stored["session_policy"])
            cfg.SESSION_POLICY = {"max_sessions": int(p.get("max_sessions", 1)),
                                  "inactive_days": int(p.get("inactive_days", 0))}
        except Exception:
            pass


class SessionPolicyIn(BaseModel):
    max_sessions: int = 3       # 单账号并发登录会话上限（超出挤最旧）
    inactive_days: int = 0      # 连续未活跃自动停用天数（0=关闭）


@router.get("/session/policy")
async def session_policy_get(u=Depends(require_role("sec"))):
    """会话与账号策略（D47b）：保密管理员视角——策略值 + 当前活跃会话规模。"""
    import time as _time
    from .. import config as cfg
    from ..db import LoginSession
    async with async_session() as s:
        n = (await s.execute(
            select(func.count()).select_from(LoginSession).where(
                LoginSession.revoked == False,           # noqa: E712
                LoginSession.exp > int(_time.time() * 1000)))).scalar() or 0
    return {**cfg.SESSION_POLICY, "active_sessions": n}


@router.post("/session/policy")
async def session_policy_set(b: SessionPolicyIn, u=Depends(require_role("sec"))):
    import json as _json
    from .. import config as cfg
    from ..db import Setting
    if not (1 <= b.max_sessions <= 10):
        raise HTTPException(400, "并发会话上限须在 1-10 之间")
    if b.inactive_days not in (0, 30, 60, 90, 180):
        raise HTTPException(400, "不活跃停用天数须为 0（关闭）/30/60/90/180")
    cfg.SESSION_POLICY = {"max_sessions": b.max_sessions,
                          "inactive_days": b.inactive_days}
    async with async_session() as s:
        row = await s.get(Setting, "session_policy")
        val = _json.dumps(cfg.SESSION_POLICY)
        if row:
            row.value, row.updated_by = val, u.username
        else:
            s.add(Setting(key="session_policy", value=val, updated_by=u.username))
        await write(s, u.username, "session_policy", "会话与账号策略",
                    cfg.SESSION_POLICY)
        await s.commit()
    from ..auth import invalidate_policy_cache
    invalidate_policy_cache()   # D59：提交后再失效本进程缓存——提前失效会让并发请求
    # 在新值落库前重读旧值并缓存 30s，策略"立即生效"出现静默延迟
    return {"ok": True, **cfg.SESSION_POLICY}


@router.get("/roleperm/matrix")
async def matrix(u=Depends(require_role("sec"))):
    cols = [{"key": c, "label": ROLE_LABELS[c], "custom": False}
            for c in cfg.BUSINESS_PRESET]
    cols += [{"key": k, "label": "自定义 · " + v, "custom": True}
             for k, v in cfg.CUSTOM_ROLES.items()]
    rows = [{"menu": m, "name": MENU_NAMES[m],
             "assignable": m in cfg.ASSIGNABLE_MENUS,
             "cells": {c["key"]: (m in cfg.effective_menus(c["key"]))
                       for c in cols}} for m in MENU_ROWS]
    admin = [{"key": r, "label": ROLE_LABELS[r],
              "menus": [MENU_NAMES.get(x, x) for x in ROLE_MENUS[r]]}
             for r in cfg.ADMIN_ROLES]
    return {"cols": cols, "rows": rows, "admin": admin}


class MenuCfg(BaseModel):
    role: str
    menus: list[str]


@router.post("/roleperm/menus")
async def set_menus(b: MenuCfg, u=Depends(require_role("sec"))):
    """调整业务/自定义角色的菜单（工作台恒有；管理菜单不可分配；三员锁定）。"""
    if b.role in cfg.ADMIN_ROLES:
        raise HTTPException(403, "三员边界由制度固定，不可调整")
    if b.role not in cfg.BUSINESS_PRESET and b.role not in cfg.CUSTOM_ROLES:
        raise HTTPException(404, "角色不存在")
    menus = [m for m in dict.fromkeys(b.menus) if m in cfg.ASSIGNABLE_MENUS]
    cfg.ROLE_MENU_OVERRIDES[b.role] = ["dash"] + menus
    await _persist_role_settings()
    async with async_session() as s:
        await write(s, u.username, "roleperm_menus",
                    f"{b.role} -> dash,{','.join(menus)}")
        await s.commit()
    return {"ok": True, "menus": cfg.ROLE_MENU_OVERRIDES[b.role]}


class RoleIn(BaseModel):
    key: str
    label: str


@router.post("/roleperm/roles")
async def create_role(b: RoleIn, u=Depends(require_role("sec"))):
    import re
    if not re.fullmatch(r"[a-z0-9_]{2,16}", b.key or ""):
        raise HTTPException(400, "角色标识须为 2-16 位小写字母/数字/下划线")
    if b.key in ROLE_MENUS or b.key in cfg.CUSTOM_ROLES:
        raise HTTPException(400, "角色标识已存在")
    if not (2 <= len(b.label.strip()) <= 24):
        raise HTTPException(400, "角色名称须为 2-24 字")
    cfg.CUSTOM_ROLES[b.key] = b.label.strip()
    cfg.ROLE_MENU_OVERRIDES[b.key] = ["dash"]
    await _persist_role_settings()
    async with async_session() as s:
        await write(s, u.username, "roleperm_role", f"新建 {b.key} {b.label}")
        await s.commit()
    return {"ok": True}


@router.delete("/roleperm/roles/{key}")
async def delete_role(key: str, u=Depends(require_role("sec"))):
    if key not in cfg.CUSTOM_ROLES:
        raise HTTPException(404, "仅可删除自定义角色")
    users = (await s_execute_users(key))
    if users:
        raise HTTPException(400, f"仍有 {len(users)} 个用户使用该角色：{users[:5]}")
    cfg.CUSTOM_ROLES.pop(key)
    cfg.ROLE_MENU_OVERRIDES.pop(key, None)
    await _persist_role_settings()
    async with async_session() as s:
        await write(s, u.username, "roleperm_role", f"删除 {key}")
        await s.commit()
    return {"ok": True}


async def s_execute_users(role: str) -> list:
    async with async_session() as s:
        rows = (await s.execute(
            select(User).where(User.role == role))).scalars().all()
        return [r.username for r in rows]


# ---------- LLM 配置（系统管理员 · 持久化到 Settings 表，重启不丢）----------
from .. import config as cfg


async def load_llm_settings() -> None:
    """启动时从 Settings 表恢复 LLM 配置（环境变量优先级更高：仅当库中无记录时用环境值）。"""
    import json as _json
    from ..db import Setting
    async with async_session() as s:
        rows = (await s.execute(select(Setting))).scalars().all()
        stored = {r.key: r.value for r in rows}
    if stored.get("llm_base_url"):
        cfg.LLM_BASE_URL = stored["llm_base_url"]
    entries = []
    if stored.get("llm_models_v2"):
        # 新版结构化注册表
        try:
            entries = [e for e in _json.loads(stored["llm_models_v2"])
                       if isinstance(e, dict) and e.get("name")]
        except Exception:
            entries = []
    if not entries:
        # 旧版逗号列表 → 迁移为 chat 条目；再退到环境变量
        names = ([m.strip() for m in stored["llm_models"].split(",") if m.strip()]
                 if stored.get("llm_models") else list(cfg.LLM_MODELS))
        if not names and cfg.LLM_MODEL:
            names = [cfg.LLM_MODEL]
        dft = stored.get("llm_model") or cfg.LLM_MODEL
        entries = [{"name": n, "type": "chat", "enabled": True,
                    "is_default": n == dft, "note": ""} for n in names]
    cfg.LLM_MODEL_ENTRIES = entries
    cfg.sync_llm_models_from_entries()


def _model_entries(kind: str = "chat", only_enabled: bool = True) -> list[dict]:
    return [m for m in cfg.LLM_MODEL_ENTRIES
            if m.get("type") == kind and (m.get("enabled", True) or not only_enabled)]


@router.get("/llm/config")
async def llm_config(u=Depends(require_role("sys"))):
    # 附带账号选项（仅用户名+显示名，信息最小化）供「模型使用名单」选择器
    async with async_session() as s:
        user_opts = [{"username": r.username, "display_name": r.display_name}
                     for r in (await s.execute(
                         select(User.username, User.display_name)
                         .where(User.status == "active")
                         .order_by(User.username))).all()]
    import os as _os
    key_status = {m["api_key_env"]: bool(_os.environ.get(m["api_key_env"]))
                  for m in cfg.LLM_MODEL_ENTRIES if m.get("api_key_env")}
    models = [{**m, "blocked": cfg.model_blocked_offline(m)}
              for m in cfg.LLM_MODEL_ENTRIES]
    return {"base_url": cfg.LLM_BASE_URL, "model": cfg.LLM_MODEL,
            "models": models,
            "user_options": user_opts,
            "key_status": key_status,
            "key_set": bool(cfg.LLM_API_KEY),
            "offline": not cfg.ALLOW_EXTERNAL}   # D39 离线基线：外联端点已阻断（前端提示用）


class WmIn(BaseModel):
    on: bool


@router.post("/admin/wm")
async def wm_set(b: WmIn, u=Depends(require_role("sys"))):
    """全局水印开关（D39，gap#3）：默认开；仅系统管理员可切换，写审计。"""
    from ..db import Setting
    async with async_session() as s:
        row = await s.get(Setting, "wm_on")
        if not row:
            row = Setting(key="wm_on", value="1" if b.on else "0")
            s.add(row)
        row.value = "1" if b.on else "0"
        await write(s, u.username, "wm_set", "开" if b.on else "关")
        await s.commit()
    return {"ok": True, "wm": b.on}


class ModelEntryIn(BaseModel):
    name: str
    type: str = "chat"            # D21 模型目录 8 类：见 cfg.MODEL_TYPES
    enabled: bool = True
    is_default: bool = False
    note: str = ""
    allowed_users: list[str] = []   # 使用名单（D20 按人开放）：空=全员；非空=仅名单内账号可用
    base_url: str = ""              # 专属端点（D21）：空=平台统一端点；非空=该模型独立调用（联网 API）
    api_key_env: str = ""           # 密钥环境变量名（不落库不回显，运行时 os.environ 解析）
    context_len: int = 0            # 上下文窗口（元信息，0=未知）
    max_tokens: int = 0             # 单次最大输出（>0 时调用透传）
    fallback: str = ""              # 备用模型（D39，gap#7）：连接失败自动切换；空=无


class LlmCfg(BaseModel):
    base_url: str
    model: str = ""               # 兼容字段：默认 chat 模型（由注册表派生，可不传）
    models: list[ModelEntryIn] | str = []


@router.post("/llm/config")
async def llm_set(c: LlmCfg, u=Depends(require_role("sys"))):
    import json as _json
    from ..db import Setting
    # 兼容旧格式（逗号字符串）
    if isinstance(c.models, str):
        c.models = [ModelEntryIn(name=m.strip()) for m in c.models.split(",") if m.strip()]
    names = {m.name for m in c.models}
    if len(names) != len(c.models):
        raise HTTPException(400, "模型名称重复")
    for m in c.models:
        if not (1 <= len(m.name.strip()) <= 64):
            raise HTTPException(400, f"模型名「{m.name[:32]}」须为 1-64 字")
        if m.type not in cfg.MODEL_TYPES:
            raise HTTPException(400, f"模型「{m.name[:32]}」类型非法（可选：{'/'.join(cfg.MODEL_TYPES)}）")
        if m.base_url and not (m.base_url.startswith("http://") or m.base_url.startswith("https://")):
            raise HTTPException(400, f"模型「{m.name[:32]}」专属端点须以 http(s):// 开头")
        if m.api_key_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", m.api_key_env):
            raise HTTPException(400, f"模型「{m.name[:32]}」密钥环境变量名非法（字母数字下划线，如 HANHAI_KEY_DEEPSEEK）")
        if m.context_len < 0 or m.max_tokens < 0 or m.max_tokens > 262144:
            raise HTTPException(400, f"模型「{m.name[:32]}」参数范围非法（最大输出 ≤ 262144）")
        if m.is_default and m.type != "chat":
            raise HTTPException(400, "仅对话模型可设为默认")
        if m.fallback:   # D39：备用模型必须是注册表里的另一个条目（不能指向自己）
            if m.fallback == m.name or m.fallback not in names:
                raise HTTPException(400, f"模型「{m.name[:32]}」备用模型须为注册表中的其他模型")
    dft = [m for m in c.models if m.type == "chat" and m.is_default]
    if len(dft) > 1:
        raise HTTPException(400, "默认模型只能有一个")
    # D20：至少保留一个「开放」的对话模型——全关会让全员对话无模型可用
    if not any(m.type == "chat" and m.enabled for m in c.models):
        raise HTTPException(400, "至少保留一个开放的对话模型（全部关闭将导致用户无模型可用）")
    # D20 按人开放：使用名单必须真实存在（防手滑）；去重限长
    for m in c.models:
        m.allowed_users = sorted({u.strip() for u in m.allowed_users if u.strip()})[:200]
    named = {u for m in c.models for u in m.allowed_users}
    if named:
        async with async_session() as s:
            known = set((await s.execute(
                select(User.username).where(User.username.in_(named)))).scalars().all())
        unknown = named - known
        if unknown:
            raise HTTPException(400, f"使用名单包含不存在的账号：{', '.join(sorted(unknown))[:120]}")
    cfg.LLM_BASE_URL = c.base_url.rstrip("/")
    cfg.LLM_MODEL_ENTRIES = [m.model_dump() for m in c.models]
    cfg.sync_llm_models_from_entries()
    async with async_session() as s:
        for key, val in (("llm_base_url", cfg.LLM_BASE_URL),
                         ("llm_models_v2", _json.dumps(cfg.LLM_MODEL_ENTRIES, ensure_ascii=False)),
                         ("llm_model", cfg.LLM_MODEL),
                         ("llm_models", ",".join(cfg.LLM_MODELS))):
            row = await s.get(Setting, key)
            if row:
                row.value, updated_by = val, u.username
            else:
                s.add(Setting(key=key, value=val, updated_by=u.username))
        await write(s, u.username, "llm_config",
                    f"{cfg.LLM_BASE_URL[:40]} · {len(c.models)} 个模型")
        await s.commit()
    return {"ok": True, "model": cfg.LLM_MODEL}


@router.get("/llm/models")
async def llm_models(type: str = "chat", u=Depends(current_user)):
    """模型选择器数据（全员可见；type=chat 对话页 / embedding 建库表单）。
    未配端点时对话模型退化为「内置模拟」；向量化退化为「内置伪向量」。"""
    # D20 按人开放：仅返回该账号可用的模型；D21 目录 8 类通用过滤
    if type not in cfg.MODEL_TYPES:
        type = "chat"
    ms = cfg.user_model_names(u.username, type)
    if type != "chat":
        return {"models": ms, "default": ms[0] if ms else ""}
    if not cfg.LLM_BASE_URL and not any(
            m.get("base_url") for m in cfg.LLM_MODEL_ENTRIES
            if m.get("type") == "chat" and m.get("enabled", True)):
        return {"models": ["内置模拟"], "default": "内置模拟", "live": False}
    ms = cfg.user_model_names(u.username, "chat")
    return {"models": ms, "default": cfg.user_default_model(u.username), "live": True}


class TestModelIn(BaseModel):
    base_url: str = ""
    api_key_env: str = ""
    model: str = ""


@router.post("/llm/test_model")
async def llm_test_model(b: TestModelIn, u=Depends(require_role("sys"))):
    """测试单个模型连通（弹窗「测试连接」）：专属端点优先，密钥经环境变量解析。"""
    import httpx
    import os as _os
    base = (b.base_url or "").rstrip("/") or cfg.LLM_BASE_URL
    if not base:
        return {"ok": False, "msg": "未配置端点（专属端点与平台统一端点均为空）"}
    key = (_os.environ.get(b.api_key_env) if b.api_key_env else "") or cfg.LLM_API_KEY
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=8) as cli:
            r = await cli.get(base + "/models", headers=headers)
        return {"ok": r.status_code < 500, "msg": f"HTTP {r.status_code}"}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:120]}


@router.post("/llm/test")
async def llm_test(u=Depends(require_role("sys"))):
    import httpx
    if not cfg.LLM_BASE_URL:
        return {"ok": False, "msg": "未配置端点（当前为内置模拟回答）"}
    try:
        headers = {"Authorization": f"Bearer {cfg.LLM_API_KEY}"} if cfg.LLM_API_KEY else {}
        async with httpx.AsyncClient(timeout=5) as cli:
            r = await cli.get(cfg.LLM_BASE_URL + "/models", headers=headers)
        return {"ok": r.status_code < 500, "msg": f"HTTP {r.status_code}"}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:100]}


# ---------- 通知 ----------
@router.get("/notifications")
async def notifications(u=Depends(require_role("sec", "user", "data", "scene",
                                                "audit", "sys"))):
    async with async_session() as s:
        rows = (await s.execute(
            select(Notification).where(Notification.username == u.username)
            .order_by(Notification.id.desc()).limit(10))).scalars().all()
        return [{"id": r.id, "title": r.title, "body": r.body, "ts": r.ts}
                for r in rows]


# ---------- 系统运维（sys 独占）：状态 / 备份 / 恢复 ----------
import os as _os
import sys as _sys
import time as _time

from ..config import DB_PATH

_START_TS = _time.time()
_BACKUP_DIR = _os.path.join(_os.path.dirname(DB_PATH), "backups")


@router.get("/sys/status")
async def sys_status(u=Depends(require_role("sys"))):
    from ..db import AuditLog, Document, DocJob, User
    async with async_session() as s:
        counts = {
            "users": (await s.execute(select(func.count(User.id)))).scalar(),
            "documents": (await s.execute(select(func.count(Document.id)))).scalar(),
            "jobs": (await s.execute(select(func.count(DocJob.id)))).scalar(),
            "audit_logs": (await s.execute(select(func.count(AuditLog.id)))).scalar(),
        }
    uploads = _os.path.join(_os.path.dirname(DB_PATH), "uploads")
    uploads_bytes = 0
    for root, _dirs, files in _os.walk(uploads):
        for f in files:
            try:
                uploads_bytes += _os.path.getsize(_os.path.join(root, f))
            except OSError:
                pass
    return {"version": "0.1.0-dev",
            "python": _sys.version.split()[0],
            "uptime_min": int((_time.time() - _START_TS) / 60),
            "db_bytes": _os.path.getsize(DB_PATH) if _os.path.exists(DB_PATH) else 0,
            "uploads_bytes": uploads_bytes, "counts": counts}


@router.post("/sys/backup")
async def sys_backup(u=Depends(require_role("sys"))):
    import datetime as dt
    import sqlite3
    _os.makedirs(_BACKUP_DIR, exist_ok=True)
    name = f"hanhai-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    dst = _os.path.join(_BACKUP_DIR, name)
    src_conn = sqlite3.connect(DB_PATH)
    try:
        out_conn = sqlite3.connect(dst)
        try:
            src_conn.backup(out_conn)      # 在线一致性备份（含 WAL 内容）
        finally:
            out_conn.close()
    finally:
        src_conn.close()
    async with async_session() as s:
        await write(s, u.username, "sys_backup", name)
        await s.commit()
    return {"ok": True, "file": name}


@router.get("/sys/backups")
async def sys_backups(u=Depends(require_role("sys"))):
    if not _os.path.isdir(_BACKUP_DIR):
        return []
    out = []
    for f in sorted(_os.listdir(_BACKUP_DIR), reverse=True):
        if f.startswith("hanhai-") and f.endswith(".db"):
            p = _os.path.join(_BACKUP_DIR, f)
            out.append({"file": f, "bytes": _os.path.getsize(p),
                        "ts": _time.strftime("%m-%d %H:%M", _time.localtime(_os.path.getmtime(p)))})
    return out[:30]


class RestoreIn(BaseModel):
    file: str


@router.post("/sys/restore")
async def sys_restore(b: RestoreIn, u=Depends(require_role("sys"))):
    import shutil
    base = _os.path.basename(b.file)
    src = _os.path.join(_BACKUP_DIR, base)
    if not base.startswith("hanhai-") or not base.endswith(".db") or not _os.path.isfile(src):
        raise HTTPException(404, "备份文件不存在")
    pending = DB_PATH + ".pending-restore"
    shutil.copy(src, pending)      # 不直接覆盖运行中的库：重启时由 lifespan 原子替换
    async with async_session() as s:
        await write(s, u.username, "sys_restore", f"{base}（重启后生效）")
        await s.commit()
    return {"ok": True, "msg": "恢复副本已暂存，重启服务后自动替换生效（systemctl restart hanhai）"}
