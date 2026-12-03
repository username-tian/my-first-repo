# -*- coding: utf-8 -*-
"""D93 E2E：三员互不侵犯——管理账号身份不由界面变更。

背景（用户实锤质疑）：保密管理员建号下拉可造 sec/audit/sys；后端 user_create/
user_patch 同样放行；user_reset_pwd/user_delete 对三员目标无限制——sec 可重置
sys 密码=变相接管，能造 aud=自己指定监督者，三员分立形同虚设。

断言：创建三员 403×3；提任三员 403；对三员目标启停/重置密码/删除 403；
业务用户全链（建/停/重置/删）不受影响；乱值角色 400；源码锚点。
账号：sec 现场建 d93tmp（业务角色）作操作对象，结束回收。
"""
import json
import os
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PWD_SEC = creds.sec_pwd()
TMP, TMP_PWD = "d93tmp", creds.tagged_pwd("93")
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
    print(("[PASS] " if cond else "[FAIL] ") + name + ("" if cond else f"  <<< {str(extra)[:240]}"))


def main():
    _, r = call("POST", "/api/auth/login", {"username": "zhaomin", "password": PWD_SEC})
    t_sec = r["token"]

    # ---- T1 创建三员角色：一律 403 ----
    for role, label in (("sys", "系统管理员"), ("audit", "审计员"), ("sec", "保密管理员")):
        st, r = call("POST", "/api/admin/users",
                     {"username": f"d93bad{role}", "display_name": "越权",
                      "dept": "t", "role": role, "password": "Passw0rd123"}, t=t_sec)
        check(f"T1 创建{label} → 403", st == 403 and "三员" in r.get("detail", ""), (st, r))

    # ---- T2 业务角色创建正常 ----
    st, r = call("POST", "/api/admin/users",
                 {"username": TMP, "display_name": "D93测试", "dept": "测试部",
                  "role": "user", "password": TMP_PWD}, t=t_sec)
    check("T2 创建业务用户 → 200", st == 200, (st, r))

    # ---- T3 提任三员 → 403 ----
    st, r = call("POST", "/api/admin/users/patch",
                 {"username": TMP, "role": "sys"}, t=t_sec)
    check("T3 提任系统管理员 → 403", st == 403 and "三员" in r.get("detail", ""), (st, r))

    # ---- T4/T5 对三员目标：启停/改角色 → 403 ----
    st, r = call("POST", "/api/admin/users/patch",
                 {"username": "sunlei", "active": False}, t=t_sec)
    check("T4 停用系统管理员 → 403", st == 403, (st, r))
    st, r = call("POST", "/api/admin/users/patch",
                 {"username": "qianjin", "role": "user"}, t=t_sec)
    check("T4b 改审计员角色 → 403", st == 403, (st, r))

    # ---- T6 重置三员密码 → 403（变相接管暗道） ----
    st, r = call("POST", "/api/admin/users/reset_pwd",
                 {"username": "sunlei", "new_password": "Hacked0r1"}, t=t_sec)
    check("T6 重置系统管理员密码 → 403", st == 403 and "三员" in r.get("detail", ""), (st, r))

    # ---- T7 删除三员 → 403 ----
    st, r = call("DELETE", "/api/admin/users/qianjin", t=t_sec)
    check("T7 删除审计员 → 403", st == 403, (st, r))

    # ---- T8 业务用户全链不受影响（停用/恢复/重置/删除） ----
    st, _ = call("POST", "/api/admin/users/patch", {"username": TMP, "active": False}, t=t_sec)
    ok1 = st == 200
    st, _ = call("POST", "/api/admin/users/patch", {"username": TMP, "active": True}, t=t_sec)
    ok2 = st == 200
    st, _ = call("POST", "/api/admin/users/reset_pwd",
                 {"username": TMP, "new_password": "NewPass93X"}, t=t_sec)
    ok3 = st == 200
    st, _ = call("DELETE", f"/api/admin/users/{TMP}", t=t_sec)
    check("T8 业务用户 停/启/重置/删 全通", ok1 and ok2 and ok3 and st == 200,
          (ok1, ok2, ok3, st))

    # ---- T9 乱值角色 → 400（护栏不吞正常校验） ----
    st, r = call("POST", "/api/admin/users",
                 {"username": "d93bad9", "display_name": "x", "dept": "",
                  "role": "hacker", "password": "Passw0rd123"}, t=t_sec)
    check("T9 非法角色 → 400", st == 400, (st, r))

    # ---- T10 源码锚点 ----
    ap = open(r"E:\hanhai\code\server\hanhai_server\routers\admin.py", encoding="utf-8").read()
    n = ap.count("_guard_admin_target(")
    check("T10a 后端护栏定义+四端点接入（≥5 处）", n >= 5, n)
    check("T10b create 角色池不含三员", '"user", "data", "scene", *cfg.CUSTOM_ROLES' in ap
          and '"sec", "audit", "sys"' not in ap.split("def _guard_admin_target")[0].split("user_create")[-1][:900])
    uv = open(r"E:\hanhai\code\portal\src\views\Usersec.vue", encoding="utf-8").read()
    check("T10c 前端建号下拉无三员选项",
          '<el-option value="sec"' not in uv and '<el-option value="audit"' not in uv
          and '<el-option value="sys"' not in uv)
    check("T10d 三员行操作禁用", "isAdminRow" in uv)

    print(f"\n==== D93: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
