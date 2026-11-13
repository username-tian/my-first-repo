# 模型选型与算力配置指南（瀚海明微）

> 版本 2026-11-13 · D32 · 面向涉密内网本地化部署（离线、开源权重、许可合规）
> 结论先行：**200GB 档即可支撑 200 人机构的日常问答与公文场景；300GB 档起可上 235B 级旗舰；
> 400/500GB 档支撑长上下文（128K）+ 视觉/标书偏离表等重场景。** 检索质量的核心不是对话模型，
> 而是 embedding——任何档位都应优先保证向量模型上真模型（P1，替换演示伪向量）。

---

## 1. 结论速览

| 显存档位 | 典型硬件 | 对话模型（权重占用） | 向量/重排 | 上下文×并发 | 定位 |
|---|---|---|---|---|---|
| **≈200GB** | 4×48G 或 8×24G | GLM-4.5-Air-INT4（106B-A12B，~60GB）或 Qwen3-32B-FP8×2 实例（各 ~34GB） | Qwen3-Emb-4B（~8G）+ Rerank-4B | 32K × 30-60 路；8K × 60-100 路 | 200 人机构日常：问答/公文/技能/纪要 全够 |
| **≈300GB** | 4×80G | Qwen3-235B-A22B-INT4（~130GB，官方推荐 4×80G TP=4） | Emb-8B（~16G）+ Rerank-4B | 32K × 40-80 路 | 旗舰对话质量；标书偏离表、复杂公文强 |
| **≈400GB** | 8×48G / 4×96G | GLM-4.6-INT4（355B，~190GB）或 235B-AWQ 双实例 | Emb-8B + Rerank-4B + Qwen3-VL-8B（~18G） | 128K × 6-10 路；8K × 60-100 路 | 长文档分析（标书全本入上下文） |
| **≈500GB** | 8×64G | DeepSeek-V4-Flash-284B（FP8 ~284GB，MIT 许可）或 V4.1-Flash-INT4（~300GB） | Emb-8B + Rerank-4B + Qwen3-VL-32B-INT4（~70G） | 128K × 20-40 路 | 顶配：多路长上下文 + 视觉全家桶 |
| 降档 80G | 2×40G | Qwen3-32B-INT4（~18GB） | bge-m3（~2G，8K ctx） | 8K × 10-20 路 | 小单位可用，质量打折 |
| 降档 24G | 单卡 | Qwen3-14B-INT4（~9GB） | bge-m3 | 8K × 3-8 路 | 科室级演示 |
| 无 GPU | 纯 CPU（当前演示） | qwen2.5-1.5b-GGUF（~1GB） | 伪向量（演示） | 串行排队，首字 0.9-2s/路 | 仅功能演示（D30 实测） |

> 并发口径：200 人机构按 10-20% 峰值同时在问 ≈ **20-40 路在线问询**；对话平均上下文 RAG 场景
> 3-8K tokens（引用 4 条 × 500 字 + 历史）。表中并发为该口径下的余量估算，非压测极限。

## 2. 本系统对模型的需求清单（按 D21 九类目录）

| 类型 | 必要性 | 本系统怎么用 | 对模型的要求 |
|---|---|---|---|
| **chat 对话** | 必须 | 问答 SSE 流式 / 思考段（think 开关）/ 技能提示词 / 存为技能总结（skillify）/ 定时任务执行 | 流式输出；支持 reasoning_content 更佳（思考面板）；指令遵循 ≥32B 级才稳出偏离表 |
| **embedding 向量** | 必须（P1） | 入库切片向量化 + 检索排序（当前为演示伪向量，同义改写不命中——D27 实测 Recall 4/6~15/40） | 中文强、32K 输入、批量吞吐；**比对话模型更影响用户体验** |
| rerank 重排 | 建议 | 检索精排（P2） | 4B 级性价比最优 |
| parser 解析/OCR | 可选 | 扫描件 PDF / 图片入库（D29 已批方案 rapidocr；重方案 olmOCR/MinerU 走 VL 模型） | 版面理解；与 vision 模型可复用 |
| vision 视觉 | 可选 | 图转文（能力面板 P1 挂账） | Qwen3-VL 系列 |
| image_gen / video_gen / asr / tts | 涉密场景通常禁用 | 能力面板可开关 | 外联 API 禁止；本地部署另计显存 |

**已实测基线（本机，D30）**：静态/检索 200 并发 p95 2.5-3.8s；LLM 对话 20 并发 p95 12.4s（外联
glm-5.3-flash）；纯 CPU 1.5B 首字 0.9-2s 仅单路。**瓶颈在推理层与登录写路径，不在本平台框架**
（框架侧生产化清单见 D30：多 worker + PostgreSQL + 写路径降频）。

## 3. 显存怎么算（估算公式，选型自查用）

```
总显存 = 模型权重 + KV Cache + 框架/激活开销
权重   ≈ 参数量 × 精度字节   (FP16/BF16=2, FP8=1, INT4≈0.55 含缩放开销)
KV     ≈ 每路并发 上下文长度 × 每token KV × 精度字节
         （GQA/MoE 模型每 token KV 约 0.05-0.2MB：Qwen3-235B ≈0.19MB/tok，
           GLM-4.5-Air ≈0.09MB/tok——以模型卡为准，此处为数量级估算）
开销   ≈ 每实例 6-10GB（CUDA graph、激活、通信缓冲）
并发路数 ≈ (总显存 − 权重 − 开销) ÷ (上下文 × 每token KV)
```

例：300GB 档跑 Qwen3-235B-INT4：130(权重)+10(开销) → KV 预算 ~160GB；8K 上下文×0.19MB ≈1.5GB/路
→ 理论 100 路，取工程折减 **40-80 路**（连续批处理、超发、碎片）。

## 4. 分档详表

### 200GB 档（4×48G，如 L20/DCU-Z100L；或 8×24G）
- **对话**：`GLM-4.5-Air-AWQ`（106B 总参/12B 激活 MoE，权重 ~60GB，支持推理思考段）——
  本档首选：质量接近大模型、激活小、TTFT 快；vLLM/SGLang TP=4。
  备选 `Qwen3-32B-FP8` 双实例（分流 + 容错，权重各 ~34GB）。
- **向量**：`Qwen3-Embedding-4B`（~8GB，32K 输入；4B 与 8B 检索质量几乎同档，是甜点）。
- **重排**：`Qwen3-Reranker-4B` 或 `bge-reranker-v2-m3`（2GB）。
- 余量 ~110GB 全给 KV：**8K 上下文 60-100 路 / 32K 上下文 30-60 路**。
- 匹配度：制度问答/公文起草/会议纪要/技能/存为技能/数据问答（NL2SQL 不走模型）全支持；
  思考面板 ✓（Air 有推理模式）；**标书偏离表基本可用**（复杂对照建议 300GB 档起）。

### 300GB 档（4×80G，如 A100/A800/DCU-K100）
- **对话**：`Qwen3-235B-A22B-INT4/AWQ`（权重 ~130GB；官方口径 4×80G TP=4 起步）。
- **向量+重排**：Qwen3-Emb-8B（~16GB，MTEB 中文首档）+ Rerank-4B。
- KV 预算 ~130GB：**8K × 40-80 路 / 32K × 15-25 路 / 128K × 4-6 路**。
- 匹配度：全部业务场景高质量；标书偏离表、跨库复杂检索稳。

### 400GB 档（8×48G=384G 或 4×96G）
- **对话**：`GLM-4.6-INT4`（355B，~190GB，200K 上下文）——长文档场景本档最优；
  或 `Qwen3-235B-AWQ` 双实例（主备/按库分流）。
- **附件视觉**：Qwen3-VL-8B（~18GB）可选。
- KV 预算 ~120-150GB：**128K × 6-10 路 / 8K × 60-100 路**。
- 匹配度：**标书全本（~1000 页 PDF 转文本 ~70 万字 ≈ 50 万 token 可分段）直入上下文**做偏离表；
  长会话多轮不截断。

### 500GB 档（8×64G=512G）
- **对话**：`DeepSeek-V4-Flash-284B`（FP8 权重 ~284GB，13B 激活，**MIT 许可**，涉密友好）
  或 `V4.1-Flash-552B-INT4`（~300GB）；备选 `Qwen3-235B-FP8`（~240GB）+ 富余 KV。
- **全家桶**：Emb-8B + Rerank-4B + `Qwen3-VL-32B-INT4`（~70GB，图转文/OCR 重方案）。
- 组合约 380-460GB，KV 余 50-130GB：**128K × 20-40 路**（MoE 激活小、长上下文吞吐好）。
- 匹配度：全场景顶配；1.6T 级 V4-Pro 超出本档，不考虑。

## 5. 与本系统功能的逐项匹配注意点

| 平台功能 | 模型侧要求 | 备注 |
|---|---|---|
| SSE 流式对话 | OpenAI 兼容 /chat/completions stream | vLLM/SGLang 原生支持；专属端点直填 base_url |
| 深度思考开关（D30） | 上游识别 `thinking:{enabled/disabled}` | vLLM 需 `--enable-reasoning --reasoning-parser deepseek_r1` 类参数把思考段从 content 分离 |
| 存为技能（D26） | 关思考 + 512 token | 小模型也能用；草稿质量随对话模型升级 |
| 标书检查偏离表 | ≥235B 级或 GLM-4.6，长上下文 | 1.5B-32B 会漏项/编造，需人工复核 |
| 检索真向量（P1） | bge-m3 / Qwen3-Emb + TEI 或 vLLM embeddings | 平台改造点：pseudo_vec → 真向量端点，全库重嵌入（reparse 通道已有） |
| 模型治理（D20/D21） | 9 类目录/按人名单/专属端点 | 已就绪：GPU 推理服务只需注册 base_url |
| 外联 API（glm 智谱） | 仅开发环境 | 涉密生产禁用（D24 口径） |

## 6. 选型与许可口径（涉密）

- 权重必须**可完全离线自托管**：MIT/Apache-2.0 优先（DeepSeek MIT、Qwen Apache-2.0、
  GLM-4.x MIT/商用友好、bge MIT）。
- 海光 DCU 部署（D7）：vLLM 有 DCU 适配版（DTK），选型同上，注意 INT4/FP8 算子在 DTK 的
  支持成熟度，验收时压测 TTFT/吞吐。
- 引擎建议：对话 vLLM（TP 跨卡）+ 向量 TEI（批量高吞吐）；每档预留 10-15% 显存给峰值。

## 7. 参考来源

- [Spheron：Qwen3 全系 GPU 配置](https://www.spheron.network/blog/deploy-qwen3-gpu-cloud)（235B INT4≈4×80G / FP8≈8×80G）
- [K8s Recipes：Qwen3-235B vLLM TP=4 部署](https://kubernetes.recipes/recipes/ai/deploy-qwen3-235b-moe-kubernetes)
- [HF：Qwen3-235B-A22B-FP8 官方卡](https://huggingface.co/Qwen/Qwen3-235B-A22B-FP8)
- [clore.ai / thundercompute：DeepSeek V4 开权与显存](https://docs.clore.ai/guides/language-models/deepseek-v4)、[本地部署](https://www.thundercompute.com/blog/deploy-deepseek-v4-locally)
- [z.ai：GLM-4.6 开权公告](https://z.ai/blog/glm-4.6)、[HF：GLM-4.5-Air 106B-A12B](https://huggingface.co/zai-org/GLM-4.5)
- [Qwen3-Embedding 官方博客](https://qwen.ai/blog?id=qwen3-embedding)、[T-Systems：bge-m3/Qwen3-Emb 规格对比](https://docs.llmhub.t-systems.net/models/embeddings)
- 本平台实测：D27（检索探针）、D30（并发压测）——见 docs/decisions.md
