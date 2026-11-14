"""数据大屏指标聚合（GET /api/screen/metrics）。

只输出平台级聚合数字与脱敏事件流（时间/账号/动作名，不含业务内容与问题原文），
任何登录账号可见；全部走 count/group/limit，30s 轮询成本可忽略。
"""
import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, func, select

from .. import config as cfg
from ..auth import current_user
from ..db import (Approval, AuditLog, Conversation, DocJob, Document,
                  KbSpace, User, UsageLog, async_session)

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
    "retrieval": "检索调用", "codelab_run": "代码运行", "codelab_ai": "AI 助手",
    "sched_add": "建定时任务", "sched_run": "定时运行", "sched_toggle": "任务启停", "sched_del": "删定时任务",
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
        jobs = {r.status: r.v for r in (await s.execute(
            select(DocJob.status.label("status"), func.count().label("v"))
            .group_by(DocJob.status))).all()}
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
                *( [{"level": "bad", "label": f"任务失败 {jobs.get('failed', 0)}"}] if jobs.get("failed", 0) else [] ),
                *( [{"level": "bad", "label": "模型端点离线"}] if not cfg.LLM_BASE_URL else [] ),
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
