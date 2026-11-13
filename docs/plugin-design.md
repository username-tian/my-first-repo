# Skill 与插件体系设计（讨论稿）

## 1. 三层能力模型

| 层 | 形态 | 执行位置 | 准入 | 优先级 |
|---|---|---|---|---|
| **内置插件** | 平台代码仓里的 Python 包（doc-ops / code-interpreter / bid-check） | 可信代码：沙箱容器内运行（统一隔离，只是代码可信） | 随版本发布 | P0 |
| **声明式 Skill** | manifest（提示词 + 绑定库 + 能力组合），无用户代码 | chat 编排内 | 用户创建，发布需审批 | P0 |
| **沙箱代码插件** | 用户/模型生成的代码 | 加固容器，静态检查 + 审批后 | 默认禁用 | P1（后置） |

> 关键修正：原 v1.0 §4.7 "P0 不含可执行代码" 收窄为 "**用户代码 P0 不进平台**"。
> 内置插件本身是代码，但一律跑在沙箱里，享受同一套加固与审计，不因"可信"而裸跑。

## 2. 插件契约（统一 manifest）

```yaml
id: plugin.doc-ops            # plugin.* 为内置命名空间
version: 1.0.0
kind: builtin                 # builtin / declarative / sandboxed
sandbox_image: doc            # doc / code / none
capabilities:                 # 必须落在全局白名单内
  - cap.retrieval
  - cap.sandbox.doc
timeout_s: 120
resources: { mem: 2G, cpu: 2, pids: 64 }
input_schema:  { ... }        # JSON Schema，chat 编排据此做参数校验
output_schema: { ... }
ops:                          # 声明式操作清单（doc 类插件）
  - fill_template
  - add_comment
  - set_track_change
  - watermark
  - merge_pdf
  - docx_to_pdf
  - set_classification_mark   # 密级标识，产物固定后置步骤，不依赖模型自觉
```

能力白名单沿用 v1.0 §4.7.4 并扩充：

| 允许 | 仍禁止 |
|---|---|
| cap.retrieval（走同一套密级过滤） | cap.http.any（任意出网） |
| cap.llm.chat / cap.llm.embed | cap.shell（宿主机命令） |
| cap.sandbox.doc（文档操作，doc 镜像） | cap.fs.any（沙箱外文件读写） |
| cap.sandbox.code（代码执行，code 镜像） | cap.plugin.invoke（插件互调，防越权链） |
| cap.template.docx / pptx / xlsx | |

## 3. 三个内置插件（P0）

### 3.1 doc-ops：文档操作

- 操作集：模板填充、文本替换、**修订/批注（OOXML 直写，最重的一块）**、水印、
  合并拆分、docx↔pdf（LibreOffice headless + 中文字体，离线打包）。
- 管线固定后置步骤：密级标识 + 水印（操作人+时间戳）→ 魔数校验 → 落 MinIO → 记审计。
- PDF 原位编辑只做批注/表单/水印/页操作；改内容一律走 docx → 转 pdf。

### 3.2 code-interpreter：写代码 + 运行代码

- code 镜像：python 工具链 + 常用库（numpy/pandas/matplotlib…，清单待定）。
- 待讨论（见 decisions.md）：语言范围是否含 Node/Shell；会话式（多轮共享变量与文件）
  还是每轮独立；产物（图/文件）如何回收与打标。
- 安全基线：禁网、禁沙箱外文件、输出大小与类型校验、代码内容进审计。

### 3.3 bid-check：标书检查

- 流程：上传标书 + 要求清单 → 解析分节 → 逐项抽取要求 → 检索知识库比对（响应/偏离判断）
  → 人工确认偏离结论 → 生成偏离表 docx（doc-ops 复用）。
- 输入输出形态待讨论（见 decisions.md）。
- 定位：这是"编排型插件"的样板 = 检索 + LLM + doc-ops 的组合，本身不含新执行能力。

## 4. 执行与调度

```
chat 编排 / 用户页面触发
  → plugin 模块：校验（能力白名单、输入 schema、超时资源）
  → Arq 队列 → sandbox-worker 领任务
  → 按需起容器（doc / code 镜像，加固参数见 architecture.md）
  → 结果回收：结构化输出 + 产物文件（MinIO）+ 审计事件
  → SSE/轮询回传前端
```

沙箱加固清单（两镜像共用，v2 —— 吸收 OneBox 数字员工的护栏设计）：
- 网络：network=none，禁网铁律；
- 文件系统：rootfs 只读 + tmpfs 工作区 + **磁盘配额（8G）**；
- 资源：mem 2G / cpu 2 / pids 64；
- 生命周期：**任务 TTL 上限**、超时强杀；
- 传输：**上传 ≤30MB / 下载 ≤500MB 限额**（按插件可调，系统管理员配置）；
- 命令：**禁用命令清单**（mkfs、mount、umount、iptables、shutdown、reboot 等，可扩展）；
- 输出：魔数校验 + 大小限制；
- 执行护栏：**回合预算**（单任务最大工具调用轮数）、**连续失败自动熔断**（如连续 3 次失败暂停该 Skill 并通知审批人）；
- 隔离升级：gVisor 可选。

## 5. 审计事件（在 v1.0 §6 基础上扩充）

| 事件 | 字段 |
|---|---|
| sandbox.job | user、plugin、op/代码哈希、输入文件哈希、输出文件哈希、耗时、结果 |
| export.artifact | user、artifact、密级标识值、水印内容 |
| citation.view | user、doc_id、version、页码（引用点击查看原文） |

原则：沙箱内发生的一切必须可回答"谁、何时、对哪个文件、干了什么、产出了什么"。

## 6. 开发顺序建议

1. 沙箱运行时 + doc-ops（文档任务页可用）→ 验收：加固清单全过 + 审计齐全；
2. code-interpreter（对话内代码执行）→ 验收：越权用例（读沙箱外文件/出网）全拒；
3. bid-check（编排样板）→ 验收：一份真实标书跑通偏离表全流程；
4. P1 沙箱代码插件（用户代码准入流程定稿后再动）。
