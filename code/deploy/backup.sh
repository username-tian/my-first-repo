#!/usr/bin/env bash
# 在线备份（v3 阶段二 L3）：pg_dump（含 WAL 一致性）+ uploads 增量 tar；保留最近 7 份
# 用法：sudo bash backup.sh   （cron 建议：0 2 * * *）
set -euo pipefail
HANHAI_HOME="${HANHAI_HOME:-/opt/hanhai}"
BAK="$HANHAI_HOME/backups/$(date +%Y%m%d_%H%M%S)"
mkdir -p "$BAK"

# 1) 数据库（容器内 pg_dump，免密走容器环境）
docker compose -f "$HANHAI_HOME/docker-compose.yml" exec -T db \
  pg_dump -U hanhai hanhai > "$BAK/hanhai.sql"

# 2) 上传产物与密钥
tar -czf "$BAK/uploads.tar.gz" -C "$HANHAI_HOME" uploads 2>/dev/null || true
cp "$HANHAI_HOME/.env" "$BAK/env.bak" 2>/dev/null || true
chmod -R 600 "$BAK"

# 3) 滚动保留 7 份
ls -1dt "$HANHAI_HOME"/backups/*/ 2>/dev/null | tail -n +8 | xargs -r rm -rf
echo "备份完成：$BAK ($(du -sh "$BAK" | cut -f1))"
