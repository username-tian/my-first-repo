# -*- coding: utf-8 -*-
"""D45 专项 E2E：工作台信息有价值化——「系统状态·运行中」恒显空卡下线，改为资产计数卡
（我的技能 / 我的知识库，均为"我创建的"，点击直达对应页）；快捷入口补齐「助手与技能」。
后端面：/api/agents?kind=skill 与 /api/kb/spaces 的 mine 口径是计数唯一来源；
前端面：计数卡与入口 tile 均按 menus 守卫（无菜单不显示）。直接跑在 dev 后端 127.0.0.1:8000。"""
import os
import json
import urllib.error
import urllib.request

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
    tz, zhang = login_me("zhang")
    menus = set(zhang.get("menus", []))

    # ===== C 计数口径：mine 是「我创建的」，与列表页所见一致 =====
    st, skills = call("GET", "/api/agents?kind=skill", t=tz)
    check("C1 技能列表 200 且带 mine 口径", st == 200 and isinstance(skills, list)
          and all(("mine" in a and "owner" in a) for a in skills), (st, skills[:1]))
    st, kbs = call("GET", "/api/kb/spaces", t=tz)
    check("C2 知识库列表 200 且带 mine 口径", st == 200 and isinstance(kbs, list)
          and all(("mine" in s and "owner" in s) for s in kbs), (st, kbs[:1]))

    mine_sk = [a for a in skills if a["mine"]]
    mine_kb = [s for s in kbs if s["mine"]]
    shared = len(kbs) - len(mine_kb)
    check("C3 mine 严格等于 owner==本人（技能）",
          all(a["owner"] == "zhang" for a in mine_sk)
          and all(a["owner"] != "zhang" for a in skills if not a["mine"]), len(mine_sk))
    check("C4 mine 严格等于 owner==本人（知识库）",
          all(s["owner"] == "zhang" for s in mine_kb)
          and all(s["owner"] != "zhang" for s in kbs if not s["mine"]), len(mine_kb))
    print(f"     （zhang：自建技能 {len(mine_sk)}，自建库 {len(mine_kb)}，共享库 {shared}）")
    check("C5 演示账号有自建资产可显示（技能或库至少一项 >0）",
          len(mine_sk) + len(mine_kb) > 0, (len(mine_sk), len(mine_kb)))

    # ===== G 菜单守卫：计数卡/入口 tile 依赖的菜单在位；最近对话接口不受影响 =====
    check("G1 业务岗菜单含 assistant（助手与技能入口可显示）", "assistant" in menus, sorted(menus))
    check("G2 业务岗菜单含 kb（知识库入口可显示）", "kb" in menus, sorted(menus))
    st, hist = call("GET", "/api/chat/history", t=tz)
    check("G3 最近对话接口 200（面板数据源不受影响）", st == 200 and isinstance(hist, list), st)

    # 三员不碰业务：sec 无 chat/kb/assistant 菜单 → 工作台不出现计数卡（前端 v-if 守卫）
    _, zhaomin = login_me("zhaomin")
    msec = set(zhaomin.get("menus", []))
    check("G4 sec 无业务菜单 → 计数卡不显示（v-if 守卫成立的前提）",
          not ({"assistant", "kb", "chat"} & msec), sorted(msec))

    print(f"\n==== D45: {len(OK)} 通过, {len(FAIL)} 失败 ====")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
