"""长程智能体任务（D107）：丢一个目标，后台自主跑——「Manus 形态」的第一块。

- POST /api/agent/run {goal, model?, kb_ids?} → 建任务即返回 id，bgtask 后台执行
- 执行循环与 chat 强档工具轮同构（插件注册表 + run_tool 熔断），差异：
  非流式聚合、步骤增量落库（GET /api/agent/tasks/{id} 轮询进度）、
  完成/失败写站内通知、产物记 steps。
- 防失控三闸与 chat 同口径：轮数上限（10）/ 连续失败×3 / 总时长 15min；
  外加同名同参重复调用拦截。
- 安全边界：全程以创建人身份执行（工具可见性/审计与对话完全一致——涉密红线
  不因后台化而放松）；目标入审计链；启动时 running→failed 僵尸恢复。
- D158：发起时可多选知识库（检索 / 读原文只在所选库内，越权的库直接 403）与
  指定模型（须在该账号对话名单内）；产物步骤带来源（job / file），详情与列表
  都给出产出物清单供下载。
"""
import datetime as dt
import time
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from .. import bgtask
from .. import config as cfg
from ..audit import write_bg
from ..auth import current_user, require_menu
from ..db import AgentTask, KbSpace, Notification, User, async_session
from ..llm_client import build_chain, stream_chat
from ..retrieval import _visible_ids
from ..textproc import content_sig

# 菜单闸门：「智能任务」在可分配菜单池里，保密员关掉后接口必须同样拒绝（非只藏入口）
router = APIRouter(prefix="/api", tags=["agent-tasks"],
                   dependencies=[Depends(require_menu("agenttasks"))])

_MAX_ROUNDS = 10
_MAX_SECONDS = 900.0     # 15min 总时长熔断
_MAX_KBS = 20            # D158：一次任务最多限定 20 个库
# D158 之前落的产物步骤没有 src：只有这些工具可能产出文件型产物（/api/files），其余都是沙箱出稿（/api/jobs）
_FILE_TOOLS = frozenset(("attach_convert", "attach_edit", "apply_edits", "apply_style", "run_file_script"))


def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class GoalIn(BaseModel):
    goal: str
    model: str = ""                      # 缺省走该账号默认档
    kb_ids: list[int] | None = None      # D158：限定知识库（多选；空 = 不限定，在全部可见库内检索）


def _clean_kb_ids(raw) -> list[int]:
    """请求体里的知识库 id：去重保序、截到上限；是否越权由调用方按可见范围复核。"""
    out: list[int] = []
    for x in raw or []:
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0 and v not in out:
            out.append(v)
    return out[:_MAX_KBS]


async def _kb_scope(u: User, raw) -> list[int]:
    """D158：解析并校验所选知识库——任一不在该账号可见范围内即整单拒绝（与定时任务同口径）。"""
    ids = _clean_kb_ids(raw)
    if not ids:
        return []
    async with async_session() as s:
        vis = await _visible_ids(s, u)
    if any(k not in vis for k in ids):
        raise HTTPException(403, "只能选择您被授权的知识库")
    return ids


def _artifacts(steps: list) -> list[dict]:
    """产出物清单：从步骤里挑出产物步骤。src = job（沙箱出稿 / 图表 / 库文档转换，走 /api/jobs/{id}/artifact）
    或 file（文件型产物，走 /api/files/{id}）；旧步骤没有 src，按其前一步的工具推断。"""
    steps = steps or []
    out = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict) or s.get("tool") != "artifact" or not s.get("art"):
            continue
        src = s.get("src")
        if src not in ("job", "file"):
            prev = steps[i - 1].get("tool") if i and isinstance(steps[i - 1], dict) else ""
            src = "file" if prev in _FILE_TOOLS else "job"
        out.append({"id": s["art"], "src": src, "round": s.get("round") or 0,
                    "name": (s.get("label") or "产物")[:80],
                    "ext": (s.get("brief") or "").strip().lower()[:12]})
    return out


async def _kb_names(ids: list) -> list[str]:
    """库名按传入顺序；库已被删除的给「#id（已删除）」占位——任务留痕要能看出当时限定了库，不能显示成「不限」。"""
    if not ids:
        return []
    async with async_session() as s:
        rows = (await s.execute(
            select(KbSpace.id, KbSpace.name).where(KbSpace.id.in_(ids)))).all()
    names = {i: n for i, n in rows}
    return [names.get(i, f"#{i}（已删除）") for i in ids]


async def _notify(username: str, text: str, link: str = "") -> None:
    async with async_session() as s:
        s.add(Notification(username=username, title=text[:120], body=link[:250],
                           ts=dt.datetime.now().strftime("%m-%d %H:%M")))
        await s.commit()


async def _run_agent_task(task_id: int, username: str, goal: str, model: str,
                          kb_ids: list | None = None) -> None:
    """后台目标循环：LLM(带插件表) → 执行工具 → 步骤落库 → 无工具调用即收题。"""
    from ..tools import ensure_ready, openai_schemas, run_tool

    async def _patch_steps(steps: list, status: str = "running",
                           answer: str = "", err: str = "") -> None:
        async with async_session() as s:
            row = await s.get(AgentTask, task_id)
            if not row:
                return
            row.steps, row.status, row.answer = steps, status, answer
            row.err = err[:250]
            if status != "running":
                row.finished_at = _now()
            await s.commit()

    steps: list = []
    kb_ids = list(kb_ids or [])
    user_msg = f"目标：{goal}"
    if kb_ids:
        # D158：把所选库告诉模型——工具层已按 ctx.kb_ids 限定范围，这里让模型知道边界在哪，
        # 库内没有依据时如实说明（与对话选库 D151 同口径）
        names = await _kb_names(kb_ids)
        user_msg += (f"\n（用户限定了知识库：{'、'.join(names) or '、'.join(map(str, kb_ids))}。"
                     "检索与读原文只在这些库内进行；库内没有依据的内容如实说明，不要凭空编造。）")
    msgs = [
        {"role": "system", "content":
            "你是瀚海明微的自主任务智能体。用户给你一个目标，你通过调用工具"
            "（检索/读原文/计算/生成文档/编辑文件/查表格等）自主完成它。"
            "每一步用工具推进；信息足够后产出最终交付（若目标要文档，"
            "调用 gen_doc 等工具生成文件），并以一段总结收尾。"},
        {"role": "user", "content": user_msg}]
    # D129：缺省走「该账号的」默认模型（原先直接用全局默认——不在其名单内时等于绕过按人开放）
    chain = build_chain(model or cfg.user_default_model(username) or cfg.LLM_MODEL, username=username)
    if not chain:
        await _patch_steps(steps, "failed", err="没有可用的模型端点")
        await _notify(username, f"智能体任务 #{task_id} 失败：无可用模型")
        return
    await ensure_ready()
    schemas = openai_schemas()
    # 工具可见性/审计与对话完全一致：以创建人真实 User 对象执行（run_tool 内
    # 的 _visible_ids/retrieval 需读真实 role / 归属等字段，不能用替身对象）
    async with async_session() as s:
        ctx_user = (await s.execute(
            select(User).where(User.username == username))).scalar_one_or_none()
    if ctx_user is None:
        await _patch_steps(steps, "failed", err="创建人账号不存在")
        return
    # D158：所选库经 ctx.kb_ids 传给工具层（kb_tools._scope_ids）——kb_search / doc_read / list_kbs
    # 只在所选库内；没选库时为 None ＝ 不限定
    ctx = SimpleNamespace(user=ctx_user, kb_ids=kb_ids or None)
    t0 = time.monotonic()
    fail_streak, seen = 0, {}
    # D118b：依库目标的 gen_doc 依据门——弱依据时拦截（与 chat 工具轮同款；否则强档
    # 自治会把无意义主题凭空编成完整公文——zzqqxxyy 实锤）。自由创作目标不受影响。
    # D158：用户选了库也算依库目标——选了库就是要以库内材料为依据
    _best_cite = 0.0
    _kb_goal = bool(kb_ids) or any(k in goal for k in ("知识库", "制度库", "依据库", "根据库", "库里"))
    try:
        for rnd in range(_MAX_ROUNDS):
            if rnd == _MAX_ROUNDS - 3:
                msgs.append({"role": "system", "content":
                             "（系统提示：轮次预算将尽，请尽快基于已有信息完成交付。）"})
            calls, round_txt = None, ""
            async for kind, txt in stream_chat(msgs, chain, temperature=0.4, tools=schemas):
                if kind == "delta":
                    round_txt += txt
                elif kind == "tool":
                    calls = txt
            if not calls:
                await _patch_steps(steps, "done", answer=round_txt)
                await _notify(username, f"智能体任务 #{task_id} 已完成：{goal[:60]}")
                await write_bg(username, "agent_task_done",
                               f"#{task_id} goal={content_sig(goal)}")
                return
            msgs.append({"role": "assistant", "content": round_txt,
                         "tool_calls": [{"id": c["id"], "type": "function",
                                         "function": {"name": c["name"],
                                                      "arguments": c["arguments"]}}
                                        for c in calls]})
            for c in calls:
                ck = f"{c.get('name')}:{c.get('arguments')}"
                seen[ck] = seen.get(ck, 0) + 1
                if seen[ck] > 1:
                    out = {"label": c.get("name", ""),
                           "result": '{"error": "重复调用相同工具与参数，请使用已有结果"}'}
                elif (c.get("name") == "gen_doc" and _kb_goal and _best_cite < 0.05):
                    out = {"label": "出稿拦截",
                           "result": '{"error": "检索依据不足（无实质相关内容），不得起草'
                                     '正式文档；请在最终交付里如实说明知识库中没有相关'
                                     '制度，建议补充资料后再起草"}'}
                else:
                    out = await run_tool(c.get("name", ""), c.get("arguments") or "{}", ctx)
                if out.get("cites"):        # D118b：跟踪本任务最强引用分（依据门数据源）
                    _best_cite = max(_best_cite,
                                     max((r.get("score") or 0 for r in out["cites"]), default=0))
                ok = '"error"' not in out["result"]
                fail_streak = fail_streak + 1 if not ok else 0
                steps.append({"round": rnd + 1, "tool": c.get("name", ""),
                              "label": out.get("label", "")[:60], "ok": ok,
                              "brief": out["result"][:200]})
                if out.get("artifact") and out["artifact"].get("id"):
                    _a = out["artifact"]
                    steps.append({"round": rnd + 1, "tool": "artifact",
                                  "label": (_a.get("name") or "产物")[:60],
                                  "ok": True, "brief": _a.get("ext", ""),
                                  "art": _a["id"],
                                  # D158：产物来源——file（文件型产物，/api/files）或 job（沙箱出稿，/api/jobs）
                                  "src": "file" if _a.get("src") == "file" else "job"})
                msgs.append({"role": "tool", "tool_call_id": c["id"], "content": out["result"]})
            await _patch_steps(steps)          # 增量进度（前端轮询可见）
            if fail_streak >= 3 or time.monotonic() - t0 > _MAX_SECONDS:
                break
        # 轮次/熔断耗尽：免工具收尾轮（强制文本交付）
        final = ""
        async for kind, txt in stream_chat(msgs, chain, temperature=0.4, tools=None):
            if kind == "delta":
                final += txt
        await _patch_steps(steps, "done" if final.strip() else "failed",
                           answer=final, err="" if final.strip() else "轮次耗尽且无交付")
        await _notify(username, f"智能体任务 #{task_id} 已收尾（轮次预算耗尽）：{goal[:50]}")
    except Exception as e:      # 后台任务兜底：任何异常落库+通知，不留 running 僵尸
        await _patch_steps(steps, "failed", err=str(e)[:250])
        await _notify(username, f"智能体任务 #{task_id} 失败：{str(e)[:80]}")


@router.post("/agent/run")
async def agent_run(b: GoalIn, u: User = Depends(current_user)):
    goal = b.goal.strip()
    if not goal or len(goal) > 2000:
        raise HTTPException(400, "目标必填（≤2000 字）")
    # D129：指定模型必须在该账号的对话名单内（与对话 / 压缩接口同口径）。此前原样透传，
    # 请求体可点名任意已配置模型，绕过「按人开放」名单。
    if b.model and b.model not in set(cfg.user_model_names(u.username, "chat")):
        raise HTTPException(400, f"模型 {b.model} 不可用（未开放或不属于对话类型）")
    kb_ids = await _kb_scope(u, b.kb_ids)      # D158：多选知识库（含不可见的库即 403）
    async with async_session() as s:
        row = AgentTask(username=u.username, goal=goal, status="running",
                        steps=[], created_at=_now(), kb_ids=kb_ids, model=b.model)
        s.add(row)
        await s.flush()
        tid = row.id
        await s.commit()
    await write_bg(u.username, "agent_task_run", f"#{tid} goal={content_sig(goal)}"
                   + (f" [库 {','.join(map(str, kb_ids))}]" if kb_ids else "")
                   + (f" [{b.model}]" if b.model else ""))
    bgtask.spawn(_run_agent_task(tid, u.username, goal, b.model, kb_ids))
    return {"id": tid, "status": "running"}


@router.get("/agent/tasks")
async def agent_tasks(limit: int = 20, u: User = Depends(current_user)):
    limit = max(1, min(limit, 100))
    async with async_session() as s:
        rows = (await s.execute(
            select(AgentTask).where(AgentTask.username == u.username)
            .order_by(AgentTask.id.desc()).limit(limit))).scalars().all()
        return [{"id": r.id, "goal": r.goal[:120], "status": r.status,
                 "steps": len(r.steps or []), "created_at": r.created_at,
                 "finished_at": r.finished_at,
                 "model": r.model or "", "kb_ids": r.kb_ids or [],
                 "arts": _artifacts(r.steps)[:6]} for r in rows]     # D158：行内直接可下载


@router.get("/agent/tasks/{tid}")
async def agent_task_one(tid: int, u: User = Depends(current_user)):
    async with async_session() as s:
        r = await s.get(AgentTask, tid)
        if not r or r.username != u.username:
            raise HTTPException(404, "任务不存在")
        kb_ids = [int(x) for x in (r.kb_ids or []) if str(x).isdigit() and int(x) > 0]
        return {"id": r.id, "goal": r.goal, "status": r.status, "steps": r.steps or [],
                "answer": r.answer, "err": r.err,
                "created_at": r.created_at, "finished_at": r.finished_at,
                "model": r.model or "", "kb_ids": kb_ids, "kb_names": await _kb_names(kb_ids),
                "artifacts": _artifacts(r.steps)}


async def recover_zombie_tasks() -> int:
    """启动恢复：上次进程退出遗留的 running 任务标记 failed（不留假活动）。"""
    async with async_session() as s:
        rows = (await s.execute(
            select(AgentTask).where(AgentTask.status == "running"))).scalars().all()
        for r in rows:
            r.status, r.err = "failed", "进程重启中断，请重新发起"
            r.finished_at = _now()
        await s.commit()
        return len(rows)
