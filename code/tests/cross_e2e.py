# -*- coding: utf-8 -*-
"""全功能交叉 E2E：业务主链路 + 功能间联动。每场景自清理。"""
import json
import time
import urllib.request
import urllib.error

import os
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
RESULTS = []


def call(m, p, b=None, t=None, raw=False):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=30) as r:
            bb = r.read()
            return r.status, (bb if raw else (json.loads(bb) if bb else {}))
    except urllib.error.HTTPError as e:
        bb = e.read()
        try:
            return e.code, json.loads(bb)
        except Exception:
            return e.code, bb


def sse(t, body):
    # 2026-11-26：超时 60 → 240 秒。默认档现在是登记为强档的本地 4B，带 16 个工具的首轮提示词冷预填
    # 就要一分多钟（实测预填约 44 token/秒），60 秒会在「授权-检索联动」第一问上读超时崩溃——
    # 崩在授权做到一半，下一次运行就带着上次的授权状态去跑「未授权时」断言（见下方清理）
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + t)
    with urllib.request.urlopen(req, json.dumps(body).encode(), timeout=240) as r:
        data = r.read().decode()
    evs = []
    for blk in data.split("\n\n"):
        ln = next((x for x in blk.split("\n") if x.startswith("data: ")), None)
        if ln:
            evs.append(json.loads(ln[6:]))
    full = "".join(e["text"] for e in evs if e["type"] == "delta")
    return evs, full


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    return (st, r["token"], r["user"]) if st == 200 else (st, None, r)


def check(sc, name, cond, extra=""):
    RESULTS.append((sc, name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + f"[{sc}] " + name + ("" if cond else "  <<< " + str(extra)[:180]))


def section(sc):
    print(f"\n===== {sc} =====")


# 临时账号
tsec = login("zhaomin")[1]
taud = login("qianjin")[1]
tz = login("zhang")[1]
tw = login("wang")[1]

# 幂等清理：上次运行可能遗留的测试用户与关系。
# 2026-11-26 修订：先删遗留的「交叉验证组」再删用户——上次运行若崩在 E 段做到一半，xtest1 是这个组的
# 归属人且带着科研课题库的使用权，删用户会被拒，这一轮就带着「已授权」状态去跑「未授权时检索不到」
# （实测假红一次）。删除结果要核对，没删干净就停，不带着脏状态往下跑。
for _t in call("GET", "/api/org/teams", t=tsec)[1] or []:
    if _t.get("name") == "交叉验证组":
        call("DELETE", f"/api/org/teams/{_t['id']}", None, tsec)
_bad = {}
for _u in ("xtest1", "xtest2", "xlei", "xroleu"):
    _st, _r = call("DELETE", f"/api/admin/users/{_u}", None, tsec)
    if _st not in (200, 404):
        _bad[_u] = (_st, _r)
if _bad:
    raise SystemExit(f"清理失败，停止运行（避免带着上次的授权状态跑断言）：{_bad}")
from _db import db_conn as _db_db_conn  # D80 双库路由
# 2026-11-25 修订：此前写死连仓库里早已停用的 SQLite 文件（E:\hanhai\code\server\hanhai.db），
# D80 换 PostgreSQL 后这段清理一直打在旧库上、没清到运行库。改走 _db.db_conn()：
# 运行库是什么就连什么（PG / SQLite / 隔离实例的临时库）
_c = _db_db_conn()
_c.execute("DELETE FROM friendships WHERE requester LIKE 'xtest%' OR addressee LIKE 'xtest%' OR requester LIKE 'xlei%' OR addressee LIKE 'xlei%'")
_c.execute("DELETE FROM account_requests WHERE username IN ('xlei','xtest1','xtest2')")
_c.execute("DELETE FROM chunks WHERE doc_id IN (SELECT id FROM documents WHERE kb_id IN (SELECT id FROM kb_spaces WHERE name IN ('交叉测试库','发布验证库')))")
_c.execute("DELETE FROM documents WHERE kb_id IN (SELECT id FROM kb_spaces WHERE name IN ('交叉测试库','发布验证库'))")
_c.execute("DELETE FROM kb_shares WHERE kb_id IN (SELECT id FROM kb_spaces WHERE name IN ('交叉测试库','发布验证库'))")
_c.execute("DELETE FROM kb_spaces WHERE name IN ('交叉测试库','发布验证库')")
_c.commit()
_c.close()

# ============ B. 附件 + 转文档 + 修订文档 + 下载 ============
section("B 对话产物链")
st, r = call("POST", "/api/admin/users", {"username": "xtest1", "display_name": "交叉测试一",
                                  "dept": "测试", "role": "user",
                                  "password": "xt123456"}, tsec)
print("  建号返回:", st, r)
tx = login("xtest1", "xt123456")
check("B", "临时用户建号可登录", tx[0] == 200, tx)
tx = tx[1]
# 上传 txt 附件（无独立 upload API 前端走 /api/files multipart —— 这里用边界法：直接对话）
evs, full = sse(tx, {"query": "帮我总结一句话", "kb_ids": []})
mid = next(e["msg_id"] for e in evs if e["type"] == "saved")
check("B", "普通问答落库有 msg_id", bool(mid))
st, art = call("POST", "/api/chat/todoc", {"msg_id": mid}, tx)
check("B", "转文档（新档）", st == 200 and art.get("id"), (st, art))
time.sleep(4)
st, b = call("GET", f"/api/jobs/{art['id']}/artifact", t=tx, raw=True)
check("B", "下载新档 docx", st == 200 and b[:2] == b"PK", (st, b[:8]))
# 修订文档（file_id 批注副本）随 D79 标注模块下线：该链路断言移除（2026-11-16）

# ============ E. 团队授权 → 检索可见性联动 ============
section("E 授权-检索联动")
# kb_ids 省略 = None = 检索全部可见库（[] 是"不检索"）
evs1, _ = sse(tx, {"query": "试验分几个阶段"})
c1 = next(e for e in evs1 if e["type"] == "citations")
check("E", "未授权时检索不到科研课题库内容",
      all(r["doc_title"] != "XX 型号试验大纲" for r in c1["records"]), c1)
# sec 授使用权限：把 xtest1 加进试验评审组（该组已授权科研课题库）
# 幂等：清掉上次运行遗留的同名组
for t in call("GET", "/api/org/teams", t=tsec)[1]:
    if t["name"] == "交叉验证组":
        call("DELETE", f"/api/org/teams/{t['id']}", None, tsec)
st, tm = call("POST", "/api/org/teams", {"name": "交叉验证组", "owner": "xtest1"}, tsec)
check("E", "sec 建组（归属人=新用户）", st == 200, (st, tm))
twang = tw   # D57 同账号单点互斥：此处再登录会把 63 行的 tw 顶掉，导致 I 段用 tw 查审批 401
kbs = call("GET", "/api/kb/spaces", t=twang)[1]   # 科研课题库仅试验评审组可见，用 wang 视角取
ky = next(k for k in kbs if k["name"] == "科研课题库")
st, _ = call("POST", "/api/org/kb-grants", {"kb_id": ky["id"], "team_id": tm["id"], "can_edit": False}, tsec)
check("E", "授予使用权", st == 200, st)
evs2, _ = sse(tx, {"query": "试验分几个阶段"})
c2 = next(e for e in evs2 if e["type"] == "citations")
check("E", "授权后立即检索到试验大纲",
      any(r["doc_title"] == "XX 型号试验大纲" for r in c2["records"]), c2)
st, _ = call("DELETE", f"/api/org/teams/{tm['id']}", None, tsec)
evs3, _ = sse(tx, {"query": "试验分几个阶段"})
c3 = next(e for e in evs3 if e["type"] == "citations")
check("E", "解组（授权回收）后检索回落",
      all(r["doc_title"] != "XX 型号试验大纲" for r in c3["records"]), c3)

# ============ F. 停用 → 会话失效 ============
section("F 停用-会话")
st, _ = call("POST", "/api/admin/users/patch", {"username": "xtest1", "active": False}, tsec)
st, me = call("GET", "/api/me", t=tx)
check("F", "停用后旧 token 即失效", st in (401, 403), (st, me))
st, r = call("POST", "/api/auth/login", {"username": "xtest1", "password": "xt123456"})
check("F", "停用后登录 403", st == 403, st)
call("POST", "/api/admin/users/patch", {"username": "xtest1", "active": True}, tsec)
st, r = call("POST", "/api/auth/login", {"username": "xtest1", "password": "xt123456"})
check("F", "启用后可登录", st == 200, st)
tx = r["token"]

# ============ G. 改密 → 旧 token 失效 ============
section("G 改密-会话")
st, r = call("POST", "/api/me/password", {"old_password": "xt123456", "new_password": "xt654321"}, tx)
check("G", "改密成功", st == 200, r)
st, _ = call("GET", "/api/me", t=tx)
check("G", "改密后旧 token 401", st == 401, st)
st, r = call("POST", "/api/auth/login", {"username": "xtest1", "password": "xt654321"})
check("G", "新密码可登录", st == 200, st)
tx = r["token"]

# ============ H. 好友全流程 + 共享联动 ============
section("H 好友-共享联动")
call("POST", "/api/admin/users", {"username": "xtest2", "display_name": "交叉测试二",
                                  "dept": "测试", "role": "user",
                                  "password": "xt123456"}, tsec)
ty = login("xtest2", "xt123456")[1]
print("  [diag] tx /api/me:", call("GET", "/api/me", t=tx))
st, _ = call("POST", "/api/friends/requests", {"username": "xtest2"}, tx)
check("H", "发起好友申请", st == 200, st)
fr = call("GET", "/api/friends", t=ty)[1]
check("H", "对方收到待审", len(fr["incoming"]) == 1, fr)
st, _ = call("POST", f"/api/friends/requests/{fr['incoming'][0]['id']}/accept", {}, ty)
check("H", "接受好友", st == 200, st)
# xtest1 建库传文档 → 共享给 xtest2 → xtest2 检索命中 + 只读
st, kb = call("POST", "/api/kb/spaces", {"name": "交叉测试库"}, tx)
st, doc = call("POST", "/api/kb/documents", {"kb_id": kb["id"], "title": "交叉测试条目",
                                             "kind": "doc", "content": "交叉验证共享检索：雨林古树茶产地云南西双版纳。"}, tx)
check("H", "建库+自动定级上传", st == 200, (st, doc))
st, _ = call("POST", f"/api/kb/spaces/{kb['id']}/share", {"username": "xtest2"}, tx)
check("H", "共享给好友", st == 200, st)
evs, _ = sse(ty, {"query": "雨林古树茶产地", "kb_ids": [kb["id"]]})
ch = next(e for e in evs if e["type"] == "citations")
check("H", "共享后对方检索命中", len(ch["records"]) >= 1, ch)
st, r = call("POST", "/api/kb/documents", {"kb_id": kb["id"], "title": "越权写",
                                           "kind": "doc", "content": "x"}, ty)
check("H", "共享库只读（写 403）", st == 403, (st, r))
# 解除好友 → 共享自动撤销
st, _ = call("DELETE", "/api/friends/xtest2", None, tx)
check("H", "解除好友", st == 200, st)
kbs = call("GET", "/api/kb/spaces", t=ty)[1]
check("H", "解除后共享库消失", all(k["id"] != kb["id"] for k in kbs),
      [k["name"] for k in kbs])
evs, _ = sse(ty, {"query": "雨林古树茶产地", "kb_ids": [kb["id"]]})
ch = next(e for e in evs if e["type"] == "citations")
check("H", "解除后检索不再命中", len(ch["records"]) == 0, ch)
call("DELETE", f"/api/kb/spaces/{kb['id']}", None, tx)

# ============ I. 非组长双审发布 + 成员可见 + 通知 ============
section("I 双审发布联动")
st, kb2 = call("POST", "/api/kb/spaces", {"name": "发布验证库"}, tz)
call("POST", "/api/kb/documents", {"kb_id": kb2["id"], "title": "发布验证条目",
                                   "kind": "doc", "content": "发布验证：外场验证需在十一月完成准备工作。"}, tz)
# zhang 是 制度编写组(team3, owner wang)成员 → 非组长发布
teams = call("GET", "/api/org/teams", t=tsec)[1]
t3 = next(t for t in teams if t["name"] == "制度编写组")
st, r = call("POST", f"/api/kb/spaces/{kb2['id']}/publish", {"target": "org", "org_id": t3["id"]}, tz)
check("I", "成员发起发布 → pending_leader", st == 200 and r["status"] == "pending_leader", (st, r))
aps = call("GET", "/api/approvals", t=tw)[1]
s1 = next((a for a in aps if a["kind"] == "kbspace_pub" and "发布验证库" in a["obj"]), None)
check("I", "组长(wang)看到内容审", s1 is not None and s1["stage"] == 1, [(a["obj"], a["stage"]) for a in aps])
st, _ = call("POST", "/api/approvals/verdict", {"id": s1["id"], "approve": True}, tw)
aps = call("GET", "/api/approvals", t=tsec)[1]
s2 = next((a for a in aps if a["kind"] == "kbspace_pub" and "发布验证库" in a["obj"]), None)
check("I", "内容审过 → sec 收到保密审", s2 is not None and s2["stage"] == 2, [(a["obj"], a["stage"]) for a in aps])
st, _ = call("POST", "/api/approvals/verdict", {"id": s2["id"], "approve": True}, tsec)
check("I", "保密审通过", st == 200, st)
evs, _ = sse(tw, {"query": "外场验证需在十一月完成什么", "kb_ids": [kb2["id"]]})
ch = next(e for e in evs if e["type"] == "citations")
check("I", "组长发布后检索命中", len(ch["records"]) >= 1, ch)
# D118 起 GET /api/notifications 返回 {unread, items}（原为裸 list）——双形态容错
nt_raw = call("GET", "/api/notifications", t=tz)[1]
nt = nt_raw if isinstance(nt_raw, list) else nt_raw.get("items", [])
check("I", "申请人收到发布通过通知", any("发布" in n["title"] for n in nt), [n["title"] for n in nt])
call("DELETE", f"/api/kb/spaces/{kb2['id']}", None, tz)

# ============ J. 开户申请全流程 ============
section("J 开户申请")
st, _ = call("POST", "/api/account-requests", {"username": "xlei", "display_name": "许雷",
                                               "dept": "综合处", "reason": "交叉测试开户"})
check("J", "登录页提交申请", st == 200, st)
reqs = call("GET", "/api/account-requests", t=tsec)[1]
rq = next((x for x in reqs if x["username"] == "xlei" and x["status"] == "pending"), None)
check("J", "sec 看到申请", rq is not None)
st, r = call("POST", f"/api/account-requests/{rq['id']}/verdict",
             {"approve": True, "role": "user", "password": "xl123456"}, tsec)
check("J", "审批开通建号", st == 200, (st, r))
st, _, u = login("xlei", "xl123456")
# D104 修订：菜单断言从硬编码（曾含 approval）改为与角色权限页配置一致——
# approval 等属可配置项，硬编码把配置当契约（配置漂移即假失败）；验收含义
# 不降级：登录返回必须精确等于「dash 恒有 + matrix 中 user 勾选项」。
# D129 修订：业务预设角色另有恒有菜单 org / appearance / sched（保存矩阵不再丢它们，
# 不进矩阵、不可关）——期望集加上这三项，仍然精确相等
_mx = call("GET", "/api/roleperm/matrix", t=tsec)[1]
_expect = {"dash", "org", "appearance", "sched"} | {r["menu"] for r in _mx["rows"] if r["cells"].get("user")}
check("J", "新号可登录且菜单正确", st == 200 and set(u["menus"]) == _expect, (u["menus"], sorted(_expect)))
st, _ = call("POST", f"/api/account-requests/{rq['id']}/verdict", {"approve": True, "role": "user", "password": "xl123456"}, tsec)
check("J", "重复审批被拒（404）", st == 404, st)

# ============ K. 自定义角色全流程 + 占用保护 ============
section("K 自定义角色")
st, _ = call("POST", "/api/roleperm/roles", {"key": "xrole", "label": "交叉角色"}, tsec)
st, _ = call("POST", "/api/roleperm/menus", {"role": "xrole", "menus": ["chat", "kb"]}, tsec)
st, _ = call("POST", "/api/admin/users", {"username": "xroleu", "display_name": "角色用户",
                                          "dept": "测试", "role": "xrole",
                                          "password": "xr123456"}, tsec)
st, _, u = login("xroleu", "xr123456")
check("K", "自定义角色登录菜单=矩阵配置", st == 200 and u["menus"] == ["dash", "chat", "kb"], u)
st, r = call("DELETE", "/api/roleperm/roles/xrole", None, tsec)
check("K", "占用中删角色被拒 400", st == 400, (st, r))
st, _ = call("POST", "/api/admin/users/patch", {"username": "xroleu", "role": "user"}, tsec)
st, _ = call("DELETE", "/api/roleperm/roles/xrole", None, tsec)
check("K", "改绑后删角色成功", st == 200, st)

# ============ L. 审计过滤/导出 ============
section("L 审计")
st, logs = call("GET", "/api/audit/logs?username=zhang&days=1&limit=50", t=taud)
check("L", "按人+时间过滤", st == 200 and all(l["user"] == "zhang" for l in logs), st)
st, csv = call("GET", "/api/audit/export?username=zhang", t=taud, raw=True)
check("L", "CSV 导出 BOM + 行数", st == 200 and csv[:3] == b"\xef\xbb\xbf" and csv.count(b"\n") >= 5, st)
st, ver = call("GET", "/api/audit/verify", t=taud)
check("L", "哈希链完整", ver.get("ok") is True, ver)

# ============ O. LLM 模型端点（全员） ============
section("O LLM")
st, m = call("GET", "/api/llm/models", t=tx)
check("O", "普通用户可取模型列表", st == 200 and "models" in m, (st, m))
st, m = call("GET", "/api/llm/models", t=login("sunlei")[1])
check("O", "sys 亦可", st == 200, st)

# ============ 清理 ============
section("清理")
for u in ("xtest1", "xtest2", "xlei", "xroleu"):
    st, _ = call("DELETE", f"/api/admin/users/{u}", None, tsec)
    print(f"  del {u}: {st}")
import sqlite3
c = _db_db_conn()
c.execute("DELETE FROM friendships WHERE requester LIKE 'xtest%' OR addressee LIKE 'xtest%'")
c.execute("DELETE FROM account_requests WHERE username='xlei'")
c.execute("DELETE FROM notifications WHERE username IN ('xtest1','xtest2','xlei','xroleu')")
c.commit()
c.close()

print("\n========== 总结 ==========")
fails = [(s, n) for s, n, ok in RESULTS if not ok]
print(f"共 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
for s, n in fails:
    print(f"  FAIL [{s}] {n}")
raise SystemExit(1 if fails else 0)     # D129：有失败项即非零退出（此前恒为 0，按退出码统计会漏）
