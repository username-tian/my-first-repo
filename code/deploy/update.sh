#!/usr/bin/env bash
# 版本更新（v3 阶段二 L3）：载入新镜像 → compose 重建 → 健康检查
# 用法：sudo bash update.sh（离线包解压目录内运行）
set -euo pipefail
HANHAI_HOME="${HANHAI_HOME:-/opt/hanhai}"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

# D120 修复（移植自交付包）：镜像包可能叫 all.tar（旧包）或 all.tar.gz（D113 起压缩包）——
# 原 glob 只匹配 *.tar，压缩包会被静默跳过（零镜像加载直奔 compose up，跑的还是旧镜像）
shopt -s nullglob
loaded=0
for img in "$SRC_DIR"/images/*.tar "$SRC_DIR"/images/*.tar.gz; do
  echo "load $(basename "$img")"
  docker load -i "$img"
  loaded=$((loaded+1))
done
shopt -u nullglob
[ "$loaded" -ge 1 ] || { echo "images/ 下没有镜像包（*.tar / *.tar.gz）——离线包不完整，停止更新"; exit 1; }
cp "$SRC_DIR"/docker-compose.yml "$HANHAI_HOME/"
# D148：隔离覆盖文件随包就一并更新到 compose 文件旁（是否启用仍由运维决定，见其文件头）
if [ -f "$SRC_DIR/docker-compose.isolation.yml" ]; then
  cp "$SRC_DIR/docker-compose.isolation.yml" "$HANHAI_HOME/"
fi
if [ -f "$SRC_DIR/seccomp/hanhai-userns.json" ]; then
  mkdir -p "$HANHAI_HOME/seccomp"
  cp "$SRC_DIR/seccomp/hanhai-userns.json" "$HANHAI_HOME/seccomp/"
fi
# D148：镜像内应用用户固定 uid/gid 10001（非 root）。旧版容器以 root 运行，写过的 uploads 属主是 root，
# 新镜像里的应用用户写不了——按镜像用户的号改过来。幂等；
# -h：只改符号链接自身的属主，不跟随链接改目标的属主（uploads 是用户可控内容，不能让 root 递归 chown 跟出去）
mkdir -p "$HANHAI_HOME/uploads"
chown -R -h 10001:10001 "$HANHAI_HOME/uploads"
cd "$HANHAI_HOME" && docker compose up -d
echo "等待后端就绪…"
# D148（HH-04）/ D160：/openapi.json 未显式 HANHAI_DEV_DOCS=1 时关闭——探活与取版本号改走
# /healthz（{"status":"ok","version":"x.y.z","dev_mode":bool}）；新镜像入口先自动迁移再起服务
ok=0
body=""
for i in $(seq 1 60); do
  sleep 2
  if body="$(curl -sf -m 5 http://127.0.0.1:8000/healthz 2>/dev/null)"; then ok=1; break; fi
done
if [ "$ok" != 1 ]; then
  echo "健康检查超时：docker compose logs -f app"; exit 1
fi
version="$(printf '%s' "$body" | grep -o '"version": *"[^"]*"' | head -1 | cut -d'"' -f4 || true)"
echo "更新完成：后端版本 ${version:-未知}（/healthz：$body）"

# D148：代码工坊隔离自检——如实报告，不让更新失败。
# ISOLATED = 完整隔离可用；NOT-ISOLATED = 代码工坊已按 fail-closed 停用（新镜像起首次带该开关，升级后最常见）
iso="$(docker compose exec -T app sh -c 'command -v bwrap >/dev/null && bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true && echo ISOLATED || echo NOT-ISOLATED' 2>/dev/null || echo NOT-ISOLATED)"
if [ "$iso" = "ISOLATED" ]; then
  echo "代码工坊完整隔离可用"
else
  # 报错原文的最后一行：对照 docker-compose.isolation.yml 文件头的对照表，定位卡在哪一档
  why="$(docker compose exec -T app sh -c 'bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true' 2>&1 | tail -1 || true)"
  cat <<EOF
 !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
 !  代码工坊未达到完整隔离：代码运行已停用（fail-closed，不会退回「受限模式」放行）
 !  不用代码工坊可忽略本提示。要用则按 docker-compose.isolation.yml 文件头 ①→②→③→④ 逐档开通
 !  （② 以后每一档都削弱 app 容器的加固，须安全负责人同意）。bwrap 报错原文（对照文件头的对照表）：
 !    ${why:-（bwrap 没有输出；查 docker compose logs app 与 dmesg）}
 !    ① 叠加隔离覆盖文件（只含 seccomp 一档）：
 !       cd $HANHAI_HOME && docker compose -f docker-compose.yml -f docker-compose.isolation.yml up -d
 !  复核：bash health.sh（codelab 一行显示「隔离自检: ISOLATED」即通）；说明见 README「交付安全基线（D148）」
 !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
EOF
fi
