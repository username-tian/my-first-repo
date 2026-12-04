# 瀚海明微 · Docker 完全体交付（v3 阶段二）

> 入档：2026-11-17（D97 批）｜对应 upgrade-roadmap v3 阶段二 L1-L12｜L1（UserSec 大小写）已修

## 拓扑（10+1 容器，`docker-compose.yml`）

| 容器 | 镜像 | 端口 | 说明 |
|---|---|---|---|
| front | hanhai-front | **80（对外）** | nginx 托管 SPA + /api 反代（SSE 透传） |
| app | hanhai-app | **8000（对外）** | FastAPI；restart:always 即守护 |
| db | pgvector/pgvector:pg16 | 内网 | PG 主库 + pgvector |
| eng-chat | hanhai-engines | 内网 :8080 | Qwen3-4B 快档（双 slot） |
| eng-quality | hanhai-engines | 内网 :8080 | Qwen3-30B-A3B 质量档（默认档） |
| eng-embed | hanhai-engines | 内网 :8080 | Qwen3-Embedding-0.6B |
| eng-rerank | hanhai-engines | 内网 :8080 | bge-reranker-v2-m3 |
| eng-vision | hanhai-engines | 内网 :8080 | Qwen2.5-VL + mmproj（F2） |
| sd | hanhai-sd | 内网 :1234 | sd.cpp（F3，t2i/t2v 同端点） |
| cache | redis:7-alpine | 内网 | 纯内存（P5 预留；不缓存业务内容红线） |

仅 80/8000 对外；引擎互访走 compose 服务名（`http://eng-chat:8080/v1`）。

front 是 app 的可信代理：compose 里 app 的 `HANHAI_TRUSTED_PROXY` 已钉成 front 的固定内网 IP。自己改拓扑（裸机加 nginx、改网段）时必须同步配这一项——不配或配错时应用读不到真实客户端 IP：审计里的登录 IP 全部失真，登录硬锁定按「用户名 + 来源 IP」计退化成按用户名计，可被人恶意锁号。

## 目录约定（bind mount，`/opt/hanhai/`）

```
/opt/hanhai/
  .env            # JWT/PG 密钥（install.sh 生成，600；不含 ALLOW_EXTERNAL）
  pgdata/         # PG 数据
  uploads/        # 产物/附件
  secrets/        # 只读挂进 app 容器（后端目前不读它，见下方说明）
  weights/        # L9 模型权重离线包（开发机 pack-weights.ps1 产出，D101）：
    chat-4b/model.gguf          # Qwen3-4B Q4_K_M（2.5G）
    chat-30b/model.gguf         # Qwen3-30B-A3B Q4_K_M（18.6G，-Skip30B 可不带）
    embed-0.6b/model.gguf       # Qwen3-Embedding-0.6B Q8（0.6G）
    rerank-bge/model.gguf       # bge-reranker-v2-m3（0.5G）
    vl-qwen3/model.gguf + mmproj.gguf   # Qwen3VL-8B Q4 + mmproj-Q8 主力（5.8G，D101）
    sd15/sd15.gguf              # SD1.5 Q8_0 sd.cpp 口径（1.9G）
    vl-qwen2.5/（可选回退档，-IncludeQwen25VL 附带）
  backups/        # backup.sh 产物（滚动 7 份）
```

> `secrets/` 只读挂进 app 容器，但**后端目前不读取它**（模型密钥走环境变量与 `/app/.llm_keys`），留作以后放密钥；
> 镜像内应用用户是 uid 10001，放进去的文件按 `chown root:10001 <文件> && chmod 640 <文件>` 准备（可读、不可写、不全局可读）。

## 脚本（L3）

| 脚本 | 用途 |
|---|---|
| `install.sh` | 离线安装：目录/.env/镜像 load/compose up/健康检查 + 代码工坊隔离自检（只报告，不让安装失败） |
| `register-models.sh <sys> <pwd>` | L5 模型注册表初始化（容器服务名端点，30B 默认档） |
| `update.sh` | 载入新镜像 → 重建 → 健康（打印版本号）+ 隔离自检 |
| `backup.sh` | pg_dump + uploads tar（cron 0 2 * * *） |
| `health.sh` | 一屏体检（容器态/引擎/磁盘/后端版本/隔离自检）+ 生产口径断言：`/healthz` 的 `dev_mode` 必须 false、`/docs` 必须 404（D160） |
| `install-baremetal.sh` | 裸机备选（venv+systemd，非 Docker 环境） |
| `docker-compose.isolation.yml` | **可选**覆盖文件：给 app 换上放行用户命名空间的 seccomp 配置（代码工坊完整隔离），见下节 |
| `seccomp/hanhai-userns.json` | 上面那份覆盖文件引用的 seccomp 配置（派生自 Moby 官方默认配置，出处与许可见覆盖文件头） |
| `pack-weights.ps1` | L9 权重离线包组装+tar+sha256（开发机跑，见上布局） |

## 交付安全基线（D148）

> 入档：2026-12-02｜对应 `security_best_practices_report.md` 的 HH-01 / 02 / 03 / 04 / 06 / 07 / 08 / 12。
> 其中**代码工坊隔离一项必须上目标机实测**（见本节末），其余为配置项，随交付测试指引逐条核对。

**1. 应用以非 root 运行，挂载卷按固定号对齐（HH-01 / HH-06）**
- 镜像内应用用户 uid/gid 固定为 **10001**（`Dockerfile.app` 与两个 legacy Dockerfile 一致；此前 app 容器以 root 运行，legacy 镜像取的是动态系统 uid）。容器内 `security_opt: no-new-privileges`——setuid 与文件 capability 一律不生效。
- 宿主机 `/opt/hanhai/uploads` 须归 10001 可写：`install.sh` / `update.sh` 自动 `chown -R -h 10001:10001`（幂等；升级旧安装时此前的 root 属主同样在这一步改正）。
- 运行期写入位置：`/app/uploads`（挂载卷）、`/app/backups`（页面备份，落容器可写层，不持久）、`/app/mcp_work`（MCP 子进程目录）、系统 `/tmp`。
- legacy 单容器拓扑（`docker/docker-compose.yml`）同理：`data/`、`uploads/` 须 `chown -R 10001:10001`（旧文档写的 uid 999 已作废）。

**2. 代码工坊 fail-closed（HH-01）**
- compose 与裸机 systemd 单元均设 `HANHAI_CODELAB_REQUIRE_ISOLATION=1`：本机达不到完整隔离（bubblewrap 沙箱）就**拒绝运行**，不再退回「受限模式」。裸机要显式放开须在 `/etc/hanhai.env` 写 `HANHAI_CODELAB_REQUIRE_ISOLATION=0`（不建议）。**2026-12-03 起不设也同义**：非开发模式默认就要求完整隔离（`codesandbox.require_isolation()`，未配置 = fail-closed），只有开发机（`HANHAI_ALLOW_DEV=1`）才默认落到受限模式。受限模式下 Python 脚本另有一层读密钥拦截（`codesandbox._PY_GUARD_BOOT`）——纵深防御、不是安全边界，不替代这里的 fail-closed。
- 基础 compose 保持 Docker 默认 seccomp 配置 → 容器内 bwrap 建不起沙箱 → 代码工坊停用。这是**刻意的默认值**：配置错误不可能弄坏基础安装。`install.sh` / `update.sh` / `health.sh` 的「隔离自检」会如实显示 `NOT-ISOLATED`。
- 启用完整隔离（需要代码工坊时）要过的关卡**不止一道**，按代价分档，逐档说明与报错对照表见 `docker-compose.isolation.yml` 文件头：
  - ① seccomp——覆盖文件默认只开这一档：`docker compose -f docker-compose.yml -f docker-compose.isolation.yml up -d`，之后的 compose 命令都带两个 `-f`（或在 `.env` 写 `COMPOSE_FILE=docker-compose.yml:docker-compose.isolation.yml`）。
  - ② `/proc` 遮蔽——`unmask=ALL` + `systempaths=unconfined`。内核不允许在 `/proc` 已被遮蔽 / 只读挂载的环境里由非特权用户命名空间再挂一份 procfs，而沙箱命令用的正是 `--proc /proc`。
  - ③ AppArmor——Docker 自带的 `docker-default` 配置写死 `deny mount` 且无 `userns` 权限；Ubuntu 等宿主机上须 `apparmor=unconfined` 或专用配置。
  - ④ Ubuntu ≥ 23.10 宿主机的非特权用户命名空间开关（`kernel.apparmor_restrict_unprivileged_userns`）。
  - **只开 ① 在目标机上很可能仍是 `NOT-ISOLATED`**（交付练机 VM 为 Ubuntu 24.04，②③④ 都在）。② 以后每一档都削弱 app 容器的加固，须安全负责人书面同意后再开。
  - 自检会打印 bwrap 报错原文，对照文件头的表即可定位卡在哪一档；自检 `ISOLATED` 且 `GET /api/codelab/sandbox` 的 `level` 为 `isolated` 才算通。
- 裸机拓扑（systemd）没有 ②③ 两道关卡：装上 bubblewrap、宿主机允许非特权用户命名空间即可（Ubuntu ≥ 23.10 靠发行版自带的 `/etc/apparmor.d/bwrap`；离线 `dpkg` 装完须 `systemctl restart apparmor`）。
- **`isolated` 档位的机器要再验一遍出稿 / 改文件**（2026-12-03 修）：出稿与文件 worker 也跑在 bwrap 里，靠 `codesandbox.worker_ro` 的只读挂载才看得见自己——此前它们不在挂载集里，`isolated` 档位上出稿 / 改文件全部失败（代码工坊本身不受影响，所以隔离自检发现不了）。升级后做两件事：① 页面上出一份 Word / PPT，再对一个附件做一次原地修改，任务应完成；② 仓库在机器上时，以服务账号在 `code/tests` 下跑 `python -m pytest unit/test_sbox.py unit/test_fileops.py unit/test_codesandbox.py -q`（只连临时 SQLite），应全过。报 `can't open file … sandbox_worker.py` / `fileops_worker.py` 或 `ModuleNotFoundError` = 只读挂载不全，补 `worker_ro` 的清单，不要靠关掉完整隔离绕过。

**3. MCP 子进程不继承服务环境，命令校验（HH-02）**
- MCP server 子进程只拿到从零构造的最小环境（不含 JWT 密钥 / PG 连接串 / 模型密钥），工作目录是专用的 `mcp_work/`。
- `sh` / `bash` / `cmd` / `powershell` 等 shell 不能直接配成启动命令（参数列表对 shell 就是任意命令执行）。可执行文件必须落在 `HANHAI_MCP_CMD_ROOTS` 列出的目录之内（逗号分隔的目录前缀，如 `/opt/hanhai/mcp`；用 venv 里的 python 启动的，把它所在的 `bin` 目录也列上）。**2026-12-03 起非开发模式必须配置**：没配（或为空）时 MCP 一律不启动、保存配置直接 400；开发机不设 = 不限制。
- 残余风险：MCP server 仍以应用用户的身份运行（与主进程同 uid）。只配置可信来源的 server；目录白名单在交付机上是必配项（见上条）。

**4. 接口文档默认关闭（HH-04 / D160 生产口径）**
- `/docs`、`/redoc`、`/openapi.json` 只在**显式** `HANHAI_DEV_DOCS=1` 时挂载（D160 起与 `HANHAI_ALLOW_DEV` 解耦：演示/练手拓扑保留 ALLOW_DEV 放启动闸，接口文档仍关）。关闭时三路径显式 404（不再落 SPA 回退返回 index.html 200）。
- `GET /healthz` → `{"status":"ok","version":"x.y.z","dev_mode":false}`；`dev_mode=true` 说明有人把 `HANHAI_ALLOW_DEV` 带进了生产——`health.sh` 对这两条直接断言 FAIL（D160）。

**5. 安全响应头（HH-03）**
- 后端（`hanhai_server/main.py`）对每个响应加 `X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`、`Referrer-Policy: same-origin`、`Permissions-Policy` 与一条 CSP（`frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'`）。CSP 刻意不含 `script-src` / `style-src`——门户构建产物带内联脚本，设了会把自己拦掉。
- front 容器的 nginx 对它直出的门户页面加同一组头，并 `server_tokens off`；`/api/` 的头由后端给出（不重复加）。

**6. PG 口令必填（HH-07）**
- compose 里 `HANHAI_PG_URL` 与 `POSTGRES_PASSWORD` 改为 `${PG_PASSWORD:?…}`，`.env` 缺该项直接报错，不再回落弱值 `hanhai`。
- **升级注意**：PG 口令只在数据目录首次初始化时生效。老安装若是手工建 `.env`、库里实际口令仍是 `hanhai`，升级时先在 `.env` 写上与库一致的 `PG_PASSWORD`（或先在库里 `ALTER ROLE hanhai PASSWORD …` 再写新口令），否则 app 连不上库。

**7. 重排引擎物理批（检索质量）**
- `eng-rerank` 启动参数加 `-ub 2048`（**物理批 / ubatch**，默认 512）。重排输入是「查询 + 800 字切片」，超批时 `/v1/rerank` 回 HTTP 500、应用静默降级成向量序。注意不是 `-b`：`-b` 是逻辑批，默认已是 2048，对这条报错无效。

**8. 构建上下文不带密钥（HH-12）**
- `code/server/.dockerignore`、`code/portal/.dockerignore`：开发机的 `.env.pg`、`.jwt_secret`、`.llm_keys`、`login.json`、数据库 / 日志 / 上传目录、`node_modules`、`dist` 等不再进入构建上下文。

**必须在目标机验证**
- 代码工坊隔离依赖目标机的内核、Docker 版本与宿主机安全模块（AppArmor 等），本仓库的开发机无法证明它成立。交付前在目标机跑通 `code/tests/codelab_isolation_e2e.py`（断网 / 文件系统隔离逐项断言），并确认 `install.sh` 自检为 `ISOLATED`；若目标机不启用代码工坊，须在交付记录里写明「代码工坊保持停用（fail-closed）」。
- 非 root 运行后的冒烟：登录、上传附件、对话里预览 docx / pptx / xlsx、系统设置里执行一次备份——任何一步报权限错误即属本节第 1 条未对齐。

## 生产镜像里有什么 / 没有什么（D160）

生产镜像只带运行所需，测试与开发期代码一律不进镜像。逐镜像口径：

| 镜像（Dockerfile） | 进入镜像的内容 | 明确不进镜像的内容 |
|---|---|---|
| `hanhai-app`（Dockerfile.app，上下文 code/server） | `hanhai_server/`（含 migrations）、`static/`（前端构建产物）、`requirements.txt`、入口脚本 | 测试与端到端套件、`code/tools/`、`_tmp/`、`.postman/`、`postman/`、`tools/pg-install/`、`__pycache__`/`*.pyc`、`.env*`（密钥）、`*.md`、数据库/日志/上传/备份 |
| `hanhai-front`（Dockerfile.front，上下文 code/portal） | 最终镜像只有 `dist/` → nginx html（多阶段构建，src 与 node_modules 留在丢弃的 build 层） | `portal/src`、`node_modules`、构建日志、`.env*` |
| `hanhai-engines` / `hanhai-sd`（上下文 docker/） | 只有 `bin/llama/`、`bin/sd-server` 二进制 | 其余一切（不联网编译） |
| `hanhai` / `hanhai-offline`（离线单容器） | `app/`（pack-offline.ps1 只组装 hanhai_server + requirements.txt + static）+ wheels 安装层 | 同 app 镜像禁入清单 |

- `.dockerignore` 四处齐备：`code/server/`、`code/portal/`（D148 已有）、`code/deploy/docker/`（D160 新增，离线包上下文与引擎上下文共用，按禁入清单兜底——即使打包脚本误把 tests/密钥 混进 `app/` 也进不了镜像）。
- 只读审计脚本 `docker/context_audit.py`：按各 Dockerfile 的 COPY 与 dockerignore 规则模拟「将进入镜像的文件清单」，对照禁入清单（黑名单）与交付物清单（白名单）断言，无 docker 可跑：`python code/deploy/docker/context_audit.py`（`--list` 打印完整清单）。
- `code/sandbox/` 核实为空目录（无运行时文件），不进任何上下文，无损失。
- 上下文里的根目录点文件（`.env.pg` / `.jwt_secret` / `.llm_keys` / `login.json` 等）在 code/server 侧由 D148 的 `.dockerignore` 排除。

## 出稿子系统的 pandoc（D164）

出稿子系统（`hanhai_server/docstudio/`，按源渲染 Word / PDF / PPT / Excel）的 Word 引擎用 pandoc 把规范 Markdown 套模板转成 .docx。
pandoc 是独立程序（GPL-2.0-or-later）：在沙箱 worker 里以子进程调用、不联网、不链接。**能否随交付包分发待用户确认**
（`docs/decisions.md` D164）——确定不带就删掉三份 Dockerfile 里的 pandoc 层，影响仅限「按源出 Word」如实报
「本机没有安装文档转换组件 pandoc」，其余格式不受影响。

- **镜像里怎么带**：三份 Dockerfile（`docker/Dockerfile.app`、`docker/Dockerfile`、`docker/Dockerfile.offline`）各有一层
  `apt-get install pandoc`，装在 `/usr/bin`——本来就在渲染 worker 的 PATH 白名单里，**不必配任何变量**。有 apt 源的构建机
  直接装（离线镜像构建走内网的离线包源 / 镜像源）。这一层单独成层、装不上不挡构建，只在构建日志里留一行 WARN
  （Ubuntu 的 pandoc 在 universe 组件里，基础镜像的 apt 源没开 universe 时就会装不上）。
- **自带一份 pandoc 时**（目标机没有 apt 源，或要求固定版本）：解到容器里看得见的任意目录，如 `/opt/hanhai/pandoc/bin/pandoc`，再指给服务：
  - 容器部署：两份 compose 已把 `HANHAI_PANDOC` / `HANHAI_PANDOC_DIRS` 透传给服务（默认空）。在 `.env` 写
    `HANHAI_PANDOC=/opt/hanhai/pandoc/bin/pandoc`（可执行文件的完整路径；直接给目录也行。多个目录用 `HANHAI_PANDOC_DIRS`，逗号分隔），
    并给 app 服务加一行只读挂载 `- /opt/hanhai/pandoc:/opt/hanhai/pandoc:ro`，然后 `docker compose up -d`。
  - 裸机 systemd 部署：`/etc/hanhai.env` 里写同样的变量；也可以直接 `apt-get install pandoc`（纯离线机把 `pandoc_*.deb`
    连同它依赖的包放进安装包 `debs/` 目录，随 LibreOffice 那一批 `dpkg -i` 装上）。
- **它怎么到 worker**：服务进程启动时读 `HANHAI_PANDOC` / `HANHAI_PANDOC_DIRS`（`sandbox.configure_pandoc()`），只把此刻存在的目录
  登记下来；渲染 worker 的 PATH 在白名单末尾多出这些目录（真实路径去重），**任何 `HANHAI_*` 变量都不进 worker**。没配、或配了但
  目录不存在时，worker 的环境与原来逐项相同（后者启动日志里有一条告警）。完整隔离（bubblewrap）下这些目录只读挂进沙箱；
  服务目录本身或它的上级不会被登记——否则等于把连接串 / 数据库所在目录交给渲染进程。
- **目标机核对**：镜像里 apt 装的 pandoc 版本与开发机验证用的不是同一个（Debian 12 约 2.17、Ubuntu 24.04 约 3.1）。上线前在目标机
  出一份带公式与表格的 Word 目检。

## 升级：拉新镜像 → 入口自动迁移 → 同一数据卷（D160）

1. 交付机解包新离线包，`sudo bash update.sh`（或手工 `docker load -i images/*.tar.gz` 后 `docker compose up -d`）。
2. 镜像入口脚本（`/usr/local/bin/hanhai-entrypoint`）**先执行 `python -m hanhai_server.migrate upgrade`（版本化迁移），失败即退出、不带病起服务**；成功后 exec 起 uvicorn。
3. 迁移是幂等的：`schema_migrations` 表按版本号记录，已应用的不重跑；数据在 `/opt/hanhai/pgdata` / `uploads` bind mount 卷里，容器随便换。**回滚靠备份**（迁移只前进）。
4. 升级后核对：`bash health.sh` 全 OK（含 `dev_mode=false`、`/docs 404` 两条 D160 断言）。
5. SQLite 单容器拓扑（`docker/`）同理：入口先迁移再起服务，数据在宿主 `./data` 卷。

## 构建（交付打包机，L4）

- 镜像构建需可拉基础镜像的构建机（VM :2222）；`docker/Dockerfile.engines` 与 `Dockerfile.sd`
  的 `bin/` 二进制由 pack-offline 在构建机预编译后 COPY（镜像内不联网编译）。
- 镜像导出：`docker save hanhai-front hanhai-app hanhai-engines hanhai-sd | gzip > images/all.tar.gz`
- 离线包结构：`docker-compose.yml`（+ 可选的 `docker-compose.isolation.yml` 与 `seccomp/`）+ `images/*.tar|*.tar.gz` + 本组脚本 + `weights/`（tar 后交付）。
  脚本只认 `images/` 下的 `*.tar` / `*.tar.gz`，一个都没有即报错停止（D120）

## 已知后续（L6-L12）

- L6 B1/M7 多实例锁（当前单 app 容器不受影响）
- L7 Redis 接入（cache 容器已起，应用侧待 P5）
- L8 限流 DB 化 / L10 VM compose 全链路回归 / L11 白皮书口径修订 / L12 手册四册
