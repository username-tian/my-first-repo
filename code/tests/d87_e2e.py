# -*- coding: utf-8 -*-
"""D87 E2E：生成菜单（文转图 gent2i / 视频制作 genvid）授权链。

语义：生成属受控业务能力——默认任何角色不配菜单；保密管理员（sec）在
「角色与权限」矩阵按角色开放；/api/gen/* 提交端点同校验（403），
前端侧栏/Chat 入口按登录回包 menus 过滤（Layout/router 守卫已有机制）。

链路断言：未授权 403 → sec 授权（写审计）→ 重登 menus 生效 → 提交 200 →
收权还原 → 403 复现。环境依赖：8087 imgserve（正向提交用例；不通则该步 SKIP）。
账号：sec 现场建 d87tmp（D57 互踢护栏），结束回收；user 角色菜单改动结束还原。
"""
import json
import os
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PWD_SEC = creds.sec_pwd()
TMP, TMP_PWD = "d87tmp", creds.tagged_pwd("87")
OK, FAIL = [], []


def fetch_raw(p, t):
    """取二进制产物：(状态码, 字节)。"""
    req = urllib.request.Request(BASE + p)
    req.add_header("Authorization", "Bearer " + t)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def call(m, p, b=None, t=None, timeout=300):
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


def login(u, p):
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, ("登录失败 " + u, st, r)
    return r


def main():
    t_sec = login("zhaomin", PWD_SEC)["token"]
    call("POST", "/api/admin/users",
         {"username": TMP, "display_name": "D87测试", "dept": "测试部",
          "role": "user", "password": TMP_PWD}, t=t_sec)
    r0 = login(TMP, TMP_PWD)
    t0 = r0["token"]

    # 快照 user 角色现有菜单（结束还原；D87 不在环境留授权痕）
    st, mx = call("GET", "/api/roleperm/matrix", t=t_sec)
    user_menus = [r_["menu"] for r_ in mx["rows"] if r_["cells"].get("user")]
    print(f"  [snapshot] user menus = {user_menus}")
    from _db import db_conn
    _db = db_conn()
    audit_base = _db.execute('SELECT COALESCE(MAX(id),0) FROM audit_logs').fetchone()[0]
    _db.close()

    # ---- T1 未授权：直调 API 提交 → 403（菜单闸门先于端点检查） ----
    st, r = call("POST", "/api/gen/t2i", {"prompt": "测试"}, t=t0)
    check("T1 未授权提交 t2i → 403", st == 403 and "未开通" in r.get("detail", ""), (st, r))
    st, r = call("POST", "/api/gen/vid", {"prompt": "测试"}, t=t0)
    check("T1b 未授权提交 vid → 403", st == 403, (st, r))

    # ---- T2 矩阵：gent2i/genvid 在分配池且默认全角色未勾 ----
    rows = {r_["menu"]: r_ for r_ in mx["rows"]}
    check("T2 矩阵含 gent2i/genvid（可分配）",
          "gent2i" in rows and "genvid" in rows
          and rows["gent2i"]["assignable"] and rows["genvid"]["assignable"],
          list(rows))
    check("T2b 默认未对 user 开放", "gent2i" not in user_menus and "genvid" not in user_menus)

    # ---- T3 sec 授权：user + gent2i + genvid（写审计） ----
    st, r = call("POST", "/api/roleperm/menus",
                 {"role": "user", "menus": user_menus + ["gent2i", "genvid"]}, t=t_sec)
    check("T3 sec 开放生成菜单", st == 200 and "gent2i" in r.get("menus", []), (st, r))

    # ---- T4 重登生效：登录回包 menus 含两菜单（路由守卫/侧栏据此显隐） ----
    r1 = login(TMP, TMP_PWD)
    menus1 = r1.get("user", {}).get("menus", [])
    check("T4 重登后 menus 含 gent2i/genvid",
          "gent2i" in menus1 and "genvid" in menus1, menus1)

    # ---- T5 授权后提交 t2i → 200（imgserve 不通则 SKIP 正向） ----
    eng_ok = True
    try:
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", 8087, timeout=3)
        c.request("GET", "/")            # imgserve 无 /health 路由——任何 HTTP 应答即在线
        eng_ok = c.getresponse().status < 500
    except Exception:
        eng_ok = False
    if eng_ok:
        st, r = call("POST", "/api/gen/t2i",
                     {"prompt": "D87授权链测试：一枚金色徽章", "size": "512x512"}, t=r1["token"])
        check("T5 授权后提交 t2i → 200 queued", st == 200 and r.get("job_id"), (st, r))
        # T5b 跑完整条正向链：轮询到 done（CPU 出图 12 步约 3-5 分钟）→ 下载产物验 PNG 头与尺寸。
        # 只验「提交受理」不验产物 = 半个正向（2026-11-25 补；同时验 D129 的 size 透传）。
        job = r.get("job_id")
        j, t0 = {}, time.time()
        for _ in range(160):
            st, j = call("GET", f"/api/gen/jobs/{job}", t=r1["token"])
            if st != 200 or j.get("status") in ("done", "failed"):
                break
            time.sleep(3)
        print(f"    T5b 任务 {j.get('status')}，耗时 {time.time() - t0:.0f}s{('，错误：' + j['error']) if j.get('error') else ''}")
        check("T5b 任务跑到 done", st == 200 and j.get("status") == "done" and j.get("artifact"), (st, j))
        st, blob = fetch_raw(f"/api/gen/jobs/{job}/artifact", t=r1["token"])
        size = ""
        if blob[:8] == b"\x89PNG\r\n\x1a\n":
            try:
                import io

                from PIL import Image
                size = "x".join(map(str, Image.open(io.BytesIO(blob)).size))
            except Exception:
                size = "?"
        check("T5b 产物可下载：PNG 头 + 512x512（size 透传生效）",
              st == 200 and len(blob) > 5000 and size == "512x512", (st, len(blob), size))
    else:
        print("SKIP 8087 imgserve 未启动——T5 提交正向未验证，SKIP≠通过")

    # ---- T6 收权还原：菜单回原样 → 重登 403 复现 ----
    st, _ = call("POST", "/api/roleperm/menus", {"role": "user", "menus": user_menus}, t=t_sec)
    check("T6 sec 收权还原", st == 200)
    r2 = login(TMP, TMP_PWD)
    menus2 = r2.get("user", {}).get("menus", [])
    check("T6b 重登后 menus 已无生成菜单", "gent2i" not in menus2, menus2)
    st, r = call("POST", "/api/gen/t2i", {"prompt": "测试"}, t=r2["token"])
    check("T6c 收权后提交 → 403 复现", st == 403, (st, r))

    # ---- T7 审计留痕：本轮 roleperm_menus 至少两条（开 + 收；按开场基线 id 截断） ----
    from _db import db_conn
    db = db_conn()
    n = db.execute('SELECT COUNT(*) FROM audit_logs WHERE action=? AND id>? AND "object" LIKE ?',
                   ("roleperm_menus", audit_base, "user ->%")).fetchone()[0]
    db.close()
    check("T7 授权/收权均写审计", n >= 2, n)

    # ---- T8 源码锚点 ----
    cfg = open(r"E:\hanhai\code\server\hanhai_server\config.py", encoding="utf-8").read()
    check("T8a ASSIGNABLE_MENUS 含两菜单", '"gent2i", "genvid"' in cfg)
    gen = open(r"E:\hanhai\code\server\hanhai_server\routers\gen.py", encoding="utf-8").read()
    check("T8b gen.py 菜单闸门", "gent2i" in gen and "未开通" in gen)
    rj = open(r"E:\hanhai\code\portal\src\router.js", encoding="utf-8").read()
    check("T8c 路由注册 gent2i/genvid", "gent2i:" in rj and "genvid:" in rj)
    lay = open(r"E:\hanhai\code\portal\src\views\Layout.vue", encoding="utf-8").read()
    check("T8d 侧栏分组/图标", "gent2i: Picture" in lay and "genvid: VideoCamera" in lay)
    cv = open(r"E:\hanhai\code\portal\src\views\Chat.vue", encoding="utf-8").read()
    # 2026-11-24 工作台改版：Chat 内生成入口自 D111 起已下线（menuSet 早已不在，本锚点此前一直为红）。
    # 改查现行机制：首页「专业工作台」入口按菜单过滤，且含文转图 / 视频制作两项
    check("T8e Chat 专业工作台入口受菜单约束", ".filter(p => hasMenu(p.key))" in cv
          and "key: 'gent2i'" in cv and "key: 'genvid'" in cv)

    # ---- 回收 ----
    call("DELETE", f"/api/admin/users/{TMP}", t=t_sec)

    print(f"\n==== D87: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
