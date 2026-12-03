# -*- coding: utf-8 -*-
"""D63 治理域 E2E：审批中心（开户+双审发布）· 审计（D57 顶替入链/分页筛选/哈希链/只读）·
好友团队（D62 组长直管）· 用户安全 · 组织 · 角色菜单 · 系统设置 · 越权矩阵。
直接跑在 127.0.0.1:8000；临时数据 t63gov_* 用完清理；角色菜单/系统设置改完还原。
注意：并发会话策略 max_sessions=1（D57 单点在线），同账号每次登录顶掉旧 token——
TOKENS 登记表 + call_as 自动重登可免疫；刻意验证 401 的场景用裸 call。"""
import os
import json
import sqlite3
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
DB = r"E:\hanhai\code\server\hanhai.db"
OK, FAIL = [], []
TAG = "t63gov"

# 团队事实（建库时种子）：1=试验评审组(wang) 3=制度编写组(wang, zhang 是成员)
TEAM1, TEAM3 = 1, 3
APPLY_LIMIT_NOTE = []


def call(m, p, b=None, t=None, timeout=30, raw=False):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    tries = 0
    while True:
        try:
            with urllib.request.urlopen(req, d, timeout=timeout) as r:
                blob = r.read()
                if raw:
                    return r.status, blob
                try:
                    return r.status, json.loads(blob or b"{}")
                except Exception:
                    return r.status, {"_raw": blob[:200]}
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read())
            except Exception:
                return e.code, {}
        except Exception as e:
            tries += 1
            if tries >= 3:
                return -1, {"err": str(e)[:150]}
            time.sleep(12)   # 连接失败/超时：等守护拉起后重试


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:260]))


TOKENS = {}


def login(user, pwd=None):
    pwd = creds.seed_pwd(user) if pwd is None else pwd
    for i in range(3):
        st, r = call("POST", "/api/auth/login", {"username": user, "password": pwd})
        # 500/503 多为并行压测下 SQLite 锁竞争（busy_timeout 5s 被长事务顶穿），瞬态：
        # 等 12s 重试；401/403 等确定性失败立即抛
        if st in (500, 502, 503, 504) and i < 2:
            time.sleep(12)
            continue
        break
    assert st == 200, ("login fail", user, st, r)
    TOKENS[user] = r["token"]
    return r


def call_as(user, m, p, b=None, pwd=None, raw=False):
    """带登记表调用：401 自动重登一次；连接失败由 call 内部 12s 重试。"""
    st, r = None, None
    for _ in range(2):
        tok = TOKENS.get(user)
        if not tok:
            login(user, pwd)
            tok = TOKENS[user]
        st, r = call(m, p, b, t=tok, raw=raw)
        if st == 401:
            TOKENS.pop(user, None)
            continue
        return st, r
    return st, r


def db_exec(fn):
    # D83：D80 迁移漏网之鱼——本套件此前仍连旧 hanhai.db（SQLite 时代残留），B2 计数
    # 断言在陈旧库上"空真"、B5b 首次真查状态即 None 崩溃。换 _db.db_conn（PG 主库
    # 双态路由 + qmark 适配，lambda 体 c.execute(...).fetchone() 原样兼容）。
    from _db import db_conn
    conn = db_conn()
    try:
        return fn(conn)
    finally:
        conn.close()


def approval_count():
    return db_exec(lambda c: c.execute(
        "SELECT COUNT(*) FROM approvals").fetchone()[0])


def kb_state(kb_id):
    return db_exec(lambda c: c.execute(
        "SELECT pub_status, org_id, scope FROM kb_spaces WHERE id=?",
        (kb_id,)).fetchone())


def team_members(tid):
    st, rows = call_as("wang", "GET", "/api/org/teams")
    for t in rows or []:
        if t["id"] == tid:
            return t["members"], rows
    return None, rows


# ============================================================ A 审批中心·开户
def sec_a():
    print("\n========== A 审批中心（开户申请流） ==========")
    login("zhaomin")
    st, rows = call_as("zhaomin", "GET", "/api/account-requests")
    check("A1 sec 可读待审申请列表", st == 200 and isinstance(rows, list), (st, rows))

    st, r = call("POST", "/api/account-requests",
                 {"username": f"{TAG}_a", "display_name": "开户通过验证",
                  "dept": "D63测试处", "reason": "D63 治理域 E2E 开户通过路径"})
    if st == 429:
        APPLY_LIMIT_NOTE.append("A 开户apply 429（进程内限流 5/h/IP，重启服务即重置）")
    check("A2 提交开户申请（公开端点）", st == 200, (st, r))

    st, rows = call_as("zhaomin", "GET", "/api/account-requests")
    mine = [x for x in rows if x["username"] == f"{TAG}_a"]
    check("A3 申请进入 sec 待审列表（pending）",
          st == 200 and mine and mine[0]["status"] == "pending", (st, mine))

    st, rows = call_as("zhaomin", "GET", "/api/account-requests")
    rid = mine[0]["id"] if mine else 0
    # 弱密码开通应被拒
    st, r = call_as("zhaomin", "POST", f"/api/account-requests/{rid}/verdict",
                    {"approve": True, "role": "user", "password": "short"})
    check("A4 弱初始密码审批 400", st == 400, (st, r))
    # 通过路径
    st, r = call_as("zhaomin", "POST", f"/api/account-requests/{rid}/verdict",
                    {"approve": True, "role": "user", "password": creds.created_pwd()})
    check("A5 sec 审批通过（status=approved）", st == 200 and r.get("status") == "approved", (st, r))
    lg = login(f"{TAG}_a", creds.created_pwd())
    check("A6 开通新号可登录", bool(lg.get("token")), lg)
    st, r = call_as("zhaomin", "POST", f"/api/account-requests/{rid}/verdict",
                    {"approve": True, "role": "user", "password": creds.created_pwd()})
    check("A7 已处理单再审批 404", st == 404, (st, r))

    # 拒绝路径
    st, r = call("POST", "/api/account-requests",
                 {"username": f"{TAG}_b", "display_name": "开户拒绝验证",
                  "dept": "D63测试处", "reason": "D63 拒绝路径"})
    if st == 429:
        APPLY_LIMIT_NOTE.append(f"A 拒绝路径 apply 429（进程内限流 5/h/IP，重启服务即重置）: {r}")
    st, rows = call_as("zhaomin", "GET", "/api/account-requests")
    rb = [x for x in rows if x["username"] == f"{TAG}_b" and x["status"] == "pending"]
    check("A8 第二笔申请进入待审", bool(rb), rows)
    if rb:
        st, r = call_as("zhaomin", "POST", f"/api/account-requests/{rb[0]['id']}/verdict",
                        {"approve": False, "note": "测试拒绝"})
        check("A9 sec 拒绝（status=rejected）",
              st == 200 and r.get("status") == "rejected", (st, r))
    st, r = call("POST", "/api/auth/login",
                 {"username": f"{TAG}_b", "password": creds.created_pwd()})
    check("A10 被拒用户名未开通（登录 401）", st == 401, (st, r))
    st, rows = call_as("zhaomin", "GET", "/api/account-requests")
    done = [x for x in rows if x["username"] in (f"{TAG}_a", f"{TAG}_b")]
    check("A11 已审状态与经手人正确",
          all(x["status"] in ("approved", "rejected") and x["handled_by"] == "zhaomin"
              for x in done) and len(done) == 2, done)


# ============================================================ B D58 口径
def sec_b():
    print("\n========== B D58 口径（共享只读不走审批 / 发布走双审） ==========")
    login("zhang"); login("zhaomin"); login("wang")
    st, r = call_as("zhang", "POST", "/api/kb/spaces", {"name": "D63共享验证库"})
    kb1 = r["id"]
    st, r = call_as("zhang", "POST", "/api/kb/spaces", {"name": "D63发布验证库"})
    kb2 = r["id"]
    st, r = call_as("zhang", "POST", "/api/kb/spaces", {"name": "D63驳回验证库"})
    kb3 = r["id"]
    check("B0 zhang 建 3 个临时个人库", all(isinstance(k, int) for k in (kb1, kb2, kb3)))

    # 共享只读（好友即时授权，不产生审批单）
    n0 = approval_count()
    st, r = call_as("zhang", "POST", f"/api/kb/spaces/{kb1}/share", {"username": "wang"})
    check("B1 知识库共享给好友（只读即时生效）", st == 200, (st, r))
    st, sh = call_as("zhang", "GET", f"/api/kb/spaces/{kb1}/shares")
    check("B1b 共享记录可见", st == 200 and any(x["to_user"] == "wang" for x in sh), (st, sh))
    st, ap = call_as("zhaomin", "GET", "/api/approvals")
    n1 = approval_count()
    check("B2 共享只读不产生审批单（D58：列表不出现 + 计数不变）",
          n1 == n0 and not any("共享" in (x.get("obj") or "") for x in ap), (n0, n1))

    # 发布 → 双审（stage1 组长内容审 → stage2 保密审）
    n0 = approval_count()
    st, r = call_as("zhang", "POST", f"/api/kb/spaces/{kb2}/publish",
                    {"target": "org", "org_id": TEAM3})
    check("B3 发起组织发布（pending_leader）",
          st == 200 and r.get("status") == "pending_leader", (st, r))
    st, wl = call_as("wang", "GET", "/api/approvals")
    st, sl = call_as("zhaomin", "GET", "/api/approvals")
    in_w = [x for x in wl if x["kind"] == "kbspace_pub" and x["applicant"] == "zhang"
            and x["stage"] == 1 and "D63发布验证库" in x["obj"]]
    in_s = [x for x in sl if "D63发布验证库" in (x.get("obj") or "")]
    check("B4 stage1 出现在组长待审、不在 sec 待审（轮次正确）",
          len(in_w) == 1 and len(in_s) == 0, (in_w, in_s))
    aid1 = in_w[0]["id"] if in_w else 0

    # 组长通过内容审 → 进入保密审
    st, r = call_as("wang", "POST", "/api/approvals/verdict", {"id": aid1, "approve": True})
    check("B5 组长内容审通过 → pending_sec", st == 200, (st, r))
    check("B5b 库状态 pending_sec", kb_state(kb2)[0] == "pending_sec", kb_state(kb2))
    st, sl = call_as("zhaomin", "GET", "/api/approvals")
    in_s2 = [x for x in sl if "D63发布验证库" in (x.get("obj") or "") and x["stage"] == 2]
    check("B6 stage2 保密审出现在 sec 待审", len(in_s2) == 1, sl)
    # 未过保密审前不可见：wang 在组内尚看不到该库
    st, spaces = call_as("wang", "GET", "/api/kb/spaces")
    vis = [s for s in spaces if s["id"] == kb2]
    check("B7 双审未完成前组内不可见", not vis, vis)
    aid2 = in_s2[0]["id"] if in_s2 else 0
    st, r = call_as("zhaomin", "POST", "/api/approvals/verdict", {"id": aid2, "approve": True})
    check("B8 sec 保密审通过 → published", st == 200, (st, r))
    stt = kb_state(kb2)
    check("B8b 库状态 published 且挂到组织", stt[0] == "published" and stt[1] == TEAM3, stt)
    st, spaces = call_as("wang", "GET", "/api/kb/spaces")
    vis = [s for s in spaces if s["id"] == kb2]
    check("B9 双审通过后组内可见", bool(vis), vis)
    st, sl = call_as("zhaomin", "GET", "/api/approvals")
    check("B10 已审单从待审列表消失",
          not any("D63发布验证库" in (x.get("obj") or "") for x in sl), sl)

    # 驳回路径：stage1 不通过 → 不生效、无 stage2
    st, r = call_as("zhang", "POST", f"/api/kb/spaces/{kb3}/publish",
                    {"target": "org", "org_id": TEAM3})
    check("B11 第二库发起发布", st == 200, (st, r))
    st, wl = call_as("wang", "GET", "/api/approvals")
    in_w = [x for x in wl if "D63驳回验证库" in (x.get("obj") or "")]
    st, r = call_as("wang", "POST", "/api/approvals/verdict",
                    {"id": in_w[0]["id"], "approve": False, "note": "内容不宜公开"})
    check("B12 组长驳回内容审", st == 200, (st, r))
    stt = kb_state(kb3)
    check("B12b 一票不通过即不生效（rejected/未挂组织）",
          stt[0] == "rejected" and stt[1] == 0, stt)
    st, sl = call_as("zhaomin", "GET", "/api/approvals")
    check("B13 驳回后无 stage2 单产生",
          not any("D63驳回验证库" in (x.get("obj") or "") for x in sl), sl)
    # 审计动作口径：组长在 stage1 驳回，审计动作不应记成保密审(_sec)
    row = db_exec(lambda c: c.execute(
        "SELECT user, action FROM audit_logs WHERE action LIKE 'kb_publish%' "
        "ORDER BY id DESC LIMIT 1").fetchone())
    check("B14 stage1 驳回审计动作记为组长环节（kb_publish_leader）",
          row and row[1] == "kb_publish_leader", row)

    # 自审自批禁止：sec 自己申请全局发布 → 自己审 → 403
    # D93 修订：三员账号不由界面创建——二号保密员建号现为 403（新口径断言）；
    # 遗留 pending 单由 _clean 的 approvals 清理兜底，不再依赖二号 sec 收尾
    st, r = call_as("zhaomin", "POST", "/api/admin/users",
                    {"username": f"{TAG}_s2", "display_name": "二号保密员",
                     "dept": "D63测试处", "role": "sec", "password": creds.created_pwd()})
    check("B15 建二号 sec → 403（D93 三员不由界面创建）", st == 403, (st, r))
    st, r = call_as("zhaomin", "POST", "/api/kb/spaces", {"name": "D63自审验证库"})
    kb4 = r.get("id")
    st, r = call_as("zhaomin", "POST", f"/api/kb/spaces/{kb4}/publish", {"target": "global"})
    check("B15b sec 个人库全局发布直达保密审（跳过内容审）",
          st == 200 and r.get("status") == "pending_sec", (st, r))
    st, sl = call_as("zhaomin", "GET", "/api/approvals")
    own = [x for x in sl if "D63自审验证库" in (x.get("obj") or "")]
    st, r = call_as("zhaomin", "POST", "/api/approvals/verdict",
                    {"id": own[0]["id"], "approve": True})
    check("B16 不得自审自批（403）", st == 403 and "自审自批" in str(r.get("detail", "")), (st, r))
    return kb1, kb2, kb3, kb4


# ============================================================ C 审计
def sec_c():
    print("\n========== C 审计（D57） ==========")
    # zhang 连续登录两次：第二次顶掉第一次（max_sessions=1）
    t1 = login("zhang")["token"]
    t2 = login("zhang")["token"]
    time.sleep(0.2)
    st, r = call("GET", "/api/me", t=t1)
    check("C1 旧会话被顶替（t1 → 401 顶替文案）",
          st == 401 and "顶替" in str(r.get("detail", "")), (st, r))
    st, r = call("GET", "/api/me", t=t2)
    check("C1b 新会话可用", st == 200, (st, r))

    login("qianjin")
    st, rows = call_as("qianjin", "GET", "/api/audit/logs?username=zhang&action=login&limit=5")
    check("C2 审计员可见 zhang 的 login 事件", st == 200 and len(rows) >= 2, (st, rows[:2]))
    latest = rows[0] if rows else {}
    det = latest.get("detail") or {}
    check("C3 登录详情含来源 IP 与顶替数（kicked=1）",
          det.get("ip") == "127.0.0.1" and det.get("kicked") == 1, latest)

    st, r3 = call_as("qianjin", "GET", "/api/audit/logs?limit=3")
    ids = [x["id"] for x in r3]
    check("C4 分页 limit=3 生效且按 id 倒序", len(r3) == 3 and ids == sorted(ids, reverse=True), ids)
    st, rq = call_as("qianjin", "GET", "/api/audit/logs?action=audit_query&limit=50")
    check("C5 按类型筛选（audit_query 全同类型）",
          st == 200 and rq and all(x["action"] == "audit_query" for x in rq), (st, rq[:2]))

    st, v = call_as("qianjin", "GET", "/api/audit/verify")
    check("C6 哈希链校验通过", st == 200 and v.get("ok") is True and v.get("broken") == 0, v)

    st, blob = call_as("qianjin", "GET", "/api/audit/export", raw=True)
    check("C7 CSV 导出（UTF-8 BOM + 表头）",
          st == 200 and blob[:3] == b"\xef\xbb\xbf" and "时间".encode() in blob[:120], (st, blob[:60] if isinstance(blob, bytes) else blob))

    # 审计员只读：治理写操作全 403
    tries = [
        ("POST", "/api/admin/users", {"username": "hax", "display_name": "x", "role": "user", "password": creds.created_pwd()}),
        ("POST", "/api/roleperm/menus", {"role": "user", "menus": ["chat"]}),
        ("POST", "/api/org/teams", {"name": "审计越权组", "owner": "wang"}),
        ("POST", "/api/account-requests/1/verdict", {"approve": True, "password": creds.rotated_pwd()}),
        ("POST", "/api/admin/users/patch", {"username": "zhang", "active": False}),
        ("POST", "/api/llm/config", {"base_url": "http://x", "models": []}),
    ]
    bad = []
    for m, p, body in tries:
        st, r = call_as("qianjin", m, p, body)
        if st != 403:
            bad.append((p, st))
    check("C8 审计员只读（治理写操作 6 项全 403）", not bad, bad)
    return


# ============================================================ D 好友/团队（D62 组长直管）
def sec_d():
    print("\n========== D 好友/团队（D62 组长直管） ==========")
    login("wang"); login("zhang")
    n0 = approval_count()
    st, r = call_as("wang", "POST", f"/api/org/teams/{TEAM1}/members",
                    {"usernames": ["zhang"]})
    check("D1 组长即选即加入组（无审批即时生效）",
          st == 200 and r.get("added") == ["zhang"], (st, r))
    mem, _ = team_members(TEAM1)
    check("D2 加人后组内立即可见（组长视角）", mem and "zhang" in mem, mem)
    st, rows = call_as("zhang", "GET", "/api/org/teams")
    m2 = [t["members"] for t in rows if t["id"] == TEAM1][0]
    check("D3 组内其他成员也可见（zhang 视角）", "zhang" in m2, m2)
    check("D4 组长加人无需审批单", approval_count() == n0, (n0, approval_count()))

    st, r = call_as("zhang", "POST", f"/api/org/teams/{TEAM1}/members",
                    {"usernames": ["lilei"]})
    check("D5 非组长不能加人（403）", st == 403, (st, r))
    st, r = call_as("zhang", "DELETE", f"/api/org/teams/{TEAM1}/members/zhang")
    check("D6 非组长不能移除成员（403）", st == 403, (st, r))
    st, r = call_as("wang", "DELETE", f"/api/org/teams/{TEAM1}/members/zhang")
    check("D7 组长移除成员即时生效", st == 200, (st, r))
    mem, _ = team_members(TEAM1)
    # D80 修订：组长（owner）不在成员表——移除 zhang 后成员可为空列表，
    # 断言语义是「zhang 不在成员表」而非「成员表非空」
    check("D7b 移除后组内不可见", "zhang" not in (mem or []), mem)


# ============================================================ E 用户安全
def sec_e():
    print("\n========== E 用户安全（sec） ==========")
    login("zhaomin")
    st, rows = call_as("zhaomin", "GET", "/api/admin/users")
    ok_fields = rows and all({"username", "display_name", "dept", "role",
                              "role_label", "status"} <= set(x) for x in rows[:3])
    check("E1 用户列表可读（字段齐备）", st == 200 and ok_fields and
          any(x["username"] == "zhang" for x in rows), (st, rows[:1]))
    st, hits = call_as("zhaomin", "GET", "/api/users/directory?q=zha")
    check("E2 用户搜索（通讯录 directory）",
          st == 200 and hits and all("dept" in x for x in hits), (st, hits))

    st, r = call_as("zhaomin", "POST", "/api/admin/users",
                    {"username": f"{TAG}_e", "display_name": "临时用户E",
                     "dept": "D63测试处", "role": "user", "password": creds.created_pwd()})
    check("E3 sec 建临时用户（挂部门）", st == 200, (st, r))
    st, rows = call_as("zhaomin", "GET", "/api/admin/users")
    ue = [x for x in rows if x["username"] == f"{TAG}_e"]
    check("E3b 列表回显部门", ue and ue[0]["dept"] == "D63测试处", ue)
    login(f"{TAG}_e", creds.created_pwd())
    check("E4 临时用户可登录", bool(TOKENS.get(f"{TAG}_e")))

    st, r = call_as("zhaomin", "POST", "/api/admin/users/patch",
                    {"username": f"{TAG}_e", "active": False})
    check("E5 停用账号", st == 200 and r.get("status") == "disabled", (st, r))
    st, r = call("POST", "/api/auth/login",
                 {"username": f"{TAG}_e", "password": creds.created_pwd()})
    check("E5b 停用后登录 403", st == 403, (st, r))
    st, r = call("GET", "/api/me", t=TOKENS.get(f"{TAG}_e"))
    check("E5c 停用后旧会话即时失效", st == 403, (st, r))
    TOKENS.pop(f"{TAG}_e", None)

    st, r = call_as("zhaomin", "POST", "/api/admin/users/patch",
                    {"username": f"{TAG}_e", "active": True})
    lg = login(f"{TAG}_e", creds.created_pwd())
    check("E6 启用后可再登录", st == 200 and bool(lg.get("token")), (st, lg))

    st, r = call_as("zhaomin", "POST", "/api/admin/users/reset_pwd",
                    {"username": f"{TAG}_e", "new_password": creds.rotated_pwd()})
    check("E7 重置密码", st == 200, (st, r))
    st, r = call("POST", "/api/auth/login",
                 {"username": f"{TAG}_e", "password": creds.created_pwd()})
    check("E7b 旧密码登录 401", st == 401, (st, r))
    lg = login(f"{TAG}_e", creds.rotated_pwd())
    check("E7c 新密码可登录", bool(lg.get("token")), lg)

    st, r = call_as("zhaomin", "DELETE", f"/api/admin/users/{TAG}_e")
    check("E8 删除临时用户", st == 200, (st, r))
    st, r = call("POST", "/api/auth/login",
                 {"username": f"{TAG}_e", "password": creds.rotated_pwd()})
    check("E8b 删除后登录 401", st == 401, (st, r))
    TOKENS.pop(f"{TAG}_e", None)
    st, r = call_as("zhaomin", "POST", "/api/admin/users/patch",
                    {"username": "zhaomin", "active": False})
    check("E9 sec 不能停用自己（403）", st == 403, (st, r))


# ============================================================ F 组织与团队
def sec_f():
    print("\n========== F 组织（团队 CRUD + 用户挂部门） ==========")
    login("zhaomin"); login("wang")
    st, r = call_as("zhaomin", "POST", "/api/org/teams",
                    {"name": "D63临时测试组", "owner": "wang", "note": "D63"})
    check("F1 sec 建团队", st == 200 and isinstance(r.get("id"), int), (st, r))
    tid = r.get("id")
    st, r = call_as("zhaomin", "POST", "/api/org/teams",
                    {"name": "D63临时测试组", "owner": "wang"})
    check("F2 重名建组 400", st == 400, (st, r))
    st, r = call_as("zhaomin", "PUT", f"/api/org/teams/{tid}",
                    {"owner": "zhang", "note": "D63 改归属人"})
    check("F3 换归属人/备注（PUT）", st == 200, (st, r))
    _, rows = team_members(tid)
    t = [x for x in rows if x["id"] == tid]
    check("F3b 归属人已流转到 zhang", t and t[0]["owner"] == "zhang", t)
    # 新组长 zhang 现在可以直管成员（D62 归属关系随字段流转）
    st, r = call_as("zhang", "POST", f"/api/org/teams/{tid}/members",
                    {"usernames": ["lilei"]})
    check("F4 归属人流转后新组长可加成员", st == 200 and r.get("added") == ["lilei"], (st, r))
    st, r = call_as("zhaomin", "DELETE", f"/api/org/teams/{tid}")
    check("F5 解散团队（成员授权一并回收）", st == 200, (st, r))
    _, rows = team_members(tid)
    check("F5b 团队已消失", not [x for x in rows if x["id"] == tid], rows)


# ============================================================ G 角色菜单
ROLE_MENUS_BASELINE = None
G_ROLE, G_USER = "t63gov_r", "t63gov_m"


def sec_g():
    global ROLE_MENUS_BASELINE
    print("\n========== G 角色菜单 ==========")
    ROLE_MENUS_BASELINE = db_exec(lambda c: c.execute(
        "SELECT value FROM settings WHERE key='role_menus'").fetchone())
    ROLE_MENUS_BASELINE = ROLE_MENUS_BASELINE[0] if ROLE_MENUS_BASELINE else None
    login("zhaomin")
    st, m = call_as("zhaomin", "GET", "/api/roleperm/matrix")
    check("G1 读角色菜单矩阵", st == 200 and m.get("cols") and m.get("rows"), (st, ""))
    # 用临时自定义角色验证（不动真实角色，删角色即还原）
    st, r = call_as("zhaomin", "POST", "/api/roleperm/roles",
                    {"key": G_ROLE, "label": "D63临时角色"})
    check("G2 建临时自定义角色", st == 200, (st, r))
    st, r = call_as("zhaomin", "POST", "/api/admin/users",
                    {"username": G_USER, "display_name": "菜单验证员",
                     "dept": "D63测试处", "role": G_ROLE, "password": creds.created_pwd()})
    check("G3 建该角色临时用户", st == 200, (st, r))
    lg = login(G_USER, creds.created_pwd())
    check("G3b 初始菜单仅工作台", lg["user"]["menus"] == ["dash"], lg["user"]["menus"])

    st, r = call_as("zhaomin", "POST", "/api/roleperm/menus",
                    {"role": G_ROLE, "menus": ["chat", "kb", "hackmenu"]})
    check("G4 sec 调整角色菜单（非法菜单项被滤掉）",
          st == 200 and r.get("menus") == ["dash", "chat", "kb"], (st, r))
    lg = login(G_USER, creds.created_pwd())
    check("G5 该角色 fresh login 后 menus 生效",
          lg["user"]["menus"] == ["dash", "chat", "kb"], lg["user"]["menus"])
    st, mm = call_as("zhaomin", "GET", "/api/roleperm/matrix")
    col = next((c for c in mm["cols"] if c["key"] == G_ROLE), None)
    row_kb = next((rr for rr in mm["rows"] if rr["menu"] == "kb"), None)
    check("G6 矩阵回读该角色 kb 菜单为开",
          col and row_kb and row_kb["cells"].get(G_ROLE) is True, (col, row_kb))
    st, r = call_as("zhaomin", "POST", "/api/roleperm/menus",
                    {"role": "sec", "menus": ["chat"]})
    check("G7 三员菜单锁定（403）", st == 403, (st, r))
    st, r = call_as("zhaomin", "POST", "/api/roleperm/menus",
                    {"role": "nobody_role", "menus": ["chat"]})
    check("G8 不存在的角色 404", st == 404, (st, r))


# ============================================================ H 系统设置
def sec_h():
    print("\n========== H 系统设置（sys） ==========")
    login("sunlei")
    st, cfg = call_as("sunlei", "GET", "/api/llm/config")
    check("H1 sys 读模型配置", st == 200 and isinstance(cfg.get("models"), list) and cfg["models"], (st, ""))
    resp_text = json.dumps(cfg, ensure_ascii=False)
    leaks = []
    import os as _os
    for envk in ("HANHAI_LLM_API_KEY", "ZHIPU_CODING_API_KEY"):
        v = _os.environ.get(envk, "")
        if v and v in resp_text:
            leaks.append(envk)
    has_plain = any(("api_key" in m and not isinstance(m.get("api_key"), bool) and m.get("api_key"))
                    for m in cfg.get("models", []) if isinstance(m, dict))
    check("H2 密钥不回明文（仅 key_set/key_status 布尔与变量名）",
          not leaks and not has_plain and isinstance(cfg.get("key_set"), bool), (leaks, has_plain))

    orig_models = cfg["models"]
    # 临时改一个无关键：给默认对话模型的 note 加标记
    import copy
    mod = copy.deepcopy(orig_models)
    dft = next((x for x in mod if x.get("is_default") and x.get("type") == "chat"), mod[0])
    dft["note"] = (dft.get("note") or "") + "·D63临时标记"
    body = {"base_url": cfg["base_url"],
            "models": [{k: v for k, v in x.items() if k != "blocked"} for x in mod]}
    st, r = call_as("sunlei", "POST", "/api/llm/config", body)
    check("H3 临时改无关键（模型备注）", st == 200, (st, r))
    st, cfg2 = call_as("sunlei", "GET", "/api/llm/config")
    dft2 = next((x for x in cfg2["models"] if x.get("name") == dft["name"]), {})
    check("H3b 改动生效（备注回读）", "D63临时标记" in (dft2.get("note") or ""), dft2.get("note"))

    body = {"base_url": cfg["base_url"],
            "models": [{k: v for k, v in x.items() if k != "blocked"} for x in orig_models]}
    st, r = call_as("sunlei", "POST", "/api/llm/config", body)
    st, cfg3 = call_as("sunlei", "GET", "/api/llm/config")
    dft3 = next((x for x in cfg3["models"] if x.get("name") == dft["name"]), {})
    check("H4 还原模型配置", st == 200 and "D63临时标记" not in (dft3.get("note") or ""), (st, dft3.get("note")))
    st, s = call_as("sunlei", "GET", "/api/sys/status")
    check("H5 sys 读系统状态（counts）", st == 200 and s.get("counts", {}).get("users", 0) > 0, (st, s if st != 200 else ""))


# ============================================================ I 越权矩阵
def sec_i():
    print("\n========== I 越权矩阵（zhang 调治理接口） ==========")
    login("zhang")
    matrix = [
        ("GET", "/api/admin/users", None),
        ("GET", "/api/account-requests", None),
        ("POST", "/api/account-requests/99999/verdict", {"approve": True, "password": creds.rotated_pwd()}),
        ("GET", "/api/audit/logs", None),
        ("GET", "/api/audit/verify", None),
        ("POST", "/api/org/teams", {"name": "越权组", "owner": "zhang"}),
        ("GET", "/api/roleperm/matrix", None),
        ("POST", "/api/roleperm/menus", {"role": "user", "menus": ["chat"]}),
        ("GET", "/api/llm/config", None),
        ("GET", "/api/sys/status", None),
        ("POST", "/api/admin/users/patch", {"username": "wang", "role": "user"}),
        ("DELETE", "/api/admin/users/lilei", None),
    ]
    bad = []
    for m, p, body in matrix:
        st, r = call_as("zhang", m, p, body)
        if st != 403:
            bad.append((m + " " + p, st))
    check(f"I1 zhang 调 {len(matrix)} 个治理接口全 403", not bad, bad)


# ============================================================ 清理
def cleanup(kbs):
    print("\n========== 清理临时数据 ==========")
    done = []

    def mark(k, ok):
        done.append(("PASS" if ok else "WARN") + " " + k)

    # 临时库：published 先撤回再删；private/rejected 直接删
    for kb in kbs or []:
        if not kb:
            continue
        st, r = call_as("zhang", "DELETE", f"/api/kb/spaces/{kb}")
        if st not in (200, 404):
            call_as("zhang", "POST", f"/api/kb/spaces/{kb}/unpublish")
            st, r = call_as("zhang", "DELETE", f"/api/kb/spaces/{kb}")
        mark(f"删临时库 kb={kb}", st in (200, 404))
    st, r = call_as("zhaomin", "DELETE", f"/api/kb/spaces/{kbs[3]}" if kbs and len(kbs) > 3 else "/api/kb/spaces/0")
    mark("删 sec 自审验证库", st in (200, 404))
    # 临时账号（G 的临时角色用户先删用户再删角色 → role_menus/custom_roles 还原）
    st, _ = call_as("zhaomin", "DELETE", f"/api/admin/users/{TAG}_a")
    mark(f"删 {TAG}_a", st in (200, 404))
    st, _ = call_as("zhaomin", "DELETE", f"/api/admin/users/{TAG}_e")
    mark(f"删 {TAG}_e", st in (200, 404))
    st, _ = call_as("zhaomin", "DELETE", f"/api/admin/users/{G_USER}")
    mark(f"删 {G_USER}", st in (200, 404))
    st, _ = call_as("zhaomin", "DELETE", f"/api/admin/users/{TAG}_s2")
    mark(f"删 {TAG}_s2", st in (200, 404))
    st, _ = call_as("zhaomin", "DELETE", f"/api/roleperm/roles/{G_ROLE}")
    mark(f"删自定义角色 {G_ROLE}", st in (200, 404))
    # 残留申请单/团队/成员关系/审批单（DB 兜底；只清本套件的精确名字，防止误删并行测试数据。
    # D83 增 approvals 清理：套件中途崩溃时审批单残留会污染下一跑的 B4 轮次断言）
    def _clean(c):
        c.execute(f"DELETE FROM account_requests WHERE username LIKE '{TAG}%'")
        c.execute("DELETE FROM team_members WHERE team_id IN "
                  "(SELECT id FROM teams WHERE name = 'D63临时测试组')")
        c.execute("DELETE FROM teams WHERE name = 'D63临时测试组'")
        c.execute("DELETE FROM approvals WHERE obj LIKE '%D63%'")
        c.execute("DELETE FROM kb_shares WHERE kb_id NOT IN (SELECT id FROM kb_spaces)")
        c.commit()
    try:
        db_exec(_clean)
        mark("DB 清残留申请/团队/孤儿共享/审批单", True)
    except Exception as e:
        mark(f"sqlite 清理失败:{e}", False)
    # 角色菜单 settings 行恢复原值（内存已由 G6 API 还原）
    if ROLE_MENUS_BASELINE is not None:
        try:
            def _restore(c):
                row = c.execute("SELECT value FROM settings WHERE key='role_menus'").fetchone()
                if row is None:
                    c.execute("INSERT INTO settings(key,value,updated_by) VALUES('role_menus',?,'d63')",
                              (ROLE_MENUS_BASELINE,))
                else:
                    c.execute("UPDATE settings SET value=? WHERE key='role_menus'", (ROLE_MENUS_BASELINE,))
                c.commit()
            db_exec(_restore)
            mark("role_menus settings 行恢复原值", True)
        except Exception as e:
            mark(f"role_menus 恢复失败:{e}", False)
    # 残留检查：本套件的临时资源应已全部清除（精确名单，不碰并行测试数据）
    my_kbs = ("D63共享验证库", "D63发布验证库", "D63驳回验证库", "D63自审验证库")
    try:
        def _res(c):
            u = c.execute("SELECT username FROM users WHERE username LIKE ?", (f"{TAG}%",)).fetchall()
            t = c.execute("SELECT name FROM teams WHERE name = 'D63临时测试组'").fetchall()
            a = c.execute("SELECT username FROM account_requests WHERE username LIKE ?", (f"{TAG}%",)).fetchall()
            k = c.execute("SELECT name FROM kb_spaces WHERE name IN (?, ?, ?, ?)",
                          my_kbs).fetchall()
            return u, t, a, k
        u, t, a, k = db_exec(_res)
        if u or t or a or k:
            mark(f"仍有残留！users={u} teams={t} reqs={a} kbs={k}", False)
        else:
            mark("无 t63gov/D63 残留", True)
    except Exception as e:
        mark(f"残留检查失败:{e}", False)
    for d in done:
        print("     " + d)


def main():
    kbs = []
    try:
        sec_a()
        kbs = sec_b()
        sec_c()
        sec_d()
        sec_e()
        sec_f()
        sec_g()
        sec_h()
        sec_i()
    finally:
        try:
            cleanup(kbs)
        except Exception as e:
            print("     WARN cleanup 异常:", e)
    if APPLY_LIMIT_NOTE:
        print("\n".join("NOTE " + x for x in APPLY_LIMIT_NOTE))
    print(f"\n==== D63 治理域: {len(OK)} 通过, {len(FAIL)} 失败 ====")
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
