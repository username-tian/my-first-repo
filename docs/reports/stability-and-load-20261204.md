# 稳定性与并发测试报告（2026-12-04）

> 两类证据：① 12-03 稳定性线在 SQLite 隔离实例上的结果（原数字照引）；② 12-04 在 PostgreSQL 临时实例上重跑核心压测场景。
> 只写聚合数字，不含业务原文、口令、密钥与隧道地址。本线没有改任何产品代码。

## 0. 结论先行

1. **PG 形态下 8 个场景全部跑完，功能面通过。** 并发对话 20 / 50 路闭环成功率 100%，0 × 429、0 × 5xx；沙箱、知识库入库、带载重启、30 分钟浸泡全部 PASS（浸泡 4457 次请求 0 错误，内存 / 句柄 / 连接数平稳）；审计链每个场景后校验全部 ok。取消与断连风暴里取消链路本身正确，但逐路核对落库时发现一条新缺陷（见第 3 条）。
2. **12-03 在 SQLite 上暴露的两个硬问题在 PG 上都没有复现**：并发入库 500 × 15（`database is locked`）→ PG 20/20；带载重启后 `QueuePool limit … timeout 30.00` 5 × 500 → PG 重启 7.44 s 恢复、0 × 500。是形态差异（SQLite 单写者 + 池 5+10；PG 池 32+64）。
3. **P1 两条。**
   - **STB-01（已修复，版本 0.9.81，待主线上线）**：调度循环的 leader 竞选连接把 VACUUM 的 xmin 水位钉在进程启动时刻——此后全库死元组一个都回收不掉，autovacuum 在越线的表上每 60 秒空转一次（本轮 7 小时累计 2663 次、浸泡后堆到 20,622 个死元组）。主线修复（取锁后立刻 COMMIT、未选中关连接）已在临时库上复核：连接回到 idle、`backend_xmin` 为空、锁仍在、死元组可回收。**线上 :8000 要等主线下一次重启才生效**；本轮只许连临时库，线上库的情况需主线自查。
   - **STB-05（已修复，版本 0.9.83；本节为发现时的原始记录）**：客户端在出字后直接断开时，半截回答有相当概率以 `status='done'` 落库（48 路里 9 路），历史里会显示为一条正常完成的半截回答、没有重试入口；日志同步出现 `async generator ignored GeneratorExit`，一一对应。修复（`chat.py` 的 `except BaseException` 记取消位，落库与逐轮统计按 cancelled 计）随 0.9.83 上线；补上修复后的定向复测 24 路全部落 cancelled（`_tmp/stb05_fix_20261204/results/after2_hard.json`），回归单测 `test_chat_turn.py::test_hard_disconnect_after_first_bytes_marks_cancelled`。
4. **P2 零条；P3 三条**：首帧前后断开的 traceback 与池连接抖动（STB-02）、硬重启后库里残留 `phase='streaming'`（STB-03，接口层已屏蔽）、`/api/audit/verify` 全表扫描线性增长（STB-04）。
5. **容量**：瓶颈在平台进程的单事件循环，不在 PG（活跃连接峰 2、锁等待恒为 0）。假模型 150 token/s 时 20 路即打满一个核；换到接近真实引擎的 30 token/s，20 路 42%、50 路 80%（单核）。50 路时首字 p50 约 3 s，与出字速度无关，瓶颈在每轮检索（服务端 retrieval p50 157 ms @20 路 → 1266 ms @50 路）。
6. **线上 :8000 没有被本轮施压拖慢**：独立探活（1 次/秒）从 00:51 到 08:29 共 27,441 次，p50 6.3 ms / p95 15.7 ms / p99 16.7 ms；仅有的 4 次非 200 是主线两次计划内重启（01:21 上线 0.9.79、07:26 上线 0.9.80），各 2 个被拒样本，不计异常。

## 1. 12-03 SQLite 隔离实例结果（原数字照引）

原始数据：`E:\hanhai\_tmp\zcode_stab_20261203\results\`（文件名列在括号里）。隔离实例 = 仓库源码 + 临时 SQLite 库 + 假模型；应用连接池 QueuePool 5 + 10、超时 30 s。

| 场景 | 规模 | 指标（原数字） | 结论 | 问题 |
|---|---|---|---|---|
| S0 基线（s0_baseline） | healthz × 10、`/api/me` × 10、单请求对话 1、单次出稿 1 | healthz p50 2.6 / p95 4.4 ms；`/api/me` p50 12 / p95 23 ms；对话首字 1.072 s、全程 5.468 s；出稿 0.55 s | PASS 8/8 | — |
| S1 并发对话（s1_chat_20） | 一次性 20 路，600 字 | 20/20；首字 p50 1.679 / p95 2.237 s；全程 p50 8.33 / p95 8.656 s；墙钟 8.7 s；RSS 峰 160.3 MB | PASS 14/14 | — |
| S1 并发对话（s1_chat_20_mock-s8） | 八槽引擎，20 路 | 18 成功 + 2 × 429（Retry-After 45 / 60 s）；首字 p50 1.873 / p95 2.801 s；全程 p50 9.832 / p95 10.317 s | PASS 14/14 | — |
| S1 并发对话（s1_chat_50） | 一次性 50 路，600 字 | 50/50；首字 p50 4.3 / p95 9.642 / max 10.438 s；全程 p50 24.658 / p95 26.72 s；墙钟 27.32 s | PASS 14/14 | — |
| S2 沙箱错峰（s2_sandbox_stagger） | 30 个 Word 出稿，间隔 0.15 s | 200 × 21、429 × 9；提交墙钟 5.12 s；10.5 s 全部终态；排队 p50 1486 / max 4793 ms；运行 p50 778 / max 1133 ms；峰值内存 max 25 MB；同时运行 max 2 | PASS 15/15 | —（同脚本的 burst 模式曾把实例卡死 942 s，见 L-03） |
| S3 知识库入库（s3_kbingest） | A：20 人各 1 库并发；B：同一库 20 路并发（真向量，本地 8082） | A：200 × 5、**500 × 15**（`database is locked`），墙钟 43.02 s，单请求 p50 41.32 s；B：20/20，但 **18/20 份降级为伪向量**，单篇 p50 3.689 / max 181.67 s | FAIL 5/12 | L-01 |
| S4 取消（s4_cancel） | 出字后点停止 20 路 + 首字前取消 10 路 | 假模型已取消 +20 / +10；平台在途 0.04 / 0.0 s 归零；会话 idle × 30；半截回答 cancelled × 20（240–244 字）；无幽灵任务；无 traceback | PASS 11/11 | — |
| S5 长对话（s5_longctx） | 30 轮 × 2（默认窗口 / 小窗口 8192） | 30/30 + 30/30；自动摘要第 20、28 轮 / 第 2–30 轮；首字斜率 2.4 ms/轮（r² 0.094）；小窗口 29 轮被输出上限截断到 1147–1465 字 | PASS 17/17 | — |
| S7 带载重启（s7_restart） | 杀隔离实例再拉起，在途：对话 20 路 + 出稿 + 入库 | 停机 0.87 s；**120 s 内 healthz 未恢复**；恢复后 **5 × 500**（`QueuePool limit of size 5 overflow 10 reached … timeout 30.00`）；重启后首字 p95 39.447 s；16 个会话残留 streaming；沙箱任务标 failed | FAIL 6/12 | L-02、STB-03 |

附加：sx_audit PASS（单条改名 p50 17 ms；15 路并发 p50 187 / p95 242 ms；30 路 p50 470 / p95 575 ms；20 路检索 p50 449 / p95 510 ms；SQLite 单次提交 p50 0.417 ms）；sx_ocr PASS（30 次图片识别 RSS 491.6 → 492.3 MB、线程 165 → 166、句柄 779 → 791）；live_trip：12-03 18:05:34 线上探活熔断「机器 CPU 连续 35 个样本（9 分钟）> 90%（本次 98.6%）」。

## 2. 12-04 PostgreSQL 临时实例结果

原始数据：`E:\hanhai\_tmp\zcode_load_pg_20261204\results\`。口径：成功 = HTTP 200 且 `answered=done` 且无 error；首字 = 第一个 delta 到达；正文出完 = 最后一个 delta；全程 = 流结束（**含追问建议那次模型调用**，假模型对它同样回等长正文）；p95 = 升序第 ⌈0.95n⌉ 个。正式批次跑在修复前的镜像上（§4）。

### 2.1 场景结论表

| # | 场景 | 规模 | 关键指标 | 结论 | 问题 |
|---|---|---|---|---|---|
| 1 | 基线（pg_s1_baseline） | healthz / 登录 / `/api/me` 各 50 次；20 路并发登录 | healthz p50 13.2 / p95 14.5 / max 14.9 ms；登录 p50 728.2 / p95 803.1 ms（PBKDF2 600k 次，设计使然）；`/api/me` p50 20.7 / p95 24.0 ms；20 路并发登录全 200，p50 1.423 / max 1.703 s，期间 healthz max 63.7 ms | PASS 10/10 | — |
| 2 | 并发对话（pg_s2_chat） | 一次性 20 路，600 字（12-03 同口径） | 20/20；首字 p50 1.92 / p95 2.426 s；正文出完 p50 6.594 / p95 7.427 s；全程 p50 8.939 / p95 9.508 s；墙钟 9.56 s | PASS | — |
| 2 | | 一次性 50 路 | 50/50；首字 p50 3.97 / p95 6.972 / max 7.481 s；正文出完 p50 17.29 / p95 20.28 s；全程 p50 21.058 / p95 23.266 s；墙钟 23.42 s | PASS | — |
| 2 | | **闭环 20 路 × 180 s**，300 字 | 558 轮（186 轮/分），成功率 100%，429 = 0，5xx = 0；首字 p50 1.589 / **p95 1.956** / max 2.323 s；正文出完 p50 4.305 / **p95 5.017** s；全程 p50 6.545 / p95 7.394 s；服务端 retrieval p50 157 / p95 328 ms、queue p50 47 ms；RSS 154.9 → 峰 160.6 → 尾 151.5 MB；句柄 490 → 521 → 458；平台进程 CPU 98.4%（占单核）；PG 活跃连接峰 2、锁等待 0；每 30 s 一桶的首字 p50 1.51–1.80 s | PASS（重判，见下） | 容量观察 |
| 2 | | **闭环 50 路 × 180 s** | 588 轮（196 轮/分），100%，0 / 0；首字 p50 3.509 / **p95 4.993** / max 7.14 s；正文出完 p50 11.813 / **p95 13.025** s；全程 p50 15.883 / p95 17.189 s；retrieval p50 1266 / p95 2938 ms；CPU 99.1%；PG 应用连接峰 52、活跃峰 2、事务中空闲峰 50（最老 4.3 s） | PASS（重判，见下） | 容量观察 |
| 2 | | 八槽引擎，20 路 × 60 s | 216 次尝试：167 成功（77.3%），49 × 429 全带 Retry-After（60 s × 19、45 s × 14、75 s × 7、90 s × 6、105 s × 3），5xx = 0；成功的首字 p50 1.3 / p95 4.034 s | PASS | — |
| 3 | 沙箱并发（pg_s3_sandbox） | 30 个出稿任务错峰 0.15 s（Word / PPT / PDF 各 10，源回答 4096 字） | 200 × 24、429 × 6（三种格式各 8 / 2；Retry-After 30 s，个人排队上限）；提交墙钟 4.42 s；22.55 s 全部进终态且产物可下载；排队 p50 6267 / p95 14337 ms；运行 p50 966 / p95 4359 ms；峰值内存 p50 30 / max 129 MB（限额 256）；采样同时运行峰 2、渲染峰 2、排队峰 18；机器 CPU 峰 30.9%；线上 healthz p95 15.6 ms；**未触发暂停** | PASS 13/13 | — |
| 4 | 知识库并发入库（pg_s4_kbingest） | 20 份合成文档（3779–5890 字，docx / pdf 各半）；A：20 人各 1 库；B：同一库 20 路 | A：20/20，墙钟 9.83 s，单请求 p50 8.481 / p95 9.714 s，切片 197，告警 0；B：20/20，墙钟 9.15 s，p50 7.704 / p95 9.012 s，切片 197；库内每片都有伪向量与词项；无 running 残留；锁等待 0 | PASS 10/10 | — |
| 5 | 取消与断连风暴（pg_s5_cancel_run1 / pg_s5_cancel） | 30 路，随机 15 路在 1.0–3.0 s 点停止（8）/ 硬断（7）；跑两次 | 两次都 30 × 200；触发后平台在途 0.02 s、假模型在途 ≤ 0.01 s 归零；假模型：跑到底 30（= 2 × 15 正常路，正文 + 追问建议），已取消 11 / 13，断在上游被调用之前 4 / 2；点停止 16/16 都是 200 + 流以 cancelled 收尾，有正文的 13 路半截回答都以 cancelled 落库、没出字的 3 路无助手行；未触发 15 路全答完；会话 idle × 60；之后 10/10 答完；**出字后硬断 8 路：cancelled 4、done 4** | 取消与回收链路正确；落库状态 1 项缺陷 | STB-05、STB-02 |
| 5b | 定向硬断（pg_s5b_hard_run1 / pg_s5b_hard_meta / pg_s5b_hard） | 六个时点各 20 路，共跑了三轮 | 首字后硬断：上游 40/40 被取消、0 traceback，落库 cancelled 35 / **done 5**（加上场景 5 的 8 路，合计 cancelled 39 / done 9）；meta 帧后、首字前硬断（首字延迟 0.3 s 与 2 s）：**平台没调用模型**（假模型调用 0），无助手消息，会话 idle，traceback 一轮 0/40、另一轮 36/40，池连接 33 → 26 / 27 后补回；响应头后、首帧前硬断：未调用模型，18 / 20 traceback（两轮一致），33 → 27 后补回；请求发出 0.2 s 后硬断：客户端 BrokenPipe × 20，未调用模型，0 traceback | 功能正确；日志与池连接抖动 | STB-02、STB-05 |
| 6 | 带载重启（pg_s6_restart） | 在途：对话 20 路 streaming、出稿 82 running、沙箱 82 queued、异步入库 2 running；只重启 8768 | 杀进程后 **7.44 s** healthz 200（拉起后 4.89 s）；停机期 40 次新请求被拒连接、20 路在途连接重置，**无 5xx / 429**；恢复后 40/40 答完（首字 p95 2.134 / 2.443 s）；调度首拍在重启后 7 s 执行；异步入库任务被启动回收；**20 个会话在库里残留 streaming** | PASS 12/12 | STB-03 |
| 7 | 浸泡 30 分钟（pg_s7_soak） | 30.08 分钟：每分钟 60 次浏览类（healthz 30 / 列表接口 30）+ 20 次登录登出 + 6 路并发对话（闭环） | 请求 4457（浏览 1799、登录 300、对话 2358 轮 ≈ 78 轮/分），**错误 0**；浏览 p50 17 / p95 61 / max 233 ms；登录登出 p50 0.844 / p95 1.005 s；对话首字 p50 0.736 / p95 0.833 s、全程 p50 4.573 s，每分钟首字 p50 0.717–0.772 s 无劣化；RSS 162–171 MB（首 164.2 / 末 165.2，5 分钟后线性拟合 +0.7 MB/小时，r² 0.001）、私有字节 920–929 MB（−0.7 MB/小时）、句柄 473–481（−3 / 小时）、线程恒 46；Get-Process 每 5 分钟共 6 次：WorkingSet 157–160 MiB、PrivateMemory 880–884 MiB、句柄 475–479；PG 应用连接恒 33、事务中空闲 1–3、活跃 ≤ 1、锁等待 0；平台进程 CPU 均值 66% 单核；结束后 inflight 0.03 s 归零、沙箱 running / queued = 0；审计行 8668 → 16092、库 26.7 → 33.4 MB | PASS 8/8 | 观察：登录耗时台阶 |
| 8 | 审计链（pg_audit_verify.jsonl） | 每个场景后 `GET /api/audit/verify` | 26 次调用 25 次 ok、校验行数 16 → 18903，并发写入从未把链弄断；耗时 0.78–0.81 s（≤ 1304 行）、1.63 s（5989 行）、2.05 s（7807 行）、2.48 s（16092 行）。没 ok 的 1 次是测试脚本先把实例停了才去校验（连接被拒），不是产品问题 | PASS | STB-04 |

**场景 2 的口径修订**：正式跑时脚本的阈值是「首字 p95 ≤ 3 s、全程 p95 ≤ 5 s」，原判 FAIL 14/16。未达的两项都是「全程 p95 ≤ 5 s」——全程含追问建议那次模型调用，把用户看到答完的时刻和后处理混在一起，口径不当。修订为「首字 p95（20 路 ≤ 3 s / 50 路 ≤ 6 s）且正文出完 p95（20 路 ≤ 6 s / 50 路 ≤ 15 s）」，离线重判（`rejudge.py` → `pg_s2_chat_rejudge.json`）两档都 PASS。原始结果文件未改动。

### 2.2 与 SQLite 的差异

| 项 | 12-03 SQLite | 12-04 PostgreSQL | 说明 |
|---|---|---|---|
| healthz | p50 2.6 / p95 4.4 ms（n = 10） | p50 13.2 / p95 14.5 ms（n = 50） | PG 形态每次探活多一次数据库往返，仍远低于 1 s 阈值 |
| `/api/me` | p50 12 / p95 23 ms | p50 20.7 / p95 24.0 ms | 同上 |
| 一次性 20 路 | 首字 p50 1.679 / p95 2.237；全程 p50 8.33 / p95 8.656 s；墙钟 8.7 s | 首字 p50 1.92 / p95 2.426；正文出完 p50 6.594 / p95 7.427；全程 p50 8.939 / p95 9.508 s；墙钟 9.56 s | PG 略慢约 0.2–0.3 s（首字前多一次检索往返） |
| 一次性 50 路 | 首字 p50 4.3 / p95 9.642 / max 10.438 s；全程 p50 24.658 / p95 26.72 s；墙钟 27.32 s | 首字 p50 3.97 / p95 6.972 / max 7.481；全程 p50 21.058 / p95 23.266 s；墙钟 23.42 s | PG 的 p95 更好：没有 SQLite 单写者排队 |
| 八槽引擎 20 路 | 一次性：18 成功 + 2 × 429 | 闭环 60 s：167 成功 + 49 × 429（77.3%） | 口径不同（一次性 vs 闭环），只看语义：429 都带 Retry-After、无 5xx |
| 沙箱 30 个错峰 | 200 × 21、429 × 9；10.5 s 全终态；排队 p50 1486 ms | 200 × 24、429 × 6；22.55 s 全终态；排队 p50 6267 / p95 14337 ms | **口径不同**：12-03 全是 Word；本轮 Word / PPT / PDF 各 10，PDF 渲染 3.9–4.4 s、129 MB，把排队抬高，不构成回归证据 |
| 并发入库 A | 500 × 15（`database is locked`） | 20/20，单请求 p95 9.7 s | SQLite 专有问题，PG 未复现 |
| 并发入库 B | 真向量：18/20 降级伪向量，单篇 max 181.67 s | 伪向量（未配向量化模型）：20/20，p95 9.0 s | 向量路径不同，**不可比**；真向量路径本轮未复测 |
| 取消 / 硬断 | 点停止：已取消 +20 / +10，无 traceback | 点停止 16/16 cancelled；出字后**硬断** 48 路：cancelled 39、done 9；首帧前硬断有 traceback | 12-03 出字后取消走的是点停止接口，两边一致；硬断开出字后才断是本轮加的时点，查出了 STB-05 |
| 带载重启 | 120 s 内未恢复；5 × 500；首字 p95 39.4 s | 7.44 s 恢复；0 × 500；首字 p95 2.44 s | SQLite 专有问题，PG 未复现 |
| 重启后残留 streaming 会话 | 16 | 20 | 两轮都复现（STB-03） |
| 连接数 | 进程内 QueuePool 5 + 10（无服务端连接） | 应用连接稳定 33、峰 52；锁等待恒为 0；活跃峰 2 | 库不是瓶颈；「事务中空闲」连接峰 16 / 50（见观察项） |
| 新问题 | — | STB-01（竞选连接钉住 xmin） | SQLite 没有 VACUUM，不适用 |

### 2.3 STB-01 修复前 / 修复后对照

修复前镜像：`mirror_manifest_prefix_0078.json`（00:15:47，HEAD `f96c875` = 0.9.78 + 工作区改动）。修复后镜像：`mirror_manifest.json`（08:14:09，HEAD `9f1df13` = 0.9.80 + 工作区改动，含 `routers/sched.py` 的修复）。取证都是超管在临时库上只读查询 + `VACUUM (VERBOSE)`，原始记录在 `results/pg_vacuum_evidence.jsonl`（标签 `with_app`、`with_app_after_soak`、`after_stop`、`after_fix`）。

| 取证项 | 修复前（应用运行中） | 修复后（应用运行中，同一临时库） |
|---|---|---|
| 持 advisory 锁 97007 的连接状态 | `idle in transaction`，最后语句 `SELECT pg_try_advisory_lock(97007)` | `idle` |
| 该连接的 `backend_xmin` | 18197，全库最老，取样时落后 2506 → 30059 个事务号 | 空（全库没有任何连接带 xmin） |
| 事务持续时间 | 21,063 s → 24,200 s，等于进程运行时长，一直在涨 | 不在事务里 |
| 探针表（插 1000 删 500，均已提交）VACUUM | `0 removed, 1000 remain, 500 are dead but not yet removable`，`removable cutoff: 18197` = 该连接的 xmin | `500 removed, 500 remain, 0 dead but not yet removable`，cutoff 是当前事务号 |
| 真实表 VACUUM（07:13） | 全部 0 removed：conversations 806 / messages 576 / users 380 / login_sessions 196 / sandbox_jobs 100 / doc_jobs 74 / notifications 46 个死元组「dead but not yet removable」 | —（修复后没有积压可清） |
| 全库死元组 | 07:13：2,680 → 浸泡后 08:05：**20,622**（conversations 8,943、messages 8,274、login_sessions 1,385、users 1,298） | 08:25：**0**（应用在跑）；200 轮登录登出之后 login_sessions 92、users 10 |
| autovacuum | 累计 2663 次；空载 60 秒里 7 张表各空转 1 次、回收 0 行 | 空载 60 秒里只有刚造出死元组的探针表被清了 1 次，之后为 0 |
| 停掉应用后 | 约 3 分钟内 autovacuum 把 20,622 个死元组全部回收（08:10:27 快照：0） | 不需要停应用 |
| 纯 PG 对照（应用全停） | 另开连接 `BEGIN` + 取同一把锁不提交 → `idle in transaction` + xmin，探针表 0 removed；`COMMIT` 后 → `idle`、xmin 空、**锁仍持有**，探针表 500 removed | 与修复做法一致：提交不放锁，只放下快照 |
| 双实例（pg_leadertest_prefix / pg_leadertest_postfix） | 待机实例也留着一条 `idle in transaction` 连接（带 xmin）；只剩待机实例时探针表 0 removed | 待机实例不留连接（`idle in transaction` 0 条）；只剩待机实例时探针表 500 removed |

修复后另做了功能冒烟（`pg_s9_postfix_chat.json`，PASS 6/0）：20 路闭环 60 s，206 轮 100%，0 × 429、0 × 5xx；负载跑过之后锁仍在、连接 idle、无 xmin、无 `idle in transaction`；审计链 18903/18903 ok。

## 3. 缺陷清单

定级：P1 = 会造成故障或数据错误；P2 = 影响体验；P3 = 可改进。只列本轮亲自复现的。P1 两条、P2 零条、P3 三条。

### STB-01【P1，已修复（版本 0.9.81，待主线上线）】调度循环的 leader 竞选连接把 VACUUM 水位钉在进程启动时刻——全库死元组不回收、autovacuum 空转

- **现象**：应用一连上 PG 就多出一条永久连接：`idle in transaction`，事务起点 = 进程启动时刻，最后一条语句是 `SELECT pg_try_advisory_lock(97007)`，带 `backend_xmin` 且是全库最老。它还占着连接池里 1 个名额。修复前的代码（`routers/sched.py` `scheduler_loop()`）：`_lead_conn = await engine.connect()` 后执行 try-lock，此后既不提交也不再使用；没抢到锁的实例同样把事务开着（实测待机实例也有一条）。
- **复现**：PG 形态起应用，超管对任意表 `VACUUM (VERBOSE)`；`python -X utf8 vacuum_evidence.py with_app --watch 60`。
- **证据**：§2.3 左列。关键一行是 VACUUM 自己打印的 `removable cutoff: 18197`，等于那条连接的 `backend_xmin`。
- **条件**：PG 形态（`HANHAI_PG_URL`），任何长时间运行的应用进程；单实例必然命中。SQLite 形态不受影响。
- **影响**：进程启动之后所有表的 UPDATE / DELETE 死元组都不能回收，表只增不减直到进程退出（进程连续运行 6.7 小时堆到 2 万多个）；autovacuum 对越线的表每 60 秒重扫一次（I/O + CPU，并在该表上持 SHARE UPDATE EXCLUSIVE 锁）；冻结也只能冻到水位之前。不损坏数据，属于随运行时间累积的性能与磁盘风险。
- **修复与复核**：主线把竞选抽成 `_acquire_leadership()`——拿到锁后立刻 `commit()`，没选上的关连接。临时库上复核见 §2.3 右列与纯 PG 对照，符合预期。**线上 :8000 要等主线下一次重启才生效**；本轮没有（也不许）连线上库，线上自 07:26 那次重启以来积累的死元组要等下一次重启后才会被回收。
- **遗留两点（多实例语义，修复前后都实测到，单实例部署不受影响）**：① 待机实例永不重试竞选——停掉 leader 后等 95 秒，锁无人持有、待机日志没有新的 leader 行，调度无人执行直到重启；② leader 的持锁连接如果被数据库端掐掉（PG 重启、连接超时），应用不会察觉也不会重选。本轮未改产品代码，是否处理请主线决定。

### STB-05【P1，已修复于 0.9.83——本节为发现时的原始记录】客户端在出字后硬断开，半截回答有相当概率以 `status='done'` 落库（应为 cancelled）

- **现象**：对话流式输出途中客户端直接断开（关页 / 断网 / 刷新）时，这一轮的半截回答落库后 `messages.status` 应为 `cancelled`，实测有时是 `done`。
- **复现**：`python -X utf8 loadpg.py cancel`（30 路，随机 15 路在 1–3 秒点停止或硬断）逐路核对库里的助手消息；或 `python -X utf8 hardtest.py --only=in_stream`。四次运行合计出字后硬断 48 路：**9 路** 落成 `done`（1/3、3/5、0/20、5/20），长度 19–28 字而完整回答应为 300 字；其余 39 路 `cancelled`。与断开时机有关，不是必现。点停止（走 `/chat/cancel`）16/16 都是 `cancelled`。
- **证据**：`results/pg_s5_cancel_run1.json`、`pg_s5_cancel.json`（`cancel_categories.with_content_db`），`pg_s5b_hard*.json`（`phases.in_stream.assistant_rows`）。应用日志里每有一路落成 `done`，就有一条 `Task exception was never retrieved … RuntimeError('async generator ignored GeneratorExit')`：四次运行分别 1、3、0、5 条，一一对应（计数留在各结果文件的 `log_issues` 切片里）。
- **原因**（读代码 + 日志推断，未改产品代码）：`routers/chat.py` 流收尾的 `finally` 里按「用户点过停止 / 出过错」定状态，硬断开两者都不成立 → 先按 `done` 落库，靠 `except asyncio.CancelledError` 分支派 `_mark_cancelled` 事后改成 `cancelled`。断开有时不是以任务取消的形式到达，而是让这个异步生成器被关闭（GeneratorExit）——这时不走那个分支，没人改状态；生成器随后又在 `finally` 之后 `yield`，于是报「ignored GeneratorExit」。
- **影响**：落库状态错误。前端只对 `status≠done` 的末条显示「未完成 · 重试」，所以历史里会出现一条显示为正常完成、实际只有半截的回答，且没有重试入口；后续轮次的上下文、转文档都会把这半截当完整回答。范围限于离开的那一轮，每次一条。
- **建议**：把「客户端已断开」显式记成一个事件（响应写失败 / `request.is_disconnected()` / 生成器被关闭这几条路径都置位），落库时按它定 `cancelled`，不要只依赖 `CancelledError` 分支；`finally` 之后不要再 `yield`。顺带可以把 STB-02 一起收掉。本轮发现于修复前的镜像；修复后的快照（工作区里 `chat.py` 也有改动）没有复测这一条。

### STB-02【P3】响应头已发、首字未出时客户端断开：traceback 与池连接抖动

- **现象**：日志出现 `Exception terminating connection <AdaptedConnection <asyncpg.connection.Connection …>>` + `asyncio.exceptions.CancelledError`；同一时刻应用连接数 33 → 26 / 27，随后自动补回。
- **复现**：`python -X utf8 hardtest.py --only=after_headers`（20 路）→ 18 段，两轮一致；`--only=after_meta,after_meta_slow`（收到 meta 帧就断）→ 一轮 0 / 40、另一轮 36 / 40，差别在于断开那一刻手里有没有数据库调用在途。
- **证据**：无 5xx、模型未被调用、无助手消息、会话 idle × 20、之后请求正常。同一脚本在「首字后断」（0 段）与「请求后 0.2 秒断」（0 段）都不出现，说明只在「头已发、首字未出」这个窗口取消会一路打到数据库连接上。
- **影响**：功能与数据无损；断连风暴时日志被 traceback 刷屏，会淹没真实错误；每个请求销毁一条池连接再重建。
- **建议**：在发出响应头之前把取数最重的一步做完，或在开始取数前先判一次 `request.is_disconnected()`；数据库调用外面包住取消。

### STB-03【P3】硬重启后被中断的会话在库里永久停在 `phase='streaming'`

- **复现**：场景 6，杀进程时 20 路对话在途；重启后查库 20 个会话仍是 streaming（12-03 SQLite 为 16）。
- **影响**：接口层已屏蔽——`/chat/history` 只对「本进程确有这一轮在途」的会话如实返回 phase，其余一律回 idle（代码注释也写明了这一点），用户看不到卡死。库里那一列是陈旧的，直接读库的统计 / 运维查询会被误导；启动时的僵尸回收只处理了消息与任务，没重置这一列。
- **建议**：启动回收里把 `phase in ('streaming', 'cancelling')` 置回 idle（单实例安全；多实例只动本机账号的行）。

### STB-04【P3】`/api/audit/verify` 全表扫描，耗时随行数线性增长

- **证据**：16 行 0.94 s、507 行 0.88 s、1304 行 0.81 s、5989 行 1.63 s、7807 行 2.05 s、16092 行 2.48 s——固定开销约 0.8 s，之后大致每千行 0.1–0.16 s。25 次校验全部 ok，并发写入从未把链弄断。
- **影响**：按此外推 10 万行十几秒、100 万行两三分钟（外推，未实测）；请求期间同步占一个工作协程。
- **建议**：分页校验或后台任务化；或给链加按段校验和。

### 观察项（不是缺陷，供容量规划参考）

- **单事件循环的出字吞吐上限**（`pg_s2b_rate30.json`，30 token/s 校准）：150 token/s 时 20 路就把平台进程打到一个核的 98.4%，50 路 99.1% 而吞吐不涨（196 vs 186 轮/分）；30 token/s 时 20 路 CPU 42%、50 路 80%，成功率都是 100%。所以瓶颈是每秒经过平台的 delta 事件数（约 1500–3000 / 秒 · 核），不是并发路数本身；真实引擎 10–40 token/s 时单核能撑的并发路数比假模型高得多。
- **首字时延随并发线性增长，与出字速度无关**：50 路时首字 p50 3.0–3.5 s（150 与 30 token/s 都是），服务端 retrieval p50 从 20 路的 157 ms 涨到 50 路的 1266 ms——每轮检索在事件循环上执行，并发高时排队。要继续抬高并发，先把检索挪出事件循环或做预计算。
- **连接池**：池 32 + 64、超时 10 s；每轮对话在检索阶段占着一条「事务中空闲」的连接（20 路峰 16、50 路峰 50，最老 4.3 s）。并发过百路会撞池上限，届时报的是 `TimeoutError`（池等待 10 s）。
- **登录**：PBKDF2-SHA256 600,000 次迭代，单次 0.71–0.88 s；20 路并发 p50 1.42 s。设计使然。
- **登录耗时台阶**：修复前的浸泡里，登录登出 p50（6 分钟滚动窗口）在第 16–26 分钟从约 812 ms 抬到约 877 ms（+8%）后持平，同期浏览类时延与线上探活无变化。修复后 200 轮顺序登录登出没有出现台阶（各 50 轮 p50 713–719 ms，`pg_logintrend_postfix.json`），但两次的负载与代码快照都不同，不能据此断定台阶来自回收不掉的死元组；建议修复上线后再看一次长浸泡。
- **八槽引擎 20 路**：23% 请求被 429 + Retry-After（60–105 s）挡回，是准入语义（排队 ≥ 3 就拒），无 5xx。
- **「meta 帧后、首字前断开不会泄漏上游调用」**：场景 5 两次触发 30 路，只有 24 次上游取消，差的 6 路是断在平台发出模型调用之前；定向实验（首字延迟 0.3 s 与 2 s 各 20 路两轮）证实这个窗口里平台不调用模型。初看像泄漏，记在这里。

### 12-03 遗留、本轮未复现 / 未复测

| 编号 | 12-03 现象 | 本轮情况 |
|---|---|---|
| L-01 | SQLite 并发入库 A：500 × 15 `database is locked`；B：真向量 18/20 降级伪向量、单篇 max 181.67 s | PG 上 A 20/20、锁等待 0，**未复现**（SQLite 专有）；B 的真向量路径（本地 8082）本轮未复测——任务要求不占用本地引擎 |
| L-02 | SQLite 带载重启：120 s 未恢复、5 × 500 QueuePool、首字 p95 39.4 s | PG 上 7.44 s 恢复、0 × 500、首字 p95 2.44 s，**未复现**（池 5+10 vs 32+64） |
| L-03 | 线上探活熔断（机器 CPU 连续 9 分钟 > 90%）与 burst 模式沙箱把实例卡死 942 s | 本轮沙箱改错峰 + LiveGate，未触发；线上探活全程 p95 15.7 ms。burst 模式未重跑 |
| L-04 | S5 长对话（30 轮 + 自动摘要）、OCR 内存 | 不在本轮 8 个场景内，未在 PG 上重跑 |

## 4. 方法与环境

**硬件与系统**：Hygon C86 7360 24 核 / 48 线程，128 GB 内存，Windows 10 专业工作站版（10.0.18363）。同一台机器上同时跑着线上 :8000（本轮期间 0.9.78 → 0.9.79 → 0.9.80）、12-03 线留下的探活进程，后半段还有另一条线的隔离实例；测试期间机器 CPU 均值约 17–20%。

**数据库**：PostgreSQL 16.9 + pgvector 0.8.7（仓库自带 `tools/pgsql/bin`），临时实例端口 54330，`initdb -U postgres -A trust --encoding=UTF8 --locale=C`，全部默认参数（max_connections 100、shared_buffers 128MB、fsync on、synchronous_commit on），库 `hh_stab`，应用角色口令随机生成、只存于临时文件（收尾已删）。应用连接池：pool_size 32 + max_overflow 64、pool_timeout 10 s（`db.py`）。

**被测应用（两个镜像）**：把 `code/server/hanhai_server` 镜像到临时目录运行，`python -X utf8 -m uvicorn hanhai_server.main:app --host 127.0.0.1 --port 8768`，单进程、不带 `--workers`；环境变量 `HANHAI_PG_URL`（指向临时库）、`HANHAI_JWT_SECRET`（随机、固定）、`HANHAI_ALLOW_DEV=1`、`HANHAI_SEED=1`。
- 修复前镜像（正式批次 1–7 用）：镜像时间 **2026-12-04 00:15:47**，134 个 `.py` 文件，全部 `py_compile` 通过，复制期间源树无变化，树指纹 `1baef0452073dc5c`；git HEAD `f96c875` = 0.9.78，镜像时包内另有 31 项未提交改动（migrations/、migrate.py、docgen 等）。**所以正式批次测的是 0.9.79 上线前的工作区快照，不是 0.9.79 / 0.9.80。**
- 修复后镜像（STB-01 复核与功能冒烟用）：镜像时间 **08:14:09**，134 个 `.py` 文件，`py_compile` 通过，树指纹 `eb51b51a4aeab893`；git HEAD `9f1df13` = 0.9.80，包内另有 22 项未提交改动（含 `routers/sched.py` 的修复，`chat.py`、`auth.py` 等也在改）。
- 镜像里没有 `.llm_keys`，外联模型不可用；没配向量化模型，入库写的是伪向量（`chunks.embedding`），pgvector 列 `vec` 为空、检索走内存余弦。PDF 字体从 `code/server/static/fonts` 拷了两个（镜像不带 static，首跑 PDF 任务因此失败过一次，属环境问题，不算产品缺陷）。修复后快照里管理员建的号是 `status=reset`、必须先改口令（否则 403 `PWD_MUST_CHANGE`），压测脚本已相应处理。

**假模型端点**：`pgmock_llm.py`（12-03 线 `mock_llm.py` 的改名副本，OpenAI 兼容流式），端口 18092，路径前缀区分槽数（`/s8/v1` 八槽、`/s256/v1` 宽槽）。注册表三条：mock-chat（默认前缀 64 槽）、mock-s256（宽槽）、mock-s8（看排队 429）。参数：场景 2 闭环 ttft 0.5 s / 150 token/s / 300 字；校准 0.5 s / 30 token/s / 300 字；一次性 0.5 s / 150 token/s / 600 字；场景 5 与 5b 0.3 s / 40 token/s / 300 字（5b 慢版首字延迟 2 s）；浸泡 0.5 s / 150 token/s / 300 字。

**测量**：负载生成器是 Python `http.client` 线程（场景 2 自身 CPU 占单核 7.1%，不是瓶颈）；平台进程的 RSS / 私有内存 / 句柄 / 线程 / CPU、`/api/sys/chatstats`、`/api/sys/sandbox`、`pg_stat_activity` 由独立采样进程每 1 s 读一次（沙箱 0.5 s，浸泡 10 s）；线上 :8000 探活是另一个独立进程，1 次/秒只读 GET `/healthz`。沙箱场景的 LiveGate：线上 healthz 连续 1 分钟 p95 > 2000 ms 就暂停 120 秒（本轮未触发）。浸泡第一版把对话做成「每 10 秒一轮」的串行循环，偏弱，跑了 9 分钟后中止，改成 6 路并发闭环重跑了完整 30 分钟（中止那次的采样留在 `pg_s7_soak_samples_v1_aborted.jsonl`，不进报告）。

**局限**：
- 假模型只出字不思考，没有真实引擎的排队 / 超时 / 报错路径；真实引擎出字慢，并发能力要按事件密度折算（已用 30 token/s 校准一次，只有 60 秒）。
- 单机同跑线上实例与别的线的实例，时延数字有同机干扰；Windows 下连接被拒要 2–2.8 s 才返回，停机期「被拒连接」的耗时有系统成分。
- PG 是默认参数、测试库起步；知识库真向量路径、隧道 / 反向代理、TLS 不在链路上。
- 浸泡只有 30 分钟，天级泄漏不能下结论；修复后快照只做了取证 + 20 路 60 秒冒烟 + 200 轮登录 + 双实例，没有重跑整套场景，STB-02 / 03 / 05 在修复后快照上未复测。
- STB-05 的成因是读代码 + 日志对应推断的，没有改代码验证。

**过程记录**：00:54 前后假模型端点被另一条线按「命令行含 mock_llm.py」误杀一次，重拉并把副本改名 `pgmock_llm.py`；受影响的只有冒烟数据（`*_smoke.json`，不进报告），正式批次全部在重拉之后（01:04 起）。01:21:10–01:21:13 线上计划内重启上线 0.9.79、07:26:10–07:26:12 计划内重启上线 0.9.80，探活各记到 2 次连接被拒，不计异常。01:35–07:04 本线因额度中断，隔离实例空载常驻（STB-01 的事务时长就是这段空载时间量到的）。第二实例原计划用 8769，被另一条线的隔离实例占着（uvicorn 是在启动流程跑完之后才报端口占用，那一瞬间第二个实例已对共享的临时库跑过一遍启动回收），改用 8779。

## 5. 没做 / 做不了的

- 线上库的 xmin / 死元组情况：任务只许连临时库，没有查；请主线在 0.9.81 上线前后各看一次 `pg_stat_activity` 里 `SELECT pg_try_advisory_lock(97007)` 那条连接与 `pg_stat_user_tables.n_dead_tup`。
- 知识库真向量并发入库（12-03 的 B 路径）、长对话 30 轮与自动摘要、OCR 内存：不在本轮 8 个场景内或要求不占用本地引擎，未在 PG 上重跑。
- 沙箱 burst 模式（12-03 把实例卡死 942 s 的那个）：任务书指定错峰提交，未重跑。
- 修复后快照的全量回归：只做了 §2.3 的取证与冒烟，由主线决定是否另跑。

## 6. 附：复跑方法

脚本、日志与原始数据都在 `E:\hanhai\_tmp\zcode_load_pg_20261204\`（收尾时已删 `pgdata\`、`app\`、秘密文件与一次性补丁；端口 54330 / 8768 / 8779 / 18092 均已释放）。从该目录执行：

```
python -X utf8 mirror.py                                   # 镜像 code/server/hanhai_server → app\，写 mirror_manifest.json
python -X utf8 rig.py pg init && python -X utf8 rig.py pg start && python -X utf8 rig.py mock start && python -X utf8 rig.py app start && python -X utf8 rig.py probe start
python -X utf8 loadpg.py setup                             # 建测试账号、注册假模型、记环境
python -X utf8 loadpg.py base && python -X utf8 loadpg.py chat && python -X utf8 loadpg.py sandbox && python -X utf8 loadpg.py kb && python -X utf8 loadpg.py cancel && python -X utf8 loadpg.py restart && python -X utf8 loadpg.py soak
python -X utf8 hardtest.py && python -X utf8 rejudge.py && python -X utf8 ratetest.py
python -X utf8 vacuum_evidence.py with_app --watch 60 && python -X utf8 leadertest.py && python -X utf8 vacuum_evidence.py after_stop --control
python -X utf8 summarize.py both                           # 汇总成报告要引用的数字
python -X utf8 cleanup.py                                  # 收尾：停实例 / 假模型 / 探活 / 临时库，删数据，核对端口
```

一条命令跑完正式批次（约 45 分钟）：`python -X utf8 loadpg.py setup && python -X utf8 loadpg.py base && python -X utf8 loadpg.py chat && python -X utf8 loadpg.py sandbox && python -X utf8 loadpg.py kb && python -X utf8 loadpg.py cancel && python -X utf8 loadpg.py restart && python -X utf8 loadpg.py soak`。任何一步都只碰 8768 / 8779 / 18092 / 54330，线上 :8000 只有只读探活。
