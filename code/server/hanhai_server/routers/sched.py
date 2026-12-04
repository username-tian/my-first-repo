"""定时任务（借鉴 WorkBuddy）：到点自动跑一条「知识库问答」，结果留痕 + 站内通知 + 审计。

治理约束：
- 任务以**创建人身份**执行——运行时重新校验知识库授权（授权被收回 → 本次失败并通知，不越权）；
- 重复规则为结构化三选一（每天 HH:MM / 每周选定星期 / 每隔 N 小时），不做自然语言 cron（防歧义）；
- 进程内 30s tick 调度循环（单进程部署足够；改多进程需换独立调度器）。
"""
import asyncio
import datetime as dt
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import case, delete, func, or_, select

from .. import config as cfg
from ..audit import write
from ..auth import current_user, require_menu
from ..llm_client import build_chain, complete
from ..db import (Notification, RateHit, SchedRun, SchedTask, User, async_session)
from ..retrieval import _rank, _visible_ids   # A7

# D129 菜单闸门：「定时任务」入口可被保密员从角色收回，接口必须同样拒绝（非只藏入口）
router = APIRouter(prefix="/api", tags=["sched"],
                   dependencies=[Depends(require_menu("sched"))])

_WD = "一二三四五六日"


# ---------- 规则计算 ----------

def _validate_rule(rule: dict) -> dict:
    kind = rule.get("kind")
    if kind == "daily":
        time = rule.get("time", "")
        if not (len(time) == 5 and time[2] == ":"):
            raise HTTPException(400, "每天规则需提供 HH:MM 时间")
        return {"kind": "daily", "time": time}
    if kind == "weekly":
        wd = sorted({int(d) for d in rule.get("weekdays", []) if 1 <= int(d) <= 7})
        time = rule.get("time", "")
        if not wd or len(time) != 5:
            raise HTTPException(400, "每周规则需选择星期并填写 HH:MM 时间")
        return {"kind": "weekly", "time": time, "weekdays": wd}
    if kind == "interval":
        h = int(rule.get("hours", 0))
        if h < 1 or h > 24 * 30:
            raise HTTPException(400, "间隔小时数需在 1 ~ 720 之间")
        return {"kind": "interval", "hours": h}
    raise HTTPException(400, "重复规则需为 daily / weekly / interval 之一")


def _next_run(rule: dict, after: dt.datetime) -> str:
    """下次运行时刻（'%Y-%m-%d %H:%M'，本地时区；字符串序即时间序）。"""
    if rule["kind"] == "interval":
        return (after + dt.timedelta(hours=rule["hours"])).strftime("%Y-%m-%d %H:%M")
    hh, mm = (int(x) for x in rule["time"].split(":"))
    if rule["kind"] == "daily":
        cand = after.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= after:
            cand += dt.timedelta(days=1)
        return cand.strftime("%Y-%m-%d %H:%M")
    # weekly：从今天起找下一个命中的星期
    for i in range(8):
        d = (after + dt.timedelta(days=i)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if d > after and d.isoweekday() in rule["weekdays"]:
            return d.strftime("%Y-%m-%d %H:%M")
    return (after + dt.timedelta(days=7)).strftime("%Y-%m-%d %H:%M")


def rule_text(rule: dict) -> str:
    k = rule.get("kind")
    if k == "daily":
        return f"每天 {rule['time']}"
    if k == "weekly":
        return "每周" + "、".join(_WD[d - 1] for d in rule["weekdays"]) + f" {rule['time']}"
    if k == "interval":
        return f"每 {rule['hours']} 小时"
    return str(rule)


# ---------- 执行引擎 ----------

_running: set[int] = set()


async def _execute(task_id: int) -> None:
    """跑一次任务：以创建人身份检索 → 模型回答 → 落 SchedRun → 通知 + 审计 + 推进 next_run。"""
    if task_id in _running:
        return
    _running.add(task_id)
    try:
        async with async_session() as s:
            t = await s.get(SchedTask, task_id)
            if not t or not t.enabled:
                return
            owner = (await s.execute(
                select(User).where(User.username == t.username))).scalar_one_or_none()
            ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            run = SchedRun(task_id=t.id, ts=ts, ok=False, answer="", records=[], err="")
            if owner is None:
                run.err = "创建人账号已注销，任务停用"
                t.enabled = False
            elif owner.status != "active":
                # D129：停用账号的任务不执行、不打扰（停用期间不产生失败通知），也不自动
                # 停用——账号恢复后按规则自动继续。推进 next_run 防止每个 tick 反复查库，
                # 留一条 sched_skip 审计便于事后核对。
                t.next_run = _next_run(t.rule, dt.datetime.now())
                await write(s, t.username, "sched_skip", f"{t.name} {rule_text(t.rule)}",
                            {"reason": "创建人账号已停用，本次未执行"})
                await s.commit()
                return
            else:
                # D129：运行时同样复核菜单——角色被收回「定时任务」或「知识库」菜单后，
                # 存量任务不能再以该身份检索（藏入口不拦请求＝假权限，与接口闸门同口径）
                if not {"sched", "kb"} <= set(cfg.effective_menus(owner.role)):
                    run.err = "创建人角色已无「定时任务」或「知识库」菜单，本次未执行——请联系保密管理员恢复权限"
                else:
                    from ..db import Chunk, Document, KbSpace
                    # D158：多库任务——逐个复核授权，只跑仍对该账号开放的库；一个不剩才算授权变更
                    vis = await _visible_ids(s, owner)
                    ids = [k for k in _task_kbs(t) if k in vis]
                    if not ids:
                        run.err = "知识库授权已变更（不再对该账号开放），本次未执行——请删除后重建任务"
                    else:
                        rows = (await s.execute(
                            select(Chunk, Document)
                            .join(Document, Chunk.doc_id == Document.id)
                            .where(Document.status == "active",
                                   Document.enabled == True,      # noqa: E712
                                   Document.kb_id.in_(ids)))).all()
                        from ..embedding import query_vecs_for
                        # 向量化模型提示取首个库的（混用不同向量化模型的库，按切片实际维度各算各的查询向量）
                        kb_row = await s.get(KbSpace, ids[0])
                        qvs = await query_vecs_for(t.query, rows,
                                                   kb_row.embed_model if kb_row else "")
                        hits = _rank(t.query, rows, 5, qvs)
                        ctx = "".join(
                            f"[{i}] {r['doc_title']} 第 {r['page_no']} 段：{r['content']}\n"
                            for i, r in enumerate(hits, 1))
                        run.records = hits
                        # D158：任务指定了模型就用它（建任务时已校验在其对话名单内），否则该账号默认
                        _chain = build_chain(t.model or cfg.user_default_model(t.username), t.username)
                    if ids and _chain:      # 一个库都不剩（授权变更）时只留上面的失败原因，不进模型
                        prompt = (f"你是涉密内网知识助手，仅依据以下引用内容回答，逐条标注出处；"
                                  f"没有依据就直说不知道。\n\n引用：\n{ctx or '（无）'}\n\n问题：{t.query}")
                        _stats: dict = {}
                        try:
                            run.answer = await complete(
                                [{"role": "user", "content": prompt}], _chain, stats=_stats)
                            run.ok = True
                            from ..usage import log_usage_mixed
                            await log_usage_mixed(t.username, _stats.get("model", cfg.LLM_MODEL),
                                                  _stats.get("usage"),
                                                  prompt, run.answer, scene="sched")
                        except Exception as e:
                            run.err = f"模型调用失败：{str(e)[:120]}"
                    elif ids:                # 有库可查但没有模型端点 → 直接把依据交出来（模拟模式）
                        run.answer = (f"根据现行制度（命中 {len(hits)} 条依据）：\n"
                                      + "".join(f"[{i}] {r['doc_title']} 第 {r['page_no']} 段："
                                                f"{r['content']}\n" for i, r in enumerate(hits, 1))
                                      + f"\n以上为「{t.query}」的依据；未命中依据恕无法作答。（未配置推理端点，模拟模式）")
                        run.ok = True
            t.last_run = ts
            t.last_status = "ok" if run.ok else "failed"
            t.next_run = _next_run(t.rule, dt.datetime.now())
            s.add(run)
            s.add(Notification(
                username=t.username,
                title="定时任务完成" if run.ok else "定时任务失败",
                body=f"{t.name}（{rule_text(t.rule)}）："
                     f"{'回答已生成，点击「定时任务」查看' if run.ok else (run.err or '未知原因')}",
                ts=ts))
            await write(s, t.username, "sched_run",
                        f"{t.name} {rule_text(t.rule)}", {"ok": run.ok, "err": run.err[:80]})
            await s.commit()
    finally:
        _running.discard(task_id)


# ---------- 回收助手（删库 / 删号时由 social.admin 在同一事务内调用）----------

async def purge_tasks_for_kb(s, kb_id: int, kb_name: str = "") -> int:
    """删库前回收引用该库的定时任务（含运行记录）并通知任务主，返回整条移除的条数。

    sched_tasks.kb_id 有外键指向 kb_spaces：不先清理，删库会在提交时外键违例（500）。
    好友在被共享的库上建的定时任务也一并移除（库没了任务无从执行）。
    D158 多库任务：还选了别的库的只摘掉被删的这个继续跑（kb_id 改指剩下的首个库）；
    只用这一个库的才整条移除。"""
    from ..db import KbSpace
    rows = (await s.execute(
        select(SchedTask).where(or_(SchedTask.kb_id == kb_id,
                                    SchedTask.kb_ids.isnot(None))))).scalars().all()
    gone: list[SchedTask] = []
    trimmed: list[tuple[str, str, int]] = []
    for t in rows:
        ids = _task_kbs(t)
        if kb_id not in ids:
            continue
        rest = [i for i in ids if i != kb_id]
        if rest:
            alive = set((await s.execute(
                select(KbSpace.id).where(KbSpace.id.in_(rest)))).scalars().all())
            rest = [i for i in rest if i in alive]
        if rest:
            t.kb_ids, t.kb_id = rest, rest[0]      # 外键改指仍存在的库
            trimmed.append((t.username, t.name, len(rest)))
        else:
            gone.append(t)
    for t in gone:
        await s.execute(delete(SchedRun).where(SchedRun.task_id == t.id)
                        .execution_options(synchronize_session=False))
        await s.delete(t)
        s.add(Notification(username=t.username, title="定时任务已移除",
                           body=f"「{t.name}」所用的知识库「{kb_name or kb_id}」已被删除，任务随之移除",
                           ts=dt.datetime.now().strftime("%m-%d %H:%M")))
    for owner, name, n in trimmed:
        s.add(Notification(username=owner, title="定时任务已调整",
                           body=f"「{name}」所用的知识库「{kb_name or kb_id}」已被删除，"
                                f"任务改为只在其余 {n} 个库运行",
                           ts=dt.datetime.now().strftime("%m-%d %H:%M")))
    return len(gone)


async def purge_tasks_for_user(s, username: str) -> int:
    """删号时回收其名下定时任务（含运行记录）——与知识库/会话同属「名下内容已回收」。
    必须先于删其知识库执行（外键）。"""
    sub = select(SchedTask.id).where(SchedTask.username == username)
    await s.execute(delete(SchedRun).where(SchedRun.task_id.in_(sub))
                    .execution_options(synchronize_session=False))
    res = await s.execute(delete(SchedTask).where(SchedTask.username == username)
                          .execution_options(synchronize_session=False))
    return int(res.rowcount or 0)


# ---------- 调度循环（main.lifespan 启动） ----------

async def daily_alerts() -> None:
    """F5（D97）数据预警（调度循环每日首 tick）：坐席 ≥90%/超席、1 小时登录失败 ≥100
    ——站内通知三员 + write_bg 审计（软口径，不阻断业务）。"""
    from sqlalchemy import func as _f
    from ..db import Setting, User, Notification
    from ..audit import write_bg
    from .. import config as cfg
    from ..licensing import verify
    alerts: list[str] = []
    async with async_session() as s:
        n = (await s.execute(
            select(_f.count()).select_from(User)
            .where(User.status == "active",
                   User.role.notin_(cfg.ADMIN_ROLES)))).scalar() or 0
        row = await s.get(Setting, "license")
        lic = verify(row.value) if row and row.value else None
        if lic and int(lic.get("seats") or 0):
            seats = int(lic["seats"])
            if n > seats:
                alerts.append(f"超席：在职业务账号 {n} 超授权坐席 {seats}（软告警）")
            elif n >= seats * 0.9:
                alerts.append(f"坐席将满：{n}/{seats}（≥90%）")
        # 数据源＝security.record_fail 落的失败流水（rate_hits，scope=login_fail）。
        # 此前查的是 login_fails.ts——该表没有 ts 列，必抛 AttributeError 又被吞，预警从未生效
        try:
            hour_ago_ms = int((time.time() - 3600) * 1000)
            fails = (await s.execute(
                select(_f.count()).select_from(RateHit)
                .where(RateHit.scope == "login_fail",
                       RateHit.ts_ms >= hour_ago_ms))).scalar() or 0
            if fails >= 100:
                alerts.append(f"1 小时内登录失败 {fails} 次（疑似暴力尝试）")
        except Exception as e:
            print("[sched] 登录失败预警查询出错:", type(e).__name__, e)
    if alerts:
        msg = "；".join(alerts)
        async with async_session() as s:
            admins = (await s.execute(
                select(User.username).where(User.status == "active",
                                            User.role.in_(cfg.ADMIN_ROLES)))).scalars().all()
            for a in admins:
                s.add(Notification(username=a, title="数据预警", body=msg[:200], ts="刚刚"))
            await s.commit()
        await write_bg("system", "alert", msg[:120])


async def _acquire_leadership() -> tuple[bool, object]:
    """M7（D99）多实例唯一调度：PG 下以会话级 advisory 锁竞选 leader，返回 (是否 leader, 持锁连接)；
    SQLite / 单实例直接 (True, None)。

    2026-12-04 修缺陷：execute 会在连接上开一个事务，之前拿到锁后不提交——这条连接常驻
    「idle in transaction」并带着 backend_xmin，服务运行期间生产库的 VACUUM 对所有表 0 行
    可回收（压测线用 VACUUM VERBOSE 坐实：removable cutoff = 该连接的 xmin）。会话级
    advisory 锁在 COMMIT 后仍由这条连接持有（直到连接关闭），所以拿到锁后立刻提交：连接回到
    普通 idle、不再占快照，锁不丢。此后这条连接不再执行任何语句（不会重新开事务）；没竞选上
    的实例把连接直接关掉。"""
    from sqlalchemy import text
    from ..db import IS_PG, engine
    if not IS_PG:
        return True, None
    conn = await engine.connect()
    try:
        leader = bool((await conn.execute(
            text("SELECT pg_try_advisory_lock(97007)"))).scalar())
    except Exception:
        await conn.close()
        raise
    await conn.commit()          # 提交 ≠ 放锁：会话级锁随连接存活；事务结束即不再占快照
    if not leader:
        await conn.close()       # 没选上：连接与锁都不需要了
        conn = None
    return leader, conn


async def scheduler_loop() -> None:
    print("[sched] 定时任务调度循环已启动（30s tick）")
    _usage_cleaned_day = ""     # D59：用量表滚动清理节流（每天一次）
    _alerts_day = ""            # F5（D97）：数据预警节流（每天一次）
    _sbox_tick = -1             # D150：沙箱清扫节流（每 20 个 tick）
    # M7（D99）：多实例唯一调度——未取得 leader 锁的实例待机（不跑任务不清理不预警）；
    # 单实例/SQLite 不受影响（见 _acquire_leadership）
    _leader, _lead_conn = True, None   # _lead_conn 只为持锁保活连接：leader 在任期间不能关（见上）
    try:
        _leader, _lead_conn = await _acquire_leadership()
        if not _leader:
            print("[sched] 未取得 leader 锁——本实例待机（M7 多实例唯一调度）")
    except Exception:
        _leader = True           # 取锁失败保守回落单实例行为
    while True:
        try:
            if not _leader:
                await asyncio.sleep(30)
                continue
            now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            # D59：usage_logs 只增不减会无限膨胀——每天首个 tick 删 90 天前的计量行
            # （大屏与统计只看 7 日；90 天足够对账回溯）
            today = now[:10]
            if _usage_cleaned_day != today:
                _usage_cleaned_day = today
                try:
                    from sqlalchemy import delete as _del
                    from ..db import UsageLog
                    cutoff = (dt.date.today() - dt.timedelta(days=90)).strftime("%Y-%m-%d")
                    async with async_session() as s:
                        await s.execute(_del(UsageLog).where(UsageLog.day < cutoff))
                        await s.commit()
                except Exception:
                    pass        # 清理失败不影响调度
            if _alerts_day != today:             # F5：每日首 tick 跑预警
                _alerts_day = today
                try:
                    await daily_alerts()
                except Exception:
                    pass
            # D150：沙箱清扫每 20 个 tick（约 10 分钟）一次，首个 tick 也跑一次（启动时残留的工作目录）。
            # 只清沙箱工作目录、代码工坊过期临时目录、超容量预览缓存与 30 天前的登记行——产物与附件不动
            _sbox_tick += 1
            if _sbox_tick % 20 == 0:
                from .. import sbox as _sbox
                try:
                    await _sbox.sweep()
                except Exception as e:        # 清扫失败不影响调度
                    print("[sched] 沙箱清扫失败:", type(e).__name__)
            async with async_session() as s:
                due = (await s.execute(
                    select(SchedTask.id).where(
                        SchedTask.enabled == True,               # noqa: E712
                        SchedTask.next_run != "",
                        SchedTask.next_run <= now))).scalars().all()
            for tid in due:
                if tid not in _running:
                    from ..bgtask import spawn   # 持引用防 GC（D75）
                    spawn(_execute(tid))
        except Exception as e:      # 单轮异常不终止循环
            print("[sched] tick error:", e)
        await asyncio.sleep(30)


# ---------- API ----------

class TaskIn(BaseModel):
    name: str
    query: str
    kb_id: int | None = None          # 单库写法（旧前端 / 脚本仍可用）；与 kb_ids 合并
    kb_ids: list[int] | None = None   # D158：多选知识库（至少一个）
    rule: dict
    enabled: bool = True
    model: str = ""                   # D158：指定模型（空 = 该账号默认；须在其对话名单内）


def _task_kbs(t: SchedTask) -> list[int]:
    """任务的知识库清单（D158）：优先 kb_ids；D158 之前的旧任务只有单库 kb_id。"""
    ids: list[int] = []
    for x in (t.kb_ids or [t.kb_id]):
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0 and v not in ids:
            ids.append(v)
    return ids


def _task_out(t: SchedTask, names: dict) -> dict:
    ids = _task_kbs(t)
    return {"id": t.id, "name": t.name, "query": t.query, "kb_id": t.kb_id,
            "kb_ids": ids, "kb_name": names.get(t.kb_id, f"#{t.kb_id}"),
            "kb_names": [names.get(i, f"#{i}") for i in ids],
            "model": t.model or "",
            "rule": t.rule, "rule_text": rule_text(t.rule),
            "enabled": t.enabled, "next_run": t.next_run,
            "last_run": t.last_run, "last_status": t.last_status}


@router.get("/sched")
async def list_tasks(u=Depends(current_user)):
    async with async_session() as s:
        from ..db import KbSpace, SchedRun
        tasks = (await s.execute(
            select(SchedTask).where(SchedTask.username == u.username)
            .order_by(SchedTask.id.desc()))).scalars().all()
        names = {k.id: k.name for k in (await s.execute(select(KbSpace))).scalars()}
        # D56：一次聚合带出每任务运行次数与最近回答摘要（免前端逐任务拉记录）
        stat = {r.task_id: (r.n, r.ok_n) for r in (await s.execute(
            select(SchedRun.task_id.label("task_id"),
                   func.count().label("n"),
                   func.sum(case((SchedRun.ok == True, 1), else_=0)).label("ok_n"))  # noqa: E712
            .group_by(SchedRun.task_id))).all()}
        last = {r.task_id: (r.ts, r.answer) for r in (await s.execute(
            select(SchedRun.task_id.label("task_id"), SchedRun.ts.label("ts"),
                   SchedRun.answer.label("answer"))
            .where(SchedRun.id.in_(select(func.max(SchedRun.id)).group_by(SchedRun.task_id))))
        ).all()}
        out = []
        for t in tasks:
            d = _task_out(t, names)
            n, ok_n = stat.get(t.id, (0, 0))
            d["runs_count"] = n
            d["ok_count"] = ok_n
            lts, lans = last.get(t.id, ("", ""))
            d["last_answer"] = (lans or "")[:80]
            out.append(d)
        return out


@router.post("/sched")
async def create_task(b: TaskIn, u=Depends(current_user)):
    if not (b.name or "").strip() or not (b.query or "").strip():
        raise HTTPException(400, "名称与提问内容不能为空")
    rule = _validate_rule(b.rule)
    ids: list[int] = []
    for x in [b.kb_id, *(b.kb_ids or [])]:
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0 and v not in ids:
            ids.append(v)
    if not ids:
        raise HTTPException(400, "请选择知识库")
    ids = ids[:20]
    # D158：指定模型须在该账号的对话名单内（与智能任务 / 对话接口同口径，绕不过「按人开放」）
    if b.model and b.model not in set(cfg.user_model_names(u.username, "chat")):
        raise HTTPException(400, f"模型 {b.model} 不可用（未开放或不属于对话类型）")
    async with async_session() as s:
        from ..db import KbSpace
        vis = await _visible_ids(s, u)
        if any(k not in vis for k in ids):
            raise HTTPException(403, "只能选择您被授权的知识库")
        names = {k.id: k.name for k in (await s.execute(
            select(KbSpace).where(KbSpace.id.in_(ids)))).scalars()}
        t = SchedTask(username=u.username, name=b.name.strip()[:64], query=b.query.strip()[:500],
                      kb_id=ids[0], kb_ids=ids, model=b.model, rule=rule, enabled=b.enabled,
                      next_run=_next_run(rule, dt.datetime.now()) if b.enabled else "",
                      created_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M"))
        s.add(t)
        await s.flush()
        await write(s, u.username, "sched_add",
                    f"{t.name} {rule_text(rule)} · 库 {'、'.join(names.get(i, f'#{i}') for i in ids)}"
                    + (f" · {b.model}" if b.model else ""))
        await s.commit()
        return {"id": t.id}


@router.post("/sched/{task_id}/toggle")
async def toggle(task_id: int, b: dict, u=Depends(current_user)):
    async with async_session() as s:
        t = await s.get(SchedTask, task_id)
        if not t or t.username != u.username:
            raise HTTPException(404, "任务不存在")
        t.enabled = bool(b.get("enabled"))
        t.next_run = _next_run(t.rule, dt.datetime.now()) if t.enabled else ""
        await write(s, u.username, "sched_toggle", f"{t.name} → {'启用' if t.enabled else '停用'}")
        await s.commit()
        return {"ok": True, "next_run": t.next_run}


@router.post("/sched/{task_id}/run")
async def run_now(task_id: int, u=Depends(current_user)):
    async with async_session() as s:
        t = await s.get(SchedTask, task_id)
        if not t or t.username != u.username:
            raise HTTPException(404, "任务不存在")
        if not t.enabled:        # 停用任务 _execute 会直接跳过——明确拒绝，不回放旧结果误导
            raise HTTPException(400, "任务已停用，请先启用再手动运行")
    await _execute(task_id)      # 同步等待本次执行完成（检索+模型 ≤ 90s）
    async with async_session() as s:
        run = (await s.execute(
            select(SchedRun).where(SchedRun.task_id == task_id)
            .order_by(SchedRun.id.desc()).limit(1))).scalar_one_or_none()
        return {"ok": run.ok if run else False,
                "answer": (run.answer or "")[:400] if run else "",
                "err": run.err if run else "无运行记录"}


@router.delete("/sched/{task_id}")
async def remove(task_id: int, u=Depends(current_user)):
    async with async_session() as s:
        t = await s.get(SchedTask, task_id)
        if not t or t.username != u.username:
            raise HTTPException(404, "任务不存在")
        await s.execute(delete(SchedRun).where(SchedRun.task_id == task_id))
        await s.delete(t)
        await write(s, u.username, "sched_del", t.name)
        await s.commit()
        return {"ok": True}


@router.get("/sched/{task_id}/runs")
async def runs(task_id: int, u=Depends(current_user)):
    async with async_session() as s:
        t = await s.get(SchedTask, task_id)
        if not t or t.username != u.username:
            raise HTTPException(404, "任务不存在")
        rows = (await s.execute(
            select(SchedRun).where(SchedRun.task_id == task_id)
            .order_by(SchedRun.id.desc()).limit(20))).scalars().all()
        return [{"id": r.id, "ts": r.ts, "ok": r.ok, "answer": r.answer,
                 "records": r.records, "err": r.err} for r in rows]
