"""记忆系统路由（F-B，D98）：四类记忆（偏好/事实/经验/事件）· 显式+自动蒸馏双写 ·
prompt 注入（字符预算封顶）·「我的记忆」可查可改可删 · 自动蒸馏可关（D-2 默认开）。

涉密红线：记忆带 owner（username）+ scope，读取/写入/删除一律 SQL 过滤（记忆随
权限走，不跨账号）；蒸馏与增删改动作记 meta 入审计链（内容不进审计，沿「对话
内容不进审计」口径）；蒸馏失败永远静默（不炸对话主链）。
"""
import datetime as dt
import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..auth import current_user, require_menu
from ..audit import write, write_bg
from ..db import Memory, Setting, User, async_session

# 菜单闸门：「我的记忆」在可分配菜单池里，保密员关掉后接口必须同样拒绝（非只藏入口）
router = APIRouter(prefix="/api", tags=["memory"], dependencies=[Depends(require_menu("memory"))])

_KINDS = ("pref", "fact", "exp", "event")
KIND_LABELS = {"pref": "偏好", "fact": "事实", "exp": "经验", "event": "事件"}
MEM_CAP = 200          # 每账号记忆上限（防蒸馏膨胀）
INJECT_MAX = 8         # 单轮注入条数上限
INJECT_CHARS = 500     # 单轮注入字符预算（≈500 token 中文）


def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


async def _auto_on(s, username: str) -> bool:
    """自动蒸馏开关（D-2 默认开）：Setting 键 mem_auto:{user}，"0"=关。"""
    row = await s.get(Setting, f"mem_auto:{username}")
    return (row.value != "0") if row else True


async def memory_block(username: str, kb_ids=None, scene: str = "") -> str:
    """prompt 组装阶段的记忆注入块（chat.py 调用）：个人域 + 命中 scope 的记忆，
    按命中数+新近排序取前 INJECT_MAX 条、总长 ≤ INJECT_CHARS。
    返回空串=无记忆不注入；命中计数写库（反馈信号，失败不影响注入）。"""
    try:
        async with async_session() as s:
            rows = (await s.execute(
                select(Memory).where(Memory.username == username)
                .order_by(Memory.hits.desc(), Memory.id.desc())
                .limit(INJECT_MAX * 3))).scalars().all()
            scope_keys = {f"kb:{k}" for k in (kb_ids or [])}
            if scene:
                scope_keys.add(f"assistant:{scene}")
            picked = [m for m in rows
                      if m.scope == "personal" or m.scope_key in scope_keys][:INJECT_MAX]
            if not picked:
                return ""
            lines, used = [], 0
            for m in picked:
                t = f"（{KIND_LABELS.get(m.kind, m.kind)}）{(m.content or '')[:80]}"
                if used + len(t) > INJECT_CHARS:
                    break
                lines.append("- " + t)
                used += len(t)
                m.hits = (m.hits or 0) + 1
            await s.commit()
            if not lines:
                return ""
            return ("【用户记忆 · 供参考（与制度依据冲突时以依据为准）】\n"
                    + "\n".join(lines))
    except Exception:
        return ""


async def distill_conv(username: str, conv_id: int):
    """会话末段蒸馏（chat.py 流结束后 bgtask 派发）：最近 6 条消息 → Mem0 式
    ADD/UPDATE/DELETE/NOOP 四操作。LLM 不可用/输出不合法/任何异常 → 静默跳过。"""
    from ..db import Conversation, Message
    from ..llm_client import build_chain, complete
    from .. import config as cfg
    from sqlalchemy import func
    try:
        async with async_session() as s:
            if not await _auto_on(s, username):
                return
            conv = await s.get(Conversation, conv_id)
            if not conv or conv.username != username:
                return
            # 节流：会话每满 6 条消息蒸馏一次（30B 单槽环境不能每轮都烧后台调用）
            total = (await s.execute(
                select(func.count()).select_from(Message)
                .where(Message.conv_id == conv_id))).scalar() or 0
            if total < 6 or total % 6 != 0:
                return
            msgs = list(reversed((await s.execute(
                select(Message).where(Message.conv_id == conv_id)
                .order_by(Message.id.desc()).limit(6))).scalars().all()))
            if len(msgs) < 4:
                return
            existing = (await s.execute(
                select(Memory).where(Memory.username == username)
                .order_by(Memory.id.desc()).limit(30))).scalars().all()
        transcript = "\n".join(
            f"{'用户' if m.role == 'user' else '助手'}：{(m.content or '')[:400]}"
            for m in msgs)[:4000]
        if len(transcript) < 60:
            return
        exist_txt = ("\n".join(f"#{m.id} [{KIND_LABELS.get(m.kind, m.kind)}] {m.content[:60]}"
                               for m in existing)) or "（无）"
        prompt = (
            "你是记忆提炼器。根据「对话」提取值得长期记住的用户信息，对照「已有记忆」输出操作。\n"
            "只输出一个 JSON 数组，元素形如："
            '{"op":"ADD|UPDATE|DELETE|NOOP","id":已有记忆编号(UPDATE/DELETE 时必填),'
            '"kind":"pref|fact|exp|event","content":"一句话，不超过 80 字"}。\n'
            "收录标准：用户偏好（称呼/格式/习惯）、稳定事实（职务/项目/口径）、"
            "经验教训（用户提出过的修正意见）、重要事件（决定/节点）。"
            "没有值得记的就输出 []；不要记对话中的临时内容与敏感数字。\n\n"
            f"已有记忆：\n{exist_txt}\n\n对话：\n{transcript}")
        chain = build_chain(cfg.user_default_model(username), username)
        if not chain:
            return
        out = await complete([{"role": "user", "content": prompt}], chain,
                             temperature=0.1, think=False, max_tokens=600,
                             utility=True)   # D145：记忆提炼是无前缀小调用，走工具槽不碰会话槽
        txt = out.strip()
        if txt.startswith("```"):
            txt = txt.strip("`").removeprefix("json").strip()
        ops = json.loads(txt or "[]")
        if not isinstance(ops, list):
            return
        n_add = n_upd = n_del = 0
        async with async_session() as s:
            for op in ops[:6]:
                if not isinstance(op, dict):
                    continue
                act = str(op.get("op", "")).upper()
                content = str(op.get("content", "")).strip()[:160]
                kind = op.get("kind") if op.get("kind") in _KINDS else "fact"
                try:
                    mid = int(op.get("id") or 0)
                except (TypeError, ValueError):
                    mid = 0
                if act == "ADD" and content:
                    cnt = (await s.execute(
                        select(Memory.id).where(Memory.username == username))).all()
                    if len(cnt) >= MEM_CAP:
                        continue
                    s.add(Memory(username=username, scope="personal", kind=kind,
                                 content=content, source_conv=conv_id, ts=_now()))
                    n_add += 1
                elif act == "UPDATE" and mid and content:
                    m = await s.get(Memory, mid)
                    if m and m.username == username:
                        m.content, m.kind = content, kind
                        n_upd += 1
                elif act == "DELETE" and mid:
                    m = await s.get(Memory, mid)
                    if m and m.username == username:
                        await s.delete(m)
                        n_del += 1
            await s.commit()
        if n_add or n_upd or n_del:
            await write_bg(username, "memory_distill",
                           f"会话{conv_id} 蒸馏 ADD×{n_add} UPDATE×{n_upd} DELETE×{n_del}")
    except Exception:
        return          # 蒸馏永远不炸对话主链


# ---------- 「我的记忆」页 CRUD ----------

class MemIn(BaseModel):
    content: str = Field(..., min_length=2, max_length=400)
    kind: str = "fact"


class MemPatch(BaseModel):
    content: str = Field("", min_length=0, max_length=400)
    kind: str = ""


class MemAutoIn(BaseModel):
    on: bool


@router.get("/memory")
async def mem_list(u: User = Depends(current_user)):
    """我的记忆列表（仅本人；按新近排序）+ 自动蒸馏开关 + 四类标签。"""
    async with async_session() as s:
        rows = (await s.execute(
            select(Memory).where(Memory.username == u.username)
            .order_by(Memory.id.desc()).limit(500))).scalars().all()
        auto = await _auto_on(s, u.username)
    return {"auto": auto, "kinds": KIND_LABELS,
            "memories": [{"id": m.id, "kind": m.kind, "content": m.content,
                          "scope": m.scope, "hits": m.hits or 0, "ts": m.ts,
                          "source": ("蒸馏" if m.source_conv else "手动")}
                         for m in rows]}


@router.post("/memory")
async def mem_add(b: MemIn, u: User = Depends(current_user)):
    """手动添加一条记忆（显式写路径；scope 固定个人域）。"""
    if b.kind not in _KINDS:
        raise HTTPException(400, f"记忆类型非法（{'/'.join(_KINDS)}）")
    async with async_session() as s:
        cnt = (await s.execute(
            select(Memory.id).where(Memory.username == u.username))).all()
        if len(cnt) >= MEM_CAP:
            raise HTTPException(400, f"记忆已达上限 {MEM_CAP} 条，请先清理")
        m = Memory(username=u.username, kind=b.kind,
                   content=b.content.strip(), ts=_now())
        s.add(m)
        await write(s, u.username, "memory_add",
                    f"{KIND_LABELS[b.kind]}·{len(b.content)}字（手动）")
        await s.commit()
        return {"id": m.id}


@router.patch("/memory/{mid}")
async def mem_patch(mid: int, b: MemPatch, u: User = Depends(current_user)):
    """修改自己的记忆（他人记忆 404，不泄露存在性）。"""
    async with async_session() as s:
        m = await s.get(Memory, mid)
        if not m or m.username != u.username:
            raise HTTPException(404, "记忆不存在")
        if b.content:
            m.content = b.content.strip()[:400]
        if b.kind in _KINDS:
            m.kind = b.kind
        await write(s, u.username, "memory_edit", f"#{mid}（{len(b.content)}字）")
        await s.commit()
        return {"ok": True}


@router.delete("/memory/{mid}")
async def mem_del(mid: int, u: User = Depends(current_user)):
    async with async_session() as s:
        m = await s.get(Memory, mid)
        if not m or m.username != u.username:
            raise HTTPException(404, "记忆不存在")
        await s.delete(m)
        await write(s, u.username, "memory_del", f"#{mid}")
        await s.commit()
        return {"ok": True}


@router.post("/memory/auto")
async def mem_auto(b: MemAutoIn, u: User = Depends(current_user)):
    """自动蒸馏开关（D-2 默认开；关闭后只保留显式记忆路径）。"""
    async with async_session() as s:
        key = f"mem_auto:{u.username}"
        row = await s.get(Setting, key)
        if not row:
            row = Setting(key=key, value="1" if b.on else "0")
            s.add(row)
        row.value = "1" if b.on else "0"
        await write(s, u.username, "memory_auto", "开" if b.on else "关")
        await s.commit()
    return {"ok": True, "auto": b.on}
