# -*- coding: utf-8 -*-
"""D63 认证/会话/账号生命周期 专项 E2E：登录、单点在线(D57/D59)、login 审计入链(D57)、
改密吊销、开户申请审批、会话策略、不活跃自动停用、last_active 节流刷新、越权抽查。
直跑 dev 后端 127.0.0.1:8000；urllib 直调 API，check() 记 PASS/FAIL。
连接失败/502 → 12s 重试（其他 agent 可能重启服务）；只读调用 audit 查询接口。"""
import json
import sqlite3
from _db import db_conn as _db_db_conn  # D80 双库路由
import sys
import time
import urllib.error
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import os
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
DB = r"E:\hanhai\code\server\hanhai.db"
OK, FAIL = [], []
PWD_DEMO = creds.seed_pwd("zhang")
POLICY_DEFAULT = {"max_sessions": 1, "inactive_days": 0}


def call(m, p, b=None, t=None, timeout=30, retries=3):
    """API 调用：连接失败/502 → 等 12s 重试（别的 agent 可能在重启服务）。"""
    for i in range(retries):
        req = urllib.request.Request(BASE + p, method=m)
        req.add_header("Content-Type", "application/json")
        if t:
            req.add_header("Authorization", "Bearer " + t)
        d = json.dumps(b).encode() if b is not None else None
        try:
            with urllib.request.urlopen(req, d, timeout=timeout) as r:
                raw = r.read()
                try:
                    return r.status, json.loads(raw or b"{}")
                except Exception:
                    return r.status, {"_raw": raw[:200]}
        except urllib.error.HTTPError as e:
            if e.code == 502 and i < retries - 1:
                time.sleep(12)
                continue
            try:
                return e.code, json.loads(e.read())
            except Exception:
                return e.code, {}
        except Exception as e:
            if i < retries - 1:
                time.sleep(12)
                continue
            return -1, {"err": str(e)[:120]}
    return -1, {"err": "unreachable"}


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:260]), flush=True)


def login_raw(u, p=PWD_DEMO):
    return call("POST", "/api/auth/login", {"username": u, "password": p})


def login(u, p=PWD_DEMO):
    st, r = login_raw(u, p)
    assert st == 200, (u, st, r)
    return r["token"]


def db_exec(sql, args=(), fetch=False):
    conn = _db_db_conn()
    try:
        cur = conn.execute(sql, args)
        rows = cur.fetchall() if fetch else None
        conn.commit()
        return rows
    finally:
        conn.close()


def sec_set_policy(tok_sec, mx, days):
    st, r = call("POST", "/api/session/policy",
                 {"max_sessions": mx, "inactive_days": days}, t=tok_sec)
    return st, r


def cleanup(t_sec_holder=None):
    """尽力恢复现场：策略复位、临时账号/申请单清理、zhang 密码复位。"""
    try:
        st, r = login_raw("zhang", creds.rotated_pwd())
        if st == 200:
            call("POST", "/api/me/password",
                 {"old_password": creds.rotated_pwd(), "new_password": PWD_DEMO}, t=r["token"])
    except Exception:
        pass
    try:
        st, r = login_raw("zhaomin")
        if st == 200:
            tsec = r["token"]
            sec_set_policy(tsec, 1, 0)
            for name in ("t63auth_appr", "t63auth_idle"):
                call("DELETE", f"/api/admin/users/{name}", t=tsec)
    except Exception:
        pass
    try:
        db_exec("DELETE FROM account_requests WHERE username LIKE 't63auth%'")
        db_exec("DELETE FROM users WHERE username LIKE 't63auth%'")
    except Exception:
        pass


def main():
    # ========== A. 登录基础 ==========
    st, r = login_raw("zhang")
    check("A1 正确登录 200（token/user/menus）",
          st == 200 and bool(r.get("token")) and r.get("user", {}).get("username") == "zhang"
          and isinstance(r.get("user", {}).get("menus"), list) and len(r["user"]["menus"]) > 0
          and r.get("user", {}).get("role_label"), (st, r))
    tz = r.get("token", "")

    st, r = login_raw("zhang", "wrong-pass-9")
    check("A2 错误密码 401", st == 401, (st, r))
    st, r = login_raw("nouser_d63", PWD_DEMO)
    check("A3 不存在的用户 401", st == 401, (st, r))
    st, _ = call("GET", "/api/me", t=tz[:-3] + "xxx")
    check("A4 篡改 token 401", st == 401, st)

    # ========== B. 单点在线（D57 默认 max_sessions=1 顶替） ==========
    # 清掉 zhang 历史会话登记，保证 kicked 计数从 0 开始
    db_exec("DELETE FROM login_sessions WHERE username = 'zhang'")
    st, r1 = login_raw("zhang")
    check("B1 首次登录 kicked=0", st == 200 and r1.get("kicked") == 0, (st, r1))
    tz1 = r1.get("token", "")
    st, r2 = login_raw("zhang")
    check("B2 二次登录顶掉旧会话 kicked=1", st == 200 and r2.get("kicked") == 1, (st, r2))
    tz2 = r2.get("token", "")
    st1, _ = call("GET", "/api/me", t=tz1)
    check("B3 被顶替的旧 token 调 API → 401", st1 == 401, st1)
    st2, _ = call("GET", "/api/me", t=tz2)
    check("B4 新 token 可用 → 200", st2 == 200, st2)
    st, r3 = login_raw("zhang")
    check("B5 三次登录仍 kicked=1（只顶最旧一个）", st == 200 and r3.get("kicked") == 1, (st, r3))
    st2b, _ = call("GET", "/api/me", t=tz2)
    st3b, _ = call("GET", "/api/me", t=r3.get("token", ""))
    check("B6 顶替链正确（上一次 token 401 / 最新 200）", st2b == 401 and st3b == 200, (st2b, st3b))

    # ========== C. login 审计入链（D57：qianjin 只读查询） ==========
    tq = login("qianjin")
    # D83：login 审计改后台异步落链（并发风暴解堵）——此处轮询 ≤3s 等落链，
    # 验收含义不变（必须入链且带 ip/kicked），只是允许异步窗口
    st, logs = 0, []
    for _ in range(6):
        st, logs = call("GET", "/api/audit/logs?username=zhang&action=login&limit=5", t=tq)
        if st == 200 and isinstance(logs, list) and any(
                isinstance(x.get("detail") or {}, dict) and "ip" in (x.get("detail") or {})
                for x in logs):
            break
        time.sleep(0.5)
    row = None
    if st == 200 and isinstance(logs, list):
        for x in logs:
            d = x.get("detail") or {}
            if isinstance(d, dict) and "ip" in d and "kicked" in d:
                row = x
                break
    check("C1 login 事件入审计链（detail 含 ip 与 kicked）",
          st == 200 and row is not None, (st, logs[:2] if isinstance(logs, list) else logs))
    check("C2 login 审计 ip 非空（来源 127.0.0.1）",
          row is not None and str((row.get("detail") or {}).get("ip", "")) not in ("", "-", "None"),
          row)
    kicked_seen = [ (x.get("detail") or {}).get("kicked") for x in (logs if isinstance(logs, list) else [])
                    if x.get("action") == "login" ]
    check("C3 login 审计 kicked 计数入链（B 段产生 kicked=1 的记录）",
          any(k == 1 for k in kicked_seen), kicked_seen[:6])
    st, v = call("GET", "/api/audit/verify", t=tq)
    check("C4 审计哈希链校验 ok（login 入链未分叉）", st == 200 and v.get("ok") is True, (st, v))

    # ========== D. 改密（弱口令 400 / 旧密码旧 token 全失效 / 恢复） ==========
    tz = login("zhang")
    st, r = call("POST", "/api/me/password",
                 {"old_password": PWD_DEMO, "new_password": "abc12"}, t=tz)
    check("D1 弱密码（<8位）400", st == 400, (st, r))
    st, r = call("POST", "/api/me/password",
                 {"old_password": PWD_DEMO, "new_password": "abcdefghz"}, t=tz)
    check("D2 弱密码（无数字）400", st == 400, (st, r))
    st, r = call("POST", "/api/me/password",
                 {"old_password": "bad-old-9", "new_password": creds.rotated_pwd()}, t=tz)
    check("D3 原密码错误 400", st == 400, (st, r))
    st, r = call("POST", "/api/me/password",
                 {"old_password": PWD_DEMO, "new_password": creds.rotated_pwd()}, t=tz)
    check("D4 合法改密 200", st == 200, (st, r))
    st, r = call("GET", "/api/me", t=tz)
    check("D5 改密后旧 token 即时失效 401", st == 401, st)
    st, r = login_raw("zhang", PWD_DEMO)
    check("D6 旧密码登录 401", st == 401, (st, r))
    st, r = login_raw("zhang", creds.rotated_pwd())
    check("D7 新密码登录 200", st == 200 and bool(r.get("token")), (st, r))
    tz_new = r.get("token", "")
    st, r = call("GET", "/api/me", t=tz_new)
    check("D8 新密码 token 可用", st == 200, st)
    # 立即恢复演示密码
    st, r = call("POST", "/api/me/password",
                 {"old_password": creds.rotated_pwd(), "new_password": PWD_DEMO}, t=tz_new)
    check(f"D9 恢复 {PWD_DEMO} 200", st == 200, (st, r))
    st, r = login_raw("zhang", PWD_DEMO)
    check("D10 恢复后可登录", st == 200, (st, r))

    # ========== E. 申请开户 → sec 审批（通过与拒绝） ==========
    st, r = call("POST", "/api/account-requests",
                 {"username": "t63auth_appr", "display_name": "开户通过测试", "dept": "测试部",
                  "reason": "D63 E2E 开户通过路径"})
    check("E1 提交开户申请 200", st == 200 and r.get("ok"), (st, r))
    tsec = login("zhaomin")
    st, reqs = call("GET", "/api/account-requests", t=tsec)
    rid = None
    for x in (reqs if isinstance(reqs, list) else []):
        if x.get("username") == "t63auth_appr" and x.get("status") == "pending":
            rid = x["id"]
    check("E2 sec 看到待审批申请", st == 200 and rid is not None, (st, reqs if not isinstance(reqs, list) else "pending not found"))
    st, r = call("POST", f"/api/account-requests/{rid}/verdict",
                 {"approve": True, "role": "user", "password": creds.created_pwd()}, t=tsec)
    check("E3 sec 审批通过 200", st == 200 and r.get("status") == "approved", (st, r))
    st, r = login_raw("t63auth_appr", creds.created_pwd())
    check("E4 新账号可登录 200", st == 200 and bool(r.get("token")), (st, r))
    # 拒绝路径
    st, r = call("POST", "/api/account-requests",
                 {"username": "t63auth_rej", "display_name": "开户拒绝测试", "dept": "测试部",
                  "reason": "D63 E2E 拒绝路径"})
    check("E5 提交第二个申请 200", st == 200 and r.get("ok"), (st, r))
    st, reqs = call("GET", "/api/account-requests", t=tsec)
    rid2 = None
    for x in (reqs if isinstance(reqs, list) else []):
        if x.get("username") == "t63auth_rej" and x.get("status") == "pending":
            rid2 = x["id"]
    st, r = call("POST", f"/api/account-requests/{rid2}/verdict",
                 {"approve": False, "note": "测试拒绝"}, t=tsec)
    check("E6 sec 拒绝 200（rejected）", st == 200 and r.get("status") == "rejected", (st, r))
    st, r = call("POST", f"/api/account-requests/{rid2}/verdict",
                 {"approve": True, "role": "user", "password": creds.created_pwd()}, t=tsec)
    check("E7 已处理单再审批 404", st == 404, (st, r))
    st, r = login_raw("t63auth_rej", creds.created_pwd())
    check("E8 被拒账号无法登录 401", st == 401, (st, r))

    # ========== F. 会话策略（sec 专属） ==========
    tsec = login("zhaomin")
    st, pol = call("GET", "/api/session/policy", t=tsec)
    check("F1 sec 读策略 200（1/0/活跃会话>=1）",
          st == 200 and pol.get("max_sessions") == 1 and pol.get("inactive_days") == 0
          and pol.get("active_sessions", 0) >= 1, (st, pol))
    tz = login("zhang")
    st, _ = call("GET", "/api/session/policy", t=tz)
    check("F2 业务账号读策略 403", st == 403, st)
    check("F3 非法上限 max_sessions=99 → 400",
          sec_set_policy(tsec, 99, 0)[0] == 400)
    check("F4 非法天数 inactive_days=45 → 400",
          sec_set_policy(tsec, 3, 45)[0] == 400)
    st, r = sec_set_policy(tsec, 3, 0)
    check("F5 合法 POST {3,0} 200", st == 200 and r.get("max_sessions") == 3, (st, r))
    st, pol = call("GET", "/api/session/policy", t=tsec)
    check("F6 POST 后 GET 生效 max_sessions=3", st == 200 and pol.get("max_sessions") == 3, (st, pol))
    st, r = sec_set_policy(tsec, 1, 30)
    check("F7 合法 POST {1,30} 200", st == 200 and r.get("inactive_days") == 30, (st, r))
    st, pol = call("GET", "/api/session/policy", t=tsec)
    check("F8 POST 后 GET 生效 inactive_days=30", st == 200 and pol.get("inactive_days") == 30, (st, pol))
    sec_set_policy(tsec, 1, 0)   # 复位（G 段会再改，最终也复位）
    # max_sessions=2 挤最旧行为（策略改完立即生效：验证 invalidate 缓存）
    db_exec("DELETE FROM login_sessions WHERE username = 'zhang'")
    sec_set_policy(tsec, 2, 0)
    _, ra_ = login_raw("zhang"); _, rb_ = login_raw("zhang"); _, rc_ = login_raw("zhang")
    sta, _ = call("GET", "/api/me", t=ra_.get("token", ""))
    stb, _ = call("GET", "/api/me", t=rb_.get("token", ""))
    stc, _ = call("GET", "/api/me", t=rc_.get("token", ""))
    check("F9 上限=2：前两次登录 kicked=0",
          ra_.get("kicked") == 0 and rb_.get("kicked") == 0, (ra_.get("kicked"), rb_.get("kicked")))
    check("F10 第 3 次登录 kicked=1（挤最旧）", rc_.get("kicked") == 1, rc_.get("kicked"))
    check("F11 顶替结果（t1 401 / t2 200 / t3 200）",
          sta == 401 and stb == 200 and stc == 200, (sta, stb, stc))
    sec_set_policy(tsec, 1, 0)

    # ========== G. 不活跃自动停用（inactive_days=30，回拨 40 天） ==========
    st, r = call("POST", "/api/admin/users",
                 {"username": "t63auth_idle", "display_name": "不活跃测试", "dept": "测试部",
                  "role": "user", "password": creds.created_pwd()}, t=tsec)
    check("G1 sec 建临时账号 200", st == 200, (st, r))
    st, r = login_raw("t63auth_idle", creds.created_pwd())
    check("G2 临时账号可登录", st == 200 and bool(r.get("token")), (st, r))
    tok_idle = r.get("token", "")
    st, _ = sec_set_policy(tsec, 1, 30)
    check("G3 策略设为 {1,30}", st == 200, st)
    db_exec("UPDATE users SET last_active = ? WHERE username = 't63auth_idle'",
            (int((time.time() - 40 * 86400) * 1000),))
    st, r = login_raw("t63auth_idle", creds.created_pwd())
    check("G4 40 天未活跃登录 → 403 自动停用",
          st == 403 and "自动停用" in str(r.get("detail", "")), (st, r))
    st, _ = call("GET", "/api/me", t=tok_idle)
    check("G5 停用后旧 token 失效（负向断言：必须被拒 401/403，拒绝=通过）", st in (401, 403), st)
    stat = db_exec("SELECT status FROM users WHERE username='t63auth_idle'", fetch=True)
    check("G6 账号状态 disabled", stat and stat[0][0] == "disabled", stat)
    # sec 恢复 → 可再登录
    st, r = call("POST", "/api/admin/users/patch",
                 {"username": "t63auth_idle", "active": True}, t=tsec)
    check("G7 sec 恢复账号 200", st == 200, (st, r))
    st, r = login_raw("t63auth_idle", creds.created_pwd())
    check("G8 恢复后可再登录", st == 200 and bool(r.get("token")), (st, r))
    tok_idle2 = r.get("token", "")
    # 带 token 静默挂机路径：不重新登录，仅调 API 也触发自动停用（current_user 分支）
    db_exec("UPDATE users SET last_active = ? WHERE username = 't63auth_idle'",
            (int((time.time() - 40 * 86400) * 1000),))
    st, r = call("GET", "/api/me", t=tok_idle2)
    check("G9 挂机 40 天后带 token 调 API → 403 自动停用",
          st == 403 and "自动停用" in str(r.get("detail", "")), (st, r))
    row = db_exec("SELECT status FROM users WHERE username='t63auth_idle'", fetch=True)
    check("G10 token 路径停用后账号 disabled", row and row[0][0] == "disabled", row)
    st, _ = call("POST", "/api/admin/users/patch",
                 {"username": "t63auth_idle", "active": True}, t=tsec)
    st, r = login_raw("t63auth_idle", creds.created_pwd())
    tok_idle2 = r.get("token", "")
    check("G11 再次恢复并可登录", st == 200 and bool(tok_idle2), st)
    sec_set_policy(tsec, 1, 0)   # 复位策略

    # ========== H. last_active 节流刷新（≥1h 才写库） ==========
    old_ms = int((time.time() - 2 * 3600) * 1000)
    db_exec("UPDATE users SET last_active = ? WHERE username = 't63auth_idle'", (old_ms,))
    st, _ = call("GET", "/api/me", t=tok_idle2)
    check("H1 带 token 调 API 200", st == 200, st)
    time.sleep(0.3)
    row = db_exec("SELECT last_active FROM users WHERE username='t63auth_idle'", fetch=True)
    check("H2 last_active 已刷新（旧 2h 前 → 当前）",
          row and row[0][0] > old_ms + 3600_000, row)

    # ========== I. 越权抽查（业务账号 / 未登录） ==========
    tz = login("zhang")
    st, _ = call("GET", "/api/admin/users", t=tz)
    check("I1 业务账号 GET /api/admin/users → 403", st == 403, st)
    st, _ = call("POST", "/api/session/policy",
                 {"max_sessions": 5, "inactive_days": 0}, t=tz)
    check("I2 业务账号 POST /api/session/policy → 403", st == 403, st)
    st, _ = call("GET", "/api/audit/logs", t=tz)
    check("I3 业务账号 GET /api/audit/logs → 403", st == 403, st)
    st, _ = call("POST", "/api/account-requests/1/verdict",
                 {"approve": False}, t=tz)
    check("I4 业务账号审批开户 → 403", st == 403, st)
    st, _ = call("GET", "/api/account-requests", t=tz)
    check("I5 业务账号查看开户申请列表 → 403", st == 403, st)
    st, _ = call("GET", "/api/me")
    check("I6 未登录调 API（负向断言：401=服务端正确拒绝=通过）", st == 401, st)

    # ========== 清理 ==========
    tsec = login("zhaomin")
    sec_set_policy(tsec, 1, 0)
    st, _ = call("DELETE", "/api/admin/users/t63auth_appr", t=tsec)
    check("Z1 删除临时账号 t63auth_appr", st == 200, st)
    st, _ = call("DELETE", "/api/admin/users/t63auth_idle", t=tsec)
    check("Z2 删除临时账号 t63auth_idle", st == 200, st)
    db_exec("DELETE FROM account_requests WHERE username LIKE 't63auth%'")
    left = db_exec("SELECT username FROM users WHERE username LIKE 't63auth%'", fetch=True)
    check("Z3 临时数据清理干净", not left, left)
    st, pol = call("GET", "/api/session/policy", t=login("zhaomin"))
    check("Z4 会话策略已复位 {1,0}", st == 200 and pol.get("max_sessions") == 1
          and pol.get("inactive_days") == 0, (st, pol))
    st, r = login_raw("zhang", PWD_DEMO)
    check(f"Z5 演示账号 zhang 密码仍为 {PWD_DEMO}", st == 200, (st, r))

    # ========== J. 登录时序等价（防用户名枚举） ==========
    # 存在用户+错密码 与 不存在用户 的登录耗时应当同量级（各自都只跑一次 PBKDF2）；
    # 修复前不存在用户是 hash+verify 双倍耗时（~1.85x），可按耗时枚举有效用户名
    def t_login(u, p):
        req = urllib.request.Request(BASE + "/api/auth/login", method="POST")
        req.add_header("Content-Type", "application/json")
        d = json.dumps({"username": u, "password": p}).encode()
        t0 = time.perf_counter()
        try:
            urllib.request.urlopen(req, d, timeout=30).read()
        except urllib.error.HTTPError:
            pass
        return (time.perf_counter() - t0) * 1000

    wrong_ms = sorted(t_login("zhang", "wrong-pass-9") for _ in range(4))[1:3]
    nouser_ms = sorted(t_login("timing_d63_probe", "wrong-pass-9") for _ in range(4))[1:3]
    ratio = (sum(nouser_ms) / 2) / (sum(wrong_ms) / 2)
    check("J1 不存在用户与错密码耗时同量级（比值<1.4，修复前≈1.85）",
          ratio < 1.4, (round(sum(wrong_ms) / 2), round(sum(nouser_ms) / 2), round(ratio, 2)))
    st, _ = login_raw("zhang")     # 成功登录清除失败计数（错 4 次未达 5 次锁定线）
    check("Z6 时序探测后 zhang 未被锁定", st == 200, st)

    print(f"\n==== D63 auth: {len(OK)} 通过, {len(FAIL)} 失败 ====")
    for f in FAIL:
        print("  FAIL:", f)
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print("EXCEPTION:", repr(e)[:300])
        cleanup()
        raise SystemExit(2)
