# -*- coding: utf-8 -*-
"""Bug 修复回归 E2E：覆盖本轮 12 类修复。直接跑在 dev 后端 127.0.0.1:8000。"""
import os
import json
import time
import urllib.request
import urllib.error

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
OK, FAIL = [], []


def call(method, path, body=None, token=None, raw=False):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data) as r:
            b = r.read()
            return r.status, (b if raw else (json.loads(b) if b else {}))
    except urllib.error.HTTPError as e:
        b = e.read()
        try:
            return e.code, json.loads(b)
        except Exception:
            return e.code, b


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name + (" | " + str(extra)[:160] if not cond and extra else ""))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:200]))


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def stream(token, body):
    """消费 SSE，返回 (事件列表, 拼接文本)"""
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, json.dumps(body).encode()) as r:
        buf, events = "", []
        for chunk in iter(lambda: r.read(1), b""):
            pass  # 占位（下面整读）
    # 简化：整读再切
    req2 = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
    req2.add_header("Content-Type", "application/json")
    req2.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req2, json.dumps(body).encode()) as r:
        data = r.read().decode()
    for blk in data.split("\n\n"):
        line = next((l for l in blk.split("\n") if l.startswith("data: ")), None)
        if line:
            events.append(json.loads(line[6:]))
    return events, "".join(e.get("text", "") for e in events if e["type"] == "delta")


# ---------- 1. 登录错误形状（前端 401 豁免的依据） ----------
st, r = call("POST", "/api/auth/login", {"username": "zhang", "password": "wrong-pass"})
check("login 401 带明确 detail", st == 401 and "用户名或密码错误" in str(r.get("detail", "")), r)

tz = login("zhang")
tsec = login("zhaomin")
taud = login("qianjin")

# ---------- 2. 超长问题 → 流式端点返回 JSON 400（前端 res.ok 检查的依据） ----------
st, r = call("POST", "/api/chat/stream", {"query": "长" * 2500, "kb_ids": []}, tz)
check("chat 超长问题 400 JSON 错误", st == 400 and "2000" in str(r.get("detail", "")), (st, r))

# ---------- 3. regen：不重复插入提问、旧答案被删 ----------
ev, txt = stream(tz, {"query": "差旅住宿标准是多少", "kb_ids": []})
conv_id = next(e["conv_id"] for e in ev if e["type"] == "meta")
st, h1 = call("GET", f"/api/chat/history/{conv_id}", token=tz)
n_user1 = sum(1 for m in h1["messages"] if m["role"] == "user")
ev2, txt2 = stream(tz, {"query": "差旅住宿标准是多少", "kb_ids": [], "conv_id": conv_id, "regen": True})
st, h2 = call("GET", f"/api/chat/history/{conv_id}", token=tz)
n_user2 = sum(1 for m in h2["messages"] if m["role"] == "user")
n_asst2 = sum(1 for m in h2["messages"] if m["role"] == "assistant")
check("regen 后提问不重复（1条）", n_user1 == 1 and n_user2 == 1, (n_user1, n_user2))
check("regen 后旧答案已删（1条）", n_asst2 == 1, n_asst2)

# ---------- 4. 数据问答文案不再引用已删除的侧栏页 ----------
ev3, txt3 = stream(tz, {"query": "你好随便什么", "kb_ids": [], "scene": "data"})
check("data 场景无「侧栏」死引用", "侧栏" not in txt3 and "试试" in txt3, txt3[:120])

# ---------- 5. 超密级文档 meta 剥除 ----------
st, docs = call("GET", "/api/kb/documents?kb_id=1", token=tz)   # 制度库（全局公开）
check("文档列表无密级字段（去密级）", len(docs) >= 1 and all(
    "cls_label" not in d and "visible" not in d for d in docs),
    [(d["title"], list(d.keys())) for d in docs[:2]])
check("列表带运维字段（enabled/chunks）", all("enabled" in d and "chunks" in d for d in docs),
    [(d["title"], d.get("enabled"), d.get("chunks")) for d in docs[:2]])

# ---------- 6. 自定义角色用户不再 500 ----------
st, _ = call("POST", "/api/roleperm/roles", {"key": "bugfix_rev", "label": "修复验证角色"}, tsec)
st, r = call("POST", "/api/admin/users", {"username": "bugfixu1", "display_name": "修复验证",
                                          "dept": "测试", "role": "bugfix_rev", "clearance": 1,
                                          "password": "fix12345"}, tsec)
st, users = call("GET", "/api/admin/users", token=tsec)
u1 = next((x for x in users if x["username"] == "bugfixu1"), None)
check("自定义角色用户列表 200 且标签正确", st == 200 and u1 and u1["role_label"] == "自定义 · 修复验证角色",
      (st, u1))

# ---------- 7. 组长发布自己的库 → 直达保密审（不再死锁） ----------
st, mine = call("POST", "/api/kb/spaces", {"name": "组长自发布验证库"}, tz)
st, teams = call("GET", "/api/org/teams", token=tsec)
t_biao = next(t for t in teams if t["name"] == "标书编制组")   # owner=zhang=申请人
st, r = call("POST", f"/api/kb/spaces/{mine['id']}/publish", {"target": "org", "org_id": t_biao["id"]}, tz)
check("组长自发布 → pending_sec", st == 200 and r.get("status") == "pending_sec", (st, r))
st, aps = call("GET", "/api/approvals", token=tsec)
pub_ap = next((a for a in aps if a["kind"] == "kbspace_pub" and "组长自发布验证库" in a["obj"]
               and a["stage"] == 2), None)
check("保密审能看到该发布单（stage2）", pub_ap is not None, [(a["kind"], a["stage"], a["obj"]) for a in aps])
if pub_ap:
    st, r = call("POST", "/api/approvals/verdict", {"id": pub_ap["id"], "approve": True}, tsec)
    check("保密审通过 → published", st == 200, (st, r))
st, _ = call("POST", f"/api/kb/spaces/{mine['id']}/unpublish", {}, tz)
call("DELETE", f"/api/kb/spaces/{mine['id']}", None, tz)

# ---------- 8. sec 下载产物密级校验 ----------
st, _ = call("POST", "/api/admin/users", {"username": "bugfixu2", "display_name": "机密用户",
                                          "dept": "测试", "role": "user", "clearance": 4,
                                          "password": "fix12345"}, tsec)
t4 = login("bugfixu2", "fix12345")
ev4, _ = stream(t4, {"query": "生成一份测试文档", "kb_ids": []})
msg_id = next(e["msg_id"] for e in ev4 if e["type"] == "saved")
st, art = call("POST", "/api/chat/todoc", {"msg_id": msg_id}, t4)
time.sleep(4)   # 等沙箱子进程
st1, b1 = call("GET", f"/api/jobs/{art['id']}/artifact", token=t4, raw=True)
st2, b2 = call("GET", f"/api/jobs/{art['id']}/artifact", token=tsec, raw=True)
check("owner 可下载自己的产物", st1 == 200, st1)
check("sec 监督下载恒可（登记制回查）", st2 == 200 and (b2[:2] == b"PK" if isinstance(b2, bytes) else True), st2)

# ---------- 9. 已发布助手编辑 → 自动下线 ----------
st, ag = call("POST", "/api/agents", {"kind": "assistant", "name": "修复验证助手",
                                      "prompt": "你是修复验证助手，用于回归测试编辑行为。"}, tz)
st, _ = call("POST", f"/api/agents/{ag['id']}/publish", {"target": "global"}, tz)
aps = call("GET", "/api/approvals", token=tsec)[1]
ap = next(a for a in aps if a["kind"] == "agent_pub" and "修复验证助手" in a["obj"])
st, _ = call("POST", "/api/approvals/verdict", {"id": ap["id"], "approve": True}, tsec)
st, r = call("POST", f"/api/agents/{ag['id']}/update", {"name": "修复验证助手2",
             "prompt": "你是修复验证助手，编辑后的提示词，应当触发自动下线重新双审。"}, tz)
ags = call("GET", "/api/agents?kind=assistant", token=tz)[1]
a2 = next(a for a in ags if a["id"] == ag["id"])
check("已发布助手编辑 → 自动转私有", r.get("unpublished") is True and a2["pub_status"] == "private",
      (r, a2["pub_status"]))

# ---------- 10. 审计：limit 夹紧 + 链完整 ----------
st, logs = call("GET", "/api/audit/logs?limit=-1", token=taud)
check("负数 limit 夹紧为 1", st == 200 and len(logs) == 1, (st, len(logs) if st == 200 else logs))
st, ver = call("GET", "/api/audit/verify", token=taud)
check("审计哈希链完整", ver.get("ok") is True, ver)
st, csv = call("GET", "/api/audit/export", token=taud, raw=True)
body = csv if isinstance(csv, bytes) else b""
check("CSV 导出 200 且含 BOM 头", st == 200 and body[:3] == b"\xef\xbb\xbf", st)

# ---------- 清理验证数据 ----------
call("DELETE", "/api/admin/users/bugfixu1", token=tsec)
call("DELETE", "/api/admin/users/bugfixu2", token=tsec)
call("DELETE", f"/api/agents/{ag['id']}", token=tz)
st, _ = call("DELETE", "/api/roleperm/roles/bugfix_rev", token=tsec)
check("清理验证角色/用户/助手", st == 200, st)

print("\n==== 结果：%d 通过 / %d 失败 ====" % (len(OK), len(FAIL)))
for f in FAIL:
    print("  FAIL:", f)
raise SystemExit(1 if FAIL else 0)      # D129：有失败项即非零退出（此前恒为 0）
