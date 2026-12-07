"""瀚海明微后端入口。启动：uvicorn hanhai_server.main:app --port 8000

装配职责：路由注册 → CORS（默认同源，白名单走 HANHAI_CORS_ORIGINS）→ 静态 SPA 托管（static/）
→ 安全响应头（D148）。
lifespan 启停：恢复副本替换 → 版本化迁移（migrations/，D160：建表 + 补列 + 补索引，失败即停）→ 种子 →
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
from .db import async_session, engine
from .routers import (account, admin, agent_tasks, agents, audit, bid, chat, codelab, docstudio, gen, kb,
                      memory, nav, research,
                      sched, screen, social)
from .routers import sbox as sbox_api
from . import experts, sandbox, security, skills


async def _recover_zombies(msg: str, recover) -> int:
    """启动期僵尸任务回收的公共句式（此前四段近似代码各写一遍，打分 3-3）：跑模块的回收函数，
    恢复数非零时打一行启动日志（msg 用 {} 占位恢复数）。返回恢复数。"""
    n = await recover()
    if n:
        print(f"[hanhai] 已恢复 {msg.format(n)}")
    return n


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
    # D160：建表与补列统一走版本化迁移（migrations/）：001 基线 create_all + 002… 逐条事务、失败即停，
    # 库里的 schema_migrations 记版本与迁移文件校验和；早于种子与调度。已应用的迁移文件被改时只告警。
    # 老库（没有 schema_migrations）第一次执行只登记：已有的表 / 列 / 索引不动，缺的补上
    from . import migrations
    _mig = await migrations.upgrade()
    _mig_msg = _mig.summary()
    if _mig_msg:
        print(f"[hanhai] {_mig_msg}")
    print(f"[hanhai] 数据库：{'PostgreSQL' if IS_PG else 'SQLite（开发模式）'}")
    # pgvector 能力就绪度（扩展 / vec 列 / HNSW 索引）不是迁移：每次启动补齐、失败只告警——没就绪时检索
    # 自动回落内存余弦，可选能力不能挡启动（原因见 migrations/pgvector.py）
    await migrations.pgvector_ready()
    async with async_session() as s:
        from .seed import seed
        await seed(s)
    # 僵尸任务恢复：上次进程退出时遗留的 running 任务重置为 failed。
    # 沙箱 / 标书 / 智能体 / 科研四类同一句式，收进 _recover_zombies（打印文案保持原样，
    # 运维 grep 启动日志不受影响）：
    from .routers.agent_tasks import recover_zombie_tasks as _rz_agent   # D107：不留假活动
    from .routers.bid import recover_zombie_tasks as _rz_bid
    from .routers.research import recover_zombie_tasks as _rz_research   # D123：立项/结题审查、申报成册
    from .sandbox import recover_zombie_jobs
    await _recover_zombies("{} 个僵尸任务（running → failed）", recover_zombie_jobs)
    await _recover_zombies("{} 个僵尸标书任务", _rz_bid)
    await _recover_zombies("{} 个中断的智能体任务（标记失败）", _rz_agent)
    await _recover_zombies("{} 个中断的科研任务（标记失败）", _rz_research)
    # 生成任务与批量入库任务同样回收——此前启动恢复只覆盖上面 4 张任务表：
    # gen_jobs / kb_ingest_jobs 重启后永远停在 running。前者还占着「每账号进行中 ≤3」
    # 的名额，攒够后该用户再也提交不了；后者让前端的进度轮询永不退出。
    # 这一段结束态与话术都不同（入库标 done 并补说明、生成标 failed），不并入上式。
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
    # D164：按源出 Word 要用 pandoc——按部署配置（HANHAI_PANDOC / HANHAI_PANDOC_DIRS）登记它所在的目录，worker 的 PATH
    # 末尾多出这些目录；没配 / 目录不存在 = 与原来完全一致。镜像里 apt 装在 /usr/bin 的本来就在白名单里，不必配
    sandbox.configure_pandoc()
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


APP_VERSION = "0.9.84"   # 版本号单一来源：FastAPI() 与 /healthz 共用（升版时与 admin.py /status、portal/package.json 一并改）


def docs_urls(dev_docs: bool) -> dict:
    """接口文档三件套（/docs /redoc /openapi.json）是否挂载（D148 引入，D160 改门控来源）。
    D160（生产镜像口径）：门控从 DEV_MODE（HANHAI_ALLOW_DEV）解耦为独立的 HANHAI_DEV_DOCS=1——
    演示/练手拓扑保留 ALLOW_DEV 放启动闸（SQLite 回落 / 演示种子），但接口文档默认仍关：
    裸机拓扑 uvicorn 直接 --host 0.0.0.0，144 个端点的结构不对任何环境匿名可见；
    开发机要看文档由 run_server.py 显式设 HANHAI_DEV_DOCS=1。
    纯函数，便于单测；返回值直接展开为 FastAPI(...) 的关键字参数。"""
    if dev_docs:
        return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


# D160：文档只认显式 HANHAI_DEV_DOCS=1（生产镜像 / compose 一律不设；交付端严禁在环境里带上）
_DOCS_ON = os.environ.get("HANHAI_DEV_DOCS") == "1"
app = FastAPI(title="瀚海明微 API", version=APP_VERSION, lifespan=lifespan, **docs_urls(_DOCS_ON))
# 文档关闭时把三个路径显式 404（而不是落到 SPA 回退返回 index.html 200）：
# health.sh 据此断言生产口径；探测方也不会把门户页误当接口文档。
# 路径与 docs_urls(True) 挂载的三件套一一对应；路由先于末尾的 SPA mount 注册，不会被回落吞掉。
if not _DOCS_ON:
    from starlette.responses import JSONResponse

    def _docs_closed() -> JSONResponse:
        return JSONResponse({"detail": "Not Found"}, status_code=404)

    for _p in ("/docs", "/redoc", "/openapi.json"):
        app.get(_p, include_in_schema=False)(_docs_closed)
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
app.include_router(docstudio.router)     # D164 出稿子系统（模板清单 / 产物详情 / 换模板 / 导出 / 改内容；系统开关仅 sys）


@app.get("/healthz")
async def healthz():
    # D148（HH-04）：带版本号——部署脚本与镜像健康检查原靠 /openapi.json 探活取版本，
    # 文档端点在交付形态关闭后改走这里（/healthz 本就匿名开放，只多一个版本号，不含结构信息）。
    # D160：多回 dev_mode（= config.DEV_MODE，即 HANHAI_ALLOW_DEV）——health.sh 据此断言
    # 生产环境没带开发开关（true 即 FAIL）；只回布尔值，不含结构信息
    return {"status": "ok", "version": APP_VERSION, "dev_mode": DEV_MODE}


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
