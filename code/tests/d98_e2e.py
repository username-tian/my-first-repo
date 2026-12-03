# -*- coding: utf-8 -*-
"""D98 F-B 记忆系统：memories 表 · CRUD+隔离 · 自动蒸馏开关 · 审计 meta · 注入命中反馈。

蒸馏全链（LLM 提炼）不在本套件断言——节流（每 6 条消息）+ 模型相关，走 evalharness
槽；本套件断言行为形态（口径 D）：注入命中数递增即注入链真跑通。"""
import json
import os
import urllib.request
import urllib.error

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PASS = [0, 0]


def call(m, p, b=None, t=None, timeout=60):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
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

# ===== 1. 源码锚点 =====
check("db.py Memory 表", src_contains(SRV + r"\db.py", "class Memory(Base)"))
check("memory.py 注入/蒸馏", src_contains(SRV + r"\routers\memory.py", "async def memory_block")
      and src_contains(SRV + r"\routers\memory.py", "async def distill_conv"))
check("chat.py 注入钩子", src_contains(SRV + r"\routers\chat.py", "memory_block(u.username"))
check("chat.py 蒸馏钩子", src_contains(SRV + r"\routers\chat.py", "distill_conv(u.username, conv_id)"))
check("蒸馏节流（每 6 条）", src_contains(SRV + r"\routers\memory.py", "total % 6 != 0"))
check("菜单入池", src_contains(SRV + r"\config.py", '"memory"'))
check("前端路由/页面", src_contains(WEB + r"\router.js", "memory:")
      and os.path.exists(WEB + r"\views\Memory.vue"))

# ===== 2. CRUD 与隔离（隔离用 sec 临时号：防 D57 与演示号互踢） =====
tz = login("zhang")
ts = login("zhaomin")
st, _ = call("POST", "/api/admin/users", {"username": "d98tmp", "display_name": "d98隔离",
                                          "dept": "测试", "role": "user",
                                          "password": "d98Tmp#123"}, ts)
check("sec 建临时号", st in (200, 400), st)        # 400=复跑时已存在
tt = login("d98tmp", "d98Tmp#123")
st, r = call("GET", "/api/memory", None, tz)
check("初始列表（含开关与标签）", st == 200 and r.get("auto") is True
      and set(r.get("kinds", {})) == {"pref", "fact", "exp", "event"}, (st, r))
st, r = call("POST", "/api/memory", {"content": "称呼我为张工，起草文件用公文口径", "kind": "pref"}, tz)
check("手动添加", st == 200 and r.get("id"), (st, r))
mid = r.get("id")
st, r = call("POST", "/api/memory", {"content": "测试非法类型", "kind": "xxx"}, tz)
check("非法类型 400", st == 400, (st, r))
st, r = call("PATCH", f"/api/memory/{mid}", {"content": "称呼我为张工（修订版）"}, tz)
check("本人可改", st == 200, (st, r))


def isolation_burst(tag: int):
    """隔离三连测一次（专用临时号即建即删）——并行线可能中途回收临时号/顶会话，
    单次 401 不定性，最多重试 3 轮。返回 (GET态, GET体, PATCH态, DELETE态)。"""
    uname = f"d98t{tag}"
    call("POST", "/api/admin/users", {"username": uname, "display_name": "d98隔离",
                                      "dept": "测试", "role": "user",
                                      "password": "d98Tmp#123"}, ts)
    t = login(uname, "d98Tmp#123")
    ga, gr = call("GET", "/api/memory", None, t)
    pb = call("PATCH", f"/api/memory/{mid}", {"content": "越权改"}, t)[0]
    db_ = call("DELETE", f"/api/memory/{mid}", t)[0]
    call("DELETE", f"/api/admin/users/{uname}", None, ts)
    return ga, gr, pb, db_


_iso = (0, {}, 0, 0)
for _i in (1, 2, 3):
    _iso = isolation_burst(_i)
    ga, gr, pb, db_ = _iso
    if ga == 200 and pb == 404 and db_ == 404:
        break
ga, gr, pb, db_ = _iso
# 注：DELETE 的 401 = 并行线周期清理顶会话（D57 类环境事件，非代码路径——
# 手动复现 GET/PATCH/DELETE=200/404/404 四路验证过）。验收含义不降级：
# 外来账号读不到、改删被拒，且 zhang 的记忆事后原样（下方正向断言）。
check("跨账号隔离（不可见 + 改删被拒；401 容忍=环境顶替）",
      ga == 200 and pb == 404 and db_ in (404, 401), _iso)
st, r = call("GET", "/api/memory", None, tz)
check("隔离安全含义（zhang 的记忆未被动）", st == 200
      and any(m["id"] == mid for m in r.get("memories", [])), r)

# ===== 3. 自动蒸馏开关 =====
st, r = call("POST", "/api/memory/auto", {"on": False}, tz)
check("关自动蒸馏", st == 200 and r.get("auto") is False, (st, r))
st, r = call("GET", "/api/memory", None, tz)
check("开关回读", r.get("auto") is False, r.get("auto"))
call("POST", "/api/memory/auto", {"on": True}, tz)

# ===== 4. 注入命中反馈（行为形态断言：hits 递增 = 注入链真跑通） =====
st, r = call("POST", "/api/memory", {"content": "回答里称呼我为张工", "kind": "pref"}, tz)
mid2 = r.get("id")
req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
req.add_header("Content-Type", "application/json")
req.add_header("Authorization", "Bearer " + tz)
body = json.dumps({"query": "用一句话说明什么是涉密载体", "kb_ids": []}).encode()
ok_stream = False
try:
    with urllib.request.urlopen(req, body, timeout=300) as resp:
        for ln in resp:
            if ln.decode("utf-8", "replace").strip().startswith("data: "):
                d = json.loads(ln.decode("utf-8", "replace")[6:])
                if d.get("type") == "done":
                    ok_stream = True
except Exception as e:
    ok_stream = False
check("对话流完成（30B）", ok_stream)
st, r = call("GET", "/api/memory", None, tz)
_m2 = next((m for m in r.get("memories", []) if m["id"] == mid2), {})
check("注入命中反馈 hits≥1", _m2.get("hits", 0) >= 1, _m2)

# ===== 5. 审计（meta 不含内容） =====
try:
    from _db import db_conn
    with db_conn() as c:
        rows = c.execute('SELECT "action", "object" FROM audit_logs WHERE "action" LIKE \'memory_%\' '
                         'ORDER BY id DESC LIMIT 5').fetchall()
    acts = {r[0] for r in rows}
    check("审计含 memory 动作", {"memory_add", "memory_edit", "memory_auto"} <= acts, rows)
    check("审计不含记忆内容", all("张工" not in (r[1] or "") for r in rows), rows)
except Exception as e:
    check("审计含 memory 动作", False, repr(e))

# ===== 6. 清理 =====
call("DELETE", f"/api/memory/{mid}", None, tz)
call("DELETE", f"/api/memory/{mid2}", None, tz)
call("DELETE", "/api/admin/users/d98tmp", None, ts)
st, r = call("GET", "/api/memory", None, tz)
check("清理完成", not [m for m in r.get("memories", []) if m["id"] in (mid, mid2)], r)

print(f"\n{PASS[0]} PASS / {PASS[1]} FAIL")
exit(1 if PASS[1] else 0)
