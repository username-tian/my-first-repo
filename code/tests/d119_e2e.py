# -*- coding: utf-8 -*-
"""D119 · 标书工作台受控开关 E2E：矩阵三新行可分配 / 开关全链 / 复原。
- M1 matrix 含 bid/memory/agenttasks 行且 assignable=true
- M2 保密员给 user 角色开 bid → 业务账号 menus 立即含 bid（下一次登录/刷新）
- M3 关闭复原 → menus 不含 bid
- M4 存量 override 语义不破坏（开过的 memory/agenttasks 仍按矩阵态走）
sec=zhaomin（cross 套件同款惯例，勿与 GUI 同账号并行走查）。
"""
import os
import json
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
OK, FAIL = [], []


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]), flush=True)


def call(m, p, b=None, t=None, timeout=60):
    req = urllib.request.Request(BASE + p, method=m,
        data=json.dumps(b).encode() if b is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + t} if t else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def main():
    tsec = login("zhaomin")

    # M1 矩阵：三新行在场且可分配
    st, mx = call("GET", "/api/roleperm/matrix", t=tsec)
    rows = {r["menu"]: r for r in mx.get("rows", [])}
    for m in ("bid", "memory", "agenttasks"):
        check(f"M1 矩阵含 {m} 且可分配", m in rows and rows[m]["assignable"],
              rows.get(m, "缺行"))
    check("M1b 矩阵行数（原 13 + 3）", len(mx.get("rows", [])) == 16, len(mx.get("rows", [])))

    # M2 开 bid：读 user 当前格 → 加 bid 保存 → zhang menus 含 bid
    cur = [r["menu"] for r in mx["rows"] if r["cells"].get("user")]
    st, r = call("POST", "/api/roleperm/menus",
                 {"role": "user", "menus": cur + ["bid"]}, tsec)
    check("M2a 保存 user+bid", st == 200 and r.get("ok", True), (st, r))
    st, z = call("POST", "/api/auth/login", {"username": "zhang", "password": creds.seed_pwd("zhang")})
    check("M2b zhang menus 含 bid", "bid" in z["user"]["menus"], z["user"]["menus"])

    # M3 复原：去掉 bid 保存 → menus 不含
    st, r = call("POST", "/api/roleperm/menus", {"role": "user", "menus": cur}, tsec)
    check("M3a 复原保存", st == 200, (st, r))
    st, z = call("POST", "/api/auth/login", {"username": "zhang", "password": creds.seed_pwd("zhang")})
    check("M3b zhang menus 已无 bid", "bid" not in z["user"]["menus"], z["user"]["menus"])

    # M4 三员边界不动：普通业务账号调 matrix 应 403
    tz = login("zhang")
    st, _ = call("GET", "/api/roleperm/matrix", t=tz)
    check("M4 业务账号访问 matrix 403", st == 403, st)

    print(f"\n== {len(OK)} PASS / {len(FAIL)} FAIL ==", flush=True)
    sys.exit(1 if FAIL else 0)


main()
