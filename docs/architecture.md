# 总体架构（现状 v0.9 + 目标态 v0.2 规划）

> **阅读指引**：§0 是已实现的现状（代码为准）；§1–§6 为**目标态规划**（原 v0.2 讨论稿，未实现，
> 切换前置条件见架构体检报告升级路线）。两态混读会得出错误结论——凡「规划」「目标」字样均未落地。

## 0. 现状架构（v0.9.18 起，代码为准）

```
 浏览器（Vue 3 SPA，Element Plus；由后端 static/ 托管，同源无 Nginx）
    │ HTTP / SSE（同源）
 ┌──▼──────────────────────────────────────────────┐
 │ FastAPI 模块化单体（hanhai_server，单进程 --workers 1）│
 │  认证 JWT 60min + D57 单会话顶替（login_sessions 表）  │
 │  审计哈希链（进程内写锁串行——多副本会分叉，B1）        │
 │  沙箱：python 子进程（同机，超时强杀），无容器/独立 worker│
 │  调度/限流/运行时配置：进程内（M7）                    │
 │  守护：run_server.py（uvicorn 挂 3s 自动拉起，装 .jwt_secret）│
 └──┬─────────────────────────┬───────────────────┘
    │ PostgreSQL 16 + pgvector（D80 起主库；   │ OpenAI 兼容端点（httpx：
    │ E:\hanhai\tools\pgsql 免安装版，.env.pg  │ 本地 llama.cpp 或外联，可配多模型）
    │ 凭据 gitignored；SQLite 为无 PG 回落）    │
```

- **D80（2026-11-16）模拟生产切换**：主库 SQLite→PostgreSQL 16.9（asyncpg，连接串取
  `code/server/.env.pg` 的 `HANHAI_PG_URL`，无该文件回落 SQLite——进程内单测可用）；
  全量数据迁移 32698 行对账一致；备份链路 pg_dump -Fc（恢复走离线 pg_restore）；
  模型层四列毫秒时间戳 Integer→BigInteger（PG int32 严格性暴露的潜在溢出）。
  pgvector 向量列/HNSW/检索 SQL 化见当轮 CHANGELOG（若未落地则以 CHANGELOG 为准）。
- **无** Redis / MinIO / Nginx / portal-server 副本 / sandbox-worker：
  `deploy/docker-compose.yml` 是与代码脱节的规划稿（M5，勿按其部署）；
- 单进程是审计链与调度器的硬约束（B1/M7）；扩容路径见 [audit/2026-11-14-架构体检报告](audit/2026-11-14-架构体检报告.md) 升级路线；
- 会话安全现状：JWT 60min + 改密/停用即时吊销 + 登录失败锁定 + D57 并发会话上限（默认 1），
  **无**分钟级空闲重认证（D9 目标项未做）。

---

## 1. 组件视图（目标态规划 · 未实现）

```
 浏览器（Vue 3 门户，Element Plus）
    │ HTTPS / SSE
 ┌──▼─────────────────────────────────────────────┐
 │ Nginx（TLS / 限流 / SSE 不缓冲）                 │
 └──┬─────────────────────────────────────────────┘
    │
 ┌──▼─────────────────────────────────────────────┐   ┌──────────────┐
 │ portal-server（FastAPI 模块化单体，无状态可扩副本）│──▶│ PostgreSQL   │
 │  ├─ auth      JWT 登录；LDAP/CSV 用户+密级同步    │   │ +pgvector    │
 │  ├─ chat      对话编排（SSE/多轮改写/引用组装/保留期）│ └──────────────┘
 │  ├─ kb        库空间/成员/文档/密级标注/入库任务    │   ┌──────────────┐
 │  ├─ retrieval 向量+关键词+重排；密级过滤在 SQL 内   │──▶│ Redis        │
 │  ├─ skill     声明式 manifest/白名单/审批          │
 │  ├─ dataqa    NL2SQL 数据问答（只读副本/SELECT 白名单）P1 │   │ 队列/缓存/限流 │
 │  ├─ plugin    内置插件注册/调度/结果回收            │ └──────────────┘
 │  ├─ sandbox   沙箱任务调度（Arq）                  │   ┌──────────────┐
 │  └─ audit     哈希链只增表 + 查询/校验 API          │──▶│ MinIO        │
 └──┬─────────────────────────────────────────────┘   │ 原件/产物     │
    │ OpenAI 兼容                │ 任务下发             └──────────────┘
 ┌──▼──────────┐          ┌──────▼──────────────────────┐
 │ vLLM        │          │ sandbox-worker ×N（弹性）     │
 │ chat/embed/ │          │  ├─ doc 镜像：LibreOffice+字体 │
 │ rerank      │          │  │   +python-docx/PyMuPDF/...  │
 └─────────────┘          │  └─ code 镜像：python 工具链   │
                          │  共同加固：禁网/只读根/tmpfs 工作 │
                          │  区/资源限额/超时强杀/输出魔数校验│
                          └─────────────────────────────┘
```

## 2. 与 v1.0 方案的差异清单

| 项 | v1.0（Dify 方案） | v0.2（本稿） |
|---|---|---|
| 用户入口 | Dify Web | 自研 Vue 3 门户 |
| 对话编排 | Dify 工作流 | 自研 chat 模块（SSE、改写、上下文、引用渲染） |
| 登录 | Dify 账号（无 SSO 硬伤） | 自研 JWT + LDAP/CSV 同步 |
| 服务间鉴权 | HMAC（HTTP 节点做不了，硬伤） | 进程内调用，无需签名；对外的门户 API 走 JWT |
| 会话数据 | 落 Dify 库，保留策略不可控 | 落自研 PG，保留期/清理任务自控 |
| 文档编辑 | 模板填充插件（200–300 行） | 独立沙箱执行器 + doc-ops 插件（修订/批注 OOXML 为重头） |
| Skill | 声明式，无代码 | 声明式 P0 不变；P1 增加"沙箱代码插件"档位 |
| 新增 | — | code-interpreter、bid-check 插件 |

## 3. 模块职责边界（不变的原则）

- 一切"能不能看"的判定只在 retrieval 做（SQL 内过滤 + 返回前二次校验）；
- 一切"跑不跑得起来"的判定只在 sandbox 做（容器加固清单）；
- 一切敏感动作必进 audit（检索/原文查看/文档任务/导出/密级变更/审批/**生成的 SQL**）；
- 会话安全硬项（D9 目标态）：JWT≤30min + Redis 会话表即时吊销、登录失败锁定、空闲 15 分钟重认证、
  并发会话=1、敏感操作重认证。**现状实现见 §0**（60min + 登记表顶替，无 Redis/空闲重认证）；
- **公文工作台（P1）= doc-ops + 审批中心 + 公文状态机（起草→核稿→审阅→定稿）编排**，
  复用同一套沙箱与审计，不引入通用工作流引擎；
- **数据问答（P1）**：业务库走只读副本接入，表级权限随角色过滤，仅 SELECT（白名单解析校验），
  超时 10s / 最多返回 500 行，SQL 与结果行数全量审计。

## 4. 并发与扩展（目标态规划 · 未实现；现状实测容量见 launch-test-report）

| 层 | 扩展手段 |
|---|---|
| portal-server | 无状态，副本 1→2；会话状态在 PG/Redis |
| sandbox-worker | 按队列深度弹性加副本（并发弹性最大的部分） |
| vLLM | 加卡（1→2）；连续批处理 + 前缀缓存 |
| PG/Redis/MinIO | 单主即可；PG 备份策略沿用 v1.0 §7.4 |

性能验收沿用 v1.0 §9.2（检索 P95<800ms、60 路 SSE 首 token<3s、24h 长稳）。

## 5. 部署形态

- **现状交付**：`pack-offline.ps1` 离线包 + `install.sh`（systemd、单进程、SQLite）；
- 目标态联调拓扑：`code/deploy/docker-compose.yml`（**规划稿，与代码脱节 M5，勿用**：引用不存在的
  Dockerfile 与 HANHAI_DB_URL，双副本违反审计链单写者约束 B1）；
- 离线交付：`offline/` 打包流程沿用 v1.0 §7（镜像 tar、wheels、模型权重、SHA256SUMS、
  前滚/回滚迁移成对交付），新增：doc/code 两个沙箱镜像、LibreOffice 与中文字体、插件包。
- **国产算力适配（若为海光 DCU，见 decisions.md D7）**：推理镜像用 DTK 适配版 vLLM
  （内网 registry 固化），容器挂载 /dev/kfd、/dev/dri 与 hyhal；MinerU / ASR 与推理分卡部署；
  模型中心提供卡级监控（显存/利用率/功耗/温度/运行时/服务分布）。

## 6. 开放问题

见 `decisions.md` 待讨论清单（数据库检索含义、code-interpreter 语言范围与会话模型、
bid-check 输入输出、记忆/定时任务优先级、用户代码插件准入）。
