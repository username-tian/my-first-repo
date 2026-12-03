"""瀚海明微后端入口。启动：uvicorn hanhai_server.main:app --port 8000

装配职责：路由注册 → CORS（默认同源，白名单走 HANHAI_CORS_ORIGINS）→ 静态 SPA 托管（static/）
→ 安全响应头（D148）。
lifespan 启停：恢复副本替换 → 建表 + 轻量 ALTER 补列（重复启动忽略已存在）→ 种子 →
僵尸任务恢复 → LLM/角色配置回读（Settings 表）→ 进程内 30s 调度循环。
版本号单一常量 APP_VERSION（本文件的 FastAPI() 与 /healthz 共用；与 admin.py /status、
portal/package.json 对表，单一来源 CHANGELOG.md）。
"""
import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .auth import login as do_login
from .auth import current_user, revoke_token, user_info
from .config import DEV_MODE
from .db import Base, async_session, engine
from .routers import (account, admin, agent_tasks, agents, audit, bid, chat, codelab, gen, kb,
                      memory, nav, research,
                      sched, screen, social)
from .routers import sbox as sbox_api
from . import experts, sandbox, security, skills


@asynccontextmanager
async def lifespan(app: FastAPI):
    # sys 在页面发起的恢复：暂存副本在首个数据库连接前原子替换（重启生效；
    # D80 PG 模式恢复走离线 pg_restore，此处文件替换仅 SQLite 生效）
    import os as _os
    import shutil as _sh
    from .config import DB_PATH
    from .db import IS_PG
    _pending = DB_PATH + ".pending-restore"
    if not IS_PG and _os.path.exists(_pending):
        for suffix in ("", "-wal", "-shm"):
            try:
                _os.remove(DB_PATH + suffix)
            except FileNotFoundError:
                pass
        _sh.copy(_pending, DB_PATH)
        _os.remove(_pending)
        print("[hanhai] 已应用暂存的数据库恢复副本")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # 轻量迁移：老库补新列（重复启动时列已存在，忽略报错）
        from sqlalchemy import text
        for ddl in (
            "ALTER TABLE documents ADD COLUMN kind VARCHAR(16) DEFAULT 'doc'",
            "ALTER TABLE documents ADD COLUMN meta JSON DEFAULT '{}'",
            # 条目停用位（DAP 运维：停用后不进检索但保留审计链）
            "ALTER TABLE documents ADD COLUMN enabled BOOLEAN DEFAULT 1",
            # 模型绑定（DAP：库选向量化模型 / 助手绑定对话模型）
            "ALTER TABLE kb_spaces ADD COLUMN embed_model VARCHAR(64) DEFAULT ''",
            "ALTER TABLE agents ADD COLUMN model VARCHAR(64) DEFAULT ''",
            # 安全加固代（改密吊销旧会话）落地的列：老库补齐，缺失会导致 auth 全局报错
            "ALTER TABLE users ADD COLUMN pwd_changed_at INTEGER DEFAULT 0",
            # 社交与库生命周期（好友/共享/双审发布）
            "ALTER TABLE kb_spaces ADD COLUMN owner VARCHAR(64) DEFAULT ''",
            "ALTER TABLE kb_spaces ADD COLUMN org_id INTEGER DEFAULT 0",
            "ALTER TABLE kb_spaces ADD COLUMN pub_status VARCHAR(16) DEFAULT 'published'",
            "ALTER TABLE approvals ADD COLUMN stage INTEGER DEFAULT 1",
            "ALTER TABLE approvals ADD COLUMN assignee VARCHAR(64) DEFAULT ''",
            # 对话转文档产物标记
            "ALTER TABLE messages ADD COLUMN meta JSON DEFAULT '{}'",
            # 会话与账号策略（D47b）：不活跃禁用依据
            "ALTER TABLE users ADD COLUMN last_active INTEGER DEFAULT 0",
            # D118 通知已读位（账号级未读数/逐条已读）
            "ALTER TABLE notifications ADD COLUMN is_read INTEGER DEFAULT 0",
            # D127 手动上下文压缩：早期轮次摘要 + 截止消息 id
            "ALTER TABLE conversations ADD COLUMN ctx_summary TEXT DEFAULT ''",
            "ALTER TABLE conversations ADD COLUMN ctx_upto INTEGER DEFAULT 0",
            # D140 对话协议：轮次状态 + 消息序号 / 内容块 / 结束状态 / 所属提问
            "ALTER TABLE conversations ADD COLUMN phase VARCHAR(16) DEFAULT 'idle'",
            "ALTER TABLE messages ADD COLUMN seq INTEGER DEFAULT 0",
            "ALTER TABLE messages ADD COLUMN blocks JSON",
            "ALTER TABLE messages ADD COLUMN status VARCHAR(16) DEFAULT 'done'",
            "ALTER TABLE messages ADD COLUMN parent_id INTEGER",
            # D152 批量入库任务区分「按库重建切片索引」
            "ALTER TABLE kb_ingest_jobs ADD COLUMN kind VARCHAR(16) DEFAULT 'ingest'",
            # D156 自建专家 / 技能绑定知识库（id 列表 + 用途：basis 依据 / ref 参考）
            "ALTER TABLE agents ADD COLUMN kb_ids JSON",
            "ALTER TABLE agents ADD COLUMN kb_mode VARCHAR(16) DEFAULT 'ref'",
            # D157 结构化切片的上下文行（「文档 › 章节 › 页码」；可空，存量切片没有）
            "ALTER TABLE chunks ADD COLUMN ctx TEXT",
            # D158 智能任务 / 定时任务：多选知识库（id 清单）+ 指定模型
            "ALTER TABLE agent_tasks ADD COLUMN kb_ids JSON",
            "ALTER TABLE agent_tasks ADD COLUMN model VARCHAR(64) DEFAULT ''",
            "ALTER TABLE sched_tasks ADD COLUMN kb_ids JSON",
            "ALTER TABLE sched_tasks ADD COLUMN model VARCHAR(64) DEFAULT ''",
        ):
            # D81 修正：每条 DDL 独立事务——PG 下同事务首个报错（列已存在）会中止
            # 整个事务并把 create_all 的新表一并回滚（gen_jobs 消失事故的根因）
            try:
                async with engine.begin() as c2:
                    await c2.execute(text(ddl))
            except Exception as e:
                # D104：只静默「列已存在」（PG: already exists / SQLite: duplicate
                # column）；其余（连接/权限/语法）真错误显式告警——原 except:pass
                # 连真故障一起吞，迁移失败无从发现
                # 2026-11-23 补：PG 中文区域（lc_messages=Chinese_China.936）报「关系 "列" 的
                # 属性 "表" 已经存在」——原只认英文，16 条 DDL 每次启动全部误告警，真故障淹没其中
                _m = str(e).lower()
                if not any(k in _m for k in ("already exists", "duplicate column", "已经存在")):
                    print(f"[hanhai] 迁移 DDL 告警（非列已存在，请排查）: "
                          f"{ddl[:60]}… → {e}")
    print(f"[hanhai] 数据库：{'PostgreSQL' if IS_PG else 'SQLite（开发模式）'}")
    if IS_PG:
        # 生产库就绪度（幂等 DDL，每次启动补齐；单条失败只告警不阻断启动，与上面补列同口径）：
        # ① 向量列与 HNSW 索引——此前只由 pg_vectorize.py 负责建列/建索引，新库没人跑它时
        #    pgvector 那条 SQL 向量腿永不启用（检索一直走内存余弦）；
        # ② 热路径索引——create_all 只建表不补索引：切片/条目/消息/通知等全是裸外键，
        #    PG 下按归属过滤每次都是全表扫描
        for ddl in (
            "CREATE EXTENSION IF NOT EXISTS vector",
            "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS vec vector(1024)",
            "CREATE INDEX IF NOT EXISTS idx_chunks_vec_hnsw ON chunks USING hnsw (vec vector_cosine_ops)",
            "CREATE INDEX IF NOT EXISTS ix_chunks_doc_id ON chunks (doc_id)",
            # D152 词法倒排（复合主键已覆盖按词项查找；这一条供「按切片找词项 / 删级联 / 查缺」用）
            "CREATE INDEX IF NOT EXISTS ix_chunk_terms_chunk_id ON chunk_terms (chunk_id)",
            "CREATE INDEX IF NOT EXISTS ix_documents_kb_id ON documents (kb_id)",
            "CREATE INDEX IF NOT EXISTS ix_messages_conv_id ON messages (conv_id)",
            "CREATE INDEX IF NOT EXISTS ix_conversations_username ON conversations (username)",
            "CREATE INDEX IF NOT EXISTS ix_notifications_username ON notifications (username)",
            "CREATE INDEX IF NOT EXISTS ix_usage_logs_day ON usage_logs (day)",
            "CREATE INDEX IF NOT EXISTS ix_sched_runs_task_id ON sched_runs (task_id)",
            "CREATE INDEX IF NOT EXISTS ix_login_sessions_username ON login_sessions (username)",
            "CREATE INDEX IF NOT EXISTS ix_audit_logs_ts ON audit_logs (ts)",
            # 审计时间按「YYYY-MM-DD%」做前缀匹配（大屏今日动作）：非 C 区域设置下
            # 普通索引不吃 LIKE 前缀，需要 text_pattern_ops 变体
            "CREATE INDEX IF NOT EXISTS ix_audit_logs_ts_pattern ON audit_logs (ts text_pattern_ops)",
            "CREATE INDEX IF NOT EXISTS ix_team_members_username ON team_members (username)",
            "CREATE INDEX IF NOT EXISTS ix_kb_grants_team_id ON kb_grants (team_id)",
        ):
            try:
                async with engine.begin() as c3:
                    await c3.execute(text(ddl))
            except Exception as e:
                print(f"[hanhai] 生产库 DDL 未就绪（请排查）: {ddl[:72]}… → {str(e)[:160]}")
    async with async_session() as s:
        from .seed import seed
        await seed(s)
    # 僵尸任务恢复：上次进程退出时遗留的 running 任务重置为 failed
    from .sandbox import recover_zombie_jobs
    recovered = await recover_zombie_jobs()
    if recovered:
        print(f"[hanhai] 已恢复 {recovered} 个僵尸任务（running → failed）")
    from .routers.bid import recover_zombie_tasks
    recovered_bid = await recover_zombie_tasks()
    if recovered_bid:
        print(f"[hanhai] 已恢复 {recovered_bid} 个僵尸标书任务")
    # D107 长程智能体任务：上次进程遗留的 running → failed（不留假活动）
    from .routers.agent_tasks import recover_zombie_tasks as _recover_agent
    _ra = await _recover_agent()
    if _ra:
        print(f"[hanhai] 已恢复 {_ra} 个中断的智能体任务（标记失败）")
    # D123 科研任务僵尸回收（立项/结题审查、申报成册）
    from .routers.research import recover_zombie_tasks as _recover_research
    _rr = await _recover_research()
    if _rr:
        print(f"[hanhai] 已恢复 {_rr} 个中断的科研任务（标记失败）")
    # 生成任务与批量入库任务同样回收——此前启动恢复只覆盖上面 4 张任务表：
    # gen_jobs / kb_ingest_jobs 重启后永远停在 running。前者还占着「每账号进行中 ≤3」
    # 的名额，攒够后该用户再也提交不了；后者让前端的进度轮询永不退出
    from sqlalchemy import select as _sel_j, update as _sa_update
    from .db import GenJob, KbIngestJob
    _now = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    async with async_session() as s:
        _rg = (await s.execute(_sa_update(GenJob).where(
            GenJob.status.in_(("queued", "running")))
            .values(status="failed", error="服务重启，任务中断，请重新提交"))).rowcount
        _ki = (await s.execute(
            _sel_j(KbIngestJob).where(KbIngestJob.status == "running"))).scalars().all()
        for _k in _ki:
            _k.status, _k.finished_at = "done", _now
            if getattr(_k, "kind", "") == "reindex":
                _k.results = list(_k.results or []) + [{"doc": "（未处理的文档）", "ok": False,
                                                        "error": "服务重启，重建切片索引中断；已重建的文档保留，其余可再次发起"}]
            else:
                _k.results = list(_k.results or []) + [{
                    "filename": "（未处理的文件）", "ok": False,
                    "error": "服务重启，入库任务中断；已入库的文件保留，其余请重新上传"}]
        await s.commit()
    if _rg or _ki:
        print(f"[hanhai] 已回收中断的生成任务 {_rg} 个（标记失败）、"
              f"批量入库任务 {len(_ki)} 个（标记结束）")
    # LLM 配置 / 角色菜单配置从 Settings 表恢复（页面配置重启不丢）
    from .routers.admin import load_llm_settings, load_role_settings
    await load_llm_settings()
    await load_role_settings()
    # 定时任务调度循环（进程内 30s tick；随进程退出取消）
    from .routers.sched import scheduler_loop
    _sched_task = asyncio.create_task(scheduler_loop())
    # D152 词法倒排：给还没有词项的存量切片补词项（升级后首次启动才有活干；之后每次启动扫一遍即结束）。
    # 后台跑、不挡启动；补齐之前检索的词法腿自动回退 LIKE 扫描
    from . import lexindex as _lex

    async def _lex_backfill():
        try:
            n = await _lex.backfill_missing()
            if n:
                print(f"[hanhai] 已给 {n} 片存量切片补建词法倒排")
        except Exception as e:  # noqa: BLE001
            print(f"[hanhai] 词法倒排补建失败（词法腿暂回退 LIKE，下次启动重试）: {e}")
    _lex_task = asyncio.create_task(_lex_backfill())
    yield
    _sched_task.cancel()
    _lex_task.cancel()
    await engine.dispose()


APP_VERSION = "0.9.77"   # 版本号单一来源：FastAPI() 与 /healthz 共用（升版时与 admin.py /status、portal/package.json 一并改）


def docs_urls(dev: bool) -> dict:
    """D148（HH-04）：接口文档三件套（/docs /redoc /openapi.json）只在开发模式挂载。
    裸机拓扑 uvicorn 直接 --host 0.0.0.0，此前 144 个端点的结构对全网匿名可见；交付形态一律关闭。
    纯函数，便于单测；返回值直接展开为 FastAPI(...) 的关键字参数。"""
    if dev:
        return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


app = FastAPI(title="瀚海明微 API", version=APP_VERSION, lifespan=lifespan, **docs_urls(DEV_MODE))
# CORS 收紧：默认同源（生产单进程托管前端）；开发环境 Vite 5173 代理白名单
_allowed = os.environ.get("HANHAI_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in _allowed.split(",") if o.strip()],
                   allow_methods=["*"], allow_headers=["*"])
app.include_router(kb.router)
app.include_router(chat.router)
app.include_router(audit.router)
app.include_router(admin.router)
app.include_router(sandbox.router)
app.include_router(security.router)
app.include_router(social.router)
app.include_router(account.router)
app.include_router(skills.router)
app.include_router(experts.router)    # D156 内置专家卡片（/api/experts，提示词不下发）
app.include_router(screen.router)
app.include_router(sbox_api.router)
app.include_router(sched.router)
app.include_router(bid.router)
app.include_router(agents.router)
app.include_router(gen.router)      # D81 生成类能力（文生图/视频制作）
app.include_router(nav.router)      # D81 导航视窗
app.include_router(memory.router)   # F-B 记忆系统（D98）
app.include_router(agent_tasks.router)   # D107 长程智能体任务（目标后台自主跑）
app.include_router(codelab.router)       # D120 代码工坊恢复（受控开关，菜单默认全关）
app.include_router(research.router)      # D123 科研工作台（受控开关：立项/结题审查、申报成册）


@app.get("/healthz")
async def healthz():
    # D148（HH-04）：带版本号——部署脚本与镜像健康检查原靠 /openapi.json 探活取版本，
    # 文档端点在交付形态关闭后改走这里（/healthz 本就匿名开放，只多一个版本号，不含结构信息）
    return {"status": "ok", "version": APP_VERSION}


@app.post("/api/auth/login")
async def login(form: dict, request: Request):
    # D57：登录来源（IP/UA）随审计入链——审计员核对登录地点的依据
    # D104：经可信代理（front 反代）时取 X-Forwarded-For 真实客户端 IP
    from .netip import client_ip
    return await do_login(form.get("username", ""),
                          form.get("password", ""),
                          ip=client_ip(request),
                          ua=request.headers.get("user-agent", ""))


_bearer = HTTPBearer(auto_error=False)


@app.post("/api/auth/logout")
async def logout(cred: HTTPAuthorizationCredentials = Depends(_bearer)):
    """登出：吊销当前令牌的会话登记并入审计链。此前退出登录只清前端本地存储——
    令牌在到期前（最长 60 分钟）仍然有效，登出动作也不入审计。
    无凭证或令牌无效按幂等处理（revoke_token 内部不发模型/库以外的任何请求）。"""
    if not cred:
        return {"ok": True}
    return {"ok": True, "revoked": await revoke_token(cred.credentials)}


@app.get("/api/me")
async def me(u=Depends(current_user)):
    info = user_info(u)
    # 全局水印开关（D39，gap#3）：默认开，sys 可在系统设置切换；涉密基线防截屏溯源
    from .db import Setting, async_session as _sess
    from .sandbox import WM_MODES
    async with _sess() as s:
        row = await s.get(Setting, "wm_on")
        drow = await s.get(Setting, "doc_wm")
    info["wm"] = (row.value if row else "1") != "0"
    # D139 文档水印策略：前端据此决定是否显示对话内「水印」开关（optional 才显示）
    _dw = (drow.value if drow else "") or "always"
    info["doc_wm"] = _dw if _dw in WM_MODES else "always"
    return info


# ---------- 生产模式：单进程托管前端构建产物（vite build → static/）----------
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException


class SPAStaticFiles(StaticFiles):
    """SPA 回退：未命中静态文件时返回 index.html（支持 /dash 等前端路由直接刷新）。
    /api/* 例外（D138）：没命中任何接口路由时回 404 JSON，不能被回落吞成 200 的 index.html——
    前端 api() 以 r.ok 判成功，拼错 / 已下线的接口会把 HTML 当 JSON 解析，错误被掩盖。"""

    async def get_response(self, path, scope):
        # path 是相对挂载点的路径，Windows 上目录分隔符是反斜杠
        rel = path.replace("\\", "/")
        if rel == "api" or rel.startswith("api/"):
            raise StarletteHTTPException(404)
        try:
            return await super().get_response(path, scope)
        except (StarletteHTTPException, OSError):
            return await super().get_response("index.html", scope)


_STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "static")
if os.path.isdir(_STATIC):
    # HTML 禁缓存（否则前端更新后浏览器一直用旧 index.html 引旧 hash 资源，需强刷）；
    # 带 hash 的静态资产可长缓存
    from starlette.middleware.base import BaseHTTPMiddleware

    class SpaCacheControl(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            resp = await call_next(request)
            if "text/html" in resp.headers.get("content-type", ""):
                resp.headers["Cache-Control"] = "no-cache"
            # D117：带 hash 的资产名不变即内容不变——immutable 长缓存，刷新不再逐个
            # 回源协商 ETag（后端重启窗口内协商失败曾致"偶尔旧页/半截页"观感）
            elif request.url.path.startswith("/assets/"):
                resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return resp

    app.add_middleware(SpaCacheControl)
    app.mount("/", SPAStaticFiles(directory=_STATIC, html=True), name="spa")


# ---------- D148：安全响应头（HH-03）----------
# 纯 ASGI 包一层 send，不加第二个 BaseHTTPMiddleware（项目在它上面踩过 cancel-scope 的坑）。
# 最后注册 = 最外层：应用发出的每个 HTTP 响应都过这里——接口、静态文件、SPA 回退、404、CORS 预检。
# 响应已带同名头的不覆盖（头名比较不区分大小写）。
# CSP 刻意不设 script-src / style-src：构建产物 index.html 带内联启动脚本，legacy 插件
# （@vitejs/plugin-legacy）注入内联 SystemJS——设了会把门户自己拦掉。只收四项：禁止被外站
# 嵌帧（点击劫持）、禁 <object>/<embed>、限 <base> 与表单提交目标为本站。
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'",
}


class SecurityHeaders:
    """补安全响应头的纯 ASGI 中间件（非 http 作用域——websocket / lifespan——原样放行）。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def _send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for k, v in _SECURITY_HEADERS.items():
                    if k not in headers:
                        headers.append(k, v)
            await send(message)

        await self.app(scope, receive, _send)


app.add_middleware(SecurityHeaders)
