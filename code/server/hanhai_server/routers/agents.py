"""技能与助手专家：用户自建 → 好友只读共享 → 组织双审发布（与知识库完全同构的生命周期）。

- kind=skill    → 对话输入卡「技能」选择器（key 形如 db:{id}）
- kind=assistant → 专家助手（对话场景 key 形如 agent:{id}，含人格提示词与建议问题）
- 内置技能仍在 skills.py 静态注册表；本模块只管用户自建与流转
- 密级不适用于提示词本身，但发布/共享全程写审计；组织发布双审与知识库一致
"""
import datetime as dt
import io
import json
import zipfile

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import config as cfg

from ..auth import current_user, require_role
from ..audit import write
from ..db import (Agent, AgentShare, Approval, Friendship, Notification,
                  Team, TeamMember, User, async_session)
from .social import _now, _pair

router = APIRouter(prefix="/api", tags=["agents"])

KINDS = {"skill": "技能", "assistant": "助手"}


async def agent_visible(s: AsyncSession, a: Agent, u: User) -> bool:
    """可见性：本人 / 好友共享 / 组织发布且我是成员 / 全局发布。"""
    if a.owner == u.username:
        return True
    if a.owner == "" and u.role == "sys":
        return True          # sys 可见全部全局技能（含已下架，便于重新上架）
    if a.pub_status == "published" and a.org_id == 0:
        return True
    shared = (await s.execute(
        select(AgentShare).where(AgentShare.agent_id == a.id,
                                 AgentShare.to_user == u.username))).scalar_one_or_none()
    if shared:
        return True
    if a.pub_status == "published" and a.org_id:
        member = (await s.execute(
            select(TeamMember).where(TeamMember.team_id == a.org_id,
                                     TeamMember.username == u.username))).scalar_one_or_none()
        if member:
            return True
        team = await s.get(Team, a.org_id)   # 组长可能不在成员表：同样可见自己组内发布物
        if team and team.owner == u.username:
            return True
    return False


def _pub_pending(a: Agent) -> bool:
    return a.pub_status in ("pending_leader", "pending_sec")


@router.get("/agents")
async def list_agents(kind: str = "assistant", u=Depends(current_user)):
    if kind not in KINDS:
        raise HTTPException(400, "类型非法")
    async with async_session() as s:
        rows = (await s.execute(
            select(Agent).where(Agent.kind == kind))).scalars().all()
        out = []
        for a in rows:
            if not await agent_visible(s, a, u):
                continue
            shared = (await s.execute(
                select(AgentShare).where(AgentShare.agent_id == a.id,
                                         AgentShare.to_user == u.username))).scalar_one_or_none()
            out.append({"id": a.id, "kind": a.kind, "name": a.name, "desc": a.desc,
                        "chips": a.chips or [], "owner": a.owner,
                        "model": a.model or "",
                        "pub_status": a.pub_status, "org_id": a.org_id,
                        "mine": a.owner == u.username,
                        "shared_to_me": bool(shared)})
        return out


class AgentIn(BaseModel):
    kind: str
    name: str
    desc: str = ""
    prompt: str
    chips: list[str] | None = None   # 仅 assistant
    model: str = ""                  # 绑定的对话模型（DAP：应用参数已配好；空=用户自选）
    as_global: bool = False          # sys 上架为全局技能（全员可用）


def _validate(b: AgentIn):
    if b.kind not in KINDS:
        raise HTTPException(400, "类型非法")
    if not (1 <= len(b.name.strip()) <= 32):
        raise HTTPException(400, "名称须为 1-32 字")
    if not (10 <= len(b.prompt.strip()) <= 4000):
        raise HTTPException(400, "提示词须为 10-4000 字")
    if len(b.desc) > 120:
        raise HTTPException(400, "描述不超过 120 字")
    chips = [c.strip()[:40] for c in (b.chips or []) if c.strip()][:5]
    return b.name.strip(), (b.desc or "").strip()[:120], b.prompt.strip(), chips


class DraftIn(BaseModel):
    desc: str               # 一句话需求描述


@router.post("/agents/import")
async def agent_import(file: UploadFile = File(...), u=Depends(current_user)):
    """导入 SKILL.md 技能包（D39，gap#8）：zip 内须含 SKILL.md（YAML 头 name/description + 正文提示词）。
    只解析不落库，返回草稿回填创建表单；正式创建/发布仍走既有通道（与 AI 起草同口径）。
    安全：仅收 .md（≤20 个 / 总 2MB），防 zip-slip，写审计。"""
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "仅支持 .zip 技能包")
    data = await file.read()
    if len(data) > 2 * 1024 * 1024:
        raise HTTPException(400, "技能包过大（>2MB）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        raise HTTPException(400, "zip 解析失败")
    skill_md, n_md = "", 0
    for info in zf.infolist():
        if info.is_dir() or info.file_size > 512 * 1024:
            continue
        name = info.filename.replace("\\", "/").lstrip("/")
        segs = name.split("/")
        if (not name.lower().endswith(".md") or n_md >= 20
                or any(s in ("", ".", "..") for s in segs) or ":" in name):
            continue
        n_md += 1
        if segs[-1].lower() == "skill.md":
            skill_md = zf.read(info).decode("utf-8", "replace")
    if not skill_md:
        raise HTTPException(400, "包内未找到 SKILL.md（须含 YAML 头 name/description 与正文提示词）")
    # 解析 YAML 头（--- 包裹）+ 正文；无头则整文当提示词
    name, desc, body = "", "", skill_md.strip()
    if body.startswith("---"):
        parts = body.split("---", 2)
        if len(parts) >= 3:
            head, body = parts[1], parts[2].strip()
            for ln in head.splitlines():
                if ":" not in ln:
                    continue
                k, v = ln.split(":", 1)
                k, v = k.strip().lower(), v.strip().strip("\"'")
                if k == "name" and not name:
                    name = v[:32]
                elif k in ("description", "desc") and not desc:
                    desc = v[:120]
    prompt = (body or skill_md).strip()[:4000]
    if not name:
        name = (file.filename or "导入技能")[:-4][:16].strip() or "导入技能"
    if not desc:
        desc = (prompt.splitlines()[0] if prompt else "")[:60]
    if len(prompt) < 10:
        raise HTTPException(400, "SKILL.md 正文过短（提示词须 ≥10 字）")
    async with async_session() as s:
        await write(s, u.username, "agent_import", f"{name}（{n_md} 个 md）")
        await s.commit()
    return {"ok": True, "name": name, "desc": desc, "prompt": prompt, "files": n_md}


@router.post("/agents/draft")
async def agent_draft(b: DraftIn, u=Depends(current_user)):
    """AI 起草技能（D38）：一句话需求 → {name, desc, prompt} 回填创建表单。
    只出草稿不落库；正式创建/发布仍走既有通道（发布经组长+保密管理员双审）。"""
    need = (b.desc or "").strip()[:500]
    if len(need) < 4:
        raise HTTPException(400, "请先描述想要的技能（至少 4 个字）")
    _name = cfg.user_default_model(u.username)
    _base, _key = cfg.llm_target(_name)
    if not _base:
        return {"live": False, "name": "", "desc": "", "prompt": "",
                "error": "未配置推理端点"}
    prompt = ("把用户需求写成一条「瀚海明微」平台的技能草稿。技能＝调用大模型时的提示词模板。"
              '严格只输出 JSON（不要代码块、不要解释）：{"name":"技能名(2-12字)",'
              '"desc":"一句话用途(10-40字)","prompt":"完整提示词：第二人称（你是……），'
              '写清角色、适用场景、执行步骤、输出格式与注意事项，150-400字"}\n'
              f"用户需求：{need}")
    headers = {"Authorization": f"Bearer {_key}"} if _key else {}
    try:
        async with httpx.AsyncClient(timeout=90) as cli:
            resp = await cli.post(f"{_base}/chat/completions", headers=headers,
                                  json={"model": _name, "stream": False, "max_tokens": 900,
                                        "thinking": {"type": "disabled"},
                                        "messages": [{"role": "user", "content": prompt}]})
            resp.raise_for_status()
            raw = (resp.json()["choices"][0]["message"]["content"] or "").strip()
            from ..usage import log_usage_mixed
            await log_usage_mixed(u.username, _name, resp.json().get("usage"),
                                  prompt, raw, scene="draft")
    except Exception as e:
        return {"live": False, "name": "", "desc": "", "prompt": "", "error": str(e)[:120]}
    txt = raw.strip().strip("`")
    if txt[:4].lower() == "json":
        txt = txt[4:]
    try:
        j = json.loads(txt[txt.find("{"):txt.rfind("}") + 1])
        name = str(j.get("name", "")).strip()[:32]
        desc = str(j.get("desc", "")).strip()[:120]
        pr = str(j.get("prompt", "")).strip()
    except Exception:
        name, desc, pr = "", "", ""
    if not pr:                       # JSON 解析失败：整段输出当提示词兜底，别让用户白等
        pr, name, desc = raw[:2000], need[:12], need[:40]
    async with async_session() as s:
        await write(s, u.username, "agent_draft", need[:40])
        await s.commit()
    return {"live": True, "name": name, "desc": desc, "prompt": pr}


@router.post("/agents")
async def agent_create(b: AgentIn, u=Depends(current_user)):
    name, desc, prompt, chips = _validate(b)
    if b.as_global and u.role != "sys":
        raise HTTPException(403, "仅系统管理员可上架全局技能")
    async with async_session() as s:
        if b.as_global:
            a = Agent(kind="skill", name=name, desc=desc, prompt=prompt,
                      owner="", pub_status="published", ts=_now())
            s.add(a)
            await write(s, u.username, "skill_publish", f"全局技能 {name}")
            await s.commit()
            return {"id": a.id, "key": f"db:{a.id}", "global": True}
        mine = (await s.execute(
            select(Agent).where(Agent.owner == u.username))).scalars().all()
        if len(mine) >= 20:
            raise HTTPException(400, "自建技能/助手总数已达上限（20）")
        a = Agent(kind=b.kind, name=name, desc=desc, prompt=prompt, chips=chips,
                  model=b.model.strip()[:64], owner=u.username, ts=_now())
        s.add(a)
        await write(s, u.username, "agent_create",
                    f"{KINDS[b.kind]} {name}")
        await s.commit()
        return {"id": a.id, "key": (f"db:{a.id}" if b.kind == "skill" else f"agent:{a.id}")}


@router.post("/agents/{aid}/shelve")
async def agent_shelve(aid: int, u=Depends(require_role("sys"))):
    """全局技能上架/下架（sys；只针对 owner 为空的全局条目）。"""
    async with async_session() as s:
        a = await s.get(Agent, aid)
        if not a or a.owner != "":
            raise HTTPException(404, "全局技能不存在")
        a.pub_status = "private" if a.pub_status == "published" else "published"
        await write(s, u.username,
                    "skill_unshelve" if a.pub_status == "private" else "skill_publish",
                    a.name)
        await s.commit()
        return {"ok": True, "pub_status": a.pub_status}


class AgentPatch(BaseModel):
    name: str
    desc: str = ""
    prompt: str
    chips: list[str] | None = None
    model: str = ""


@router.post("/agents/{aid}/update")
async def agent_update(aid: int, b: AgentPatch, u=Depends(current_user)):
    name, desc, prompt, chips = _validate(AgentIn(kind="assistant", name=b.name,
                                                  desc=b.desc, prompt=b.prompt, chips=b.chips))
    async with async_session() as s:
        a = await s.get(Agent, aid)
        if not a or a.owner != u.username:
            raise HTTPException(404, "仅创建者可编辑")
        if _pub_pending(a):
            raise HTTPException(400, "发布审核进行中，暂不可编辑")
        was_published = a.pub_status == "published"
        a.name, a.desc, a.prompt, a.chips = name, desc, prompt, chips
        a.model = b.model.strip()[:64]
        if was_published:
            # 提示词即发布内容：编辑后原双审结论失效 → 自动转私有，重新发布需再走双审
            a.pub_status, a.org_id = "private", 0
        await write(s, u.username, "agent_update",
                    f"{KINDS[a.kind]} {name}" + ("（已发布内容被修改，自动下线待重新双审）"
                                                 if was_published else ""))
        await s.commit()
        return {"ok": True, "unpublished": was_published}


@router.delete("/agents/{aid}")
async def agent_delete(aid: int, u=Depends(current_user)):
    async with async_session() as s:
        a = await s.get(Agent, aid)
        if not a or a.owner != u.username:
            raise HTTPException(404, "仅创建者可删除")
        if _pub_pending(a):
            raise HTTPException(400, "发布审核进行中，不可删除")
        for sh in (await s.execute(
                select(AgentShare).where(AgentShare.agent_id == aid))).scalars().all():
            await s.delete(sh)
        await s.delete(a)
        await write(s, u.username, "agent_delete", f"{KINDS[a.kind]} {a.name}")
        await s.commit()
        return {"ok": True}


# ---------- 好友共享（只读使用） ----------
class ShareIn(BaseModel):
    username: str


async def _my_agent(s, aid: int, me: str) -> Agent:
    a = await s.get(Agent, aid)
    if not a or a.owner != me:
        raise HTTPException(404, "技能/助手不存在或非您所有")
    return a


@router.get("/agents/{aid}/shares")
async def share_list(aid: int, u=Depends(current_user)):
    async with async_session() as s:
        await _my_agent(s, aid, u.username)
        rows = (await s.execute(
            select(AgentShare).where(AgentShare.agent_id == aid))).scalars().all()
        return [{"to_user": r.to_user, "ts": r.ts} for r in rows]


@router.post("/agents/{aid}/share")
async def share_add(aid: int, b: ShareIn, u=Depends(current_user)):
    async with async_session() as s:
        a = await _my_agent(s, aid, u.username)
        target = b.username.strip()
        fr = (await s.execute(
            select(Friendship).where(_pair(u.username, target)).limit(1))).scalar_one_or_none()
        if not fr or fr.status != "accepted":
            raise HTTPException(400, "仅可共享给已确认的好友")
        dup = (await s.execute(
            select(AgentShare).where(AgentShare.agent_id == aid,
                                     AgentShare.to_user == target).limit(1))).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "已共享给该好友")
        s.add(AgentShare(agent_id=aid, to_user=target, granted_by=u.username, ts=_now()))
        s.add(Notification(username=target, title=f"{KINDS[a.kind]}共享",
                           body=f"{u.display_name} 将「{a.name}」共享给您（可在对话中使用）",
                           ts=_now()))
        await write(s, u.username, "agent_share", f"{a.name} -> {target}（只读）")
        await s.commit()
        return {"ok": True}


@router.delete("/agents/{aid}/share/{username}")
async def share_del(aid: int, username: str, u=Depends(current_user)):
    async with async_session() as s:
        a = await _my_agent(s, aid, u.username)
        sh = (await s.execute(
            select(AgentShare).where(AgentShare.agent_id == aid,
                                     AgentShare.to_user == username))).scalar_one_or_none()
        if not sh:
            raise HTTPException(404, "共享记录不存在")
        await s.delete(sh)
        await write(s, u.username, "agent_unshare", f"{a.name} x {username}")
        await s.commit()
        return {"ok": True}


# ---------- 双审发布（与知识库同构） ----------
class PublishIn(BaseModel):
    target: str                 # org / global
    org_id: int = 0


@router.post("/agents/{aid}/publish")
async def agent_publish(aid: int, b: PublishIn, u=Depends(current_user)):
    if b.target not in ("org", "global"):
        raise HTTPException(400, "发布目标非法")
    async with async_session() as s:
        a = await _my_agent(s, aid, u.username)
        if a.pub_status not in ("private", "rejected"):
            raise HTTPException(400, "当前状态不可发起发布")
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
        note = f"agent_id={a.id};org_id={b.org_id if b.target == 'org' else 0};target={b.target}"
        s.add(Approval(kind="agent_pub", obj=f"「{a.name}」{KINDS[a.kind]} → {dest}",
                       applicant=u.username, note=note, ts=_now(),
                       stage=stage, assignee=assignee))
        a.pub_status = "pending_leader" if stage == 1 else "pending_sec"
        if assignee and not assignee.startswith("role:"):
            s.add(Notification(username=assignee, title="发布待审（内容审）",
                               body=f"{u.display_name} 申请发布{KINDS[a.kind]}「{a.name}」到 {dest}",
                               ts=_now()))
        await write(s, u.username, "agent_publish_apply", f"{a.name} -> {dest}")
        await s.commit()
        return {"ok": True, "status": a.pub_status}
