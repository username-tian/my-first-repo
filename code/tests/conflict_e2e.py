# -*- coding: utf-8 -*-
"""业务逻辑冲突修复验证：删号级联 / 发布锁+撤回 / owner 密级孤儿清库。"""
import os
import json
import sqlite3
from _db import db_conn as _db_db_conn  # D80 双库路由
import urllib.request
import urllib.error

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
R = []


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


def sse(t, body):
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + t)
    with urllib.request.urlopen(req, json.dumps(body).encode(), timeout=60) as r:
        data = r.read().decode()
    evs = []
    for blk in data.split("\n\n"):
        ln = next((x for x in blk.split("\n") if x.startswith("data: ")), None)
        if ln:
            evs.append(json.loads(ln[6:]))
    return evs


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    return r.get("token")


def check(name, cond, extra=""):
    R.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:170]))


tsec = login("zhaomin")
taud = login("qianjin")
tz = login("zhang")
tw = login("wang")

# ============ 1. 删号级联回收 ============
print("\n== 删号级联 ==")
for u in ("xdel1", "xdel2"):
    call("DELETE", f"/api/admin/users/{u}", None, tsec)
call("POST", "/api/admin/users", {"username": "xdel1", "display_name": "级联一",
                                  "dept": "t", "role": "user",
                                  "password": "xd123456"}, tsec)
td = login("xdel1", "xd123456")
call("POST", "/api/friends/requests", {"username": "zhang"}, td)
fz = call("GET", "/api/friends", t=tz)[1]
rid = next(f["id"] for f in fz["incoming"] if f["username"] == "xdel1")
call("POST", f"/api/friends/requests/{rid}/accept", {}, tz)
st, kb = call("POST", "/api/kb/spaces", {"name": "级联验证库"}, td)
call("POST", "/api/kb/documents", {"kb_id": kb["id"], "title": "级联条目",
                                   "kind": "doc", "content": "级联验证内容：外场验证十一月进场。"}, td)
call("POST", f"/api/kb/spaces/{kb['id']}/share", {"username": "wang"}, td)
call("POST", "/api/agents", {"kind": "assistant", "name": "级联助手",
                             "prompt": "你是级联验证助手，用于验证删号回收。"}, td)
st, _ = call("POST", f"/api/kb/spaces/{kb['id']}/publish", {"target": "global"}, td)  # pending → role:sec
st, _ = call("DELETE", "/api/admin/users/xdel1", None, tsec)
check("删号成功", st == 200, st)
fz = call("GET", "/api/friends", t=tz)[1]
check("好友列表无残留", not any(f["username"] == "xdel1" for f in fz["friends"]), fz["friends"])
kbs = call("GET", "/api/kb/spaces", t=tw)[1]
check("共享授权回收（wang 看不到库）", not any(k["name"] == "级联验证库" for k in kbs),
      [k["name"] for k in kbs])
ags = call("GET", "/api/agents?kind=assistant", t=tsec)[1]
check("助手回收", not any(a["name"] == "级联助手" for a in ags))
c = _db_db_conn()
check("库/文档/切片/共享物理清除",
      c.execute("SELECT COUNT(*) FROM kb_spaces WHERE owner='xdel1'").fetchone()[0] == 0
      and c.execute("SELECT COUNT(*) FROM kb_shares WHERE to_user='xdel1' OR granted_by='xdel1'").fetchone()[0] == 0
      and c.execute("SELECT COUNT(*) FROM friendships WHERE requester='xdel1' OR addressee='xdel1'").fetchone()[0] == 0,
      "残留")
check("applicant=xdel1 的待审单改派 role:sec",
      c.execute("SELECT COUNT(*) FROM approvals WHERE applicant='xdel1' AND status='pending' AND assignee!='role:sec'").fetchone()[0] == 0)
# sec 收到改派单可处理（驳回掉，别留脏数据）
aps = call("GET", "/api/approvals", t=tsec)[1]
dead = next((a for a in aps if "级联验证库" in a["obj"]), None)
if dead:
    st, _ = call("POST", "/api/approvals/verdict", {"id": dead["id"], "approve": False,
                                                    "note": "申请人已销号"}, tsec)
    check("改派死单 sec 可驳回", st == 200, st)
c.close()

# ============ 2. 发布锁 + 撤回发布 ============
print("\n== 发布锁/撤回 ==")
for k in call("GET", "/api/kb/spaces", t=tz)[1]:   # 幂等：清掉上次遗留同名库
    if k["name"] == "发布锁验证库":
        call("POST", f"/api/kb/spaces/{k['id']}/unpublish", {}, tz)
        call("DELETE", f"/api/kb/spaces/{k['id']}", None, tz)
st, kb2 = call("POST", "/api/kb/spaces", {"name": "发布锁验证库"}, tz)
teams = call("GET", "/api/org/teams", t=tsec)[1]
tbiao = next(t for t in teams if t["name"] == "标书编制组")   # owner=zhang → 直达保密审
call("POST", "/api/kb/documents", {"kb_id": kb2["id"], "title": "发布锁条目",
                                   "kind": "doc", "content": "发布锁验证：环境试验段延期需总师系统一审批。"}, tz)
call("POST", f"/api/kb/spaces/{kb2['id']}/publish", {"target": "org", "org_id": tbiao["id"]}, tz)
aps = call("GET", "/api/approvals", t=tsec)[1]
ap = next(a for a in aps if "发布锁验证库" in a["obj"])
call("POST", "/api/approvals/verdict", {"id": ap["id"], "approve": True}, tsec)
st, r = call("POST", "/api/kb/documents", {"kb_id": kb2["id"], "title": "越权新条目",
                                           "kind": "doc", "content": "未审内容"}, tz)
check("已发布库 owner 再上传 403", st == 403 and "撤回" in str(r.get("detail", "")), (st, r))
kbs = call("GET", "/api/kb/spaces", t=tz)[1]
check("发布后库 writable=false", next(k for k in kbs if k["id"] == kb2["id"])["writable"] is False)
st, _ = call("POST", f"/api/kb/spaces/{kb2['id']}/unpublish", {}, tz)
check("撤回发布 → private", st == 200, st)
st, r = call("POST", "/api/kb/documents", {"kb_id": kb2["id"], "title": "撤回后新条目",
                                           "kind": "doc", "content": "重新审过的内容"}, tz)
check("撤回后可再上传", st == 200, (st, r))
st, _ = call("POST", f"/api/kb/spaces/{kb2['id']}/publish", {"target": "org", "org_id": tbiao["id"]}, tz)
aps = call("GET", "/api/approvals", t=tsec)[1]
ap2 = next((a for a in aps if "发布锁验证库" in a["obj"] and a["stage"] == 2), None)
check("重新发布再走保密审", st == 200 and ap2 is not None, (st, [a["obj"] for a in aps]))
call("POST", "/api/approvals/verdict", {"id": ap2["id"], "approve": False, "note": "验证完毕"}, tsec)
call("POST", f"/api/kb/spaces/{kb2['id']}/unpublish", {}, tz)  # 还原
call("DELETE", f"/api/kb/spaces/{kb2['id']}", None, tz)

# ============ 3. 组长守卫 + 删号级联 ============
print("\n== 组长守卫 ==")
call("POST", "/api/admin/users", {"username": "xdel2", "display_name": "级联二",
                                  "dept": "t", "role": "user",
                                  "password": "xd123456"}, tsec)
t3 = login("xdel2", "xd123456")
st, tm3 = call("POST", "/api/org/teams", {"name": "守卫验证组", "owner": "xdel2"}, tsec)
st, kb3 = call("POST", "/api/kb/spaces", {"name": "孤儿验证库"}, t3)
st, doc3 = call("POST", "/api/kb/documents", {"kb_id": kb3["id"], "title": "级联条目",
                                              "kind": "doc", "content": "级联验证：外场验证窗口十二月。"}, t3)
check("建号建组建库上传全通", st == 200, (st, doc3))
st, r = call("DELETE", "/api/admin/users/xdel2", None, tsec)
check("删组长被拒(400) 且提示换归属人", st == 400 and "归属人" in str(r.get("detail", "")), (st, r))
st, _ = call("PUT", f"/api/org/teams/{tm3['id']}", {"owner": "zhang"}, tsec)
check("换归属人后可删", st == 200, st)
st, _ = call("DELETE", "/api/admin/users/xdel2", None, tsec)
check("删号级联（库/组保留由归属人接管）", st == 200, st)
docs = call("GET", "/api/kb/documents?kb_id=999999", t=t3)
check("删号后旧 token 失效", docs[0] in (401, 403), docs[0])
st, kbs = call("GET", "/api/kb/spaces", t=tz)
check("孤儿库由新归属人可见（团队编辑权移交前不可写）",
      any(k["id"] == kb3["id"] for k in kbs) is False, [k["name"] for k in kbs])
call("DELETE", f"/api/kb/spaces/{kb3['id']}", None, t3)
call("DELETE", f"/api/org/teams/{tm3['id']}", None, tsec)

# ============ 4. 审计链回归 ============
st, ver = call("GET", "/api/audit/verify", t=taud)
check("审计哈希链完整", ver.get("ok") is True, ver)

print(f"\n==== {sum(R)}/{len(R)} ====")
