# -*- coding: utf-8 -*-
"""授权闭环 E2E（D129）：经真实接口验证「藏入口必须拦请求」与角色矩阵的恒有菜单。

- A 角色矩阵：业务预设角色保存过矩阵后，组织与团队 / 外观 / 定时任务 三个恒有菜单不丢
      （线上实测：user 角色保存过一次矩阵，这三项就从 /api/me 的菜单里消失了）；
- B 菜单闸门：三员账号不得经接口访问业务数据（对话 / 知识库 / 定时任务 / 助手）；
      保密员的组织页、系统管理员的技能上架页需要的只读入口放行；
- C 自定义角色：没开对话 / 知识库菜单时接口 403，开了才 200；
- D 智能任务：请求体点名未开放的模型 → 400（此前原样透传，可绕过「按人开放」）；
- E 模型配置保存：系统管理员把配置原样存回 → 200（此前 updated_by 解包写错，必 500）。

账号：sec / sys / audit 三个管理号 + sec 建的临时号（测完删除，D57 护栏：不占演示业务号）。
用法：cd code/tests && BASE=http://127.0.0.1:8765 python -X utf8 authz_gate_e2e.py
"""
import json
import os
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PW = creds.seed_pwd("admin")          # 线上演示口令漂移时用 PWD_ADMIN / E2E_DEMO_PWD 覆盖（_creds 集中取数）
OK, FAIL = [], []
FIXED = {"org", "appearance", "sched"}


def call(method, path, body=None, token=None, timeout=60):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:240]))


def login(u, p):
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def main():
    tag = str(int(time.time()) % 100000)
    t_sec = login(os.environ.get("SEC_USER", "zhaomin"), os.environ.get("PWD_SEC", PW))
    t_sys = login(os.environ.get("SYS_USER", "sunlei"), os.environ.get("PWD_SYS", PW))
    t_aud = login(os.environ.get("AUDIT_USER", "qianjin"), os.environ.get("PWD_AUDIT", PW))
    made_users, made_roles = [], []

    def new_user(name, role):
        pwd = "Az#" + tag + name
        st, r = call("POST", "/api/admin/users", {"username": name, "display_name": "授权测试", "role": role,
                                                  "password": pwd}, token=t_sec)
        assert st == 200, ("建临时号失败", st, r)
        made_users.append(name)
        return login(name, pwd)

    st, mx = call("GET", "/api/roleperm/matrix", token=t_sec)
    assert st == 200, ("读取角色矩阵失败", st, mx)
    user_menus = [r_["menu"] for r_ in mx["rows"] if r_["cells"].get("user")]
    try:
        # ---------- A ----------
        print("A 角色矩阵恒有菜单")
        u_tok = new_user("azuser" + tag, "user")
        st, me = call("GET", "/api/me", token=u_tok)
        check("A1 新建 user 账号带齐恒有菜单", st == 200 and FIXED <= set(me.get("menus", [])), me.get("menus"))
        toggle = "bid" if "bid" not in user_menus else "chat"          # 随便拨动一个可分配项，触发一次保存
        saved = sorted(set(user_menus) ^ {toggle})
        st, r = call("POST", "/api/roleperm/menus", {"role": "user", "menus": saved}, token=t_sec)
        check("A2 保密员保存矩阵 200，返回的菜单含恒有项", st == 200 and FIXED <= set(r.get("menus", [])), (st, r))
        st, me = call("GET", "/api/me", token=u_tok)
        check("A3 保存后 user 账号仍有 组织与团队/外观/定时任务", FIXED <= set(me.get("menus", [])), me.get("menus"))
        check("A3 被拨动的可分配项确实生效", (toggle in me.get("menus", [])) == (toggle in saved), (toggle, saved))

        # ---------- B ----------
        print("B 三员经接口访问业务数据")
        business = [("GET", "/api/chat/history"), ("POST", "/api/chat/stream", {"query": "x", "kb_ids": []}),
                    ("GET", "/api/kb/documents"), ("POST", "/api/retrieval", {"query": "x"}),
                    ("GET", "/api/sched"), ("GET", "/api/agents")]
        for tok, who in ((t_sec, "保密员"), (t_aud, "审计员"), (t_sys, "系统管理员")):
            for item in business:
                m, p, *b = item
                if who == "系统管理员" and (m, p) == ("GET", "/api/agents"):
                    continue                                   # 系统管理员的技能上架页需要读技能列表，见下方放行断言
                st, _r = call(m, p, b[0] if b else None, token=tok)
                check(f"B {who} {m} {p} → 403（预期拒绝）", st == 403, st)
        st, _r = call("GET", "/api/kb/spaces", token=t_sec)
        check("B 保密员 GET /api/kb/spaces → 200（组织与团队页要用）", st == 200, st)
        st, _r = call("GET", "/api/agents?kind=skill", token=t_sys)
        check("B 系统管理员 GET /api/agents → 200（技能上架页要用）", st == 200, st)
        st, _r = call("GET", "/api/kb/spaces", token=u_tok)
        check("B 业务账号 GET /api/kb/spaces → 200", st == 200, st)

        # ---------- C ----------
        print("C 自定义角色")
        key = "azrole" + tag
        st, _r = call("POST", "/api/roleperm/roles", {"key": key, "label": "授权测试角色"}, token=t_sec)
        assert st == 200, ("建自定义角色失败", st, _r)
        made_roles.append(key)
        c_tok = new_user("azcust" + tag, key)
        for m, p, body in (("GET", "/api/chat/history", None), ("GET", "/api/kb/spaces", None),
                           ("GET", "/api/sched", None)):
            st, _r = call(m, p, body, token=c_tok)
            check(f"C 未授权的自定义角色 {m} {p} → 403", st == 403, st)
        st, _r = call("POST", "/api/roleperm/menus", {"role": key, "menus": ["chat", "kb", "assistant"]}, token=t_sec)
        assert st == 200, ("给自定义角色开菜单失败", st, _r)
        for m, p in (("GET", "/api/chat/history"), ("GET", "/api/kb/spaces"), ("GET", "/api/agents")):
            st, _r = call(m, p, token=c_tok)
            check(f"C 开通后 {m} {p} → 200", st == 200, st)
        st, _r = call("GET", "/api/sched", token=c_tok)
        check("C 自定义角色拿不到定时任务（恒有项只属业务预设角色）", st == 403, st)
        st, me = call("GET", "/api/me", token=c_tok)
        check("C 自定义角色菜单 = dash + 勾选项", set(me.get("menus", [])) == {"dash", "chat", "kb", "assistant"},
              me.get("menus"))

        # ---------- D ----------
        print("D 智能任务模型校验")
        st, r = call("POST", "/api/agent/run", {"goal": "整理一份本周工作要点", "model": "__ghost__"}, token=u_tok)
        check("D 点名未开放的模型 → 400 且说明不可用", st == 400 and "不可用" in str(r.get("detail", "")), (st, r))
        st, r = call("POST", "/api/agent/run", {"goal": "整理一份本周工作要点"}, token=u_tok)
        check("D 不指定模型 → 200 建任务", st == 200 and r.get("id"), (st, r))

        # ---------- E ----------
        print("E 模型配置保存")
        st, cfg = call("GET", "/api/llm/config", token=t_sys)
        assert st == 200, ("读取模型配置失败", st, cfg)
        body = {"base_url": cfg.get("base_url") or "http://127.0.0.1:1/v1",
                "models": [{"name": "az-chat", "type": "chat", "enabled": True, "is_default": True}]}
        st, r = call("POST", "/api/llm/config", body, token=t_sys)
        check("E 系统管理员保存模型配置 → 200", st == 200, (st, r))
        st, r = call("GET", "/api/llm/config", token=t_sys)
        check("E 保存后可读回", st == 200 and any(m.get("name") == "az-chat" for m in r.get("models", [])), (st, r))
    finally:
        for n in made_users:
            st, _r = call("DELETE", f"/api/admin/users/{n}", token=t_sec)
            print(f"  [cleanup] 临时号 {n} 删除 -> {st}")
        for k in made_roles:
            st, _r = call("DELETE", f"/api/roleperm/roles/{k}", token=t_sec)
            print(f"  [cleanup] 自定义角色 {k} 删除 -> {st}")
        st, _r = call("POST", "/api/roleperm/menus", {"role": "user", "menus": user_menus}, token=t_sec)
        print(f"  [restore] user 菜单还原 -> {st}")
        # 模型配置还原为空库原样（无对话模型）：仅隔离实例适用；线上跑请在 finally 前保存原配置
    print(f"\n===== authz_gate_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    for f in FAIL:
        print("  FAIL:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
