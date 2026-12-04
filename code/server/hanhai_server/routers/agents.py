"""技能与助手专家：用户自建 → 好友只读共享 → 组织双审发布（与知识库完全同构的生命周期）。

- kind=skill    → 对话输入卡「技能」选择器（key 形如 db:{id}）
- kind=assistant → 专家助手（对话场景 key 形如 agent:{id}，含人格提示词与建议问题）
- 内置技能仍在 skills.py 静态注册表；本模块只管用户自建与流转
- 提示词按发布 / 共享范围控制可见性，发布/共享全程写审计；组织发布双审与知识库一致
"""
import io
import json
import zipfile

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..llm_client import build_chain, complete
from ..auth import require_menu, require_role
from ..audit import write
from ..db import (Agent, AgentShare, Approval, Friendship, Notification,
                  Team, TeamMember, User, async_session)
from ..retrieval import _visible_ids, visible_kbs   # D156：绑定知识库的可见性校验与名称回显
from ..textproc import content_sig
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
async def list_agents(kind: str = "assistant", u=Depends(require_menu("assistant", "chat", "sysset"))):
    if kind not in KINDS:
        raise HTTPException(400, "类型非法")
    async with async_session() as s:
        rows = (await s.execute(
            select(Agent).where(Agent.kind == kind))).scalars().all()
        # D156：绑定知识库的名称只回显请求人自己看得见的库（别人的私有库连名字都不给）
        names = {k.id: k.name for k in await visible_kbs(s, u)}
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
                        "kb_ids": list(a.kb_ids or []), "kb_mode": a.kb_mode or "ref",
                        "kb_names": [names[x] for x in (a.kb_ids or []) if x in names],
                        "pub_status": a.pub_status, "org_id": a.org_id,
                        "mine": a.owner == u.username,
                        "shared_to_me": bool(shared)})
        return out


@router.get("/agents/{aid}")
async def get_agent(aid: int, u=Depends(require_menu("assistant", "chat", "sysset"))):
    """单个详情（D156）。提示词只下发给创建者本人——编辑时要回填；列表接口照旧不带提示词（防拖库），
    共享 / 发布给别人的只给卡片字段。"""
    async with async_session() as s:
        a = await s.get(Agent, aid)
        if not a or not await agent_visible(s, a, u):
            raise HTTPException(404, "技能/专家不存在")
        names = {k.id: k.name for k in await visible_kbs(s, u)}
        out = {"id": a.id, "kind": a.kind, "name": a.name, "desc": a.desc or "", "chips": a.chips or [],
               "model": a.model or "", "pub_status": a.pub_status,
               "kb_ids": list(a.kb_ids or []), "kb_mode": a.kb_mode or "ref",
               "kb_names": [names[x] for x in (a.kb_ids or []) if x in names],
               "mine": a.owner == u.username}
        if a.owner == u.username:
            out["prompt"] = a.prompt
        return out


KB_MODES = ("basis", "ref")      # D156：绑定知识库的用途——依据（库内没有就明说）/ 参考（当写作素材）


async def _check_kbs(s, ids, mode, u):
    """D156：绑定的知识库只收整数 id、最多 10 个、必须存在且创建者自己看得见（防把别人的私有库 id 填进来
    借专家去探）。用途不在 KB_MODES 里按「参考」。"""
    mode = mode if mode in KB_MODES else "ref"
    picked = sorted({x for x in (ids or []) if isinstance(x, int) and not isinstance(x, bool)})[:10]
    if picked:
        vis = await _visible_ids(s, u)
        if any(x not in vis for x in picked):
            raise HTTPException(400, "绑定的知识库里有不存在或您无权访问的库")
    return picked, mode


class AgentIn(BaseModel):
    kind: str
    name: str
    desc: str = ""
    prompt: str
    chips: list[str] | None = None   # 仅 assistant
    model: str = ""                  # 绑定的对话模型（DAP：应用参数已配好；空=用户自选）
    as_global: bool = False          # sys 上架为全局技能（全员可用）
    kb_ids: list[int] | None = None  # D156：绑定的知识库（对话时自动在这些库里检索）
    kb_mode: str | None = None       # D156：basis 依据 / ref 参考（缺省 ref）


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


def _loc(v) -> str:
    """专家包清单里的文案可以是字符串，也可以是 {zh, en}：取中文，没有就取英文。"""
    if isinstance(v, dict):
        return str(v.get("zh") or v.get("en") or next(iter(v.values()), "") or "").strip()
    return str(v or "").strip()


def _md_body(text: str) -> str:
    """Markdown 正文：去掉开头的 YAML 头（--- 包裹的 name / description 等），只留正文。"""
    t = (text or "").strip()
    if t.startswith("---"):
        parts = t.split("---", 2)
        if len(parts) >= 3:
            t = parts[2].strip()
    return t


@router.post("/agents/import")
async def agent_import(file: UploadFile = File(...), u=Depends(require_menu("assistant"))):
    """导入技能包 / 专家包，只解析不落库，返回草稿回填创建表单；正式创建 / 发布仍走既有通道。
    - D39：zip 里有一份 SKILL.md（YAML 头 name / description + 正文提示词）→ 技能。
    - D156：兼容目录式专家包（与 Octop / Anthropic Agent Skills 同形）：根目录（或唯一一层子目录）有
      manifest.json，人设写在 SOUL.md 等根目录 Markdown 里，skills/<名称>/SKILL.md 是附带技能——
      人设与各技能正文按顺序拼成一条提示词；清单里的名称 / 简介 / 快捷提示一并回填。
    安全：仅收 .md / manifest.json（≤20 个 md / 总 2MB），不解压落盘（没有 zip-slip 的落点），写审计。"""
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "仅支持 .zip 技能包")
    data = await file.read(2 * 1024 * 1024 + 1)     # D147 / HH-08：带上限读，超限的只多读 1 字节
    if len(data) > 2 * 1024 * 1024:
        raise HTTPException(400, "技能包过大（>2MB）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        raise HTTPException(400, "zip 解析失败")
    mds: dict[str, str] = {}
    manifest_txt, man_path, n_md = "", "", 0
    for info in zf.infolist():
        if info.is_dir() or info.file_size > 512 * 1024:
            continue
        name = info.filename.replace("\\", "/").lstrip("/")
        segs = name.split("/")
        if any(s in ("", ".", "..") for s in segs) or ":" in name:
            continue
        base = segs[-1].lower()
        if base == "manifest.json" and not manifest_txt and len(segs) <= 2:
            try:
                manifest_txt = zf.read(info).decode("utf-8", "replace")
                man_path = name
            except Exception:
                pass
            continue
        if not base.endswith(".md") or n_md >= 20:
            continue
        n_md += 1
        try:
            mds[name] = zf.read(info).decode("utf-8", "replace")
        except Exception:
            continue
    man = {}
    if manifest_txt:
        try:
            j = json.loads(manifest_txt)
            man = j if isinstance(j, dict) else {}
        except ValueError:
            man = {}
    # 包根＝清单所在的目录（清单在 zip 根上时包根就是根；在唯一一层子目录里时以那个目录为包根）
    root = (man_path.rsplit("/", 1)[0] + "/") if (man and "/" in man_path) else ""

    def _rel(n):
        return n[len(root):] if n.startswith(root) else None

    name, desc, chips, parts = "", "", [], []
    if man:
        name = _loc(man.get("label") or man.get("name") or man.get("id"))[:32]
        desc = _loc(man.get("description") or man.get("desc"))[:120]
        for q in (man.get("quick_prompts") or [])[:5]:
            p = _loc(q.get("prompt") or q.get("title")) if isinstance(q, dict) else str(q or "").strip()
            if p:
                chips.append(p[:40])
        # 人设：清单点名的根目录 Markdown，没点名就用 SOUL.md；都没有时把根目录的 Markdown 都算上
        root_mds = {_rel(n): t for n, t in mds.items() if _rel(n) and "/" not in _rel(n)}
        want = [f for f in (man.get("prompt_files") or []) if isinstance(f, str)]
        files = [f for f in want if f in root_mds] or ([x for x in ("SOUL.md", "IDENTITY.md", "AGENTS.md") if x in root_mds]
                                                        or list(root_mds))
        parts = [_md_body(root_mds[f]) for f in files if _md_body(root_mds[f])]
        # 附带技能：skills/<名称>/SKILL.md，正文接在人设之后
        for n, t in mds.items():
            segs = (_rel(n) or "").split("/")
            if len(segs) == 3 and segs[0] == "skills" and segs[2].lower() == "skill.md":
                body = _md_body(t)
                if body:
                    parts.append(f"## 技能：{segs[1]}\n{body}")
    skill_md = next((n for n in mds if n.rsplit("/", 1)[-1].lower() == "skill.md"), None)
    if not parts and skill_md:
        parts = [_md_body(mds[skill_md])]
        # 单文件技能包：名称 / 简介取 YAML 头的 name / description（D39 口径）
        head = mds[skill_md].strip().split("---", 2)[1] if mds[skill_md].strip().startswith("---") else ""
        for ln in head.splitlines():
            k, _, v = ln.partition(":")
            k, v = k.strip().lower(), v.strip().strip("\"'")
            if k == "name" and not name:
                name = v[:32]
            elif k in ("description", "desc") and not desc:
                desc = v[:120]
    prompt = "\n\n".join(parts).strip()[:4000]
    if not name:
        name = (_loc(man.get("id")) or (file.filename or "导入技能")[:-4])[:16].strip() or "导入技能"
    if not desc:
        desc = (prompt.splitlines()[0] if prompt else "")[:60]
    if len(prompt) < 10:
        raise HTTPException(400, "包内未找到可用的提示词（SKILL.md 或专家人设 SOUL.md 正文须 ≥10 字）")
    async with async_session() as s:
        await write(s, u.username, "agent_import", f"{name}（{n_md} 个 md）")
        await s.commit()
    return {"ok": True, "name": name, "desc": desc, "prompt": prompt, "files": n_md,
            "chips": chips, "packaged": bool(man)}   # packaged＝目录式专家包，创建时默认按「专家」


class DraftIn(BaseModel):
    desc: str               # 一句话需求描述
    kind: str = "assistant"    # D156：assistant＝专家（角色设定）/ skill＝技能（做事的要求），提示词措辞不同


@router.post("/agents/draft")
async def agent_draft(b: DraftIn, u=Depends(require_menu("assistant"))):
    """AI 起草技能（D38）：一句话需求 → {name, desc, prompt} 回填创建表单。
    只出草稿不落库；正式创建/发布仍走既有通道（发布经组长+保密管理员双审）。"""
    need = (b.desc or "").strip()[:500]
    if len(need) < 4:
        raise HTTPException(400, "请先描述想要的技能（至少 4 个字）")
    _chain = build_chain("", u.username)
    if not _chain:
        return {"live": False, "name": "", "desc": "", "prompt": "",
                "error": "未配置推理端点"}
    # D156：草稿按内置专家 / 技能同一副骨架写（角色 → 适用 → 做法 → 输出 → 依据与边界 → 自检），
    # 六段都要有——此前只要求「写清角色、步骤、格式」，模型给回来的多是三五句话，与一句话设定没差别
    _what, _how = (("专家", "回答问题时扮演的角色和工作方法（你是……）") if b.kind != "skill"
                   else ("技能", "做某一类事的要求（你是……助手）"))
    prompt = (f"把用户需求写成一条「瀚海明微」平台的{_what}设定。{_what}＝调用大模型时的提示词。"
              '严格只输出 JSON（不要代码块、不要解释）：{"name":"名称(2-12字)",'
              '"desc":"一句话说明：做什么、什么时候用它、不做什么(20-60字)",'
              '"prompt":"完整设定，用第二人称，按下面的骨架分六段、每段以【】开头，共 400-900 字：\\n'
              '【角色】身份和专长；\\n【适用】做什么、不做什么；\\n'
              f'【工作方法】分步写清怎么做事（1-5 步，每步一句话）；\\n【输出】交付物的结构模板；\\n'
              '【知识、依据与边界】哪些内容只能依据用户材料或知识库引用、找不到怎么办（留「____」）、不编造；\\n'
              '【自检】交付前内部核对什么，写明「内部完成，不写进回答」"}\n'
              f"用户需求：{need}")
    _stats: dict = {}
    try:
        raw = await complete([{"role": "user", "content": prompt}], _chain,
                             max_tokens=1600, stats=_stats,
                             utility=True)   # D145：智能体草案是无前缀小调用，走工具槽不碰会话槽
        from ..usage import log_usage_mixed
        await log_usage_mixed(u.username, _stats.get("model", ""),
                              _stats.get("usage"), prompt, raw, scene="draft")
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
        await write(s, u.username, "agent_draft", content_sig(need))
        await s.commit()
    return {"live": True, "name": name, "desc": desc, "prompt": pr}


@router.post("/agents")
async def agent_create(b: AgentIn, u=Depends(require_menu("assistant", "sysset"))):
    # 三员分立（2026-12-04 打分整改 5-8）：系统管理员对助手只有上架与查看——sysset 闸门只放行
    # as_global=true 的全局技能上架（系统设置「技能上架」卡），不能借它建个人助手 / 技能
    # （个人创建与发布双审是业务侧能力，system 管理员不碰业务内容）
    if u.role == "sys" and not b.as_global:
        raise HTTPException(403, "系统管理员不能创建个人助手/技能；全局技能请走「上架」（as_global）")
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
        kb_ids, kb_mode = await _check_kbs(s, b.kb_ids, b.kb_mode or "ref", u)   # D156
        a = Agent(kind=b.kind, name=name, desc=desc, prompt=prompt, chips=chips,
                  model=b.model.strip()[:64], owner=u.username, ts=_now(),
                  kb_ids=kb_ids, kb_mode=kb_mode)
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
    kb_ids: list[int] | None = None   # D156：None＝不改绑定；[]＝清空
    kb_mode: str | None = None        # D156：None＝不改用途


@router.post("/agents/{aid}/update")
async def agent_update(aid: int, b: AgentPatch, u=Depends(require_menu("assistant"))):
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
        # D156：绑定知识库（None＝不改，[]＝清空）。已发布的专家改绑定同样要重新走双审——与改提示词一个道理
        if b.kb_ids is not None:
            a.kb_ids, a.kb_mode = await _check_kbs(s, b.kb_ids, b.kb_mode or a.kb_mode or "ref", u)
        if was_published:
            # 提示词即发布内容：编辑后原双审结论失效 → 自动转私有，重新发布需再走双审
            a.pub_status, a.org_id = "private", 0
        await write(s, u.username, "agent_update",
                    f"{KINDS[a.kind]} {name}" + ("（已发布内容被修改，自动下线待重新双审）"
                                                 if was_published else ""))
        await s.commit()
        return {"ok": True, "unpublished": was_published}


@router.delete("/agents/{aid}")
async def agent_delete(aid: int, u=Depends(require_menu("assistant"))):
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


@router.get("/agents/{aid}/export")
async def agent_export(aid: int, u=Depends(require_menu("assistant"))):
    """导出专家包（D156）：内网之间拷文件是专家 / 技能的主要分发方式。包结构与 Octop / Anthropic Agent Skills
    的目录式专家包同形，导入端（/agents/import）能原样读回：
        manifest.json                    名称 / 说明 / 快捷提示（另记绑定的库名，供人核对）
        SOUL.md                          专家人设（kind=assistant）
        skills/<名称>/SKILL.md           技能（kind=skill，YAML 头带 name / description）
    只有创建者本人能导（2026-12-04 打分整改 5-8 起系统管理员不能导出，三员不碰业务内容）——
    包里是提示词正文，共享 / 发布给别人的不能带走。
    绑定知识库只写库名不写 id：换一套环境 id 对不上，导入后要重新绑定。"""
    from urllib.parse import quote
    async with async_session() as s:
        a = await s.get(Agent, aid)
        if not a or a.owner != u.username:
            raise HTTPException(404, "仅创建者可导出")
        names = {k.id: k.name for k in await visible_kbs(s, u)}
        data = {"kind": a.kind, "name": a.name, "desc": a.desc or "", "prompt": a.prompt or "",
                "chips": list(a.chips or []), "model": a.model or "",
                "kb_names": [names[x] for x in (a.kb_ids or []) if x in names],
                "kb_mode": a.kb_mode or "ref"}
        await write(s, u.username, "agent_export", f"{KINDS[a.kind]} {a.name}")
        await s.commit()
    manifest = {
        "id": f"hh-{aid}", "format": "hanhai-expert/1",
        "label": {"zh": data["name"]}, "description": {"zh": data["desc"]},
        "quick_prompts": [{"title": {"zh": c[:20]}, "prompt": {"zh": c}} for c in data["chips"][:5]],
        "kb_names": data["kb_names"], "kb_mode": data["kb_mode"], "model": data["model"],
    }
    safe = "".join(c if (c.isalnum() or c in "-_") else "-" for c in data["name"]).strip("-")[:40] or "expert"
    files = {"manifest.json": json.dumps(manifest, ensure_ascii=False, indent=2)}
    if data["kind"] == "assistant":
        files["SOUL.md"] = (data["prompt"].strip() or "（这个专家没有填写提示词）") + "\n"
    else:
        files[f"skills/{safe}/SKILL.md"] = (f"---\nname: {data['name']}\ndescription: {data['desc']}\n---\n\n"
                                            + (data["prompt"].strip() or "（这个技能没有填写提示词）") + "\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, t in files.items():
            zf.writestr(n, t)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(f"{data['name']}-专家包.zip")})


# ---------- 好友共享（只读使用） ----------
class ShareIn(BaseModel):
    username: str


async def _my_agent(s, aid: int, me: str) -> Agent:
    a = await s.get(Agent, aid)
    if not a or a.owner != me:
        raise HTTPException(404, "技能/助手不存在或非您所有")
    return a


@router.get("/agents/{aid}/shares")
async def share_list(aid: int, u=Depends(require_menu("assistant"))):
    async with async_session() as s:
        await _my_agent(s, aid, u.username)
        rows = (await s.execute(
            select(AgentShare).where(AgentShare.agent_id == aid))).scalars().all()
        return [{"to_user": r.to_user, "ts": r.ts} for r in rows]


@router.post("/agents/{aid}/share")
async def share_add(aid: int, b: ShareIn, u=Depends(require_menu("assistant"))):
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
async def share_del(aid: int, username: str, u=Depends(require_menu("assistant"))):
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
async def agent_publish(aid: int, b: PublishIn, u=Depends(require_menu("assistant"))):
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
