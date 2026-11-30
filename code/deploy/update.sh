#!/usr/bin/env bash
# 版本更新（v3 阶段二 L3）：载入新镜像 → compose 重建 → 健康检查
# 用法：sudo bash update.sh（离线包解压目录内运行）
set -euo pipefail
HANHAI_HOME="${HANHAI_HOME:-/opt/hanhai}"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

for img in "$SRC_DIR"/images/*.tar; do
  [ -e "$img" ] || continue
  echo "load $(basename "$img")"
  docker load -i "$img"
done
cp "$SRC_DIR"/docker-compose.yml "$HANHAI_HOME/"
cd "$HANHAI_HOME" && docker compose up -d
echo "等待后端就绪…"
for i in $(seq 1 60); do
  sleep 2
  curl -sf http://127.0.0.1:8000/openapi.json >/dev/null 2>&1 && { echo "更新完成：$(curl -s http://127.0.0.1:8000/openapi.json | grep -o '"version":"[^"]*"')"; exit 0; }
done
echo "健康检查超时：docker compose logs -f app"; exit 1
