#!/usr/bin/env bash
# 瀚海明微 · Docker 完全体安装（v3 阶段二 L2/L3；裸机备选方案见 install-baremetal.sh）
# 用法：tar xzf hanhai-offline-docker-*.tar.gz && sudo bash install.sh
#   可选：HANHAI_HOME（默认 /opt/hanhai）
set -euo pipefail

HANHAI_HOME="${HANHAI_HOME:-/opt/hanhai}"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "== [1/6] 环境检查 =="
[ "$(id -u)" -eq 0 ] || { echo "请用 sudo 运行"; exit 1; }
command -v docker >/dev/null || { echo "未安装 docker（离线机请随包提供 docker 静态包/rpm）"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "缺少 docker compose 插件"; exit 1; }
echo "docker $(docker --version) / $(nproc) 核 / $(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo) MB 内存"

echo "== [2/6] 目录与密钥 =="
mkdir -p "$HANHAI_HOME"/{pgdata,uploads,secrets,weights}
if [ ! -f "$HANHAI_HOME/.env" ]; then
  cat > "$HANHAI_HOME/.env" <<EOF
HANHAI_JWT_SECRET=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
PG_PASSWORD=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')
# 涉密基线：不设 HANHAI_ALLOW_EXTERNAL（外联放行仅开发机）；密钥只走本文件（600）
EOF
fi
chmod 600 "$HANHAI_HOME/.env"

echo "== [3/6] 载入离线镜像 =="
for img in "$SRC_DIR"/images/*.tar; do
  [ -e "$img" ] || continue
  echo "  load $(basename "$img")"
  docker load -i "$img"
done

echo "== [4/6] 权重就位检查（引擎组默认不起，见第 5 步说明） =="
for d in chat-4b chat-30b embed-0.6b rerank-bge vl-qwen3; do
  if [ ! -f "$HANHAI_HOME/weights/$d/model.gguf" ]; then
    echo "  [warn] weights/$d/model.gguf 缺失——对应引擎容器将启动失败（可后补后 restart）"
  fi
done
[ -f "$HANHAI_HOME/weights/vl-qwen3/mmproj.gguf" ] ||   echo "  [warn] weights/vl-qwen3/mmproj.gguf 缺失——VL 容器将起不来"
[ -f "$HANHAI_HOME/weights/sd15/sd15.gguf" ] ||   echo "  [warn] weights/sd15/sd15.gguf 缺失——sd 容器将起不来"

echo "== [5/6] compose up（核心四容器：front/app/db/cache；引擎组带 --profile engines 起） =="
cp "$SRC_DIR"/docker-compose.yml "$HANHAI_HOME/"
cd "$HANHAI_HOME" && docker compose up -d

echo "== [6/6] 健康检查 =="
ok=0
for i in $(seq 1 60); do
  sleep 2
  curl -sf http://127.0.0.1:8000/openapi.json >/dev/null 2>&1 && { ok=1; break; }
done
if [ "$ok" != 1 ]; then
  echo "后端未就绪：docker compose logs -f app"
  exit 1
fi
echo "=============================================================="
echo " 部署成功：门户 http://<IP>/ （API 仅宿主本机 http://127.0.0.1:8000 调试用）"
echo " 接模型时（两步）："
echo "   ① tar xzf hanhai-weights-*.tar.gz -C $HANHAI_HOME/weights/"
echo "   ② docker compose --profile engines up -d   # 在 $HANHAI_HOME 下"
echo " 下一步（必须，L5 模型注册表初始化）："
echo "   bash register-models.sh <sys用户名> <密码>   # 自动注册六端点+设默认"
echo "   （或 sys 登录 → 系统设置·模型服务 手工录入，端点用容器服务名）"
echo " 管理账号（默认不带演示账号——演示账号是固定口令）：空库需先初始化三员，各执行一次"
echo "   （口令经标准输入传入，不留在命令历史里；<账号> <姓名> 自行替换）："
echo "     printf '%s\\n' '<口令>' | docker compose exec -T app python -m hanhai_server.bootstrap --role sys   --username <账号> --display-name <姓名> --password-stdin"
echo "     printf '%s\\n' '<口令>' | docker compose exec -T app python -m hanhai_server.bootstrap --role sec  --username <账号> --display-name <姓名> --password-stdin"
echo "     printf '%s\\n' '<口令>' | docker compose exec -T app python -m hanhai_server.bootstrap --role audit --username <账号> --display-name <姓名> --password-stdin"
echo "   本机演示要演示账号时：.env 写 HANHAI_SEED=1 后 docker compose up -d"
echo " 日常运维：bash health.sh · bash backup.sh · bash update.sh"
echo "=============================================================="
