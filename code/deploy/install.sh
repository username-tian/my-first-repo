#!/usr/bin/env bash
# 瀚海明微一键安装（目标 Linux 服务器 · 完全离线）
# 用法：tar xzf hanhai-offline-*.tar.gz && sudo bash install.sh
#   可选环境变量：HANHAI_HOME（默认 /opt/hanhai）HANHAI_PORT（默认 8000）
set -euo pipefail

HANHAI_HOME="${HANHAI_HOME:-/opt/hanhai}"
HANHAI_PORT="${HANHAI_PORT:-8000}"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "== [1/7] 环境检查 =="
if [ "$(id -u)" -ne 0 ]; then echo "请用 sudo 运行"; exit 1; fi
PY=""
for v in python3.12 python3.11 python3; do
  if command -v $v >/dev/null && $v -c 'import sys;exit(0 if sys.version_info>=(3,11) else 1)'; then PY=$v; break; fi
done
[ -z "$PY" ] && { echo "需要 Python >= 3.11（当前无）"; exit 1; }
echo "Python: $($PY --version)"
echo "CPU: $(nproc) 核 / 内存: $(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo) MB"

echo "== [2/7] 部署目录与系统用户 =="
mkdir -p "$HANHAI_HOME"
id hanhai >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin hanhai
cp -r "$SRC_DIR/app" "$SRC_DIR/wheels" "$HANHAI_HOME/"
cd "$HANHAI_HOME"

echo "== [3/7] 离线安装依赖（wheels）=="
# 最小化系统（云镜像/容器）常缺 ensurepip：退回 --without-pip，再用包内 pip wheel 自举
$PY -m venv venv 2>/dev/null || { rm -rf venv; $PY -m venv --without-pip venv; }
if [ ! -e ./venv/bin/pip ]; then
  PIPWHL=$(ls wheels/pip-*.whl 2>/dev/null | head -1)
  [ -z "$PIPWHL" ] && { echo "缺少 pip wheel（wheels/pip-*.whl），无法离线自举"; exit 1; }
  ./venv/bin/python "$PIPWHL/pip" install --no-index --find-links wheels pip
fi
./venv/bin/pip install --no-index --find-links wheels \
  -r app/requirements.txt python-docx lxml

echo "== [4/7] 初始化数据与上传目录 =="
mkdir -p "$HANHAI_HOME/app/uploads" && chown -R hanhai:hanhai "$HANHAI_HOME"

echo "== [5/7] 生成密钥 =="
[ -f /etc/hanhai.env ] || cat > /etc/hanhai.env <<EOF
HANHAI_JWT_SECRET=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
HANHAI_PORT=$HANHAI_PORT
# 演示数据开关：正式上线先建正式账号并删除演示账号，再改为 0 并重启（新库将不再生成演示数据）
HANHAI_SEED=1
EOF
chmod 600 /etc/hanhai.env

echo "== [6/7] 安装服务 =="
if command -v systemctl >/dev/null; then
  cat > /etc/systemd/system/hanhai.service <<EOF
[Unit]
Description=Hanhai Knowledge Platform
After=network.target

[Service]
User=hanhai
WorkingDirectory=$HANHAI_HOME/app
EnvironmentFile=/etc/hanhai.env
# 单 worker：SQLite 单写者，且审计哈希链写锁目前是进程内 asyncio.Lock，多 worker 跨进程会分叉
ExecStart=$HANHAI_HOME/venv/bin/python -m uvicorn hanhai_server.main:app --host 0.0.0.0 --port $HANHAI_PORT --workers 1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload && systemctl enable --now hanhai
else
  # 无 systemd（WSL/容器）：nohup 后台
  cd "$HANHAI_HOME/app"
  set -a; . /etc/hanhai.env; set +a
  nohup "$HANHAI_HOME/venv/bin/python" -m uvicorn hanhai_server.main:app \
    --host 0.0.0.0 --port "$HANHAI_PORT" \
    > "$HANHAI_HOME/hanhai.log" 2>&1 &
  echo $! > "$HANHAI_HOME/hanhai.pid"
  echo "（无 systemd，已 nohup 启动，日志 $HANHAI_HOME/hanhai.log）"
fi

echo "== [7/7] 健康检查 =="
if command -v curl >/dev/null 2>&1; then
  http_ok() { curl -sf "http://127.0.0.1:$HANHAI_PORT/healthz" >/dev/null 2>&1; }
else
  http_ok() { wget -q -O /dev/null "http://127.0.0.1:$HANHAI_PORT/healthz" 2>/dev/null; }
fi
ok=0
# 慢机（虚拟化/低配）首次启动可能 30 秒以上，窗口放到 120 秒
for i in $(seq 1 60); do
  sleep 2
  if http_ok; then ok=1; break; fi
done
if [ "$ok" = 1 ]; then
  echo "=============================================================="
  echo " 部署成功：http://<服务器IP>:$HANHAI_PORT"
 echo " 演示账号：zhang/lizhao/wang/zhaomin/qianjin/sunlei 密码 hanhai123"
 echo " 首次上线请立即改密；生产建议配置 nginx 反代 + TLS"
 echo " 正式上线：/etc/hanhai.env 将 HANHAI_SEED 改 0 并 systemctl restart hanhai"
  echo "=============================================================="
else
  echo "健康检查失败，请查看日志：journalctl -u hanhai -e 或 $HANHAI_HOME/hanhai.log"
  exit 1
fi
