#!/usr/bin/env bash
# 健康巡检（v3 阶段二 L3）：门户/后端/引擎组/数据库一屏体检
set -uo pipefail
HANHAI_HOME="${HANHAI_HOME:-/opt/hanhai}"
cd "$HANHAI_HOME" 2>/dev/null || { echo "未找到 $HANHAI_HOME"; exit 1; }

p() { printf "%-14s %s\n" "$1" "$2"; }

# 对外端口
curl -sf -o /dev/null -m 5 http://127.0.0.1/ && p "front :80" "OK" || p "front :80" "FAIL"
# D148（HH-04）：/openapi.json 只在开发模式挂载——版本号改从 /healthz 取（{"status":"ok","version":"x.y.z"}）
VER=$(curl -sf -m 5 http://127.0.0.1:8000/healthz 2>/dev/null | grep -o '"version": *"[^"]*"' | head -1 | cut -d'"' -f4)
[ -n "$VER" ] && p "app :8000" "OK 版本 $VER" || p "app :8000" "FAIL"
# 代码工坊隔离自检（D148）：ISOLATED = bubblewrap 能在 app 容器内建起完整沙箱；
# NOT-ISOLATED = 达不到完整隔离，代码运行已按 fail-closed 停用。不通时再打印 bwrap 报错原文的最后一行——
# 对照 docker-compose.isolation.yml 文件头的对照表即可定位卡在哪一档（seccomp / /proc 遮蔽 / AppArmor）
ISO=$(docker compose exec -T app sh -c 'command -v bwrap >/dev/null && bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true && echo ISOLATED || echo NOT-ISOLATED' 2>/dev/null \
  || echo "未知（app 容器未运行）")
p "codelab" "隔离自检: $ISO"
[ "$ISO" = "ISOLATED" ] || p "codelab-err" "自检报错: $(docker compose exec -T app sh -c 'bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --die-with-parent true' 2>&1 | tail -1)"

# 容器态（10 容器应全 Up）
echo "--- 容器 ---"
docker compose ps --format "table {{.Service}}\t{{.Status}}" 2>/dev/null | tail -n +2

# 引擎（内网服务名，经容器内 curl）
echo "--- 引擎 ---"
for svc in eng-chat eng-quality eng-embed eng-rerank eng-vision; do
  R=$(docker compose exec -T "$svc" curl -sf -m 5 http://127.0.0.1:8080/health 2>/dev/null && echo OK || echo FAIL)
  p "$svc" "$R"
done
docker compose exec -T sd curl -sf -m 5 http://127.0.0.1:1234/health >/dev/null 2>&1 \
  && p "sd" "OK" || p "sd" "FAIL（imgserve 类无 /health 时按端口应答口径复核）"

# 磁盘
echo "--- 磁盘 ---"
df -h /opt/hanhai | tail -1
du -sh /opt/hanhai/{pgdata,uploads,weights} 2>/dev/null
