# -*- coding: utf-8 -*-
"""D96 模型档位元数据化（F1，0.9.31）：注册表 tier 字段 · tier_at_least 消费 · agent 名单 · 审计标档。

快照-改-断言-还原（照 dap_e2e §9 模式，防覆盖在产配置）。"""
import json
import os
import urllib.request
import urllib.error

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PASS = [0, 0]


def call(m, p, b=None, t=None):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def login(u, p=None):
    p = p or creds.seed_pwd(u)
    return call("POST", "/api/auth/login", {"username": u, "password": p})[1]["token"]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def src_contains(path, needle):
    try:
        with open(path, encoding="utf-8") as f:
            return needle in f.read()
    except OSError:
        return False


SRV = r"E:\hanhai\code\server\hanhai_server"
WEB = r"E:\hanhai\code\portal\src"

# ===== 1. 源码锚点（D93 式：实现落地证据）=====
check("config.py 档位目录", src_contains(SRV + r"\config.py", "MODEL_TIERS = ("))
check("config.py tier_at_least", src_contains(SRV + r"\config.py", "def tier_at_least("))
check("admin.py 注册表 tier 字段", src_contains(SRV + r"\routers\admin.py", 'tier: str = ""'))
check("admin.py agent 名单切 tier_at_least", src_contains(SRV + r"\routers\admin.py", 'cfg.tier_at_least(m, "strong")'))
check("chat.py 分档切 tier_at_least", src_contains(SRV + r"\routers\chat.py", "cfg.tier_at_least(_chain[0][0])"))
check("bid.py 自动强档切 tier_at_least", src_contains(SRV + r"\routers\bid.py", 'cfg.tier_at_least(m["name"])'))
check("llm_client 标档本地端点携带 tools", src_contains(SRV + r"\llm_client.py", 'in ("strong", "flagship")'))
check("SysSet.vue 能力档下拉", src_contains(WEB + r"\views\SysSet.vue", "能力档"))
check("SysSet.vue saveEndpoint 补 fallback/tier", src_contains(WEB + r"\views\SysSet.vue", "fallback: m.fallback || '', tier: m.tier || ''"))

tsys = login("sunlei")

# ===== 2. 版本一致 + 快照 =====
def _changelog_version():
    """CHANGELOG 最新条目版本号（单一来源）——D99 起断言动态对表，不再硬编码。"""
    with open(r"E:\hanhai\CHANGELOG.md", encoding="utf-8") as f:
        for ln in f:
            if ln.startswith("## ["):
                return ln.split("[")[1].split("]")[0]
    return ""


st, ver = call("GET", "/api/sys/status", None, tsys)
check("版本与 CHANGELOG 一致", st == 200 and ver.get("version") == _changelog_version(),
      (ver.get("version"), _changelog_version()))
st, orig = call("GET", "/api/llm/config", None, tsys)
check("快照 llm/config", st == 200 and orig.get("models"), st)
_orig_models = orig.get("models") or []


def post_models(models):
    return call("POST", "/api/llm/config",
                {"base_url": orig.get("base_url", ""), "models": models}, tsys)


def _mark(name, tier):
    """快照条目改 tier（其余字段原样）；剥 GET 附加的派生字段 blocked。"""
    out = []
    for m in _orig_models:
        m = {k: v for k, v in m.items() if k != "blocked"}
        if m["name"] == name:
            m["tier"] = tier
        out.append(m)
    return out


def entry(name):
    _, c = call("GET", "/api/llm/config", None, tsys)
    return next((m for m in c.get("models", []) if m["name"] == name), {})


_local = next((m["name"] for m in _orig_models
               if m.get("type") == "chat" and "127.0.0.1:8081" in (m.get("base_url") or "")), None)
_local30 = next((m["name"] for m in _orig_models
                 if m.get("type") == "chat" and "127.0.0.1:8083" in (m.get("base_url") or "")), None)

# ===== 3. 未标注兜底（现状回归）：本地端点启发式 = standard，不进 agent 名单 =====
check("环境前提：8081/8083 本地条目在册", bool(_local and _local30),
      [m["name"] for m in _orig_models])
st, ms = call("GET", "/api/llm/models", None, tsys)
_agent0 = ms.get("agent") or []
if _local:
    check("未标注：本地端点不进 agent 名单（启发式 standard）", _local not in _agent0, _agent0)

if _local and _local30:
    # ===== 4. tier 标注生效（★核心：本地端点标强档 → 进 agent 名单；交付机 vLLM 场景）=====
    st, r = post_models(_mark(_local, "strong"))
    check("sys 标注 4B tier=strong", st == 200, (st, r))
    check("回读 tier=strong（白名单不再剥字段）", entry(_local).get("tier") == "strong", entry(_local))
    st, ms = call("GET", "/api/llm/models", None, tsys)
    check("标档后本地模型进 agent 名单", _local in (ms.get("agent") or []), ms.get("agent"))

    # ===== 5. flagship ≥ strong + 大小写归一 =====
    models5 = _mark(_local30, "flagship")
    for m in models5:
        if m["name"] == _local:
            m["tier"] = "Strong"           # 大小写归一顺带验证
    st, r = post_models(models5)
    check("sys 标注 30B=flagship + 4B=Strong", st == 200, (st, r))
    check("回读 30B tier=flagship", entry(_local30).get("tier") == "flagship", entry(_local30))
    check("回读 4B tier 归一为 strong", entry(_local).get("tier") == "strong", entry(_local))
    st, ms = call("GET", "/api/llm/models", None, tsys)
    _agent5 = ms.get("agent") or []
    check("flagship 进 agent 名单（tier_at_least 防漏旗舰）", _local30 in _agent5, _agent5)
    check("归一后的 strong 也在 agent 名单", _local in _agent5, _agent5)

    # ===== 6. 非法档位 400 =====
    st, r = post_models(_mark(_local, "super"))
    check("非法档位 400", st == 400 and "能力档非法" in str(r.get("detail", "")), (st, r))

    # ===== 7. 审计标档明细（直读库；user/object 是 PG 保留字须引号）=====
    try:
        from _db import db_conn
        with db_conn() as con:
            row = con.execute('SELECT "object" FROM audit_logs WHERE action=\'llm_config\' '
                              'AND id=(SELECT MAX(id) FROM audit_logs WHERE action=\'llm_config\')').fetchone()
        check("审计含标档明细", bool(row) and "标档" in row[0] and "flagship×1" in row[0], row)
    except Exception as e:
        check("审计含标档明细", False, repr(e))

# ===== 8. 还原快照（剥 tier，回到未标注状态）=====
_restore = [{k: v for k, v in m.items() if k not in ("blocked", "tier")} for m in _orig_models]
st, r = post_models(_restore)
check("还原快照 200", st == 200, (st, r))
if _local:
    check("还原后无 tier 残留", not entry(_local).get("tier"), entry(_local).get("tier"))
    st, ms = call("GET", "/api/llm/models", None, tsys)
    check("还原后 agent 名单回到启发式", _local not in (ms.get("agent") or []), ms.get("agent"))

print(f"\n{PASS[0]} PASS / {PASS[1]} FAIL")
exit(1 if PASS[1] else 0)
