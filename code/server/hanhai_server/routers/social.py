"""社交与知识库生命周期：好友（双向确认，仅作共享授权载体）· 个人库 · 只读共享 · 双审发布。

发布状态机（个人库 → 组织/全局）：
  private → [提交发布] → pending_leader（组长内容审，stage1）
                       → pending_sec（安全保密管理员保密审，stage2）
                       → published（组织内可见 / 全局可见）／ rejected（任一票驳回）
直接申请全局发布时跳过组长环节（无组织归属，仅保密审一票）。
"""
import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select

from ..auth import current_user, require_menu
from ..audit import write
from ..db import (Approval, Chunk, Document, Friendship, KbGrant, KbShare,
                  KbSpace, Notification, Team, TeamMember, User, async_session)

router = APIRouter(prefix="/api", tags=["social"])


def _now() -> str:
    return dt.datetime.now().strftime("%m-%d %H:%M")


# ---------- 好友 ----------
def _pair(a: str, b: str):
    """好友对条件（注意用 & | 而非 and/or —— SQLAlchemy 表达式必须位运算）。"""
    return ((Friendship.requester == a) & (Friendship.addressee == b)) | \
           ((Friendship.requester == b) & (Friendship.addressee == a))


async def _notify(s, username: str, title: str, body: str):
    s.add(Notification(username=username, title=title, body=body, ts=_now()))


@router.get("/friends")
async def friends(u=Depends(require_menu("friends"))):
    """好友关系只回本人的；挂好友菜单闸门（2026-12-04 打分整改 5-8）：通讯录面（好友清单）此前只挂登录校验，
    三员账号、被保密员关掉「好友」菜单的账号都能查。好友是共享授权载体，friends 菜单被关＝共享通道一并关闭
    （知识库 / 助手页的共享选人弹窗拉不到好友列表，本就依赖好友关系）。"""
    async with async_session() as s:
        rows = (await s.execute(
            select(Friendship).where((Friendship.requester == u.username) |
                                     (Friendship.addressee == u.username)))).scalars().all()
        names, friends, incoming, outgoing = set(), [], [], []
        for f in rows:
            other = f.addressee if f.requester == u.username else f.requester
            names.add(other)
            if f.status == "accepted":
                friends.append({"username": other})
            elif f.addressee == u.username:
                incoming.append({"id": f.id, "username": other, "ts": f.ts})
            else:
                outgoing.append({"id": f.id, "username": other, "ts": f.ts})
        info = {}
        if names:
            us = (await s.execute(
                select(User).where(User.username.in_(names)))).scalars().all()
            info = {x.username: (x.display_name, x.dept) for x in us}
        for it in friends:
            it["display_name"], it["dept"] = info.get(it["username"], ("", ""))
        return {"friends": friends, "incoming": incoming, "outgoing": outgoing}


class FriendReq(BaseModel):
    username: str


@router.post("/friends/requests", dependencies=[Depends(require_menu("friends"))])
async def friend_request(b: FriendReq, u=Depends(current_user)):
    target = b.username.strip()
    if target == u.username:
        raise HTTPException(400, "不能加自己为好友")
    async with async_session() as s:
        t = (await s.execute(
            select(User).where(User.username == target))).scalar_one_or_none()
        if not t or t.status != "active":
            raise HTTPException(404, "用户不存在或已停用")
        exists = (await s.execute(select(Friendship).where(_pair(u.username, target))
                                  .limit(1))).scalar_one_or_none()   # limit(1)：并发重复合行时不炸
        if exists:
            raise HTTPException(400, "已发送过申请或已是好友")
        s.add(Friendship(requester=u.username, addressee=target, ts=_now()))
        await _notify(s, target, "好友申请",
                      f"{u.display_name}（{u.username}）请求加您为好友，可在「好友」页处理")
        await write(s, u.username, "friend_request", target)
        await s.commit()
        return {"ok": True}


async def _my_pending_request(s, rid: int, me: str) -> Friendship | None:
    f = await s.get(Friendship, rid)
    if not f or f.status != "pending" or f.addressee != me:
        raise HTTPException(404, "申请不存在或已处理")
    return f


@router.post("/friends/requests/{rid}/accept", dependencies=[Depends(require_menu("friends"))])
async def friend_accept(rid: int, u=Depends(current_user)):
    async with async_session() as s:
        f = await _my_pending_request(s, rid, u.username)
        f.status = "accepted"
        await _notify(s, f.requester, "好友申请已通过",
                      f"{u.display_name} 已接受您的好友申请，现在可以向 TA 共享知识库了")
        await write(s, u.username, "friend_accept", f.requester)
        await s.commit()
        return {"ok": True}


@router.post("/friends/requests/{rid}/reject", dependencies=[Depends(require_menu("friends"))])
async def friend_reject(rid: int, u=Depends(current_user)):
    async with async_session() as s:
        f = await _my_pending_request(s, rid, u.username)
        await s.delete(f)
        await write(s, u.username, "friend_reject", f.requester)
        await s.commit()
        return {"ok": True}


@router.delete("/friends/{username}", dependencies=[Depends(require_menu("friends"))])
async def friend_remove(username: str, u=Depends(current_user)):
    """解除好友：双向撤销知识库共享授权（共享随关系终止，防残留访问）。"""
    async with async_session() as s:
        f = (await s.execute(
            select(Friendship).where(_pair(u.username, username)).limit(1))).scalar_one_or_none()
        if not f:
            raise HTTPException(404, "不是好友关系")
        await s.delete(f)
        kbs = (await s.execute(select(KbSpace).where(KbSpace.owner.in_([u.username, username])))).scalars().all()
        if kbs:
            kb_ids = [k.id for k in kbs]
            shares = (await s.execute(
                select(KbShare).where(KbShare.kb_id.in_(kb_ids),
                                      KbShare.to_user.in_([u.username, username])))).scalars().all()
            for sh in shares:
                await s.delete(sh)
        await _notify(s, username, "好友关系已解除", f"{u.display_name} 解除了与您的好友关系，相关共享已撤销")
        await write(s, u.username, "friend_remove", username)
        await s.commit()
        return {"ok": True}


@router.get("/users/directory")
async def directory(q: str = "", u=Depends(require_menu("friends"))):
    """通讯录检索（加好友/共享选人用；只返回姓名部门）。挂好友菜单闸门（2026-12-04 打分整改 5-8）：
    通讯录对三员关闭——sec / audit / sys 没有 friends 菜单，照常 403。"""
    q = (q or "").strip()
    if not q:
        return []
    like = f"%{q}%"
    async with async_session() as s:
        rows = (await s.execute(
            select(User).where(User.status == "active", User.username != u.username,
                               (User.username.like(like)) | (User.display_name.like(like)))
            .limit(20))).scalars().all()
        return [{"username": r.username, "display_name": r.display_name, "dept": r.dept}
                for r in rows]


# ---------- 个人知识库 ----------
# 生命周期接口与知识库其它接口同一道菜单闸门 require_menu("kb")（2026-12-03 补）：此前只挂登录校验——三员账号、
# 以及被保密员关掉「知识库」菜单的账号，都能经接口直接建库 / 删库 / 共享 / 发布（页面入口拦得住，接口拦不住）。
class KbCreate(BaseModel):
    name: str
    embed_model: str = ""         # 向量化模型（DAP：空=系统默认；同组库建议选同一个，统一检索效果）


@router.post("/kb/spaces", dependencies=[Depends(require_menu("kb"))])
async def kb_create(b: KbCreate, u=Depends(current_user)):
    name = b.name.strip()
    if not (1 <= len(name) <= 64):
        raise HTTPException(400, "库名须为 1-64 字")
    embed = b.embed_model.strip()[:64]
    async with async_session() as s:
        mine = (await s.execute(
            select(KbSpace).where(KbSpace.owner == u.username))).scalars().all()
        if len(mine) >= 20:
            raise HTTPException(400, "个人库数量已达上限（20）")
        kb = KbSpace(name=name, scope="personal", owner=u.username,
                     pub_status="private", embed_model=embed,
                     note=f"个人库 · {u.display_name}")
        s.add(kb)
        await write(s, u.username, "kb_create",
                    name + (f"（向量：{embed}）" if embed else ""))
        await s.commit()
        return {"id": kb.id, "name": kb.name}


@router.delete("/kb/spaces/{kb_id}", dependencies=[Depends(require_menu("kb"))])
async def kb_delete(kb_id: int, u=Depends(current_user)):
    async with async_session() as s:
        kb = await s.get(KbSpace, kb_id)
        if not kb or kb.scope != "personal" or kb.owner != u.username:
            raise HTTPException(404, "个人库不存在")
        if kb.pub_status.startswith("pending"):
            raise HTTPException(400, "发布审核进行中，不可删除（可先等审核完成或被驳回）")
        # 引用该库的定时任务先回收：sched_tasks.kb_id 有外键，不清理则提交时违例（500）
        from .sched import purge_tasks_for_kb
        await purge_tasks_for_kb(s, kb_id, kb.name)
        # 条目与切片批量删除（原为逐文档、逐切片加载后逐条 DELETE：千级切片的库要跑
        # 数千条语句并长时间占住事务）。先删切片再删条目（外键顺序）
        await s.execute(delete(Chunk).where(Chunk.doc_id.in_(
            select(Document.id).where(Document.kb_id == kb_id)))
            .execution_options(synchronize_session=False))
        await s.execute(delete(Document).where(Document.kb_id == kb_id)
                        .execution_options(synchronize_session=False))
        for sh in (await s.execute(
                select(KbShare).where(KbShare.kb_id == kb_id))).scalars().all():
            await s.delete(sh)
        for g in (await s.execute(
                select(KbGrant).where(KbGrant.kb_id == kb_id))).scalars().all():
            await s.delete(g)
        await s.delete(kb)
        await write(s, u.username, "kb_delete", kb.name)
        await s.commit()
        return {"ok": True}


# ---------- 只读共享（好友） ----------
class ShareIn(BaseModel):
    username: str


async def _my_kb(s, kb_id: int, me: str) -> KbSpace:
    kb = await s.get(KbSpace, kb_id)
    if not kb or kb.owner != me:
        raise HTTPException(404, "知识库不存在或非您所有")
    return kb


@router.get("/kb/spaces/{kb_id}/shares", dependencies=[Depends(require_menu("kb"))])
async def share_list(kb_id: int, u=Depends(current_user)):
    async with async_session() as s:
        await _my_kb(s, kb_id, u.username)
        rows = (await s.execute(
            select(KbShare).where(KbShare.kb_id == kb_id))).scalars().all()
        return [{"to_user": r.to_user, "ts": r.ts} for r in rows]


@router.post("/kb/spaces/{kb_id}/share", dependencies=[Depends(require_menu("kb"))])
async def share_add(kb_id: int, b: ShareIn, u=Depends(current_user)):
    async with async_session() as s:
        kb = await _my_kb(s, kb_id, u.username)
        target = b.username.strip()
        fr = (await s.execute(
            select(Friendship).where(_pair(u.username, target)).limit(1))).scalar_one_or_none()
        if not fr or fr.status != "accepted":
            raise HTTPException(400, "仅可共享给已确认的好友")
        dup = (await s.execute(
            select(KbShare).where(KbShare.kb_id == kb_id,
                                  KbShare.to_user == target).limit(1))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "已共享给该好友")
        s.add(KbShare(kb_id=kb_id, to_user=target, granted_by=u.username, ts=_now()))
        await _notify(s, target, "知识库共享",
                      f"{u.display_name} 将「{kb.name}」共享给您（只读）")
        await write(s, u.username, "kb_share", f"{kb.name} -> {target}（只读）")
        await s.commit()
        return {"ok": True}


@router.delete("/kb/spaces/{kb_id}/share/{username}", dependencies=[Depends(require_menu("kb"))])
async def share_del(kb_id: int, username: str, u=Depends(current_user)):
    async with async_session() as s:
        kb = await _my_kb(s, kb_id, u.username)
        sh = (await s.execute(
            select(KbShare).where(KbShare.kb_id == kb_id,
                                  KbShare.to_user == username))).scalar_one_or_none()
        if not sh:
            raise HTTPException(404, "共享记录不存在")
        await s.delete(sh)
        await _notify(s, username, "共享已撤销", f"{u.display_name} 撤销了「{kb.name}」对您的共享")
        await write(s, u.username, "kb_unshare", f"{kb.name} x {username}")
        await s.commit()
        return {"ok": True}


# ---------- 双审发布 ----------
class PublishIn(BaseModel):
    target: str                 # org=组织内 / global=全局公开
    org_id: int = 0


@router.post("/kb/spaces/{kb_id}/publish", dependencies=[Depends(require_menu("kb"))])
async def kb_publish(kb_id: int, b: PublishIn, u=Depends(current_user)):
    if b.target not in ("org", "global"):
        raise HTTPException(400, "发布目标非法")
    async with async_session() as s:
        kb = await _my_kb(s, kb_id, u.username)
        if kb.pub_status not in ("private", "rejected"):
            raise HTTPException(400, "当前状态不可发起发布（审核中或已发布）")
        assignee, dest, stage = "", "", 1
        if b.target == "org":
            team = await s.get(Team, b.org_id)
            if not team:
                raise HTTPException(404, "组织不存在")
            members = (await s.execute(
                select(TeamMember).where(TeamMember.team_id == team.id))).scalars().all()
            if u.username != team.owner and u.username not in [m.username for m in members]:
                raise HTTPException(403, "您不是该组织成员，不能发布到该组织")
            dest = team.name
            if u.username == team.owner:
                # 组长本人发布：内容审会变成自审自批（制度禁止）→ 跳过内容审直达保密审
                assignee, stage = "role:sec", 2
            else:
                assignee = team.owner
        else:
            assignee, dest, stage = "role:sec", "全局公开", 2
        note = f"kb_id={kb.id};org_id={b.org_id if b.target == 'org' else 0};target={b.target}"
        s.add(Approval(kind="kbspace_pub", obj=f"「{kb.name}」→ {dest}",
                       applicant=u.username, note=note, ts=_now(),
                       stage=stage, assignee=assignee))
        kb.pub_status = "pending_leader" if stage == 1 else "pending_sec"
        if assignee and not assignee.startswith("role:"):
            await _notify(s, assignee, "发布待审（内容审）",
                          f"{u.display_name} 申请将「{kb.name}」发布到 {dest}，请审批")
        await write(s, u.username, "kb_publish_apply", f"{kb.name} -> {dest}")
        await s.commit()
        return {"ok": True, "status": kb.pub_status}


@router.post("/kb/spaces/{kb_id}/unpublish", dependencies=[Depends(require_menu("kb"))])
async def kb_unpublish(kb_id: int, u=Depends(current_user)):
    """撤回发布（owner，published 状态）：转回私有。
    与双审一致——已发布库的内容要变更（增删条目），必须先撤回、改完重新走双审。"""
    async with async_session() as s:
        kb = await _my_kb(s, kb_id, u.username)
        if kb.pub_status != "published":
            raise HTTPException(400, "仅已发布的库可撤回（审核中的单子请等审批或驳回）")
        kb.pub_status, kb.org_id = "private", 0
        if kb.scope == "global":       # 全局发布时 scope 被提升，撤回时还原为个人库
            kb.scope = "personal"
        await write(s, u.username, "kb_unpublish",
                    f"{kb.name}（组织内/全局可见性已收回）")
        await s.commit()
        return {"ok": True, "status": kb.pub_status}
