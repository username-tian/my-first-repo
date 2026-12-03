#!/usr/bin/env bash
# 瀚海明微 · Docker 完全体安装（v3 阶段二 L2/L3；裸机备选方案见 install-baremetal.sh）
# 用法：tar xzf hanhai-offline-docker-*.tar.gz && sudo bash install.sh
#   可选：HANHAI_HOME（默认 /opt/hanhai）
set -euo pipefail
# D148：密钥文件一律按 077 掩码生成——此前 cat > 之后才 chmod 600，中间有一段 0644 的窗口。
# 第 2 步写完 .env 即恢复 022：compose 文件拷贝等保持常规权限（docker 组的运维账号要能读）
umask 077

HANHAI_HOME="${HANHAI_HOME:-/opt/hanhai}"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

# D148：代码工坊隔离自检——只如实报告，不改变安装结果。
# ISOLATED = 容器里 bubblewrap 能建起完整沙箱；NOT-ISOLATED = 达不到完整隔离，
# 此时 app 的 HANHAI_CODELAB_REQUIRE_ISOLATION=1 会让代码工坊拒绝运行（fail-closed，不退回受限模式）。
isolation_check() {
  docker compose exec -T app sh -c 'command -v bwrap >/dev/null && bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true && echo ISOLATED || echo NOT-ISOLATED' 2>/dev/null \
    || echo NOT-ISOLATED
}
# 自检不过时取 bwrap 报错原文的最后一行：对照 docker-compose.isolation.yml 文件头的对照表，
# 一眼看出卡在哪一档（seccomp / /proc 遮蔽 / AppArmor / 镜像里没有 bwrap）
isolation_why() {
  docker compose exec -T app sh -c 'bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true' 2>&1 | tail -1 \
    || true
}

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
# 审计链签名密钥（2026-12-03）：与登录密钥分开生成——日后轮换登录密钥不影响已签名审计记录的校验。
# 一经使用不能更换（换了之后此前签名的记录整体校验失败）；升级老安装时不要补这一行（老库的签名段
# 是按登录密钥派生的，补了等于换钥匙），只有全新安装才由这里生成
HANHAI_AUDIT_KEY=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
PG_PASSWORD=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')
# 涉密基线：不设 HANHAI_ALLOW_EXTERNAL（外联放行仅开发机）；密钥只走本文件（600）
EOF
fi
chmod 600 "$HANHAI_HOME/.env"
umask 022
# D148：镜像内应用用户固定 uid/gid 10001（非 root），uploads 以 bind mount 进容器，须归 10001 可写。
# 幂等：全新安装时目录是 root 建的；升级旧安装时此前的容器以 root 写入、属主同样是 root，都靠这一步。
# -h：只改符号链接自身的属主，不跟随链接去改目标的属主——uploads 是用户可控内容，里面若有指向外部的
# 链接，以 root 递归 chown 一旦跟随，等于把宿主机任意文件的属主交出去
chown -R -h 10001:10001 "$HANHAI_HOME/uploads"
# secrets/ 只读挂进容器（后端目前不读它，留作以后放密钥）。目录让 uid 10001 可进不可写；
# 放进去的文件按「可读不可写、不全局可读」准备： chown root:10001 <文件> && chmod 640 <文件>
chown root:10001 "$HANHAI_HOME/secrets" && chmod 750 "$HANHAI_HOME/secrets"

echo "== [3/6] 载入离线镜像 =="
# D120 修复（移植自交付包）：匹配 *.tar 与 *.tar.gz（D113 起镜像包为压缩格式，原 glob 只认 *.tar
# 会静默跳过——全新机器上将零镜像加载，第 5 步 compose up 直接失败）
shopt -s nullglob
loaded=0
for img in "$SRC_DIR"/images/*.tar "$SRC_DIR"/images/*.tar.gz; do
  echo "  load $(basename "$img")"
  docker load -i "$img"
  loaded=$((loaded+1))
done
shopt -u nullglob
[ "$loaded" -ge 1 ] || { echo "images/ 下没有镜像包（*.tar / *.tar.gz）——离线包不完整，停止安装"; exit 1; }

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
# D148：代码工坊完整隔离的可选覆盖文件随包就一并拷到 compose 文件旁；启用与否由运维显式决定（第 6 步自检后给提示）
if [ -f "$SRC_DIR/docker-compose.isolation.yml" ]; then
  cp "$SRC_DIR/docker-compose.isolation.yml" "$HANHAI_HOME/"
fi
if [ -f "$SRC_DIR/seccomp/hanhai-userns.json" ]; then
  mkdir -p "$HANHAI_HOME/seccomp"
  cp "$SRC_DIR/seccomp/hanhai-userns.json" "$HANHAI_HOME/seccomp/"
fi
cd "$HANHAI_HOME" && docker compose up -d

echo "== [6/6] 健康检查 =="
# D148（HH-04）/ D160：探活改 /healthz——接口文档三件套未显式 HANHAI_DEV_DOCS=1 时关闭，
# 不拿文档端点当健康依据。/healthz 返回 {"status":"ok","version":"x.y.z","dev_mode":bool}，
# 版本号从这里取（取不到也不影响安装结果）
ok=0
body=""
for i in $(seq 1 60); do
  sleep 2
  if body="$(curl -sf -m 5 http://127.0.0.1:8000/healthz 2>/dev/null)"; then ok=1; break; fi
done
if [ "$ok" != 1 ]; then
  echo "后端未就绪：docker compose logs -f app"
  exit 1
fi
version="$(printf '%s' "$body" | grep -o '"version": *"[^"]*"' | head -1 | cut -d'"' -f4 || true)"
echo "后端就绪：/healthz $body"

# D148：代码工坊隔离自检——如实报告，不让安装失败（代码工坊是默认关闭的可选功能）
iso="$(isolation_check)"
echo "--------------------------------------------------------------"
if [ "$iso" = "ISOLATED" ]; then
  echo " 代码工坊完整隔离可用：bubblewrap 已在 app 容器内建起沙箱（断网 · 文件系统隔离）"
else
  why="$(isolation_why)"
  cat <<EOF
 !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
 !  代码工坊未达到完整隔离：代码运行已停用（fail-closed，不会退回「受限模式」放行）
 !  不用代码工坊可忽略本提示。要用则按 docker-compose.isolation.yml 文件头的 ①→②→③→④ 逐档开通：
 !  ② 以后每一档都在削弱 app 容器的加固，须安全负责人同意。彻底验证：code/tests/codelab_isolation_e2e.py
 !  bwrap 报错原文（对照文件头的对照表，定位卡在哪一档）：
 !    ${why:-（bwrap 没有输出；查 docker compose logs app 与 dmesg）}
 !    ① 叠加隔离覆盖文件（只含 seccomp 一档）：
 !       cd $HANHAI_HOME && docker compose -f docker-compose.yml -f docker-compose.isolation.yml up -d
 !  复核：bash health.sh（codelab 一行显示「隔离自检: ISOLATED」即通）
 !  应用内复核（需登录会话；不带会话返回 401 属正常）：
 !       curl -s http://127.0.0.1:8000/api/codelab/sandbox      （level 应为 isolated）
 !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
EOF
fi
echo "=============================================================="
echo " 部署成功：门户 http://<IP>/ （API 仅宿主本机 http://127.0.0.1:8000 调试用）  后端版本 ${version:-未知}"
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
echo " 代码工坊：见上方隔离自检结果（NOT-ISOLATED = 代码运行已停用）；启用方法见 docker-compose.isolation.yml 文件头 / README「交付安全基线」"
echo "=============================================================="
