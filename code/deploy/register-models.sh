#!/usr/bin/env bash
# L5：模型注册表初始化——容器服务名端点一次性注册（v3 阶段二）
# 用法：bash register-models.sh <sys用户名> <密码>
set -euo pipefail
BASE="${BASE:-http://127.0.0.1:8000}"
USER="${1:?用法: register-models.sh <sys用户名> <密码>}"
PASS="${2:?缺少密码}"

TOKEN=$(curl -sf -X POST "$BASE/api/auth/login" \
  -H 'Content-Type: application/json' \
  -d "{\"username\":\"$USER\",\"password\":\"$PASS\"}" | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
[ -n "$TOKEN" ] || { echo "登录失败（检查账号密码）"; exit 1; }

# 六端点（容器内网服务名；30B 为默认档——D96 口径 B 择优）
curl -sf -X POST "$BASE/api/llm/config" -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{
  "base_url": "http://eng-chat:8080/v1",
  "models": [
    {"name": "qwen3-4b", "type": "chat", "enabled": true, "is_default": false,
     "note": "快档（容器 eng-chat；D106 标 strong：快档插件化，3-7s 工具调用）", "base_url": "http://eng-chat:8080/v1",
     "fallback": "qwen3-30b-a3b", "tier": "strong"},
    {"name": "qwen3-30b-a3b", "type": "chat", "enabled": true, "is_default": true,
     "note": "质量档·默认（容器 eng-quality；D105 标 strong：松绑+托管工具轮，智能体形态）",
     "base_url": "http://eng-quality:8080/v1",
     "fallback": "qwen3-4b", "tier": "strong"},
    {"name": "qwen3-emb-0.6b", "type": "embedding", "enabled": true,
     "note": "向量化（容器 eng-embed）", "base_url": "http://eng-embed:8080/v1"},
    {"name": "bge-reranker-v2-m3", "type": "rerank", "enabled": true,
     "note": "重排（容器 eng-rerank）", "base_url": "http://eng-rerank:8080/v1"},
    {"name": "qwen3-vl-8b", "type": "vision", "enabled": true,
     "note": "视觉理解（容器 eng-vision，mmproj；D101 主力）", "base_url": "http://eng-vision:8080/v1"},
    {"name": "sd15", "type": "image_gen", "enabled": true,
     "note": "文生图（容器 sd，/v1/images/generations；模型名以 sd:1234/v1/models 为准）",
     "base_url": "http://sd:1234/v1"}
  ]}' && echo "注册完成（默认档=qwen3-30b-a3b；写审计）" || { echo "注册失败"; exit 1; }
