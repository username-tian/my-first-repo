"""数据大屏指标聚合（GET /api/screen/metrics）。

只输出平台级聚合数字与脱敏事件流（时间/账号/动作名，不含业务内容与问题原文），
任何登录账号可见；全部走 count/group/limit，30s 轮询成本可忽略。
"""
import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, func, select

from .. import config as cfg
from ..auth import current_user
from ..db import (Approval, AuditLog, BidTask, Conversation, DocJob, Document,
                  GenJob, KbSpace, ResearchTask, User, UsageLog, async_session)
from ..sandbox import JOB_TYPES

router = APIRouter(prefix="/api", tags=["screen"])

# 审计动作 → 大屏显示名（脱敏：只映射动作名，不带 object/detail）
_ACT = {
    "login": "登入", "logout": "登出", "chat_qa": "知识问答",
    "file_upload": "附件上传", "export": "导出（登记）",
    "chat_doc": "对话转文档", "kb_doc_add": "文档入库",
    "kb_doc_toggle": "启停文档", "kb_doc_test": "检索调试",
    "sec_artifact_inspect": "保密监督", "llm_set": "模型配置", "backup": "数据备份",
    "session_kick": "顶号下线", "auto_disable": "停用(不活跃)", "session_policy": "会话策略",
    "audit_query": "审计检索", "kb_test": "检索调试", "kb_export": "库导出",
    "agent_add": "建助手", "skill_use": "技能调用",
    "retrieval": "检索调用", "codelab_run": "代码运行", "codelab_ai": "AI 助手",   # codelab 两键随 D79 模块下线，保留供历史审计展示
    "sched_add": "建定时任务", "sched_run": "定时运行", "sched_toggle": "任务启停", "sched_del": "删定时任务",
    "bid_review": "标书审查", "bid_draft": "标书制作", "bid_export": "标书导出",
    "builtin_prompt_set": "内置提示词", "docwm_set": "文档水印", "wm_set": "屏幕水印",   # D146 / D139 / D39 治理配置
    "kb_scope_mode_set": "选库口径",   # D149
    "sbox_limits_set": "沙箱限额", "sbox_sweep": "沙箱清扫",   # D150
}


async def _cnt(s, model, *where):
    q = select(func.count()).select_from(model)
    for w in where:
        q = q.where(w)
    return (await s.execute(q)).scalar() or 0


ADMIN_ROLES = ("sec", "audit", "sys")


@router.get("/screen/metrics")
async def metrics(u=Depends(current_user)):
    """数据大屏 = 治理视角（D17）：仅管理账号可见。
    内容三问：平台今天健康吗 / 在被正常使用吗 / 治理在轨吗。
    永不上屏：问题原文、文档内容（分保：保密员不碰业务内容）。"""
    if u.role not in ADMIN_ROLES:
        raise HTTPException(403, "数据大屏为治理视角，仅管理账号可见")
    today = dt.date.today()
    days = [(today - dt.timedelta(days=i)) for i in range(6, -1, -1)]
    keys = [d.strftime("%m-%d") for d in days]
    async with async_session() as s:
        # —— 7 日对话趋势（按会话创建日聚合；created_at 为 "MM-DD HH:MM"）——
        rows = (await s.execute(
            select(func.substr(Conversation.created_at, 1, 5).label("d"),
                   func.count().label("v")).group_by("d"))).all()
        by_day = {r.d: r.v for r in rows}
        trend = [{"d": k, "v": by_day.get(k, 0)} for k in keys]

        # —— 知识库文档 TOP5（只数在库 active 文档：软删除条目不入榜，口径与检索一致）——
        kb_top = (await s.execute(
            select(KbSpace.name.label("n"), func.count(Document.id).label("v"))
            .outerjoin(Document, and_(Document.kb_id == KbSpace.id,
                                      Document.status == "active"))
            .group_by(KbSpace.id).order_by(func.count(Document.id).desc())
            .limit(5))).all()

        # —— 今日治理动作分布（替代原"高频问题榜"：动作计数，不含任何业务内容）——
        tkey = dt.date.today().strftime("%Y-%m-%d")
        acts = (await s.execute(
            select(AuditLog.action.label("a"), func.count().label("v"))
            .where(AuditLog.ts.startswith(tkey))
            .group_by(AuditLog.action)
            .order_by(func.count().desc()).limit(6))).all()
        # —— 活跃账号（今日有会话的去重用户）——
        active_today = (await s.execute(
            select(func.count(func.distinct(Conversation.username)))
            .where(func.substr(Conversation.created_at, 1, 5) == keys[-1]))).scalar() or 0

        # —— 账号构成 / 沙箱任务 / 审批 ——
        roles = (await s.execute(
            select(User.role.label("r"), func.count().label("v"))
            .group_by(User.role))).all()
        # —— 任务面板覆盖全任务域（D123）：沙箱 DocJob + 标书 BidTask + 科研
        #    ResearchTask + 生成 GenJob——此前只数 DocJob，标书/科研/生成失败在大屏
        #    不可见（用户下钻只见沙箱任务），失败告警同样漏报
        _today = dt.datetime.now().strftime("%m-%d")
        _TASK_SOURCES = (   # (表, 类型列, 名称列, 类型中文名映射, 时间是否带日期前缀)
            (DocJob, "job_type", "input_name", JOB_TYPES, False),   # DocJob 时间只有 %H:%M（当日钟）
            (BidTask, "kind", "input_name",
             {"review": "标书审查", "draft": "标书制作"}, True),
            (ResearchTask, "kind", "input_name",
             {"lixiang": "立项审查", "jieti": "结题审查", "chengce": "申报成册"}, True),
            (GenJob, "kind", "prompt",                  # GenJob 无 input_name，用提示词代位
             {"t2i": "文转图", "vid": "视频制作"}, True),
        )
        jobs, failed_all = {}, []
        for _m, _kcol, _ncol, _kmap, _has_date in _TASK_SOURCES:
            for r in (await s.execute(select(_m.status.label("s"), func.count().label("v"))
                                      .group_by(_m.status))).all():
                jobs[r.s] = jobs.get(r.s, 0) + r.v
            rows = (await s.execute(
                select(_m.id, getattr(_m, _kcol).label("k"),
                       getattr(_m, _ncol).label("n"), _m.owner, _m.created_at)
                .where(_m.status == "failed")
                .order_by(_m.id.desc()).limit(20))).all()
            failed_all += [{"_id": f"{_m.__tablename__}-{r.id}",
                            "_sort": (r.created_at if _has_date
                                      else f"{_today} {r.created_at}"),
                            "kind": _kmap.get(r.k, r.k), "name": (r.n or "")[:60],
                            "user": r.owner, "ts": r.created_at} for r in rows]
        failed = sorted(failed_all, key=lambda x: str(x["_sort"]), reverse=True)[:20]
        appr_pending = await _cnt(s, Approval, Approval.status == "pending")

        # —— 审计链 ——
        audit_total = await _cnt(s, AuditLog)
        recent = (await s.execute(
            select(AuditLog.ts, AuditLog.user, AuditLog.action, AuditLog.object)
            .order_by(AuditLog.id.desc()).limit(8))).all()

        # —— 模型用量（D47a）：按日聚合 token；api/est 口径构成如实分开 ——
        u_rows = (await s.execute(
            select(UsageLog.model.label("m"), func.sum(UsageLog.total_tokens).label("v"),
                   func.sum(UsageLog.prompt_tokens).label("p"),
                   func.sum(UsageLog.completion_tokens).label("c"),
                   func.count().label("n"))
            .where(UsageLog.day == tkey).group_by("m")
            .order_by(func.sum(UsageLog.total_tokens).desc()).limit(5))).all()
        u_days = {r.d: r.v for r in (await s.execute(
            select(UsageLog.day.label("d"), func.sum(UsageLog.total_tokens).label("v"))
            .where(UsageLog.day >= (today - dt.timedelta(days=6)).strftime("%Y-%m-%d"))
            .group_by("d"))).all()}
        u_api = (await s.execute(
            select(func.sum(UsageLog.total_tokens)).where(
                UsageLog.day == tkey, UsageLog.source == "api"))).scalar() or 0
        u_calls = (await s.execute(
            select(func.count()).select_from(UsageLog).where(
                UsageLog.day == tkey))).scalar() or 0   # D59：独立计数（by_model 只留 v>0 的行，反推会少计零 token 调用）

        return {
            "kpis": {
                "users": await _cnt(s, User),
                "docs": await _cnt(s, Document, Document.status == "active"),
                "convs": await _cnt(s, Conversation),
                "convs_today": by_day.get(keys[-1], 0),
                "convs_yesterday": by_day.get(keys[-2], 0),
                "active_today": active_today,
                "jobs_done": jobs.get("done", 0),
                "jobs_fail": jobs.get("failed", 0),
                "appr_pending": appr_pending,
                "audit_total": audit_total,
            },
            # 告警位（skill 铁律：安静直到有事——健康时为空，前端显示安静绿点）
            "alerts": [
                *( [{"level": "warn", "label": f"待审单 {appr_pending}"}] if appr_pending else [] ),
                # D114：任务失败告警带 jobs 标记——前端可点击下钻 failed_jobs 明细
                *( [{"level": "bad", "label": f"任务失败 {jobs.get('failed', 0)}", "jobs": True}]
                   if jobs.get("failed", 0) else [] ),
                *( [{"level": "bad", "label": "模型端点离线"}] if not cfg.LLM_BASE_URL else [] ),
            ],
            # 失败任务明细（D114+D123 全任务域）：元数据级（类型中文名/输入文件名/
            # 操作人/时间），供告警位下钻；不含产物内容与错误堆栈（分保口径不变）
            "failed_jobs": [
                {"id": r["_id"], "kind": r["kind"], "name": r["name"],
                 "user": r["user"], "ts": r["ts"]}
                for r in failed
            ],
            "trend": trend,
            "kb_top": [{"name": r.n, "v": r.v} for r in kb_top],
            "actions": [{"a": _ACT.get(r.a, r.a), "v": r.v} for r in acts],
            "roles": [{"role": cfg.ROLE_LABELS.get(r.r, r.r), "v": r.v} for r in roles],
            "audit_recent": [{"ts": r.ts, "user": r.user,
                              "act": _ACT.get(r.action, r.action)} for r in recent],
            "model": {"name": cfg.LLM_MODEL or "内置模拟",
                      "live": bool(cfg.LLM_BASE_URL)},
            # 模型服务面板（D46）：全量注册表逐行状态。脱敏口径——只出名称/类型/开关/连通态/名单人数，
            # 端点 URL、密钥环境变量、名单明细一律不上屏（分保：大屏只给治理状态，不给配置细节）
            "models": [
                {"name": m.get("name", ""), "type": m.get("type", "chat"),
                 "enabled": bool(m.get("enabled", True)),
                 "blocked": cfg.model_blocked_offline(m),
                 "live": bool((m.get("base_url") or "").rstrip("/") or cfg.LLM_BASE_URL),
                 "limited": len(m.get("allowed_users") or []),
                 "dft": bool(m.get("is_default"))}
                for m in cfg.LLM_MODEL_ENTRIES
            ],
            # 模型用量面板（D47a）：token 计量；api_ratio=今日 API 回执计量占比（其余为字符估算）
            "usage": {
                "today_total": u_days.get(tkey, 0),
                "yesterday_total": u_days.get((today - dt.timedelta(days=1)).strftime("%Y-%m-%d"), 0),
                "week_total": sum(u_days.values()),
                "calls_today": u_calls,
                "api_ratio": round(u_api / u_days[tkey], 3) if u_days.get(tkey) else 0,
                "by_model": [{"name": r.m, "v": r.v or 0,
                              "p": r.p or 0, "c": r.c or 0} for r in u_rows if r.v],
            },
            "server_now": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
