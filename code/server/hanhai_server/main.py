"""瀚海明微后端入口（演示版）。启动：uvicorn hanhai_server.main:app --port 8000"""
import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .auth import login as do_login
from .auth import current_user, user_info
from .db import Base, async_session, engine
from .routers import account, admin, agents, audit, chat, codelab, kb, sched, screen, social
from . import sandbox, security, skills


@asynccontextmanager
async def lifespan(app: FastAPI):
    # sys 在页面发起的恢复：暂存副本在首个数据库连接前原子替换（重启生效）
    import os as _os
    import shutil as _sh
    from .config import DB_PATH
    _pending = DB_PATH + ".pending-restore"
    if _os.path.exists(_pending):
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
        ):
            try:
                await conn.execute(text(ddl))
            except Exception:
                pass  # 列已存在（重复启动）
    async with async_session() as s:
        from .seed import seed
        await seed(s)
    # 僵尸任务恢复：上次进程退出时遗留的 running 任务重置为 failed
    from .sandbox import recover_zombie_jobs
    recovered = await recover_zombie_jobs()
    if recovered:
        print(f"[hanhai] 已恢复 {recovered} 个僵尸任务（running → failed）")
    # LLM 配置 / 角色菜单配置从 Settings 表恢复（页面配置重启不丢）
    from .routers.admin import load_llm_settings, load_role_settings
    await load_llm_settings()
    await load_role_settings()
    # 定时任务调度循环（进程内 30s tick；随进程退出取消）
    from .routers.sched import scheduler_loop
    _sched_task = asyncio.create_task(scheduler_loop())
    yield
    _sched_task.cancel()
    await engine.dispose()


app = FastAPI(title="瀚海明微 API", version="0.1.0-dev", lifespan=lifespan)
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
app.include_router(screen.router)
app.include_router(sched.router)
app.include_router(codelab.router)
app.include_router(agents.router)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.post("/api/auth/login")
async def login(form: dict, request: Request):
    # D57：登录来源（IP/UA）随审计入链——审计员核对登录地点的依据
    return await do_login(form.get("username", ""),
                          form.get("password", ""),
                          ip=(request.client.host if request.client else ""),
                          ua=request.headers.get("user-agent", ""))


@app.get("/api/me")
async def me(u=Depends(current_user)):
    info = user_info(u)
    # 全局水印开关（D39，gap#3）：默认开，sys 可在系统设置切换；涉密基线防截屏溯源
    from sqlalchemy import select as _sel
    from .db import Setting, async_session as _sess
    async with _sess() as s:
        row = await s.get(Setting, "wm_on")
    info["wm"] = (row.value if row else "1") != "0"
    return info


# ---------- 生产模式：单进程托管前端构建产物（vite build → static/）----------
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException


class SPAStaticFiles(StaticFiles):
    """SPA 回退：未命中静态文件时返回 index.html（支持 /dash 等前端路由直接刷新）"""

    async def get_response(self, path, scope):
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
            return resp

    app.add_middleware(SpaCacheControl)
    app.mount("/", SPAStaticFiles(directory=_STATIC, html=True), name="spa")
