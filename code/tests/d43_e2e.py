# -*- coding: utf-8 -*-
"""D43 专项 E2E：三员菜单去交叉——审计员不再挂「审批中心」（系统内没有任何轮到 audit 的
审批单，空页即废弃入口）；sec 的保密审/开户与业务岗组长内容审不受影响；审批接口对 audit
返回空列表（而非 403，属监督可看可不管，与 _actionable 口径一致）。
直接跑在 dev 后端 127.0.0.1:8000。"""
import json
import urllib.error
import urllib.request

import os
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
OK, FAIL = [], []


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


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def login_me(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"], r.get("user", r)


def main():
    # ===== M 菜单矩阵：三员各归其位，业务岗不动 =====
    tz, zhang = login_me("zhang")
    ta, zhaomin = login_me("zhaomin")
    ts, sunlei = login_me("sunlei")          # sys（demo 种子账号）
    tq, qianjin = login_me("qianjin")        # audit 审计员（demo 种子账号）

    mz = set(zhang.get("menus", []))
    check("M1 业务岗保留 approval（组长内容审入口）", "approval" in mz, sorted(mz))
    msec = set(zhaomin.get("menus", []))
    check("M2 sec 职能齐全：approval/org/usersec/roleperm/screen",
          {"approval", "org", "usersec", "roleperm", "screen"} <= msec, sorted(msec))
    check("M3 sec 无业务功能菜单（分保）",
          not ({"chat", "kb", "friends", "sched"} & msec), sorted(msec))   # codelab 随 D79 下线移出断言
    maud = set(qianjin.get("menus", []))
    check("M4 audit 不再挂审批中心（空页废弃入口）", "approval" not in maud, sorted(maud))
    check("M5 audit 职能收为 审计链+大屏+皮肤", maud == {"audit", "screen", "appearance"}, sorted(maud))
    msys = set(sunlei.get("menus", []))
    check("M6 sys 职能不交叉（无 approval，含 sysset/screen）",
          "approval" not in msys and "sysset" in msys, sorted(msys))

    # ===== A 审批接口口径不变（菜单收口 ≠ 接口砍掉；audit 看到空列表） =====
    st, rows = call("GET", "/api/approvals", None, tq)
    check("A1 audit 查审批列表仍 200（监督可看，内容为空）",
          st == 200 and rows == [], (st, rows))
    st, rows = call("GET", "/api/approvals", None, tz)
    check("A2 业务岗查审批列表 200（组长内容审不受影响）", st == 200 and isinstance(rows, list), st)

    print(f"\n===== d43_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
