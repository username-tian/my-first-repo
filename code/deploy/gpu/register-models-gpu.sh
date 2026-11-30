#!/usr/bin/env bash
# D103 · GPU 生产注册表切换：vLLM 池接管 chat 快/质量档；embed/rerank 不动（原容器）
set -euo pipefail
BASE="${BASE:-http://127.0.0.1:8000}"
USER="${1:?用法: register-models-gpu.sh <sys用户名> <密码>}"; PASS="${2:?缺少密码}"
TOKEN=$(curl -sf -X POST "$BASE/api/auth/login" -H 'Content-Type: application/json' \
  -d "{\"username\":\"$USER\",\"password\":\"$PASS\"}" | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
[ -n "$TOKEN" ] || { echo 登录失败; exit 1; }
# 读现表 → 改两个 chat 条目 base_url → 写回（其余条目一律不动）
python3 - "$TOKEN" <<'PY'
import json, os, sys, urllib.request
tok = sys.argv[1]
def call(m, p, b=None):
    req = urllib.request.Request("http://127.0.0.1:8000" + p, method=m,
        data=json.dumps(b).encode() if b is not None else None)
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + tok)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"{}")
cfg = call("GET", "/api/llm/config")
models = [dict(m) for m in cfg["models"]]
for m in models:
    if m.get("type") == "chat" and m["name"] == "qwen3-4b":
        m["base_url"] = "http://vllm-fast-0:8080/v1"
        m["note"] = "快档（vLLM GPU 池，D103）"
    if m.get("type") == "chat" and m["name"] == "qwen3-30b-a3b":
        m["base_url"] = "http://vllm-quality-0:8080/v1"
        m["note"] = "质量档·默认（vLLM GPU 池，D103）"
call("POST", "/api/llm/config", {"base_url": cfg.get("base_url", ""), "models": models})
print("注册表已切 GPU 池（embed/rerank/vision/sd 不动）")
PY
