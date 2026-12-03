# -*- coding: utf-8 -*-
"""D100 F8 建组申请-审批 · F9 坐席授权 license · F5 数据预警（锚点 + API 全链 + 进程内预警）。"""
import asyncio
import json
import os
import sys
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
check("F8 申请端点", src_contains(SRV + r"\routers\admin.py", '"/org/team-apply"'))
check("F8 审批建组分枝", src_contains(SRV + r"\routers\admin.py", 'a.kind == "team_create"'))
check("F9 licensing 模块", src_contains(SRV + r"\licensing.py", "def fingerprint")
      and src_contains(SRV + r"\licensing.py", "def make_license"))
check("F9 端点", src_contains(SRV + r"\routers\admin.py", '"/license"')
      and src_contains(SRV + r"\routers\admin.py", '"/admin/license"'))
check("F5 预警", src_contains(SRV + r"\routers\sched.py", "async def daily_alerts"))
check("前端：Org 双视角/审批标签/授权卡", src_contains(WEB + r"\views\Org.vue", "openApply")
      and src_contains(WEB + r"\views\Approval.vue", "team_create")
      and src_contains(WEB + r"\views\SysSet.vue", "licDlg"))
check("发证工具", os.path.exists(r"E:\hanhai\tools\make_license.py"))

tz = login("zhang")
ts = login("zhaomin")
tsys = login("sunlei")

# ===== 2. F9 license 全链 =====
st, r = call("GET", "/api/license", None, tsys)
check("sys 查授权状态", st == 200 and len(r.get("fingerprint", "")) == 24
      and isinstance(r.get("warnings"), list), (st, r))
st, r = call("GET", "/api/license", None, tz)
check("业务账号 403", st == 403, st)
os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, r"E:\hanhai\code\server")
from hanhai_server.licensing import make_license, fingerprint  # noqa: E402

lic = make_license(fingerprint(), 3, 1, 30)
st, r = call("POST", "/api/admin/license", {"license": lic}, tsys)
check("上传合法 license", st == 200 and r.get("seats") == 3, (st, r))
st, r = call("GET", "/api/license", None, tsys)
check("状态回读（licensed/占用）", r.get("licensed") is True and r.get("seats") == 3
      and r.get("used", 0) >= 1, r)
st, r = call("POST", "/api/admin/license", {"license": lic[:-4] + "aaaa"}, tsys)
check("篡改 license 400", st == 400, (st, r))

# ===== 3. F8 建组申请-审批全链 =====
st, r = call("POST", "/api/org/team-apply", {"name": "d100测试组", "leader": "wang",
                                             "note": "d100 回归"}, tz)
check("业务提交建组申请", st == 200 and r.get("ok"), (st, r))
st, r = call("POST", "/api/org/team-apply", {"name": "d100测试组", "leader": "wang"}, tz)
check("重复申请 400", st == 400, (st, r))
st, aps = call("GET", "/api/approvals", None, ts)
row = next((a for a in aps if a["kind"] == "team_create" and a["obj"] == "d100测试组"), None)
check("审批中心出现建组单", bool(row), len(aps))
st, r = call("POST", "/api/approvals/verdict", {"id": row["id"], "approve": True}, ts)
check("sec 通过即建组", st == 200, (st, r))
st, teams = call("GET", "/api/org/teams", None, ts)
tm = next((t for t in teams if t["name"] == "d100测试组"), None)
check("组建成（组长=拟任）", tm and tm["owner"] == "wang", tm)
# 驳回路径
st, _ = call("POST", "/api/org/team-apply", {"name": "d100驳回组", "leader": "wang"}, tz)
st, aps = call("GET", "/api/approvals", None, ts)
row2 = next((a for a in aps if a["kind"] == "team_create" and a["obj"] == "d100驳回组"), None)
st, r = call("POST", "/api/approvals/verdict", {"id": row2["id"], "approve": False,
                                                "note": "d100 驳回回归"}, ts)
check("驳回路径", st == 200 and r.get("status") == "rejected", (st, r))
st, teams = call("GET", "/api/org/teams", None, ts)
check("驳回不建组", not any(t["name"] == "d100驳回组" for t in teams))

# ===== 4. F5 预警（进程内：超席场景直调） =====
from hanhai_server.routers.sched import daily_alerts  # noqa: E402
from _db import db_conn                              # noqa: E402
with db_conn() as c:
    c.execute("UPDATE settings SET value=? WHERE key='license'",
              (make_license(fingerprint(), 1, 1, 30),))   # 坐席=1 → 必超席
asyncio.run(daily_alerts())
with db_conn() as c:
    hit = c.execute("SELECT COUNT(*) FROM notifications WHERE title='数据预警' "
                    "AND body LIKE '%超席%'").fetchone()[0]
    aud = c.execute("SELECT COUNT(*) FROM audit_logs WHERE action='alert' "
                    "AND \"object\" LIKE '%超席%'").fetchone()[0]
check("超席预警通知三员", hit >= 1, hit)
check("预警入审计链", aud >= 1, aud)

# ===== 5. 清理 =====
call("DELETE", f"/api/org/teams/{tm['id']}", None, ts)
with db_conn() as c:
    c.execute("DELETE FROM settings WHERE key='license'")          # 撤测试 license
    c.execute("DELETE FROM notifications WHERE title='数据预警'")
st, teams = call("GET", "/api/org/teams", None, ts)
check("清理完成", not any(t["name"].startswith("d100") for t in teams))

print(f"\n{PASS[0]} PASS / {PASS[1]} FAIL")
exit(1 if PASS[1] else 0)
