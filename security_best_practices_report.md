# 瀚海明微 · 安全最佳实践审计报告

- 审计日期：2026-11-30
- 审计范围：`E:\hanhai\code`（FastAPI 后端 `hanhai_server`、Vue3 前端 `portal`、部署脚本 `deploy`）
- 审计依据：`security-best-practices` 技能参考（python-fastapi / vue / web-frontend）
- 方法：配置与部署面人工审阅 + AST 扫描全部 144 个端点的鉴权覆盖 + 注入 sink / SQL 拼接 / 文件处理 / 外联 / 前端危险模式全量 grep

## 执行摘要

整体安全水位**明显高于同类项目**：无 `eval`/`exec`/`pickle`/`shell=True`，SQL 全部走 ORM，144 个端点除 `/healthz`、`/login`、`/account-requests`（IP 限流）外 100% 带鉴权，密码 PBKDF2-SHA256 600k 次，JWT 算法白名单 + 会话注册表 + 原子登录锁定，启动期弱密钥/弱 PG 配置直接拒绝启动，Markdown 全链 DOMPurify，服务端 SVG 全文本转义，上传白名单与路径安全到位。

**最需要处理的是"交付部署配置"而非业务代码**：

1. **HH-01（高）** 代码工坊在交付拓扑下退化为"受限模式"：镜像未装 bubblewrap、以 root 运行、compose 未强制 `HANHAI_CODELAB_REQUIRE_ISOLATION=1`。拥有该菜单权限的用户可在 app 容器内以 root 跑任意代码，读取全部用户附件与 JWT/PG 密钥，进而伪造任意角色（含三员）令牌。
2. **HH-02（中）** 系统管理员可配置任意 MCP 子进程命令并直接 exec，子进程继承完整 `os.environ`（含 JWT 密钥），等价于 sys 角色的服务端 RCE，打破三员分立。
3. **HH-03/04/05（中）** 无任何安全响应头与 CSP；裸机安装路径下 `/docs`、`/openapi.json` 对全网匿名可见；Token 存 localStorage。

建议优先级：先堵 HH-01、HH-02（身份边界），再补 HH-03/04/05（浏览器侧纵深），Low 项随版本迭代。

---

## High

### HH-01 代码工坊在交付拓扑下为"受限模式"，且容器以 root 运行

- 位置：
  - [codesandbox.py:33](file:///E:/hanhai/code/server/hanhai_server/codesandbox.py#L33) `REQUIRE_ISOLATION = os.environ.get("HANHAI_CODELAB_REQUIRE_ISOLATION") == "1"`（默认关）
  - [codesandbox.py:217-224](file:///E:/hanhai/code/server/hanhai_server/codesandbox.py#L217-L224) 无 bwrap → `LEVEL_RESTRICTED`（"文件系统与网络未隔离"）
  - [Dockerfile.app](file:///E:/hanhai/code/deploy/docker/Dockerfile.app) 全文：无 `USER`、apt 未安装 `bubblewrap`、第 16 行 uvicorn 以 root 启动
  - [docker-compose.yml:30-45](file:///E:/hanhai/code/deploy/docker-compose.yml#L30-L45) app 服务 `environment` 未设 `HANHAI_CODELAB_REQUIRE_ISOLATION`
  - [install-baremetal.sh:129,141-142](file:///E:/hanhai/code/deploy/install-baremetal.sh#L129-L142) 裸机安装同样未装 bwrap、未设开关
- 影响：获得「代码工坊」菜单权限的任何登录用户，可在 app 容器内以 **root** 执行任意 Python/Node 代码：读取 `uploads/` 下**全部用户**的涉密附件、读取 `/app/.secrets`（compose 只读挂载的 JWT/PG 密钥）或 `/proc/1/environ`；拿到 `HANHAI_JWT_SECRET` 后可离线伪造任意用户（含 sec/sys/audit）的 Bearer Token，三员分立与审计链路整体失守。裸机路径以专用 `hanhai` 用户运行，但同 UID 可读 `/proc/<uvicorn pid>/environ`，结论相同。
- 缓解因素：代码工坊默认关闭，需保密管理员按角色开放；UI 诚实标注"受限运行"；项目已提供 fail-closed 开关（设计正确，只是交付未启用）。
- 建议：
  1. `Dockerfile.app` 增加 `bubblewrap` 安装；`docker-compose.yml` app 服务增加 `HANHAI_CODELAB_REQUIRE_ISOLATION: "1"`。
  2. Docker 内 bwrap 需要用户命名空间：为 app 服务加 `security_opt: ["no-new-privileges:true"]` 并使用放行 `clone/unshare(CLONE_NEWUSER)` 的 seccomp 配置（或 `cap_add: [SYS_ADMIN]`），交付前以 `GET /api/codelab/sandbox` 确认 `level == "isolated"`。
  3. 裸机脚本安装 `bubblewrap`，并在 systemd 单元 `Environment=` 中写入 `HANHAI_CODELAB_REQUIRE_ISOLATION=1`。
  4. 与 HH-06 一并恢复非 root 运行，即便退化也降低爆炸半径。

## Medium

### HH-02 MCP 子进程命令由 sys 角色任意配置并直接 exec，且继承完整环境

- 位置：[admin.py:1095-1125](file:///E:/hanhai/code/server/hanhai_server/routers/admin.py#L1095-L1125)（仅校验名称/参数长度/超时）、[mcp_bridge.py:55](file:///E:/hanhai/code/server/hanhai_server/tools/mcp_bridge.py#L55)（`[command, *args]` 直接下发）、[mcp_lite.py:30-33](file:///E:/hanhai/code/server/hanhai_server/mcp_lite.py#L30-L33)（`create_subprocess_exec` 无 `env=`、无 `cwd=`）
- 影响：sys 角色可执行 `/bin/sh -c <任意命令>`，子进程拿到与主进程相同的环境（JWT 密钥、PG 连接串）；叠加 HH-01 的 root 容器，等于"系统管理员 = 服务端任意代码执行 + 可伪造任意身份"，违背三员分立中"系统管理员不接触业务数据/其他角色身份"的边界。同一类问题项目已在代码工坊/渲染沙箱修复（见 [codelab.py:226](file:///E:/hanhai/code/server/hanhai_server/routers/codelab.py#L226) 注释），MCP 通道遗漏。
- 建议：
  1. 命令白名单：只允许 `/opt/hanhai/mcp/`（或 `plugins/`）目录内的绝对路径可执行文件 / 固定解释器 + 校验后的脚本路径；拒绝 `sh`、`bash`、`cmd`、`powershell` 等解释器直接作为 command。
  2. 复用 `codesandbox.py` 的环境构造，给子进程传净化后的 `env=`，设置 `cwd=`。
  3. 保留现有审计 `mcp_config`；如业务上确需 sys 任意命令，请在运维文档中明确记录该风险接受（ Overrides 条款）。

### HH-03 无任何安全响应头 / CSP（FastAPI 与 nginx 双侧缺失）

- 位置：[main.py:174-178](file:///E:/hanhai/code/server/hanhai_server/main.py#L174-L178)（仅 CORS）、[Dockerfile.front:12-29](file:///E:/hanhai/code/deploy/docker/Dockerfile.front#L12-L29)（内嵌 nginx 配置无 `add_header`）、[portal/index.html](file:///E:/hanhai/code/portal/index.html)（无 CSP meta）
- 影响：后台页面可被内网任意站点 `<iframe>` 嵌套（点击劫持）；一旦出现任何 HTML 注入，浏览器侧无任何拦截层。对涉密平台而言，CSP 是成本最低的纵深防线。
- 建议（二选一或叠加）：
  - FastAPI 增加一个中间件统一加头：`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Permissions-Policy: camera=(), microphone=(), geolocation=()`，并在非 DEV 模式加 `Content-Security-Policy`。
  - 起步 CSP：`default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'`。注意 `index.html` 的内联启动脚本与 `@vitejs/plugin-legacy` 注入的内联 SystemJS 需改为外置文件或加 hash，否则会被拦截。
  - nginx 侧同步 `server_tokens off;`。

### HH-04 OpenAPI 文档端点默认暴露；裸机拓扑下对全网匿名可见

- 位置：[main.py:174](file:///E:/hanhai/code/server/hanhai_server/main.py#L174)（未设 `docs_url=None, redoc_url=None, openapi_url=None`）；依赖方：[install.sh:51](file:///E:/hanhai/code/deploy/install.sh#L51)、[Dockerfile.app:15](file:///E:/hanhai/code/deploy/docker/Dockerfile.app#L15) 用 `/openapi.json` 做健康检查
- 影响：compose 拓扑下 app 仅绑定 `127.0.0.1:8000`（[docker-compose.yml:45](file:///E:/hanhai/code/deploy/docker-compose.yml#L45)），nginx 只代理 `/api/`，实际暴露面有限；但 **裸机安装**直接 `--host 0.0.0.0`（[install-baremetal.sh:129](file:///E:/hanhai/code/deploy/install-baremetal.sh#L129)），`/docs`、`/redoc`、`/openapi.json` 对全网内网匿名开放，泄露全部 144 个端点结构（含 sys/sec/audit 管理面）与参数模型，为后续攻击提供地图。
- 建议：`docs_url/openapi_url` 仅在 `DEV_MODE` 下开启；健康检查改用已有的 [`/healthz`](file:///E:/hanhai/code/server/hanhai_server/main.py#L201)。

### HH-05 Bearer Token 与用户对象持久化在 localStorage

- 位置：[api.js:3-7](file:///E:/hanhai/code/portal/src/api.js#L3-L7)、[store.js:7](file:///E:/hanhai/code/portal/src/store.js#L7)
- 影响：Token 有效期 24h，任何一处 XSS 即可离线盗用；`hanhai_user` 缓存含角色/菜单，仅影响前端展示（后端以 DB 角色为准，已正确）。当前 XSS 面控制良好（Markdown 全 DOMPurify、SVG 全转义、无用户 URL 直绑 `:href`），故定 Medium 而非 High。
- 建议：落地 HH-03 的 CSP 后风险可接受；更稳妥是改为 `HttpOnly; SameSite=Strict` Cookie（需配套 CSRF 防护：自定义请求头 + `Origin` 校验），或至少缩短 token 有效期 + 刷新机制。

## Low

### HH-06 app 容器以 root 运行，缺少容器加固
- 位置：[Dockerfile.app](file:///E:/hanhai/code/deploy/docker/Dockerfile.app)（无 `USER`），对比旧 [Dockerfile:7,22](file:///E:/hanhai/code/deploy/docker/Dockerfile#L7-L22) 已有 `useradd hanhai` + `USER hanhai`；[docker-compose.yml:28-45](file:///E:/hanhai/code/deploy/docker-compose.yml#L28-L45) 无 `cap_drop` / `security_opt` / `read_only`
- 建议：恢复 `USER hanhai`（`chown uploads/`），compose 增加 `cap_drop: ["ALL"]`、`security_opt: ["no-new-privileges:true"]`，非持久目录可 `read_only: true` + `tmpfs`。

### HH-07 PG 口令默认回退弱值
- 位置：[docker-compose.yml:33,59](file:///E:/hanhai/code/deploy/docker-compose.yml#L33-L59) `${PG_PASSWORD:-hanhai}`
- 影响：手工 `docker compose up` 未带 `.env` 时静默使用 `hanhai`（DB 未暴露端口，仅 compose 网络可达，故 Low）。
- 建议：与 JWT 同款改为 `${PG_PASSWORD:?必须设置}`。

### HH-08 上传体先全量读入内存再判大小
- 位置：[sandbox.py:260-262](file:///E:/hanhai/code/server/hanhai_server/sandbox.py#L260-L262)、[agents.py:115-116](file:///E:/hanhai/code/server/hanhai_server/routers/agents.py#L115-L116)、[kb.py:630](file:///E:/hanhai/code/server/hanhai_server/routers/kb.py#L630)
- 影响：单 worker 部署下，认证用户可用超大请求体触发内存峰值。项目内已有正确范式 [codelab.py:371-372](file:///E:/hanhai/code/server/hanhai_server/routers/codelab.py#L371-L372)（`read(上限+1)`）。
- 建议：统一改为 `read(MAX+1)`；nginx 显式 `client_max_body_size`（当前 nginx 默认 1MB，与业务 10MB 上限不一致，属于功能性问题，顺手修正）。

### HH-09 依赖无锁文件 / 前端 ci 失败静默回落
- 位置：[requirements.txt](file:///E:/hanhai/code/server/requirements.txt)（全部 `>=`，仅 `rapidocr_onnxruntime` 有上界）、[Dockerfile.app:9](file:///E:/hanhai/code/deploy/docker/Dockerfile.app#L9) 在线构建、[Dockerfile.front:6](file:///E:/hanhai/code/deploy/docker/Dockerfile.front#L6) `npm ci || npm install`
- 建议：`pip-compile` 生成锁文件用于镜像构建；去掉 `|| npm install`，ci 失败即构建失败。

### HH-10 口令策略偏弱
- 位置：[bootstrap.py:39](file:///E:/hanhai/code/server/hanhai_server/bootstrap.py#L39)、[security.py](file:///E:/hanhai/code/server/hanhai_server/security.py)（改密同口径）：仅 ≥8 位且含数字
- 建议：≥10 位或长度+复杂度二选一；拒绝常见弱口令表；禁止包含用户名。

### HH-11 "测试连接"端点为 sys 角色的 SSRF 面
- 位置：[admin.py:1170-1226](file:///E:/hanhai/code/server/hanhai_server/routers/admin.py#L1170-L1226)（服务端向 sys 配置的任意 URL 发请求并回显状态码/60 字符）
- 现状：离线模式下保存端点经 [`_base_is_local`](file:///E:/hanhai/code/server/hanhai_server/config.py#L169) 校验，但测试端点本身未二次校验。
- 建议：测试端点复用 `cfg` 的离线校验函数；属受信角色功能，可接受但应一致。

### HH-12 缺少 `.dockerignore`
- 位置：`portal/`、`server/` 均无；[Dockerfile.front:7](file:///E:/hanhai/code/deploy/docker/Dockerfile.front#L7) `COPY . .` 会把 `node_modules`、`dist` 带入镜像层；server 侧构建上下文含 `hanhai.db`、日志、`.jwt_secret`（当前 COPY 为白名单式未入镜像，但缺乏纵深）
- 建议：两处补 `.dockerignore`（`node_modules`、`dist`、`.env*`、`*.db`、`*.log`、`.jwt_secret`、`.llm_keys`、`.venv`）。

### HH-13 zip 成员大小依赖 central directory 声明
- 位置：[agents.py:124-133](file:///E:/hanhai/code/server/hanhai_server/routers/agents.py#L124-L133)
- 影响：声明 `file_size` 可与实际解压大小不符（zip bomb），受 2MB 压缩包上限约束，风险有限。
- 建议：`zf.open(info).read(512*1024 + 1)` 硬截断。

## Informational

- 未配置 `TrustedHostMiddleware`（[main.py:174](file:///E:/hanhai/code/server/hanhai_server/main.py#L174)）：内网部署建议以配置项提供 `allowed_hosts`。
- [/api/auth/login](file:///E:/hanhai/code/server/hanhai_server/main.py#L206) 以 `dict` 收参：建议改 Pydantic 模型获得校验与 OpenAPI 文档一致性。
- 秘密文件写入窗口：[install.sh:19-25](file:///E:/hanhai/code/deploy/install.sh#L19-L25)、[install-baremetal.sh:92-111](file:///E:/hanhai/code/deploy/install-baremetal.sh#L92-L111) 先 `cat >` 后 `chmod 600`，建议脚本开头 `umask 077`。
- [`_base_is_local`](file:///E:/hanhai/code/server/hanhai_server/config.py#L182) 未覆盖 IPv6 私网段（`fc00::/7`、`fe80::/10`）。
- TLS：按惯例假定由上游 TLS 代理/内网边界承担，未作为问题列出；若上游有 TLS 终结，请确保 `X-Forwarded-Proto` 正确传递（nginx 已传）。
- 进程内限流回退 [`_req_log`](file:///E:/hanhai/code/server/hanhai_server/routers/account.py#L23) 仅在 DB 异常时启用，按 IP 键无上限，极端情况下可缓慢增长，可忽略。

## 做得好的地方（供保持）

- 密码：PBKDF2-HMAC-SHA256 600k 次 + 随机盐 + `hmac.compare_digest`；登录失败原子锁定 + 恒时等化。
- Token：HS256 算法白名单、`exp` 强制、会话注册表（仅存 SHA-256 哈希）、登出即吊销、角色以 DB 为准而非 token 声明。
- 启动闸：弱/默认 JWT 密钥、弱 PG 配置在非 DEV 模式直接拒绝启动；`ALLOW_EXTERNAL`/`SEED` 默认关闭。
- 网络：可信代理 CIDR 解析真实 IP；离线基线阻断外联端点。
- 鉴权：AST 扫描 144 个端点，除 3 个设计公开端点外全部 `current_user`/`require_role`/`require_menu`；社交模块 owner 校验以 404 回避枚举。
- 注入：无 `eval`/`exec`/`shell=True`/`pickle`/`yaml.load`；SQL 全 ORM；MCP/沙箱均 `create_subprocess_exec` 列表参数。
- 前端：Markdown 转义 → marked → DOMPurify；服务端 SVG 全部文本 `_esc()`、数值 `float()` 强转；无 `javascript:` URL 入口；`import.meta.env` 不携带密钥，演示账号受构建开关门控。
- 文件：扩展名白名单、`basename` + 字符替换、用户名 `[a-zA-Z0-9_]{3,32}` 严校验、备份恢复 `basename` + 前后缀校验、KB zip 成员数/总量/嵌套三重上限。
- 代码工坊沙箱本身：bwrap `--unshare-all --cap-drop ALL`、`/etc` 白名单、环境净化、rlimit/Job Object、`PR_SET_NO_NEW_PRIVS`、fail-closed 开关——设计完善，问题仅在交付配置未启用（HH-01）。
