<div align="center">

<img src="docs/brand/concept-b-sun-sea.svg" width="120" alt="瀚海明微标识" />

# 瀚海明微（Hanhai Mingwei）

**完全离线的涉密内网 AI 知识与文档平台**

*Self-hosted AI knowledge & document platform for air-gapped classified intranets.*

![License](https://img.shields.io/badge/license-私有·保留所有权利-red)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Vue](https://img.shields.io/badge/Vue-3-4FC08D?logo=vuedotjs&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Element Plus](https://img.shields.io/badge/Element_Plus-2.x-409EFF)
![模型](https://img.shields.io/badge/LLM-OpenAI%20兼容端点%20%2F%20本地llama.cpp-8A2BE2)

</div>

---

> [!CAUTION]
> **涉密项目 · 私有仓库**
> 本仓库面向涉密内网场景设计，**未获仓库所有者书面授权，任何人不得克隆、拉取、分发或二次开发**。
> 仓库不含任何真实业务数据：数据库、上传产物、密钥文件均已通过 `.gitignore` 排除。

## ✨ 功能特性

| 模块 | 说明 |
|---|---|
| 💬 **智能对话** | SSE 流式回答 · 场景分类（制度问答/公文写作/数据问答…）· 知识库范围 / 技能 / 助手三选输入卡 · 引用溯源逐条标注出处 · 附件直读（一个任务可带多份附件，最多 10 份；扫描件自动识别图片文字；图片附件由文字识别与视觉理解两路并用，文字多的不必等，同一附件追问不重算）· 一个任务可以一直聊：近期对话原文带给模型（按模型实际窗口伸缩，不再卡 5～6 轮），聊得特别长时早期对话自动整理成要点带着（原文保留、可撤销）· 模型忙时界面说得出在等什么（「模型正在处理 / 前面还有 N 个请求 · 已等待 M 秒」，等待期间连接不会被当成超时掐断），用的人太多时直接提示换模型或稍后再来 · 没答完的那一轮明确标「未完成」，一键重试，已出来的部分保留 · 长文一次写不完会如实提示，可「继续输出」· 知道今天的日期、知道自己不联网 · 材料已给就直接成稿，转出的文档不带对话痕迹 |
| 📚 **知识库** | 个人库 / 团队库 / 组织库 · 库级授权（使用 / 编辑两维度，不授权就看不到）· 好友只读共享 · 双审发布（内容审 + 保密审）· 老版 Office / RTF / 网页 / ODF 直接入库 · 扫描件、只有图片的 Word / PDF 自动识别文字 |
| 🧭 **内置提示词** | 系统管理员在「系统设置 → 模型配置」里配置所有对话共用的内置提示词（平台身份、口径、禁忌），放在每轮 system 最前面；问「你是谁 / 你是什么模型」按它回答、不自报底层模型；留空恢复内置默认文本（D146） |
| 🧮 **数据问答** | 白名单 NL2SQL 真查库，回答直接带 SQL 与结果表——确定性数据不经模型编数 |
| ⏱️ **定时任务** | 每天/每周/间隔三种结构化规则，到点自动跑知识库问答，结果留痕 + 站内通知；运行时复核授权（授权被收回即失败不越权）|
| 📊 **数据大屏** | 治理视角（仅三员可见）· KPI 较昨日基线 · 治理动作排行 · 审计链滚播 · 安静告警（有事才亮）· 零业务内容 |
| 🎨 **皮肤与外观** | 4 套内置皮肤 + 自定义主色 · 黑夜/白天双模式 · 全局令牌化（一套变量驱动全站）|
| 🛡️ **能力授权面板** | 对话页按需授权 8 项 AI 能力（文转图/图转文/视频制作/导航视窗/AI 运维/上下文压缩/PPT 制作/标注审查）|
| 🤝 **协作** | 好友双向确认 · 开户自助申请 + 保密办审批 · 批量导出登记制（直接下载 + 全量留痕审计） |
| 📝 **文档任务** | 沙箱生成带操作人水印的公文版式 docx / pdf / pptx / xlsx · 回答一键转文档 · AI 修订建议 |
| 🧩 **工作台类** | 标书工作台（招标 / 投标各可传多份文件）· 科研工作台 · 智能任务（后台自主多步）· 我的记忆 · 代码工坊（Python / Node，隔离执行器）|

## 🏛️ 治理模型（三员分立 · 分保对齐）

```
系统管理员 sys   → 运维：备份/恢复/推理端点/技能上架/数据大屏
安全保密管理员 sec → 账号/审批/开户/组织与团队/角色权限（不碰业务内容）
审计员 audit     → 只读审计 + 数据大屏（不碰业务内容）
业务角色 user/data/scene → 对话/知识库/任务（无治理页）
```

- 三员**不接触业务数据**（问题原文、文档内容），业务内容不上大屏——分保红线；接口与入口是同一道菜单闸门，三员账号直调业务接口同样被拒
- **数据边界 = 三员分立 + 库级授权 + 审计全量**。密级体系已放弃（用户 / 库 / 文档的密级字段保留但休眠，不做密级过滤），见 decisions.md D-1=B、D129
- 审计表只增不改 + **哈希链**（改任何一条即断链可验）；全部敏感操作写审计
- 一人一账号一员；演示环境一人多账号仅为测试便利

## 🧱 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python 3.11+ · FastAPI · SQLAlchemy(async) · **PostgreSQL 16 + pgvector**（D80 起主库；SQLite 为无 PG 回落）|
| 前端 | Vue 3 · Vite · Element Plus |
| 推理 | OpenAI 兼容端点（vLLM / Ollama / llama.cpp），环境变量配置，未配置走内置模拟回答 |
| 字体 | 自托管开源字体：思源黑体/宋体（SIL OFL）+ JetBrains Mono——**零商业字体** |
| 部署 | 单进程（前后端同体）· systemd 离线安装 · Docker Compose 离线交付（D102）|

## 🚀 快速开始（源码运行 · Windows）

```bat
:: 1. 后端（FastAPI :8000）。本机演示：放行 SQLite 回落 + 写入演示数据；正式环境必须配 PostgreSQL，见下方「离线部署」
cd code\server
pip install -r requirements.txt
set HANHAI_ALLOW_DEV=1
set HANHAI_SEED=1
set HANHAI_JWT_SECRET=change-me-to-a-random-string-of-32-chars
python -m uvicorn hanhai_server.main:app --port 8000

:: 2. 前端（Vite :5173，或构建后由后端 :8000 直接服务）
cd code\portal
npm install
npm run dev
```

开发机日常用 `code\server\run_server.py`（守护式启动，自动装载 `.jwt_secret`、后端挂掉 3 秒拉起）。
有 PostgreSQL 的环境：把连接串放进 `code\server\.env.pg`（`HANHAI_PG_URL=...`，gitignored），不要设 `HANHAI_ALLOW_DEV`。

```text
开发与提交前检查：pip install -r code\server\requirements-dev.txt
  code\server 下  ruff check hanhai_server          静态检查
  code\tests  下  python -m pytest                  单元测试（临时 SQLite，不连真实库）
  git config core.hooksPath .githooks               启用提交前钩子（两项都过才允许提交）
```

或一键启动：`code\deploy\start.bat`（开发调试，每次生成随机 JWT 密钥）。

### 演示账号（密码统一 `hanhai123`，上线第一件事改掉；仅 `HANHAI_SEED=1` 时创建）

| 账号 | 角色 | 可见 |
|---|---|---|
| `zhang` | 普通用户 | 工作台/对话/知识库/任务/外观/定时任务 |
| `wang` | 场景管理员 · 组长 | 业务页 + 内容审 |
| `zhaomin` | 安全保密管理员 | 账号/审批/组织与团队/角色权限/大屏/外观 |
| `qianjin` | 审计员 | 只读审计 + 大屏 |
| `sunlei` | 系统管理员 | 系统设置/大屏/外观 |

## 📦 离线部署（目标 Linux 服务器）

```
开发机（Windows）                          目标服务器（Linux，完全离线）
────────────────────                      ────────────────────────────
powershell code\deploy\pack-offline.ps1   拷贝 hanhai-offline-<日期>.tar.gz
  → offline\hanhai-offline-*.tar.gz       sha256sum -c hanhai-offline-*.sha256
    + .sha256 校验文件                     tar xzf hanhai-offline-*.tar.gz
                                           sudo bash install.sh
                                           → systemd 服务 hanhai 自启
                                           → http://<IP>:8000
```

- **目标机**：Linux x86_64 · Python 3.11/3.12 · root · tar（离线 wheels 双版本已打包）
- **install.sh**：环境检查 → `/opt/hanhai` 部署 → venv 离线装依赖 → 随机 JWT 密钥（`/etc/hanhai.env`，600 权限）→ systemd 自启 → 健康检查
- **上线四件事**：① 改全部演示账号密码 ② 系统设置配真 LLM 端点 ③ 防火墙放行 8000 ④ 生产加 nginx 反代 + TLS
- **运维**：`systemctl status|restart|stop hanhai`；日志 `journalctl -u hanhai -e`
- **升级**：备份（PG：`pg_dump -Fc`）与 `uploads/` → 覆盖 `app/` → `systemctl restart hanhai`
- 已在便携 QEMU + Ubuntu 24.04 全新装机验证（healthz/登录/种子数据全通过）

## 📁 目录结构

```
hanhai/
├── code/
│   ├── server/                # 后端（FastAPI 模块化单体：auth/chat/kb/bid/research/sched/agent_tasks/codelab/screen/audit…）
│   │   └── hanhai_server/     #   routers/ 路由 · tools/ 工具插件内核 + MCP 白名单桥 · formats/ 老格式读取器
│   │                          #   codesandbox.py 代码工坊隔离执行器 · sandbox.py 文档渲染沙箱 · textproc.py 文本提取
│   ├── portal/                # 前端门户（Vue 3 + Vite + Element Plus）
│   │   └── src/               #   views/ 24 页 · components/ · 主题引擎
│   ├── tests/                 # unit/ 单元测试（pytest）· *_e2e.py 端到端套件（本地 LLM / 回归 / 越权）
│   └── deploy/                # 部署：systemd 离线安装 / Docker Compose / GPU 覆盖 / 离线打包脚本
├── docs/
│   ├── architecture.md        # 总体架构
│   ├── portal-design.md       # 门户信息架构与设计系统
│   ├── business-logic.md      # 业务规则全集（权限矩阵/状态机/测试对照）
│   ├── decisions.md           # 决策记录 D1–D129 + 待讨论清单（活的文档）
│   ├── improvements-local-llm.md
│   ├── brand/                 # 标识系统（SVG 源文件 + 动画 + 规范页）
│   └── manual/                # 操作手册与界面截图
└── README.md / LICENSE / CONTRIBUTING.md / CHANGELOG.md / SECURITY.md
```

## 📚 文档索引

| 文档 | 内容 |
|---|---|
| [docs/architecture.md](docs/architecture.md) | 总体架构与技术选型 |
| [docs/portal-design.md](docs/portal-design.md) | 门户页面、信息架构、设计令牌 |
| [docs/business-logic.md](docs/business-logic.md) | 权限矩阵、状态机、全部业务规则 |
| [docs/decisions.md](docs/decisions.md) | **决策记录 D1–D129**（先读这个了解为什么）|
| [docs/开发规范.md](docs/开发规范.md) | 分层与 import 规则、编码约定、静态检查 / 单元测试 / 提交前钩子 |
| [docs/model-sizing.md](docs/model-sizing.md) | 模型选型与算力配置（显存档位/并发/匹配度） |
| [docs/manual/](docs/manual/) | 操作手册 + 界面截图 |

## 🔒 安全基线（摘要）

- PBKDF2(120k) 密码哈希 · 登录失败 5 次锁 10 分钟（落库，重启仍有效）· 防时序枚举
- token 60 分钟 · 改密即时吊销全部旧会话 · 启动拒绝默认/空 JWT 密钥
- 越权三防线：路由守卫 / API 403 / 菜单收口（接口与入口同一道菜单闸门）；数据边界 = 库级授权，不做密级过滤
- 审计哈希链防篡改防并发分叉；文档沙箱子进程 TTL 强杀 + 产物白名单
- 代码工坊隔离执行器：环境净化（不继承服务进程密钥）+ 内存 / 进程数 / 输出限额 + 超时杀整棵进程树；Linux + bubblewrap 为完整隔离（断网、系统目录只读），其余环境为受限模式并如实标注
- 交付形态（D148）：应用以非 root（固定 uid 10001）运行；代码工坊 fail-closed——达不到完整隔离即拒绝执行，不退回受限模式（隔离是否生效以目标机自检为准）；非开发模式关闭 `/docs`；统一安全响应头（nosniff / SAMEORIGIN / Referrer-Policy / Permissions-Policy / CSP 的 frame-ancestors 等，见 `main.py`）；PG 口令必填
- MCP 子进程与预览转换（LibreOffice）子进程只拿净化后的环境，不继承平台密钥（D148）
- 详见 [SECURITY.md](SECURITY.md)

## 🤝 参与开发

见 [CONTRIBUTING.md](CONTRIBUTING.md) —— 包含分支规范、提交格式、**决策记录（ADR）机制**与测试要求。

## 📄 许可与访问控制

本仓库为**私有仓库**。代码版权归仓库所有者，**保留所有权利**；克隆、拉取、分发、二次开发均需书面授权。详见 [LICENSE](LICENSE)。

---

<div align="center"><sub>瀚海明微 · 制度问答 · 公文起草 · 知识治理 —— 内网专用，未接入任何外部网络</sub></div>
