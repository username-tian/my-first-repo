"""治理面 API：审批 / 用户管理 / 组织与团队（DAP 式：建组·归属人·成员·库授权）/ 角色权限矩阵 / 通知。

另含系统管理员域：LLM 模型配置（Settings 表持久化 + 30s 热生效）、备份恢复、运行状态 /status。
本文件 7 个域聚在一起（M10 待拆：先抽 llm 配置与备份，再拆审批）。
"""
import asyncio
import datetime as dt
import re
import shutil

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select, update

from ..auth import RESET_STATUS, current_user, require_role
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
    """团队清单。2026-12-04 收口（独立打分 5-8）：保密管理员照旧全量——组织页要建组、授权、
    管成员；业务角色只回本人所在（组长或成员）的团队，团队授权条目只保留**本人可见**的库名
    （retrieval.visible_kbs 同一口径）——此前对所有业务角色返回全部团队、全部成员与每个团队
    被授权的全部库名，是没有用途的越权面。响应结构不变，前端零改动。"""
    async with async_session() as s:
        rows = (await s.execute(select(Team))).scalars().all()
        grants = (await s.execute(
            select(KbGrant, KbSpace).join(KbSpace, KbGrant.kb_id == KbSpace.id))).all()
        per_team: dict[int, list] = {}
        for g, kb in grants:
            per_team.setdefault(g.team_id, []).append(
                {"kb_id": kb.id, "kb_name": kb.name, "can_edit": g.can_edit})
        if u.role != "sec":
            from ..retrieval import visible_kbs
            visible = {k.id for k in await visible_kbs(s, u)}
            mine = {t.id for t in rows if t.owner == u.username}
            mine |= {m.team_id for m in (await s.execute(
                select(TeamMember).where(TeamMember.username == u.username))).scalars().all()}
            rows = [t for t in rows if t.id in mine]
            per_team = {tid: [g for g in gl if g["kb_id"] in visible]
                        for tid, gl in per_team.items() if tid in mine}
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


class TeamApplyIn(BaseModel):
    name: str
    leader: str            # 拟任组长（须为在职业务账号）
    note: str = ""


@router.post("/org/team-apply")
async def team_apply(b: TeamApplyIn, u=Depends(current_user)):
    """F8（D97，原 P10）：业务用户自助提交建组申请 → 审批中心 sec 裁决。
    权力归属不变（建组仍由 sec 审批），只是从「手工录入四字段」变为「点确认」；
    否决项维持：业务用户不可全自助建组（三员分立红线）。"""
    name = b.name.strip()
    if not (2 <= len(name) <= 36):
        raise HTTPException(400, "团队名称须为 2-36 字")
    async with async_session() as s:
        await _active_user(s, b.leader.strip())
        dup = (await s.execute(
            select(Team).where(Team.name == name).limit(1))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "团队名称已存在")
        pend = (await s.execute(select(Approval).where(
            Approval.kind == "team_create", Approval.status == "pending",
            Approval.obj == name).limit(1))).scalar_one_or_none()
        if pend:
            raise HTTPException(400, "该团队已有待审批的申请")
        s.add(Approval(kind="team_create", obj=name, applicant=u.username,
                       note=f"拟任组长：{b.leader.strip()}；事由：{b.note.strip()[:120]}",
                       ts=dt.datetime.now().strftime("%m-%d %H:%M"),
                       assignee="role:sec"))
        s.add(Notification(username=u.username, title="建组申请已提交",
                           body=f"「{name}」待保密办审批（组长拟 {b.leader.strip()}）", ts="刚刚"))
        await write(s, u.username, "team_apply",
                    f"{name}（拟任组长 {b.leader.strip()}）")
        await s.commit()
    return {"ok": True, "msg": "建组申请已提交，等待保密办审批"}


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
            # 个人库仅本人（business-logic §4，2026-12-03 补）：库主没共享给好友、也没发布过的个人库，保密管理员
            # 不能替他授权给团队——此前只校验库存在，别人私有库里的内容一授权团队成员就能读。审核中 / 被驳回的
            # 也算没发布。只拦新授权：存量授权照旧可以调整维度或收回。
            from ..db import KbShare
            if kb.scope == "personal" and kb.pub_status != "published" and not (await s.execute(
                    select(KbShare.id).where(KbShare.kb_id == kb.id).limit(1))).first():
                raise HTTPException(400, f"「{kb.name}」是库主的私有个人库（仅本人可见），不能授权给团队；"
                                         "请库主先共享或发布后再授权")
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
        if a.kind == "team_create":
            # F8（D97）：建组申请——通过即建组（sec 单票；复用 team_create 校验/审计）
            if v.approve:
                m = re.search(r"拟任组长：(\S+?)；", a.note or "")
                leader = m.group(1).strip() if m else ""
                if not leader:
                    raise HTTPException(400, "申请单缺少拟任组长，请改用「新建团队」直接录入")
                await _active_user(s, leader)
                dup = (await s.execute(
                    select(Team).where(Team.name == a.obj).limit(1))).scalar_one_or_none()
                if dup:
                    raise HTTPException(400, "团队名称已存在（可能与并行申请冲突）")
                s.add(Team(name=a.obj, owner=leader,
                           note=f"建组申请·{a.applicant}"[:128]))
                await write(s, u.username, "team_create",
                            f"{a.obj}（组长 {leader}·经申请审批）")
                s.add(Notification(username=a.applicant, title="建组申请已通过",
                                   body=f"团队「{a.obj}」已创建，组长 {leader}", ts=now))
                s.add(Notification(username=leader, title="你已被任命为组长",
                                   body=f"团队「{a.obj}」：可在组织页管理成员与共享", ts=now))
            else:
                await write(s, u.username, "team_apply_reject",
                            f"{a.obj} {v.note.strip()[:48]}")
                s.add(Notification(username=a.applicant, title="建组申请未通过",
                                   body=f"「{a.obj}」：{v.note.strip()[:60] or '未通过'}", ts=now))
            await s.commit()
            return {"ok": True, "status": a.status}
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
                if a.kind == "kbspace_pub" and target == "global":   # 用上面解析出的 target（原先解析后未用、改做子串匹配）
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


def _guard_admin_target(target_role: str, action: str):
    """D93 三员互不侵犯：任一三员的账号（创建/提任/启停/重置密码/删除）不由
    另一名三员在界面上单方面变更——三员分立的底线是身份独立：保密管理员若能
    造出/接管系统管理员与审计员，制衡即失效（能造 sys=拿到系统设置权，能造
    aud=自己指定自己的监督者，能重置 sys 密码=变相接管）。三员账号的设立与
    变更走部署初始化（seed/线下流程）；本人操作自己另有各端点自检拦截。"""
    if target_role in cfg.ADMIN_ROLES:
        raise HTTPException(403, f"不能对管理账号（三员）执行「{action}」：三员身份不由界面变更，请走部署初始化流程")


@router.post("/admin/users/patch")
async def user_patch(p: UserPatch, u=Depends(require_role("sec"))):
    if p.username == u.username:
        raise HTTPException(403, "不能修改自己的状态/角色")
    if p.role is not None:
        # D93：管理角色移出可取值——界面不可提任三员（历史误配的修复走线下）
        _guard_admin_target(p.role, "提任管理角色")
        if p.role not in ("user", "data", "scene", *cfg.CUSTOM_ROLES):
            raise HTTPException(400, "角色取值非法")
    async with async_session() as s:
        r = (await s.execute(
            select(User).where(User.username == p.username))).scalar_one_or_none()
        if not r:
            raise HTTPException(404, "用户不存在")
        _guard_admin_target(r.role, "变更状态或角色")   # 三员目标：启停/改角色全禁
        old_role = r.role
        if p.role is not None and p.role != r.role:
            r.role = p.role
            await write(s, u.username, "role_change",
                        f"{r.username} {old_role}->{r.role}")
        if p.active is not None:
            # 待改密（系统管理员重置口令后）的账号：启停都不丢「必须改口令」——停用时记成
            # disabled_reset，重新启用回到 reset；对 reset 账号再点一次启用也不把它洗成 active
            if p.active:
                r.status = ("reset" if r.status in ("reset", "disabled_reset") else "active")
            else:
                r.status = "disabled_reset" if r.status == "reset" else "disabled"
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
    # D93：三员账号不由界面创建（部署初始化设定）——此前 sec 可直接造出
    # sys/aud/sec，三员分立形同虚设（用户实锤质疑）
    _guard_admin_target(p.role, "创建管理账号")
    if p.role not in ("user", "data", "scene", *cfg.CUSTOM_ROLES):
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
        # 2026-12-04（独立打分 5-2）：与重置口令同口径——管理员定的初始口令只用于首次登录，
        # 账号建出来即置 reset：下次登录口令正确也只拿受限令牌（403 PWD_MUST_CHANGE），
        # 必须先在改口令接口换成自己的口令（security.change_pwd 改完回 active）。
        s.add(User(username=p.username, display_name=p.display_name or p.username,
                   dept=p.dept, role=p.role, status=RESET_STATUS,
                   pwd=await asyncio.to_thread(hash_pwd, p.password)))  # PBKDF2 百毫秒级：放线程池
        await write(s, u.username, "account_create",
                    f"{p.username} role={p.role}")
        await s.commit()
        return {"ok": True, "username": p.username,
                "msg": f"已创建 {p.username}：初始口令只用于首次登录，对方下次登录须先设置新口令"}


@router.delete("/admin/users/{username}")
async def user_delete(username: str, u=Depends(require_role("sec"))):
    """删号即回收（涉密惯例：人员离岗，其名下内容与授权同步回收；审计日志永久保留）。

    回收范围按「用户名归属」穷举——全系统用用户名当身份，漏掉的表会让同名重建的账号
    继承前任的数据。此前漏了：定时任务（其外键还指向本人知识库，导致删除报 500 整体
    回滚）、记忆、智能体/标书/科研/生成/入库任务、已生成的产物文件、代码工坊工作目录、
    他人共享给本人的技能授权。删除语句一律批量（原为逐行加载后逐条 DELETE）。"""
    import os as _os
    import shutil as _sh
    if username == u.username:
        raise HTTPException(403, "不能删除自己")
    async with async_session() as s:
        r = (await s.execute(
            select(User).where(User.username == username))).scalar_one_or_none()
        if not r:
            raise HTTPException(404, "用户不存在")
        _guard_admin_target(r.role, "删除")   # D93：三员账号不可经界面删除
        # 组长守卫：名下有团队先换归属人，防死归属人（发布审批/成员管理失去落点）
        owned = (await s.execute(
            select(Team).where(Team.owner == username))).scalars().all()
        if owned:
            names = "、".join(t.name for t in owned[:3])
            raise HTTPException(400, f"该用户是团队「{names}」的归属人（组长），请先在组织与团队页更换归属人")
        from ..db import (AccountRequest, Agent, AgentShare, AgentTask, Approval, BidTask,
                          Chunk, Conversation, DocJob, Document, FileUpload, Friendship,
                          GenJob, KbGrant, KbIngestJob, KbShare, LoginFail, LoginSession,
                          Memory, Message, Notification, RateHit, ResearchTask, SandboxJob,
                          TeamMember)
        from ..sandbox import UPLOADS
        from .sched import purge_tasks_for_kb, purge_tasks_for_user
        _bulk = {"synchronize_session": False}   # 批量语句：被删行未加载进会话，无需回写

        async def _wipe(*stmts):
            for st in stmts:
                await s.execute(st.execution_options(**_bulk))

        # 0) 名下定时任务（含运行记录）先回收：其 kb_id 外键指向下面要删的知识库
        await purge_tasks_for_user(s, username)
        # 1) 名下个人库：先回收引用这些库的定时任务（好友在其上建的，外键），再批量删子表
        kbs = (await s.execute(
            select(KbSpace.id, KbSpace.name).where(KbSpace.owner == username))).all()
        for _kb_id, _kb_name in kbs:
            await purge_tasks_for_kb(s, _kb_id, _kb_name)
        if kbs:
            _kb_ids = [k for k, _n in kbs]
            await _wipe(
                delete(Chunk).where(Chunk.doc_id.in_(
                    select(Document.id).where(Document.kb_id.in_(_kb_ids)))),
                delete(Document).where(Document.kb_id.in_(_kb_ids)),
                delete(KbShare).where(KbShare.kb_id.in_(_kb_ids)),
                delete(KbGrant).where(KbGrant.kb_id.in_(_kb_ids)),
                delete(KbSpace).where(KbSpace.id.in_(_kb_ids)))
        # 2) 名下自建技能/助手（含其共享授权）
        _ag = select(Agent.id).where(Agent.owner == username)
        await _wipe(delete(AgentShare).where(AgentShare.agent_id.in_(_ag)),
                    delete(Agent).where(Agent.id.in_(_ag)))
        # 3) 好友关系与共享授权（含他人共享给本人的技能/助手授权——此前只回收知识库共享）
        await _wipe(
            delete(Friendship).where((Friendship.requester == username)
                                     | (Friendship.addressee == username)),
            delete(KbShare).where(KbShare.to_user == username),
            delete(AgentShare).where(AgentShare.to_user == username))
        # 4) 死单兜底：待审单的申请人/指派审批人是本人 → 改派保密员处理，防永久锁死
        for ap in (await s.execute(
                select(Approval).where(Approval.status == "pending",
                                       (Approval.applicant == username) |
                                       (Approval.assignee == username)))).scalars().all():
            ap.assignee = "role:sec"
        # 5) 会话与消息（先消息后会话，外键顺序）
        await _wipe(
            delete(Message).where(Message.conv_id.in_(
                select(Conversation.id).where(Conversation.username == username))),
            delete(Conversation).where(Conversation.username == username))
        # 6) 附件文件与上传记录
        for fu in (await s.execute(
                select(FileUpload).where(FileUpload.owner == username))).scalars().all():
            try:
                if fu.path and _os.path.isfile(fu.path):
                    _os.remove(fu.path)
            except OSError:
                pass
        await _wipe(delete(FileUpload).where(FileUpload.owner == username))
        # 7) 产物：任务行与落盘文件一并回收（此前文件留在磁盘——人员离岗后其生成的文档仍在服务器）
        _arts = [p for (_i, p) in (await s.execute(
                    select(DocJob.id, DocJob.artifact).where(DocJob.owner == username))).all()]
        _arts += [p for (_i, p) in (await s.execute(
                    select(GenJob.id, GenJob.artifact).where(GenJob.owner == username))).all()]
        await asyncio.to_thread(_remove_upload_files, _arts, UPLOADS)
        await _wipe(delete(DocJob).where(DocJob.owner == username),
                    delete(GenJob).where(GenJob.owner == username))
        # 8) 其余按用户名归属的数据
        await _wipe(delete(AgentTask).where(AgentTask.username == username),
                    delete(BidTask).where(BidTask.owner == username),
                    delete(ResearchTask).where(ResearchTask.owner == username),
                    delete(KbIngestJob).where(KbIngestJob.username == username),
                    delete(Memory).where(Memory.username == username),
                    delete(Notification).where(Notification.username == username),
                    delete(SandboxJob).where(SandboxJob.owner == username),      # D150：沙箱登记行一并回收
                    delete(AccountRequest).where(AccountRequest.username == username,
                                                 AccountRequest.status == "pending"),
                    # 登录失败计数键是「用户名|摘要」（security.lock_key）：连带回收，
                    # 同名重建的账号不继承前任的锁定与软节流；失败流水同理（多来源判定按它算）
                    delete(LoginFail).where(or_(
                        LoginFail.username == username,
                        LoginFail.username.startswith(username + "|", autoescape=True))),
                    delete(RateHit).where(
                        RateHit.scope == "login_fail",
                        RateHit.key.startswith(username + "|", autoescape=True)),
                    delete(LoginSession).where(LoginSession.username == username))
        # 9) 代码工坊工作目录（uploads/codelab/<账号>/）：同名重建的账号会继承前任代码
        await asyncio.to_thread(_sh.rmtree, _os.path.join(UPLOADS, "codelab", username), True)
        # 10) 退出其所在团队（组长被删：组长位空缺，发布到该组的单走 sec 兜底）
        await _wipe(delete(TeamMember).where(TeamMember.username == username))
        await s.delete(r)
        await write(s, u.username, "account_delete",
                    f"{username}（名下内容与授权已回收）")
        await s.commit()
        return {"ok": True}


def _remove_upload_files(paths: list, uploads_dir: str) -> None:
    """删除落盘产物。artifact 存的是绝对路径：只删 uploads 目录第一层里的文件——
    以目录归属为界，库字段即便被改也不会删到别处。"""
    import os as _os
    base = _os.path.abspath(uploads_dir)
    for p in paths:
        try:
            ap = _os.path.abspath(p) if p else ""
            if ap and _os.path.dirname(ap) == base and _os.path.isfile(ap):
                _os.remove(ap)
        except OSError:
            pass


class PwdReset(BaseModel):
    username: str
    new_password: str


@router.post("/admin/users/reset_pwd")
async def user_reset_pwd(p: PwdReset, u=Depends(require_role("sec"))):
    """重置业务账号的口令——保密管理员（sec）在「用户与安全」页执行（账号生命周期归 sec，
    见 business-logic §10）。2026-12-03 加固：此前重置后对方拿着管理员定的口令就能照常使用；
    现在重置后账号置为 reset，下次登录口令正确也只拿到受限令牌，必须先在改口令接口换成
    自己的口令（auth.current_user 放行名单见 PWD_MUST_CHANGE）。
    三员账号不可经界面重置（D93：能重置三员密码＝变相接管，含 sec 自己）；停用账号重置后仍是停用。"""
    from ..auth import DISABLED_RESET_STATUS, RESET_STATUS
    from ..security import hash_pwd
    if len(p.new_password) < 8 or not any(c.isdigit() for c in p.new_password):
        raise HTTPException(400, "重置密码至少 8 位且含数字")
    async with async_session() as s:
        r = (await s.execute(
            select(User).where(User.username == p.username))).scalar_one_or_none()
        if not r:
            raise HTTPException(404, "用户不存在")
        _guard_admin_target(r.role, "重置密码")   # D93：三员账号不由界面重置（含 sys 自己：改自己的走改口令）
        if r.status in ("active", RESET_STATUS):
            r.status = RESET_STATUS                # 在用账号：重置后须先改口令
        elif r.status in ("disabled", DISABLED_RESET_STATUS):
            r.status = DISABLED_RESET_STATUS       # 停用账号：重置不恢复登录，启用后仍须先改口令
        else:
            raise HTTPException(409, "该账号当前不是在用状态（待审批等），重置口令会同时恢复其登录，请先由保密管理员处理")
        r.pwd = await asyncio.to_thread(hash_pwd, p.new_password)   # PBKDF2：放线程池，不卡事件循环
        # 毫秒粒度（同 security.change_pwd：避免同秒签发的 token 漏吊销）
        r.pwd_changed_at = int(__import__("time").time() * 1000)  # 该用户全部旧会话即时吊销
        await write(s, u.username, "pwd_reset", p.username, {"must_change": True})
        await s.commit()
        return {"ok": True, "msg": f"已重置 {p.username} 的口令：其全部旧会话已失效，下次登录后须先设置新口令"}


# ---------- 角色与权限（预设矩阵；自定义角色 P2）----------
# D119：bid/memory/agenttasks 补进矩阵行——此前三页不在 MENU_ROWS，保密员在
# 「角色与权限」根本看不到它们的开关（新页默认全关 + 池里可分配才是完整受控形态）
# D122：矩阵只放可分配的行——治理/系统五页永不可分配给业务角色，渲染成"—"纯噪音
# （用户拍板不要显示；三员范围在下方制度锁定区本来就有）；codelab（D121 恢复）补进
# 矩阵行——同 D119 坑：只在 ASSIGNABLE_MENUS 入池而不加 MENU_ROWS，保密员看不到开关。
MENU_ROWS = ["dash", "chat", "kb", "assistant",
             "friends", "approval", "bid", "memory", "agenttasks",
             "gent2i", "genvid", "codelab", "research"]
MENU_NAMES = {"dash": "工作台", "chat": "对话", "kb": "知识库",
              "assistant": "助手与技能",
              "friends": "好友", "approval": "审批中心", "org": "组织与团队",
              "usersec": "用户管理", "roleperm": "角色与权限",
              "audit": "审计中心", "sysset": "系统设置",
              "bid": "标书工作台", "memory": "我的记忆", "agenttasks": "智能任务",
              "gent2i": "文转图", "genvid": "视频制作",
              "codelab": "代码工坊",
              "research": "科研工作台"}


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
        # 剔除已下线页面的存量 key（如 insight），防止老配置把死菜单带回；
        # D129：恒有项（FIXED_BUSINESS_MENUS）属合法 key，不再被当成死菜单剔除
        legal = {"dash", *cfg.ASSIGNABLE_MENUS, *cfg.FIXED_BUSINESS_MENUS}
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
    # D57 单点在线基线：默认 1（此前残留 3——sec 只调 inactive_days 时并发被静默放宽，decisions.md 已勘误）
    max_sessions: int = 1       # 单账号并发登录会话上限（超出挤最旧）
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
    # D129：恒有项（组织与团队 / 外观 / 定时任务）随业务预设角色写入——它们不在矩阵里，
    # 保密员既看不到也关不掉，保存矩阵不得把它们冲掉（config.effective_menus 读取时也会补齐）
    fixed = [m for m in cfg.FIXED_BUSINESS_MENUS] if b.role in cfg.BUSINESS_PRESET else []
    cfg.ROLE_MENU_OVERRIDES[b.role] = ["dash"] + fixed + menus
    await _persist_role_settings()
    async with async_session() as s:
        await write(s, u.username, "roleperm_menus",
                    f"{b.role} -> dash,{','.join(fixed + menus)}")
        await s.commit()
    return {"ok": True, "menus": cfg.effective_menus(b.role)}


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
                  for m in cfg.LLM_MODEL_ENTRIES
                  if m.get("api_key_env") and cfg.api_key_env_ok(m["api_key_env"])}
    # D164：出稿能力一律带出来——整库迁移带来的老条目没有这个键，读取时按 auto 补（不改内存里的注册表）
    models = [{**m, "docgen_level": cfg.model_docgen_level(m["name"]), "blocked": cfg.model_blocked_offline(m)}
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


class DocWmIn(BaseModel):
    mode: str = "always"           # D139 文档水印策略：always 始终附加 / optional 允许用户选择 / off 全部不附加


@router.post("/admin/docwm")
async def doc_wm_set(b: DocWmIn, u=Depends(require_role("sys"))):
    """文档（docx/pdf/pptx/xlsx 产物）操作人水印策略（D139）：默认 always＝涉密基线不变；
    optional 时对话框出现「水印」开关、导出与自动出稿按请求值；off 全部不附加。仅 sys，写审计。"""
    from ..sandbox import WM_MODES
    from ..db import Setting
    if b.mode not in WM_MODES:
        raise HTTPException(400, "mode 仅支持 always / optional / off")
    async with async_session() as s:
        row = await s.get(Setting, "doc_wm")
        if not row:
            row = Setting(key="doc_wm", value=b.mode)
            s.add(row)
        row.value = b.mode
        await write(s, u.username, "docwm_set", WM_MODES[b.mode])
        await s.commit()
    return {"ok": True, "doc_wm": b.mode}


class BuiltinPromptIn(BaseModel):
    text: str | None = ""        # D146 内置提示词：空白 = 恢复默认


@router.get("/admin/builtin-prompt")
async def builtin_prompt_get(u=Depends(require_role("sys"))):
    """内置提示词（D146）：text=生效文本、custom=已保存的自定义文本（空=未配置）、default=默认文本、
    max_chars=上限。仅 sys（治理面配置，越权 403）——文本不随 /api/me 下发给普通用户。"""
    from ..builtin_prompt import DEFAULT_TEXT, MAX_CHARS, stored_prompt
    custom = await stored_prompt()
    return {"text": custom or DEFAULT_TEXT, "custom": custom, "default": DEFAULT_TEXT,
            "max_chars": MAX_CHARS}


@router.post("/admin/builtin-prompt")
async def builtin_prompt_set(b: BuiltinPromptIn, u=Depends(require_role("sys"))):
    """设置内置提示词（D146）：空白 = 恢复默认（删掉自定义值）；超过上限 400。仅 sys，写审计；
    下一轮提问即生效（对话流每轮读一次）。"""
    from ..builtin_prompt import DEFAULT_TEXT, MAX_CHARS, KEY
    from ..db import Setting
    text = (b.text or "").strip()
    if len(text) > MAX_CHARS:
        raise HTTPException(400, f"内置提示词最多 {MAX_CHARS} 字")
    async with async_session() as s:
        row = await s.get(Setting, KEY)
        if not text:
            if row:
                await s.delete(row)
            obj = "恢复默认"
        else:
            if not row:
                row = Setting(key=KEY, value=text)
                s.add(row)
            row.value = text
            row.updated_by = u.username
            obj = f"设置（{len(text)} 字）"
        await write(s, u.username, "builtin_prompt_set", obj)
        await s.commit()
    return {"ok": True, "text": text or DEFAULT_TEXT, "custom": text}


class KbScopeModeIn(BaseModel):
    mode: str = ""


@router.get("/admin/kb-scope-mode")
async def kb_scope_mode_get(u=Depends(require_role("sys"))):
    """选库口径（D149）：当前值、默认值与可选项。仅 sys。"""
    from .. import chat_policy as _cp
    return {"mode": await _cp.kb_scope_mode(), "default": _cp.DEFAULT,
            "options": [{"value": m, "label": _cp.LABEL[m]} for m in _cp.MODES]}


@router.post("/admin/kb-scope-mode")
async def kb_scope_mode_set(b: KbScopeModeIn, u=Depends(require_role("sys"))):
    """设置选库口径（D149）：选了知识库、库内却没有相关内容时强档模型怎么答。mode 须为 answer / strict；
    空白 = 恢复默认（删掉设置行）。仅 sys，写审计；下一轮提问即生效（对话流每轮读一次）。"""
    from .. import chat_policy as _cp
    from ..db import Setting
    mode = (b.mode or "").strip().lower()
    if mode and mode not in _cp.MODES:
        raise HTTPException(400, "口径只能是 answer（说明库内无依据后可按库外知识简答）或 strict（只说明库内没有）")
    async with async_session() as s:
        row = await s.get(Setting, _cp.KEY)
        if not mode:
            if row:
                await s.delete(row)
            obj = "恢复默认"
        else:
            if not row:
                row = Setting(key=_cp.KEY, value=mode)
                s.add(row)
            row.value = mode
            row.updated_by = u.username
            obj = _cp.LABEL[mode]
        await write(s, u.username, "kb_scope_mode_set", obj)
        await s.commit()
    return {"ok": True, "mode": mode or _cp.DEFAULT, "custom": mode}


class DocgenSettingsIn(BaseModel):
    complex: str = ""             # D159 出稿分工：复杂任务模型（规划 / 审校），空 = 默认（账号默认模型）
    fast: str = ""                # 快速任务模型（按章撰写），空 = 默认（注册表首项）
    enabled: bool | None = None   # 演示流水线开关；None = 不改


def _docgen_view(username: str, cur: dict, enabled: bool) -> dict:
    """出稿分工给设置页的那一份（读取与保存后共用）：存着的值、下拉名单、不设时的默认，以及
    effective（按存着的值此刻实际会用的模型，选链口径同 docgen.models.chain_for）与
    missing（哪一项存着、但已不在该账号的对话名单里）。"""
    names = cfg.user_model_names(username, "chat")
    saved = {r: cur.get(r) or "" for r in ("complex", "fast")}
    try:
        from ..docgen import models as _dm
        effective = _dm.chains_from(username, "", saved)["models"]
    except Exception:  # noqa: BLE001 —— docgen 包不完整（旧副本）：只回基本信息，提示行按「无数据」处理
        effective = {}
    return {"enabled": enabled, "complex": saved["complex"], "fast": saved["fast"], "options": names,
            "defaults": {"complex": cfg.user_default_model(username), "fast": names[0] if names else ""},
            "effective": effective,
            "missing": {r: bool(saved[r]) and saved[r] not in names for r in saved}}


@router.get("/admin/docgen-settings")
async def docgen_settings_get(u=Depends(require_role("sys"))):
    """出稿分工（D159）：演示流水线开关、复杂 / 快速任务模型的当前值与默认值，options = 该账号可用的对话模型（下拉用）。
    仅 sys。读不到 docgen 模块（旧副本）时按默认回。

    D163：库里存着的模型可能已不在名单（离线部署整库迁移带来的外联模型 / 已停用 / 未对该账号开放）——
    这种值不生效，选链时被跳过。effective / missing 一并给前端，设置页据实提示，不让下拉里
    挂着一个并不生效的名字。"""
    try:
        from ..docgen import models as _dm
        cur, enabled = await _dm.get_stage_models(), bool(await _dm.pipeline_enabled())
    except Exception:
        cur, enabled = {}, True
    return _docgen_view(u.username, cur, enabled)


@router.post("/admin/docgen-settings")
async def docgen_settings_set(b: DocgenSettingsIn, u=Depends(require_role("sys"))):
    """设置出稿分工（D159）：模型名须在该账号的对话名单内（否则 400），空 = 恢复默认；开关只管演示流水线。
    仅 sys，写审计；下一轮提问即生效（对话流每轮读一次）。

    D163：提交回来的值与库里存着的相同、却已不在名单（设置页原样回传的旧值）不算新选——跳过它，
    这一项按默认落库；只有新选了一个不在名单的模型才 400。"""
    try:
        from ..docgen import models as _dm
    except ImportError as e:
        raise HTTPException(503, "出稿分工模块未就绪（docgen 包不完整），请稍后再试") from e
    names = set(cfg.user_model_names(u.username, "chat"))
    cur = await _dm.get_stage_models()
    patch = {}
    for k, v in (("complex", (b.complex or "").strip()), ("fast", (b.fast or "").strip())):
        if not v:
            continue
        if v not in names:
            if v == (cur.get(k) or ""):
                continue
            raise HTTPException(400, f"{v} 不在对话模型名单里，不能设为出稿分工模型")
        patch[k] = v
    try:
        out = await _dm.set_stage_models(patch, names, by=u.username)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if b.enabled is not None:
        await _dm.set_pipeline_enabled(bool(b.enabled), by=u.username)
        out["enabled"] = bool(b.enabled)
    async with async_session() as s:
        await write(s, u.username, "docgen_settings_set",
                    f"复杂={out.get('complex') or '默认'} · 快速={out.get('fast') or '默认'} · "
                    f"流水线={'开' if out.get('enabled', True) else '关'}")
        await s.commit()
    saved = {r: out.get(r) or "" for r in ("complex", "fast")}
    return {"ok": True, **out, **{k: v for k, v in _docgen_view(u.username, saved, bool(out.get("enabled", True))).items()
                                  if k in ("effective", "missing")}}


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
    tier: str = ""                  # 能力档（D96 模型无关性 A）：standard/strong/flagship；空=按端点启发式自动判定
    docgen_level: str | None = None  # 出稿能力（D164）：auto / strong / weak；None = 请求没带这一项（沿用该模型已存的值）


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
    # D164：出稿能力——旧版设置页回传不带这一项时，沿用该模型已存的值（不被一次保存悄悄改回 auto）；新条目按 auto
    _kept_level = {e.get("name"): cfg.model_docgen_level(e.get("name")) for e in cfg.LLM_MODEL_ENTRIES}
    for m in c.models:
        if not (1 <= len(m.name.strip()) <= 64):
            raise HTTPException(400, f"模型名「{m.name[:32]}」须为 1-64 字")
        if m.type not in cfg.MODEL_TYPES:
            raise HTTPException(400, f"模型「{m.name[:32]}」类型非法（可选：{'/'.join(cfg.MODEL_TYPES)}）")
        if m.base_url and not (m.base_url.startswith("http://") or m.base_url.startswith("https://")):
            raise HTTPException(400, f"模型「{m.name[:32]}」专属端点须以 http(s):// 开头")
        if m.api_key_env and not cfg.api_key_env_ok(m.api_key_env):
            # 只认专用密钥变量（XXX_KEY / XXX_TOKEN，可用 HANHAI_KEY_ 前缀）——名字可任意
            # 填时，平台配置变量（签名密钥/库口令）会被当成密钥发往任意模型端点
            raise HTTPException(400, f"模型「{m.name[:32]}」密钥环境变量名非法：须是以 _KEY / _TOKEN "
                                     "结尾的专用密钥变量（如 HANHAI_KEY_DEEPSEEK），不可指向平台配置变量")
        if m.context_len < 0 or m.max_tokens < 0 or m.max_tokens > 262144:
            raise HTTPException(400, f"模型「{m.name[:32]}」参数范围非法（最大输出 ≤ 262144）")
        if m.is_default and m.type != "chat":
            raise HTTPException(400, "仅对话模型可设为默认")
        if m.fallback:   # D39：备用模型必须是注册表里的另一个条目（不能指向自己）
            if m.fallback == m.name or m.fallback not in names:
                raise HTTPException(400, f"模型「{m.name[:32]}」备用模型须为注册表中的其他模型")
        m.tier = m.tier.strip().lower()   # D96 档位标注：归一后校验（空=自动判定）
        if m.tier and m.tier not in cfg.MODEL_TIERS:
            raise HTTPException(400, f"模型「{m.name[:32]}」能力档非法（{'/'.join(cfg.MODEL_TIERS)}，留空=自动判定）")
        m.docgen_level = (m.docgen_level or "").strip().lower()   # D164：归一后校验（空=沿用已存 / auto）
        if m.docgen_level and m.docgen_level not in cfg.DOCGEN_LEVELS:
            raise HTTPException(400, f"模型「{m.name[:32]}」出稿能力非法（{'/'.join(cfg.DOCGEN_LEVELS)}，"
                                     f"默认 {cfg.DOCGEN_LEVELS[0]}）")
        m.docgen_level = m.docgen_level or _kept_level.get(m.name, "auto")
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
                row.value, row.updated_by = val, u.username
            else:
                s.add(Setting(key=key, value=val, updated_by=u.username))
        _tier_bits = [f"{t}×{sum(1 for m in c.models if m.type == 'chat' and m.tier == t)}"
                      for t in cfg.MODEL_TIERS
                      if any(m.type == "chat" and m.tier == t for m in c.models)]
        await write(s, u.username, "llm_config",
                    f"{cfg.LLM_BASE_URL[:40]} · {len(c.models)} 个模型"
                    + (f" · 标档 {'/'.join(_tier_bits)}" if _tier_bits else ""))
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
        from ..retrieval import retrieval_mode     # D161：知识库页的检索档位（伪向量时页顶提示「按词面匹配」）
        return {"models": ms, "default": ms[0] if ms else "", "retrieval_mode": await retrieval_mode()}
    if not cfg.LLM_BASE_URL and not any(
            m.get("base_url") for m in cfg.LLM_MODEL_ENTRIES
            if m.get("type") == "chat" and m.get("enabled", True)):
        return {"models": ["内置模拟"], "default": "内置模拟", "live": False}
    ms = cfg.user_model_names(u.username, "chat")
    # D66 agent：强档模型（托管工具调用 · 编排松绑）名单，前端选择器加徽标
    # D96：tier_at_least 使管理员标注的 flagship 也进 agent 名单（历史 == "strong" 会漏旗舰）
    return {"models": ms, "default": cfg.user_default_model(u.username), "live": True,
            "agent": [m for m in ms if cfg.tier_at_least(m, "strong")]}


class LicenseIn(BaseModel):
    license: str


@router.get("/license")
async def license_status(u=Depends(current_user)):
    """F9（D97）：授权状态（三员可见）——指纹/坐席占用/到期/告警项；软口径不阻断。"""
    from .. import config as cfg
    from ..licensing import status
    from ..db import Setting
    if u.role not in cfg.ADMIN_ROLES:
        raise HTTPException(403, "授权状态仅三员可见")
    async with async_session() as s:
        row = await s.get(Setting, "license")
        n = (await s.execute(
            select(func.count()).select_from(User)
            .where(User.status == "active",
                   User.role.notin_(cfg.ADMIN_ROLES)))).scalar() or 0
    return status(row.value if row else "", n)


@router.post("/admin/license")
async def license_set(b: LicenseIn, u=Depends(require_role("sys"))):
    """F9：上传 license（sys；签名校验通过才落库，写审计）。"""
    from ..licensing import verify
    from ..db import Setting
    d = verify(b.license)
    if not d:
        raise HTTPException(400, "license 无效（签名校验失败）")
    async with async_session() as s:
        row = await s.get(Setting, "license")
        if not row:
            row = Setting(key="license", value=b.license.strip())
            s.add(row)
        row.value = b.license.strip()
        await write(s, u.username, "license_set",
                    f"坐席 {d.get('seats')}·节点 {d.get('nodes')}·到期 {d.get('expire')}")
        await s.commit()
    return {"ok": True, "seats": d.get("seats"), "expire": d.get("expire")}


class McpServerIn(BaseModel):
    name: str
    command: str
    args: list[str] = []
    note: str = ""
    timeout: float = 30.0


class McpServersIn(BaseModel):
    servers: list[McpServerIn]


@router.get("/mcp/servers")
async def mcp_servers_get(u=Depends(require_role("sys"))):
    """MCP 白名单（D67）：本地 MCP server 子进程清单——模型工具生态的标准协议对接。
    默认空 = 特性休眠；只有系统管理员能配（子进程命令属高危面，审计同 llm_config）。"""
    from ..tools.mcp_bridge import _load_servers
    return {"servers": await _load_servers()}


@router.put("/mcp/servers")
async def mcp_servers_put(b: McpServersIn, u=Depends(require_role("sys"))):
    import json as _json
    import re
    from ..db import Setting
    seen = set()
    for sv in b.servers:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", sv.name):
            raise HTTPException(400, f"MCP 名「{sv.name}」仅限 1-24 位字母数字_-")
        if sv.name in seen:
            raise HTTPException(400, f"MCP 名「{sv.name}」重复")
        seen.add(sv.name)
        if not sv.command.strip():
            raise HTTPException(400, f"MCP「{sv.name}」启动命令不能为空")
        if len(sv.args) > 8 or any(len(a) > 200 for a in sv.args):
            raise HTTPException(400, f"MCP「{sv.name}」参数过多/过长")
        if not 5 <= sv.timeout <= 120:
            raise HTTPException(400, f"MCP「{sv.name}」超时须在 5-120s")
        # D148：拒绝以 sh / bash / cmd / powershell 等解释器作启动命令（argv 列表只在程序本身不是 shell 时
        # 才是安全的）；目录白名单 HANHAI_MCP_CMD_ROOTS——开发模式下未配置 = 不限制，非开发模式下必须配置
        # （2026-12-03 收紧：否则已配置的 MCP server 不启动、这里回 400）。子进程环境净化见 mcp_lite.child_env
        from ..mcp_lite import command_problem
        _why = command_problem([sv.command.strip(), *sv.args])
        if _why:
            raise HTTPException(400, f"MCP「{sv.name}」{_why}")
    val = _json.dumps([s.model_dump() for s in b.servers], ensure_ascii=False)
    async with async_session() as s:
        row = await s.get(Setting, "mcp_servers")
        if row:
            row.value, row.updated_by = val, u.username
        else:
            s.add(Setting(key="mcp_servers", value=val, updated_by=u.username))
        await write(s, u.username, "mcp_config",
                    f"{len(b.servers)} 个 server · " + ",".join(x.name for x in b.servers)[:80])
        await s.commit()
    from ..tools.mcp_bridge import refresh
    await refresh(force=True)     # 配置即时生效（拉起子进程握手取工具表）
    return {"ok": True, "servers": len(b.servers)}


class TestModelIn(BaseModel):
    base_url: str = ""
    api_key_env: str = ""
    model: str = ""
    type: str = "chat"     # D69：按类型走真实调用——连通 ≠ 可用


@router.post("/llm/test_model")
async def llm_test_model(b: TestModelIn, u=Depends(require_role("sys"))):
    """测试单个模型（弹窗「测试连接」）——**真实调用判定可用性**（D69 严谨性修复：
    此前 GET /models 且 status<500 即「连通正常」，密钥无效 401 也显示绿色通过）。
    chat/embedding/rerank 发最小真实请求（2xx 才算可用）；其余类型无统一轻量调用
    协议，GET /models 探测（200=密钥有效；401=失败；404/405=无法自动验证→warn）。"""
    import httpx
    import os as _os
    import time as _time
    base = (b.base_url or "").rstrip("/") or cfg.LLM_BASE_URL
    if not base:
        return {"ok": False, "level": "fail", "msg": "未配置端点（专属端点与平台统一端点均为空）"}
    if cfg.model_blocked_offline({"base_url": base}):
        return {"ok": False, "level": "fail", "msg": "离线基线：外联端点已阻断（涉密部署环境）"}
    if b.api_key_env and not cfg.api_key_env_ok(b.api_key_env):
        # 「测试连接」会把该环境变量的值随请求头发往 base_url——名字必须过同一道闸
        return {"ok": False, "level": "fail",
                "msg": "密钥环境变量名非法：须是以 _KEY / _TOKEN 结尾的专用密钥变量，不可指向平台配置变量"}
    key = (_os.environ.get(b.api_key_env) if b.api_key_env else "") or cfg.LLM_API_KEY
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    model = b.model or "chat-main"
    t0 = _time.time()

    def _verdict(status: int, body: str = "") -> tuple[bool, str, str]:
        if 200 <= status < 300:
            return True, "ok", f"HTTP {status}"
        if status in (401, 403):
            return False, "fail", f"密钥无效或未授权（HTTP {status}）——模型不可用"
        if status == 404:
            return False, "fail", "端点或模型不存在（HTTP 404）——检查地址与模型名"
        if status == 429:
            return False, "fail", "限流（HTTP 429），稍后再试"
        return False, "fail", f"HTTP {status} {body[:60]}"

    try:
        async with httpx.AsyncClient(timeout=15) as cli:
            if b.type == "embedding":
                r = await cli.post(f"{base}/embeddings", headers=headers,
                                   json={"model": model, "input": "测试"})
                ok, level, msg = _verdict(r.status_code, r.text)
            elif b.type == "rerank":
                r = await cli.post(f"{base}/rerank", headers=headers,
                                   json={"model": model, "query": "测试", "documents": ["测试"]})
                ok, level, msg = _verdict(r.status_code, r.text)
            elif b.type == "chat":
                r = await cli.post(f"{base}/chat/completions", headers=headers, json={
                    "model": model, "messages": [{"role": "user", "content": "只回复：OK"}],
                    "max_tokens": 8, "stream": False})
                ok, level, msg = _verdict(r.status_code, r.text)
                msg += " · 真实对话调用"
            else:
                # vision/image_gen/video_gen/asr/tts 等：/models 探测密钥有效性
                r = await cli.get(f"{base}/models", headers=headers)
                ms = int((_time.time() - t0) * 1000)
                if r.status_code == 200:
                    return {"ok": True, "level": "ok", "ms": ms,
                            "msg": "密钥有效（/models 200）；该类型无统一测试协议，具体模型可用性未验证"}
                if r.status_code in (401, 403):
                    return {"ok": False, "level": "fail", "ms": ms,
                            "msg": f"密钥无效或未授权（HTTP {r.status_code}）——模型不可用"}
                return {"ok": False, "level": "warn", "ms": ms,
                        "msg": f"端点可达（HTTP {r.status_code}）但该类型无统一测试协议、"
                               f"/models 不可用——密钥与模型可用性均未验证，不能视为正常"}
            return {"ok": ok, "level": level, "msg": msg,
                    "ms": int((_time.time() - t0) * 1000)}
    except httpx.TimeoutException:
        return {"ok": False, "level": "fail", "msg": "连接超时（15s）"}
    except Exception as e:
        return {"ok": False, "level": "fail",
                "msg": "连接失败：" + (str(e).strip() or type(e).__name__)[:100]}


@router.post("/llm/test")
async def llm_test(u=Depends(require_role("sys"))):
    import httpx
    if not cfg.LLM_BASE_URL:
        return {"ok": False, "level": "fail", "msg": "未配置端点（当前为内置模拟回答）"}
    try:
        headers = {"Authorization": f"Bearer {cfg.LLM_API_KEY}"} if cfg.LLM_API_KEY else {}
        async with httpx.AsyncClient(timeout=8) as cli:
            r = await cli.get(cfg.LLM_BASE_URL + "/models", headers=headers)
        # D69：401/404 不再算通——只有 2xx 才显示正常
        if 200 <= r.status_code < 300:
            return {"ok": True, "level": "ok", "msg": f"HTTP {r.status_code}"}
        if r.status_code in (401, 403):
            return {"ok": False, "level": "fail",
                    "msg": f"密钥无效或未授权（HTTP {r.status_code}）"}
        return {"ok": False, "level": "fail",
                "msg": f"HTTP {r.status_code} {r.text[:60]}"}
    except Exception as e:
        # 连接被拒 / 读超时的 str(e) 是空串——此前界面只显示「失败：」后面什么都没有（D125 同款）
        return {"ok": False, "level": "fail", "msg": (str(e).strip() or type(e).__name__)[:100]}


# ---------- 通知（个人数据：username 过滤即边界，D118b 起不设角色白名单——
# 自定义角色成员也要收通知，require_role 固定六角色会把他们 403 挡在铃铛外） ----------
@router.get("/notifications")
async def notifications(u=Depends(current_user)):
    async with async_session() as s:
        rows = (await s.execute(
            select(Notification).where(Notification.username == u.username)
            .order_by(Notification.id.desc()).limit(10))).scalars().all()
        unread = (await s.execute(
            select(func.count(Notification.id)).where(
                Notification.username == u.username,
                Notification.is_read == 0))).scalar() or 0   # noqa: E711
        return {"unread": unread,
                "items": [{"id": r.id, "title": r.title, "body": r.body,
                           "ts": r.ts, "read": r.is_read} for r in rows]}


class ReadIn(BaseModel):
    ids: list[int] = []      # 空 = 全部标已读


@router.post("/notifications/read")
async def notifications_read(b: ReadIn, u=Depends(current_user)):
    async with async_session() as s:
        q = update(Notification).where(Notification.username == u.username)
        if b.ids:
            q = q.where(Notification.id.in_(b.ids))
        await s.execute(q.values(is_read=1))
        await s.commit()
        return {"ok": True}


# ---------- 系统运维（sys 独占）：状态 / 备份 / 恢复 ----------
import os as _os
import sys as _sys
import time as _time

from ..config import BASE_DIR, DB_PATH

_START_TS = _time.time()
_BACKUP_DIR = _os.path.join(_os.path.dirname(DB_PATH), "backups")

# 反代探测采样窗（独立打分 5-7）：取最近 N 条成功登录审计算来源 IP 去重数。N=100——
# 太少（三五条）单人单机也常命中「来源相同」，提示变噪音；太多查询变重。可按部署调。
_LOGIN_IP_SAMPLE = 100
# 前端提示门槛：样本里登录条数达到它且去重数为 1 才提示（避免「只登录过一次」误报）
_LOGIN_IP_HINT_MIN = 10


def _resolve_pg_dump() -> str:
    """备份用 pg_dump 的位置：HANHAI_PG_DUMP 环境变量 > PATH 上的 pg_dump（裸机 PostgreSQL
    自带）> 仓库 tools/pgsql/bin（随仓库携带的客户端工具，从 config.BASE_DIR 往上两级推仓库根，
    不写盘符——开发机绝对路径不进产品代码，2026-12-04 打分 2-6）。都没有返回空串，调用方给中文报错。
    纯函数，便于单测。"""
    exe = _os.environ.get("HANHAI_PG_DUMP") or shutil.which("pg_dump")
    if exe:
        return exe
    repo = _os.path.dirname(_os.path.dirname(BASE_DIR))
    cand = _os.path.join(repo, "tools", "pgsql", "bin",
                         "pg_dump.exe" if _os.name == "nt" else "pg_dump")
    return cand if _os.path.isfile(cand) else ""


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
        # 登录来源去重（独立打分 5-7 的代码侧）：最近 _LOGIN_IP_SAMPLE 条成功登录审计里的来源
        # IP 去重数。全部相同且样本量够时，多半是前置了反向代理但没配 HANHAI_TRUSTED_PROXY——
        # 所有人的来源都成了同一个地址，登录锁定退化成按用户名计、审计 IP 失真。是否提示由
        # 前端按门槛（hint_min）判断，防单人单机误报。查询必须在 session 块内：块外复用已
        # 关闭的 s 会再借一条连接且无人归还（连接泄漏，2026-12-04 探针抓过）。
        _recent = (await s.execute(
            select(AuditLog.detail).where(AuditLog.action == "login")
            .order_by(AuditLog.id.desc()).limit(_LOGIN_IP_SAMPLE))).scalars().all()
    _ips = {(r.get("ip") or "").strip() for r in _recent if isinstance(r, dict)}
    _ips.discard("")
    uploads = _os.path.join(_os.path.dirname(DB_PATH), "uploads")
    uploads_bytes = 0
    for root, _dirs, files in _os.walk(uploads):
        for f in files:
            try:
                uploads_bytes += _os.path.getsize(_os.path.join(root, f))
            except OSError:
                pass
    from ..db import IS_PG
    if IS_PG:
        from ..db import engine as _eng
        from sqlalchemy import text as _text
        db_bytes = (await (await _eng.connect()).execute(
            _text("SELECT pg_database_size(current_database())"))).scalar()
    else:
        db_bytes = _os.path.getsize(DB_PATH) if _os.path.exists(DB_PATH) else 0
    from .. import llm_client as _llm
    from .. import turnstats as _ts
    from ..main import APP_VERSION     # 版本单一来源（打分 2-7）：不再另写字面量
    from ..retrieval import retrieval_mode as _rm
    _snap = _ts.snapshot(recent=0)      # D137：对话负载摘要（在途 / 排队 / 首字分布 / 空答率 / 结束原因）
    return {"version": APP_VERSION,
            "retrieval": await _rm(),   # D161：检索档位（向量真 / 伪 / 混、有无重排、强化是否生效）
            "python": _sys.version.split()[0],
            "uptime_min": int((_time.time() - _START_TS) / 60),
            "db_bytes": db_bytes,
            "db_engine": "postgresql" if IS_PG else "sqlite",   # D110：运维卡如实显示引擎（曾写死 SQLite）
            "uploads_bytes": uploads_bytes, "counts": counts,
            "login_ips": {"distinct": len(_ips), "logins": len(_recent),
                          "window": _LOGIN_IP_SAMPLE, "hint_min": _LOGIN_IP_HINT_MIN},
            "chat": {"inflight": _snap["inflight"], "queue": _llm.engine_load()["waiting"],
                     "ttft_ms": _snap["ttft_ms"], "empty_rate": _snap["empty_rate"],
                     "finished": _snap["finished"], "since_min": _snap["since_min"]}}


@router.get("/sys/chatstats")
async def sys_chatstats(u=Depends(require_role("sys"))):
    """对话负载与耗时观测（D137，评测报告 2.1）：在途 / 排队、首字与总耗时分布、结束原因、空答率、
    最近若干轮的分段计时（检索 / 读附件 / 排队 / 预填 / 首字 / 生成）、各端点的在途调用数。
    进程内存数据，重启清零；记录里只有计时、模型名、会话号，不含任何对话文本。"""
    from .. import llm_client as _llm
    from .. import turnstats as _ts
    return {**_ts.snapshot(), "engines": _llm.engine_load()["engines"]}


@router.post("/sys/backup")
async def sys_backup(u=Depends(require_role("sys"))):
    import datetime as dt
    from ..db import IS_PG
    _os.makedirs(_BACKUP_DIR, exist_ok=True)
    if IS_PG:
        # D80 模拟生产：pg_dump 自定义格式（-Fc 压缩、可 pg_restore 选表恢复）
        import subprocess
        from ..config import PG_URL
        import re as _re
        m = _re.match(r"postgresql\+\w+://([^:]+):([^@]+)@([^:/]+):(\d+)/(\w+)", PG_URL)
        if not m:
            raise HTTPException(500, "数据库连接串无法解析（须含主机与端口），备份失败")
        user, _pwd, host, port, dbname = m.groups()
        name = f"hanhai-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.dump"
        dst = _os.path.join(_BACKUP_DIR, name)
        env = {**_os.environ, "PGPASSWORD": _pwd}
        # pg_dump 位置见 _resolve_pg_dump（环境变量 > PATH > 仓库 tools/pgsql/bin，不写盘符）
        exe = _resolve_pg_dump()
        # 最长 300s：放线程池——同步跑会把事件循环整段卡住，期间全站请求与对话流冻结
        try:
            r = await asyncio.to_thread(
                subprocess.run,
                [exe, "-Fc", "-h", host, "-p", port, "-U", user, "-f", dst, dbname],
                env=env, capture_output=True, timeout=300)
        except FileNotFoundError:
            raise HTTPException(500, "未找到 pg_dump：请安装 PostgreSQL 客户端工具，或用 HANHAI_PG_DUMP 指定路径")
        if r.returncode != 0:
            raise HTTPException(500, f"pg_dump 失败: {r.stderr.decode('utf-8', 'replace')[:200]}")
    else:
        import sqlite3
        name = f"hanhai-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
        dst = _os.path.join(_BACKUP_DIR, name)
        def _sqlite_backup():
            src_conn = sqlite3.connect(DB_PATH)
            try:
                out_conn = sqlite3.connect(dst)
                try:
                    src_conn.backup(out_conn)      # 在线一致性备份（含 WAL 内容）
                finally:
                    out_conn.close()
            finally:
                src_conn.close()
        await asyncio.to_thread(_sqlite_backup)   # 文件级拷贝不放事件循环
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
        if f.startswith("hanhai-") and (f.endswith(".db") or f.endswith(".dump")):
            p = _os.path.join(_BACKUP_DIR, f)
            out.append({"file": f, "bytes": _os.path.getsize(p),
                        "ts": _time.strftime("%m-%d %H:%M", _time.localtime(_os.path.getmtime(p)))})
    return out[:30]


class RestoreIn(BaseModel):
    file: str


@router.post("/sys/restore")
async def sys_restore(b: RestoreIn, u=Depends(require_role("sys"))):
    import shutil
    from ..db import IS_PG
    base = _os.path.basename(b.file)
    src = _os.path.join(_BACKUP_DIR, base)
    if IS_PG:
        raise HTTPException(400, "PG 模式恢复走离线流程：下载 .dump 备份后 "
                                 "pg_restore -h 127.0.0.1 -U hanhai -d <新库> --clean 再切换"
                                 "（在线整库替换会断全部会话，不做自动化）")
    if not base.startswith("hanhai-") or not base.endswith(".db") or not _os.path.isfile(src):
        raise HTTPException(404, "备份文件不存在")
    pending = DB_PATH + ".pending-restore"
    # 不直接覆盖运行中的库：重启时由 lifespan 原子替换（拷贝放线程池）
    await asyncio.to_thread(shutil.copy, src, pending)
    async with async_session() as s:
        await write(s, u.username, "sys_restore", f"{base}（重启后生效）")
        await s.commit()
    return {"ok": True, "msg": "恢复副本已暂存，重启服务后自动替换生效（systemctl restart hanhai）"}
