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

## 目录约定（bind mount，`/opt/hanhai/`）

```
/opt/hanhai/
  .env            # JWT/PG 密钥（install.sh 生成，600；不含 ALLOW_EXTERNAL）
  pgdata/         # PG 数据
  uploads/        # 产物/附件
  secrets/        # .llm_keys 等（app 只读挂载）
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

## 脚本（L3）

| 脚本 | 用途 |
|---|---|
| `install.sh` | 离线安装：目录/.env/镜像 load/compose up/健康检查 |
| `register-models.sh <sys> <pwd>` | L5 模型注册表初始化（容器服务名端点，30B 默认档） |
| `update.sh` | 载入新镜像 → 重建 → 健康 |
| `backup.sh` | pg_dump + uploads tar（cron 0 2 * * *） |
| `health.sh` | 一屏体检（容器态/引擎/磁盘） |
| `install-baremetal.sh` | 裸机备选（venv+systemd，非 Docker 环境） |
| `pack-weights.ps1` | L9 权重离线包组装+tar+sha256（开发机跑，见上布局） |

## 构建（交付打包机，L4）

- 镜像构建需可拉基础镜像的构建机（VM :2222）；`docker/Dockerfile.engines` 与 `Dockerfile.sd`
  的 `bin/` 二进制由 pack-offline 在构建机预编译后 COPY（镜像内不联网编译）。
- 镜像导出：`docker save hanhai-front hanhai-app hanhai-engines hanhai-sd | gzip > images/all.tar`
- 离线包结构：`docker-compose.yml + images/*.tar + 本组脚本 + weights/`（tar 后交付）。

## 已知后续（L6-L12）

- L6 B1/M7 多实例锁（当前单 app 容器不受影响）
- L7 Redis 接入（cache 容器已起，应用侧待 P5）
- L8 限流 DB 化 / L10 VM compose 全链路回归 / L11 白皮书口径修订 / L12 手册四册
