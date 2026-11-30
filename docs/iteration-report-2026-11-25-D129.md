# 迭代报告 · 2026-11-25 · D129（0.9.59）

> 授权闭环 · 代码工坊隔离执行器 · 工程护栏。决策背景见 `decisions.md` D129，逐条变更见 `CHANGELOG.md` 0.9.59。
> 本文件只放**验证数据、根因证据、改动清单与遗留**。

## 1. 范围与做法

用户两项拍板：密级体系放弃；代码工坊做真隔离。其余按评审路线「止血 → 授权闭环 → 隔离 → 护栏 → 文档」。

全程在**隔离实例**上验证后再上线：代码包副本（不带 `.env.pg` / 密钥文件）+ 临时 SQLite + 本地 4B / 向量 /
重排引擎，端口 8765。真实库与在线用户只在最后一次重启时被触碰。仓库积压三百多项未提交改动，本轮差异以
会话开头的基线快照为准：`_tmp/zcode_optimize_20261125/optimize-change.patch`（可单独反向应用）。

## 2. 验证数据

### 2.1 静态检查 / 单元测试

| 项 | 结果 |
|---|---|
| `ruff check`（`code/server/ruff.toml`，Python 3.11 口径） | 全过（首轮报 15 项，含未定义名、重复键、3.12 专属语法，见 §3.3 / §3.4） |
| 单元测试 `code/tests/unit`（pytest） | **70 通过**，约 12 秒 |
| CI 等价命令（静态检查 → 单元测试 → 导入检查，含「不得连接 PostgreSQL」断言） | 本机全过（Python 3.12；CI 固定 3.11，**未在 GitHub 上实际触发**） |
| 提交前钩子 `.githooks/pre-commit` | 本机试跑通过 |

### 2.2 新增端到端套件（隔离实例）

| 套件 | 结果 | 覆盖 |
|---|---|---|
| `authz_gate_e2e.py` | **36 / 0** | 角色矩阵恒有菜单；三员访问业务接口 403；两类只读入口放行；自定义角色授权前后；智能任务模型校验；模型配置保存 |
| `codelab_isolation_e2e.py` | **17 / 0**（6 项记录） | 环境净化、HOME / 临时目录落位、标准输入关闭、内存上限、进程数上限、输出截断、超时杀进程树、后台进程清理、Node；网络与文件系统在受限模式下**只报不断言** |

### 2.3 存量套件回归（隔离实例，4B 快档标 strong，与线上一致）

| 套件 | 结果 | 备注 |
|---|---|---|
| d43 菜单 | 8 / 0 | |
| d63_auth 认证与治理 | 69 / 0 | |
| d63_ops 运营域 | 53 / 0 | C6 断言修订，见 §3.6 |
| codelab | 24 / 0 | |
| d107 智能体 | 17 / 0 | 投机缓存段改走 `speccache`，增补 2 条 |
| upload_formats 上传链路 | 54 / 0 | |
| d63_kb 知识库与向量检索 | 70 / 0 | 1 条既有备注 |
| d68 编辑重发 / 追问建议 | 8 / 0 | |
| d118 附件工具 / 通知 | 14 / 0 | |
| d87 生成菜单授权链 | 15 / 0 | T5 **跳过**（imgserve 未启动，未验证） |
| d123_realworld 科研真实场景 | 23 / 0 | `json_loose` 消费方 |
| d71 标书双管线 | 27 / 0 | 729 秒；`json_loose` 消费方 |

未跑：d40 / d42 / d63_chat / local_llm（标准档对话链，改动未触及对话编排）与 d66 / d67 / d82（外联强档，
隔离实例不可达）。这些套件要用演示账号登录开发机实例，会把在线用户的会话顶掉（D57），本轮没有在
开发机实例上跑——需要时由用户安排空档，按 skill 的 runbook 执行。

### 2.4 真实前端（应用内浏览器，1280×720，截图留证）

| 场景 | 结果 |
|---|---|
| 代码工坊页头 | 「受限运行」标注与明细提示在位；模板运行「退出码 0 · 522 毫秒」；侧栏「自动化」入口在位 |
| 用户管理 · 删除 | 先弹「删除确认」并写明级联范围；取消后弹层关闭、账号仍在 |
| 角色与权限 | 矩阵正常渲染，13 个可分配项（恒有项不进矩阵） |
| 文转图 | 页头副标题不再有「密级标」字样；模型选择器无报错 |

### 2.5 验证过程中被自己干扰过的两处（均已复跑确认）

- 套件运行期间在隔离实例上登录了同一账号（d68 的巡检号、d118 的保密员）→ D57 单会话互踢，套件收到 401。
- 为页面抽查提前给 `user` 角色开了文转图菜单 → d87「受控开关默认关」的前提被破坏（4 项假失败）。

## 3. 根因证据与修复

### 3.1 授权

| 现象 | 根因（位置） | 修复 |
|---|---|---|
| 没有菜单也能调接口 | `routers/chat.py`、`kb.py`、`agents.py`、`sched.py` 的端点只用 `Depends(current_user)`。线上实测：专用账号无定时任务菜单，`GET /api/sched` 200 | 四组接口挂 `require_menu`；`GET /kb/spaces` 对用到库的模块与保密员的组织页放行，`GET /agents` 对系统管理员放行 |
| 保存矩阵后丢了三个菜单 | `admin.set_menus` 写出的 override 只含「dash + 可分配项」；`org / appearance / sched` 不在 `ASSIGNABLE_MENUS` 也不在 `MENU_ROWS`。线上实测：`user` 角色菜单已无这三项 | `config.FIXED_BUSINESS_MENUS`；`effective_menus` 读取时合并 |
| 停用账号的任务照常跑 | `sched._execute` 只处理「创建人已注销」 | 停用即跳过（`sched_skip` 审计、推进 `next_run`、不停用）；运行时复核菜单 |
| 智能任务可点名任意模型 | `agent_tasks._run_agent_task` 原样透传 `model`，缺省用全局默认 | 入口按该账号对话名单校验；缺省用该账号默认 |
| 投机缓存跨账号 | `routers/kb.py` 的 `_spec_put / _spec_get` 只按问题做键，且被 `chat.py` 与工具插件跨层 import | 转正为 `speccache.py`：键 = 账号 + 问题，命中复核可见库 |

### 3.2 代码工坊隔离

| 原实现（`routers/codelab.py` 的 `run_code`） | 现实现（`hanhai_server/codesandbox.py`） |
|---|---|
| `create_subprocess_exec` 不传 `env`：整份 `os.environ` 下发（JWT 密钥、PG 连接串、模型密钥） | 从零构造白名单环境；HOME / TEMP 指向工作区内的隐藏目录 |
| 无资源限额 | 内存 1GB、进程数 128、单文件 64MB、输出 64KB；全进程并发 4 份 |
| `communicate()` 全量读入后再截断 | 边读边截断并计数，结果里如实提示 |
| 超时只 `proc.kill()` 直接子进程 | Windows 用 Job Object，Linux 杀进程组 / bubblewrap 整体消亡；正常结束也清一次 |
| 标准输入继承服务进程 | 显式接 `DEVNULL`，`input()` 立即 `EOFError` |
| 无网络 / 文件系统隔离 | Linux + bubblewrap：独立命名空间、断网、系统目录只读；其余环境为受限模式并如实标注 |

实测数据（Windows 受限模式）：子进程可见环境变量 18 个、无任何 `HANHAI_*`；分配超过 1GB 报 `MemoryError`；
第 128 个进程之后 `WinError 1816`；死循环 30 秒被杀且孙进程一并消失；留后台进程的脚本 2.2 秒返回。

### 3.3 工程护栏首次运行就抓到的存量问题

| 问题 | 位置 | 影响 |
|---|---|---|
| f-string 在替换字段内换行（3.12 专属语法） | `routers/chat.py` 的 `ctxnote` 事件 | **3.11 目标机导入即 SyntaxError，后端起不来** |
| `json_loose` 固定先截 `[..]` | `textproc.json_loose` | 对象带数组时返回内层数组：科研工作台的立项信息卡、材料摘要卡被调用方按「不是字典」丢弃 |
| 参数 schema 重复键 | `tools/chart_tools.py` 的 `categories.items` | 后一个 `type: number` 生效，分类标签被声明成数字 |
| 注解写 `"async_generator"` | `llm_client.stream_chat` | 未定义名（字符串注解，未被求值） |
| 未用导入 / 变量、无占位符 f-string、lambda 赋值等 | 9 处 / 2 处 / 1 处 | 死代码 |

### 3.4 其它修复

- 用户管理「删除」确认框被并进注释（`UserSec.vue`）；生成页缺 `api` 导入（`Gen.vue`）。
- 系统管理员保存模型配置 `row.value, updated_by = …` 解包写错（`admin.llm_set`）。
- 生成尺寸 / 时长校验后未透传（`gen._run_gen`）。
- ODF `mimetype` 成员先整读再切片：实测 598KB 的包峰值分配 1.4GB（`formats/odf.zip_doc_kind`）。
- xlsx 产物下载 MIME（`sandbox.download`）；`/api/retrieval` 的 `elapsed_ms` 写死 8。
- 三个套件有失败项也退出 0；`tests/_db.py` 写死的 `E:\` 库路径、7 个套件写死的 `BASE`。

### 3.5 审查后撤回

「工具出稿绕过导出审计」不成立：导出审计写在下载环节（`sandbox.download`），工具生成的文档同样经过它。未改。

### 3.6 测试修订（验收含义未放松）

- `d63_ops` C6：原断言「审计员能调会话历史并只看到自己的」，现为「审计员 403 + 两个业务账号的列表互不相交、
  条数与库中本人会话数一致」。
- `d107` S 段：改走 `speccache`，增补「他人同问不命中」「授权收回即作废」。

## 4. 改动清单（66 个文件：改 50、新增 16）

- **后端新增**：`hanhai_server/codesandbox.py`、`speccache.py`、`ruff.toml`、`requirements-dev.txt`。
- **后端修改**：`config.py`（恒有菜单、`HANHAI_FORCE_SQLITE`）、`textproc.py`（`json_loose`）、`llm_client.py`、
  `main.py`、`sandbox.py`、`formats/__init__.py`、`formats/odf.py`；路由 `admin / agent_tasks / agents / bid /
  chat / codelab / gen / kb / nav / sched`；工具 `tools/__init__ / chart_tools / file_tools / kb_agent_tools / kb_tools`。
- **前端**：`views/UserSec.vue`、`Gen.vue`、`CodeLab.vue`、`Approval.vue`、`caps.js`、`package.json`。
- **测试**：新增 `tests/unit/`（8 个文件）、`tests/pytest.ini`、`authz_gate_e2e.py`、`codelab_isolation_e2e.py`；
  修改 `_db.py` 与 12 个存量套件（退出码 / `BASE` 环境变量 / 上述断言修订）。
- **工程**：`.github/workflows/ci.yml`、`.githooks/pre-commit`、`.gitignore`（`weights-hf/`、`.pytest_cache/`、`.ci/`）。
- **文档**：`README.md`、`SECURITY.md`、`CHANGELOG.md`、`docs/decisions.md`、`business-logic.md`、`开发规范.md`、
  `模块说明.md`、`白皮书口径修订.md`、本文件。

## 5. 遗留与待拍板

| # | 事项 | 性质 |
|---|---|---|
| 1 | **切片不切长段**：`textproc.split_chunks` 只按空行聚合，40 段 3825 字的 Word 入库后是 1 个切片；重排每条只看前 800 字 | 待拍板，建议单独立项（牵动入库 / 检索 / 标书 / 科研与「块数上限」语义） |
| 2 | **保密员监督下载通道**：sec 可下载任意账号的沙箱产物；旧前提「sec 密级 ≥ owner 密级」随密级放弃而不存在 | 待拍板 |
| 3 | **Linux 完整隔离未实测**：bubblewrap 路径只过了编译与代码审查 | 上线前在目标机跑 `codelab_isolation_e2e.py` |
| 4 | GitHub CI 未在远端触发；d87 T5 图像生成正向未验证 | 环境 |
| 5 | 11-24～11-25 三轮（生产必改集 / 工作台改版 / 上传改造）的 CHANGELOG / decisions 条目待补 | 文档欠账 |
| 6 | 评审路线里未做的：`sandbox.py` 内嵌 worker 字符串外提、`chat_stream`（829 行）拆分、交付加固（Dockerfile 非 root、nginx 上传上限与安全响应头、compose 口令与端口）、依赖锁定 | 后续轮次 |
| 7 | 界面与建号流程里的密级字段尚未下线 | 随界面整理 |

## 6. 上线记录（开发机实例）

- 16:01 重启前只读检查：六张任务表均无在途任务；最近 5 分钟 `usage_logs` / `audit_logs` 均为 0 行。
- 前端：`portal/dist` 构建后经 `tools/sync_static.py` 覆盖式同步，入口 `index-BTagKrFm.js` →
  `index-DIIko5cF.js`（旧入口文件保留）。
- 后端：`code/tools/hh_svc.ps1 -Role backend` 重启，`/openapi.json` 版本 0.9.59，一个实例；重启后日志
  无 Traceback / 5xx。
- 冒烟（巡检号 chateval）：未登录访问 6 个业务接口均 401；`/api/me` 菜单含 org / appearance / sched；
  `GET /api/sched` 200；`/api/codelab/sandbox` = restricted；代码运行 exit 0 且 `limits` 非空（真实服务
  进程里 Job Object 生效）；一轮对话 4.0 秒；冒烟留下的会话已清理。
- 线上未跑使用演示账号的套件（会顶掉在线用户的会话，D57）。
- 回退：把 `_tmp/zcode_optimize_20261125/pre_deploy_index.html` 恢复为 `code/server/static/index.html`
  （前端即时回退）；后端执行 `git apply -R _tmp/zcode_optimize_20261125/optimize-change.patch` 后重启
  （只撤本轮；须在上一轮补丁链之后反向应用）。
