#!/usr/bin/env bash
# 瀚海明微一键安装（目标 Linux 服务器 · 完全离线 · 裸机 systemd，非 Docker 环境）
# 用法：tar xzf hanhai-offline-*.tar.gz && sudo bash install.sh
#   可选环境变量：HANHAI_HOME（默认 /opt/hanhai） HANHAI_PORT（默认 8000）
#                HANHAI_PG_URL（外部 PostgreSQL 连接串；不设则用本机 PostgreSQL 自动建角色建库）
#                HANHAI_DB=sqlite（仅演示/试用：显式允许 SQLite；正式环境必须 PostgreSQL）
set -euo pipefail
# D148：密钥文件一律按 077 掩码生成——此前 cat > /etc/hanhai.env 之后才 chmod 600，中间有一段 0644 的窗口。
# 第 5 步写完环境文件即恢复 022（服务单元文件等保持常规权限）
umask 077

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
mkdir -p "$HANHAI_HOME/app" "$HANHAI_HOME/wheels"
id hanhai >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin hanhai
# 拷「目录内容」而非目录本身：重装/升级时目标目录已存在，cp -r app/ $HOME/ 会套出 app/app/
cp -r "$SRC_DIR/app/." "$HANHAI_HOME/app/"
cp -r "$SRC_DIR/wheels/." "$HANHAI_HOME/wheels/"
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

echo "== [4/7] 数据库与目录 =="
# 正式环境必须 PostgreSQL（含 pgvector）：后端在非开发模式下缺 PG 连接会直接拒绝启动
# （hanhai_server/config.py）——SQLite 是单写者，多人并发下会报锁错误，仅限演示/试用。
#   ① 已有外部 PG：用环境变量 HANHAI_PG_URL 传入，直接使用；
#   ② 本机装有 PostgreSQL：自动建角色 hanhai 与库 hanhai（随机口令）、启用 pgvector；
#   ③ 两者都没有：默认报错退出；HANHAI_DB=sqlite 可显式选择 SQLite（演示/试用）。
mkdir -p "$HANHAI_HOME/app/uploads"
HANHAI_PG_URL="${HANHAI_PG_URL:-}"
USE_SQLITE=0
LOCAL_PG=0
if [ -z "$HANHAI_PG_URL" ] && command -v psql >/dev/null 2>&1 && id postgres >/dev/null 2>&1; then
  LOCAL_PG=1
  run_pg() { sudo -u postgres psql -v ON_ERROR_STOP=1 -qtA "$@"; }
  PG_PORT="$(run_pg -c 'SHOW port' 2>/dev/null | tr -d '[:space:]' || true)"
  PG_PORT="${PG_PORT:-5432}"
  PG_PWD="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"   # 十六进制：放进连接串无需转义
  if [ "$(run_pg -c "SELECT 1 FROM pg_roles WHERE rolname='hanhai'")" = "1" ]; then
    run_pg -c "ALTER ROLE hanhai WITH LOGIN PASSWORD '$PG_PWD'"      # 重装：轮换应用账号口令（仅本服务使用）
  else
    run_pg -c "CREATE ROLE hanhai LOGIN PASSWORD '$PG_PWD'"
  fi
  if [ "$(run_pg -c "SELECT 1 FROM pg_database WHERE datname='hanhai'")" != "1" ]; then
    run_pg -c "CREATE DATABASE hanhai OWNER hanhai"
  fi
  # pgvector：向量列与 HNSW 索引由后端每次启动时幂等补齐，但扩展本身须预先装在这里
  if [ "$(run_pg -c "SELECT count(*) FROM pg_available_extensions WHERE name='vector'")" = "1" ]; then
    run_pg -d hanhai -c "CREATE EXTENSION IF NOT EXISTS vector"
    echo "PostgreSQL：本机就绪（端口 $PG_PORT，角色与库 hanhai，pgvector 已启用）"
  else
    echo "  [warn] 本机 PostgreSQL 未安装 pgvector 扩展——向量检索腿不可用（检索回落内存排序："
    echo "         功能可用，但知识库变大后每次问答变慢）。请安装 postgresql-<主版本>-pgvector 后重启服务"
  fi
  HANHAI_PG_URL="postgresql+asyncpg://hanhai:${PG_PWD}@127.0.0.1:${PG_PORT}/hanhai"
fi
if [ -z "$HANHAI_PG_URL" ]; then
  if [ "${HANHAI_DB:-}" = "sqlite" ]; then
    USE_SQLITE=1
    echo "  [warn] 已按 HANHAI_DB=sqlite 选择 SQLite——仅限演示/试用，正式环境必须 PostgreSQL"
  else
    echo "未找到 PostgreSQL：正式环境必须使用 PostgreSQL（含 pgvector）。三选一："
    echo "  · 外部数据库：HANHAI_PG_URL='postgresql+asyncpg://用户:口令@主机:端口/库名' bash install.sh"
    echo "  · 本机数据库：先安装 PostgreSQL 与 pgvector（离线包随交付提供），再执行本脚本"
    echo "  · 仅演示试用：HANHAI_DB=sqlite bash install.sh"
    exit 1
  fi
fi
chown -R hanhai:hanhai "$HANHAI_HOME"

echo "== [5/7] 生成密钥与环境文件 =="
if [ ! -f /etc/hanhai.env ]; then
  cat > /etc/hanhai.env <<EOF
HANHAI_JWT_SECRET=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
# 审计链签名密钥（2026-12-03）：与登录密钥分开生成——日后轮换登录密钥不影响已签名审计记录的校验。
# 一经使用不能更换；升级老安装时不要补这一行（老库的签名段按登录密钥派生，补了等于换钥匙）
HANHAI_AUDIT_KEY=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
HANHAI_PORT=$HANHAI_PORT
EOF
fi
# 数据库连接写进环境文件。升级旧安装（旧版装的是 SQLite、没有这一行）时后端会因缺连接
# 拒绝启动——这里一并补上。本机建库时口令每次安装都轮换，连接串随之更新
if [ "$LOCAL_PG" = "1" ]; then
  sed -i '/^HANHAI_PG_URL=/d' /etc/hanhai.env
  echo "HANHAI_PG_URL=$HANHAI_PG_URL" >> /etc/hanhai.env
elif [ "$USE_SQLITE" = "1" ]; then
  if ! grep -q '^HANHAI_ALLOW_DEV=' /etc/hanhai.env; then
    echo "HANHAI_ALLOW_DEV=1   # 仅演示：放行 SQLite 回落（生产启动闸见 hanhai_server/config.py）" >> /etc/hanhai.env
  fi
elif ! grep -q '^HANHAI_PG_URL=' /etc/hanhai.env; then
  echo "HANHAI_PG_URL=$HANHAI_PG_URL" >> /etc/hanhai.env      # 外部库：沿用首次传入的连接串
fi
# 不写 HANHAI_SEED：演示数据默认不播种（演示账号是固定口令，正式环境不得带出）。
# 第一个管理账号用部署初始化命令创建，见脚本末尾提示
chmod 600 /etc/hanhai.env
umask 022

echo "== [6/7] 安装服务 =="
# D151：对话里的保真格式转换（docx / xlsx / pptx / pdf 互转）与 Word/PPT/Excel 在线预览都靠 LibreOffice 无头模式；
# 没有它时转换退回「按平台版式重排」、预览退回文本概览（产物上会如实标明），不中断安装。
# 纯离线机：把 libreoffice-*.deb 与 fonts-noto-cjk*.deb 放进安装包 debs/ 目录；有 apt 源则直接装
if command -v soffice >/dev/null 2>&1 || command -v libreoffice >/dev/null 2>&1; then
  echo "LibreOffice：已就位（保真转换 / 在线预览可用）"
elif ls "$SRC_DIR"/debs/libreoffice-core_*.deb >/dev/null 2>&1; then
  { dpkg -i "$SRC_DIR"/debs/*.deb || apt-get -y -f install; } \
    || echo "  [warn] LibreOffice 离线包安装失败（dpkg 报错见上）——格式转换退回重排、预览退回文本概览"
else
  { apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=10 -o Acquire::https::Timeout=10 update -qq \
      && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
           libreoffice-writer libreoffice-calc libreoffice-impress libreoffice-draw fonts-noto-cjk fontconfig; } \
    || echo "  [warn] 未能安装 LibreOffice（无 apt 源的离线机请把 libreoffice-*.deb 放进安装包 debs/ 目录后重跑）——格式转换退回重排、预览退回文本概览"
fi
# D148（HH-01）：代码工坊完整隔离依赖 bubblewrap，与下面写进服务单元的 HANHAI_CODELAB_REQUIRE_ISOLATION=1 配套——
# 装不上时代码工坊按 fail-closed 停用，不退回「受限模式」（那等于让登录用户以服务账号身份跑任意代码）。
# 纯离线机：把 bubblewrap_*.deb 放进安装包 debs/ 目录；有 apt 源则直接装；两样都没有只告警，不中断安装
if command -v bwrap >/dev/null 2>&1; then
  echo "bubblewrap：$(command -v bwrap) 已就位"
elif ls "$SRC_DIR"/debs/bubblewrap_*.deb >/dev/null 2>&1; then
  { dpkg -i "$SRC_DIR"/debs/bubblewrap_*.deb || apt-get -y -f install; } \
    || echo "  [warn] bubblewrap 离线包安装失败（dpkg 报错见上）——代码工坊将停用"
else
  { apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=10 -o Acquire::https::Timeout=10 update -qq \
      && apt-get install -y --no-install-recommends bubblewrap; } \
    || echo "  [warn] 未能安装 bubblewrap（无 apt 源的离线机请把 bubblewrap_*.deb 放进安装包 debs/ 目录后重跑）——代码工坊将停用"
fi
if command -v systemctl >/dev/null; then
  AFTER_PG=""
  if [ "$LOCAL_PG" = "1" ]; then AFTER_PG=" postgresql.service"; fi
  cat > /etc/systemd/system/hanhai.service <<EOF
[Unit]
Description=Hanhai Knowledge Platform
After=network.target${AFTER_PG}
Wants=${AFTER_PG}

[Service]
User=hanhai
WorkingDirectory=$HANHAI_HOME/app
EnvironmentFile=/etc/hanhai.env
# D148（HH-01）：代码工坊 fail-closed——本机达不到完整隔离就拒绝运行。要显式放开须在 /etc/hanhai.env
# 里写 HANHAI_CODELAB_REQUIRE_ISOLATION=0（EnvironmentFile 的值优先于本行）
Environment=HANHAI_CODELAB_REQUIRE_ISOLATION=1
# 单 worker：进程内调度循环、模型注册表等运行时状态都在进程内存里，多 worker 会重复调度、
# 配置互不一致（审计链写锁在 PostgreSQL 下另有跨进程 advisory 锁，但不改变前两条）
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
  : "${HANHAI_CODELAB_REQUIRE_ISOLATION:=1}"      # D148：与 systemd 单元同口径（环境文件里显式写了的优先）
  export HANHAI_CODELAB_REQUIRE_ISOLATION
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
# 慢机（虚拟化/低配）首次启动可能 30 秒以上；建表、补索引也在首个启动里完成，窗口放到 120 秒
for i in $(seq 1 60); do
  sleep 2
  if http_ok; then ok=1; break; fi
done
if [ "$ok" = 1 ]; then
  echo "=============================================================="
  echo " 部署成功：http://<服务器IP>:$HANHAI_PORT"
  echo " 下一步（必须）：初始化三员管理账号——空库不带任何演示账号。三员各执行一次，"
  echo "   口令交互输入（不回显、不留在命令历史里）："
  echo "   cd $HANHAI_HOME/app && set -a && . /etc/hanhai.env && set +a && \\"
  echo "   $HANHAI_HOME/venv/bin/python -m hanhai_server.bootstrap --role sys --username <账号> --display-name <姓名>"
  echo "   （--role 再分别换成 sec、audit 各执行一次；业务账号由保密员登录后在「用户管理」创建）"
  echo " 生产建议：配置 nginx 反代 + TLS；为 PostgreSQL 配置 pg_dump 定时备份"
  if [ "$USE_SQLITE" = "1" ]; then
    echo " 注意：当前为 SQLite 演示模式，正式环境请改用 PostgreSQL"
  fi
  echo "=============================================================="
  # D148：代码工坊隔离自检——以服务用户 hanhai 的身份实测 bubblewrap（如实报告，不改变安装结果）。
  # NOT-ISOLATED 时服务照常运行，只是代码工坊按 fail-closed 停用（不退回「受限模式」放行）
  iso="$(su -s /bin/sh hanhai -c 'command -v bwrap >/dev/null && bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true && echo ISOLATED || echo NOT-ISOLATED' 2>/dev/null || echo NOT-ISOLATED)"
  if [ "$iso" = "ISOLATED" ]; then
    echo " 代码工坊完整隔离可用：bubblewrap 已能建起沙箱（断网 · 文件系统隔离）"
  else
    # 报错原文的最后一行（对照 docker-compose.isolation.yml 文件头的对照表）
    why="$(su -s /bin/sh hanhai -c 'bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true' 2>&1 | tail -1 || true)"
    cat <<EOF
 !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
 !  代码工坊未达到完整隔离：代码运行已停用（fail-closed，不会退回「受限模式」放行）
 !  不用代码工坊可忽略本提示。bwrap 报错原文：
 !    ${why:-（bwrap 没有输出；查 journalctl -u hanhai 与 dmesg）}
 !  要启用按顺序排查：
 !    ① 安装 bubblewrap：apt-get install bubblewrap，或把 bubblewrap_*.deb 放进安装包 debs/ 后重跑
 !    ② Ubuntu >= 23.10：bwrap 要有 AppArmor 放行 userns 才能建用户命名空间——发行版自带的
 !       /etc/apparmor.d/bwrap 即含该权限；用 dpkg 离线装的，装完执行 systemctl restart apparmor 让它加载。
 !       journalctl -k | grep -i 'apparmor="DENIED"' 有 bwrap 相关拒绝即这一条
 !    ③ 宿主机用户命名空间：sysctl user.max_user_namespaces（须 > 0）；
 !       kernel.unprivileged_userns_clone（有此开关须为 1）
 !    ④ 以服务用户复核：su -s /bin/sh hanhai -c 'bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true && echo OK'
 !  应用内复核（需登录会话）：curl -s http://127.0.0.1:$HANHAI_PORT/api/codelab/sandbox（level 应为 isolated）
 !  服务单元已设 HANHAI_CODELAB_REQUIRE_ISOLATION=1；确需放开须在 /etc/hanhai.env 显式写 =0（不建议）
 !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
EOF
  fi
  echo "=============================================================="
else
  echo "健康检查失败，请查看日志：journalctl -u hanhai -e 或 $HANHAI_HOME/hanhai.log"
  echo "（若日志出现「拒绝启动：未配置 PostgreSQL 连接」，按上面 [4/7] 的三种方式之一提供数据库）"
  exit 1
fi
