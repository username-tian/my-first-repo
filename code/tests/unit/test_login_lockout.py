# -*- coding: utf-8 -*-
"""登录防爆破（security.check_lock / record_fail / clear_fail，经 auth.login 进程内走真实登录链路）。

2026-12-03 加固。此前 login_fails 的主键只有用户名：任何人知道用户名、连输 5 次错就能把别人的
账号锁 10 分钟（拒绝服务）。钉住：
- 硬锁定按「用户名 + 来源 IP」计：同一来源连错 5 次只锁这一对，别的 IP 用正确口令照常登录；
- 锁到期自动恢复；
- 登录成功清掉该「用户名 + IP」的计数，别的来源的计数不动；
- 同一用户名 15 分钟内 ≥3 个不同来源失败 → 站内通知 + 事件审计 + 60 秒软节流（登录被延迟，不硬锁）；
- 旧数据（username 不带「|」的纯用户名行，哪怕锁期未到）不再被读取，不会误伤任何人。"""
import asyncio
import hashlib
import secrets
import time

import pytest
from conftest import run_async
from fastapi import HTTPException
from sqlalchemy import select

from hanhai_server import audit, auth, bgtask, security
from hanhai_server.db import (AuditLog, LoginFail, LoginSession, Notification, RateHit, User,
                              async_session)
from hanhai_server.routers import admin

TABLES = (LoginFail, RateHit, Notification, LoginSession, AuditLog, User)


async def _drain():
    """等本次派发的后台审计任务写完——asyncio.run 退出时会取消没跑完的任务，审计行就断档了。"""
    todo = [t for t in list(bgtask._bg) if not t.done()]
    if todo:
        await asyncio.wait(todo, timeout=10)


def run(coro):
    """同步跑一个协程。审计写锁每次换新的：它一旦争用过就绑定当时的事件循环，下一个 asyncio.run
    里再争用会报「bound to a different event loop」。"""
    async def inner():
        audit._wlock = asyncio.Lock()
        try:
            return await coro
        finally:
            await _drain()
    return run_async(inner())


async def _wipe():
    async with async_session() as s:
        for model in TABLES:
            for row in (await s.execute(select(model))).scalars().all():
                await s.delete(row)
        await s.commit()


def new_pwd():
    """随机口令（≥8 位、含数字）：测试里不写可用的凭据字面量。"""
    return "Lk" + secrets.token_urlsafe(10) + "7a"


@pytest.fixture(autouse=True)
def env(monkeypatch, clean_db):
    """空表 + 低强度哈希：本文件每个用例要登十几次，锁定判定与 PBKDF2 迭代数无关（强度另有单测）。"""
    monkeypatch.setattr(security, "_ITER", 1000)
    run(_wipe())
    yield
    run(_wipe())


def seed_user(name):
    pwd = new_pwd()

    async def go():
        async with async_session() as s:
            s.add(User(username=name, display_name=name, role="user", pwd=security.hash_pwd(pwd)))
            await s.commit()
    run(go())
    return pwd


def lock_rows():
    """login_fails 全表：[(键, count, lock_until)]"""
    async def go():
        async with async_session() as s:
            return sorted((r.username, r.count, r.lock_until)
                          for r in (await s.execute(select(LoginFail))).scalars().all())
    return run(go())


def audit_rows():
    """audit_logs 全表（按入链顺序）：[(action, object, detail)]"""
    async def go():
        async with async_session() as s:
            return [(r.action, r.object, r.detail or {})
                    for r in (await s.execute(
                        select(AuditLog).order_by(AuditLog.id))).scalars().all()]
    return run(go())


def notif_rows(username):
    async def go():
        async with async_session() as s:
            return [(r.title, r.body) for r in (await s.execute(
                select(Notification).where(Notification.username == username))).scalars().all()]
    return run(go())


def set_lock_until(key, value):
    async def go():
        async with async_session() as s:
            for r in (await s.execute(
                    select(LoginFail).where(LoginFail.username == key))).scalars().all():
                r.lock_until = value
            await s.commit()
    run(go())


def ok(username, pwd, ip):
    return run(auth.login(username, pwd, ip=ip, ua="pytest"))


def denied(username, pwd, ip, status):
    """预期被拒：断言状态码并返回异常（调用处再看 detail）。"""
    with pytest.raises(HTTPException) as ei:
        run(auth.login(username, pwd, ip=ip, ua="pytest"))
    assert ei.value.status_code == status
    return ei.value


def fail_n(username, ip, n):
    for _ in range(n):
        denied(username, new_pwd(), ip, 401)


# ---------- 键 ----------
def test_lock_key_is_username_plus_digest_and_fits_column():
    key = security.lock_key("zhang", "1.1.1.1")
    digest = hashlib.sha1("zhang|1.1.1.1".encode()).hexdigest()[:16]
    assert key == f"zhang|{digest}" and len(key) <= 64          # varchar(64)
    assert security.lock_key("zhang", "1.1.1.2") != key          # 来源不同 → 不同键
    assert security.lock_key("wang", "1.1.1.1") != key           # 用户名不同 → 不同键
    long = "u" * 64                                               # 超长用户名：可见段截到 47 位，总长恰 64
    assert security.lock_key(long, "2001:db8::1") == "u" * 47 + "|" + hashlib.sha1(
        f"{long}|2001:db8::1".encode()).hexdigest()[:16]
    assert len(security.dist_key(long)) <= 64
    assert security.dist_key("zhang") == f"zhang|{security._DIST_SUFFIX}"
    assert security._DIST_SUFFIX not in digest and len(digest) == 16   # 节流键不会与任何「用户名|IP」键相同


# ---------- 硬锁定：用户名 + 来源 IP ----------
def test_same_ip_locked_other_ip_still_logs_in():
    pwd = seed_user("lk_a")
    fail_n("lk_a", "10.0.0.1", security.MAX_FAILS)            # 同一来源连错 5 次
    assert "锁定至" in denied("lk_a", pwd, "10.0.0.1", 429).detail    # 第 6 次：口令对了也锁，但只锁这一对
    assert ok("lk_a", pwd, "10.0.0.2")["user"]["username"] == "lk_a"  # 别的 IP 用正确口令照常登录
    assert [r[0] for r in lock_rows()] == [security.lock_key("lk_a", "10.0.0.1")]
    assert ok("lk_a", pwd, "10.0.0.2")["user"]["username"] == "lk_a"  # 再登一次仍然不受影响


def test_each_source_counts_on_its_own():
    pwd = seed_user("lk_pair")
    for ip in ("10.0.0.9", "10.0.0.8"):
        fail_n("lk_pair", ip, security.MAX_FAILS - 1)         # 两个来源各错 4 次：谁都没到 5
    assert ok("lk_pair", pwd, "10.0.0.9")["kicked"] == 0
    assert ok("lk_pair", pwd, "10.0.0.8")["kicked"] == 1      # 第二次登录顶掉上一次（D57 单点在线），与锁定无关


def test_lock_expires_and_success_clears_that_pair():
    pwd = seed_user("lk_b")
    key = security.lock_key("lk_b", "10.0.1.1")
    fail_n("lk_b", "10.0.1.1", security.MAX_FAILS)
    denied("lk_b", pwd, "10.0.1.1", 429)
    set_lock_until(key, int(time.time()) - 1)                 # 把锁拨到过去（单测不等 10 分钟）
    assert ok("lk_b", pwd, "10.0.1.1")["user"]["username"] == "lk_b"       # 锁到期自动恢复
    assert key not in [r[0] for r in lock_rows()]             # 成功登录清掉这一对的计数


def test_success_clears_only_that_pair():
    pwd = seed_user("lk_c")
    k1, k2 = security.lock_key("lk_c", "10.0.2.1"), security.lock_key("lk_c", "10.0.2.2")
    for _ in range(3):
        fail_n("lk_c", "10.0.2.1", 1)
        fail_n("lk_c", "10.0.2.2", 1)                          # 两个来源各错 3 次
    assert {r[0]: r[1] for r in lock_rows()} == {k1: 3, k2: 3}
    ok("lk_c", pwd, "10.0.2.1")                                # 来源 1 登录成功
    assert {r[0]: r[1] for r in lock_rows()} == {k2: 3}        # 只清来源 1 这一对
    fail_n("lk_c", "10.0.2.1", security.MAX_FAILS - 1)         # 清零后重新累计：4 次不锁
    assert ok("lk_c", pwd, "10.0.2.1")["user"]["username"] == "lk_c"


# ---------- 分布式爆破 ----------
def test_three_sources_notify_audit_and_soft_throttle(monkeypatch):
    pwd = seed_user("lk_d")
    monkeypatch.setattr(security, "DIST_DELAY_SEC", 0.4)       # 只验「被延迟」，不等 2 秒
    fail_n("lk_d", "10.0.3.1", 1)
    fail_n("lk_d", "10.0.3.2", 1)
    assert not notif_rows("lk_d")
    assert "login_dist_bruteforce" not in [r[0] for r in audit_rows()]     # 2 个来源还不算
    fail_n("lk_d", "10.0.3.3", 1)                              # 15 分钟内第 3 个不同来源失败
    notes = notif_rows("lk_d")
    assert len(notes) == 1 and "口令爆破" in notes[0][0] and "3 个不同来源" in notes[0][1]
    events = [r for r in audit_rows() if r[0] == "login_dist_bruteforce"]
    assert len(events) == 1 and events[0][1] == "lk_d" and events[0][2]["ips"] == 3
    # 每次失败照旧各记一条 login_fail（带来源），与事件审计并存
    fails = [r[2].get("ip") for r in audit_rows() if r[0] == "login_fail" and r[1] == "lk_d"]
    assert sorted(fails) == ["10.0.3.1", "10.0.3.2", "10.0.3.3"]
    throttle = {r[0]: r for r in lock_rows()}[security.dist_key("lk_d")]
    assert abs(throttle[2] - (int(time.time()) + security.DIST_THROTTLE_SEC)) <= 2
    assert 0 < security.DIST_THROTTLE_SEC <= 300 and security.DIST_WINDOW_SEC <= 900   # 「短时」
    # 软节流：任何来源都被延迟，但不硬锁——口令正确仍能登录，口令错误是 401 而不是 429
    t0 = time.perf_counter()
    assert ok("lk_d", pwd, "10.0.9.9")["user"]["username"] == "lk_d"
    assert time.perf_counter() - t0 >= 0.4
    t0 = time.perf_counter()
    denied("lk_d", new_pwd(), "10.0.3.4", 401)
    assert time.perf_counter() - t0 >= 0.4
    # 冷却期内不重复打扰：第 4 个来源不再发第二条通知、不重复写事件审计
    assert len(notif_rows("lk_d")) == 1
    assert [r[0] for r in audit_rows()].count("login_dist_bruteforce") == 1
    # 节流到期后不再延迟
    set_lock_until(security.dist_key("lk_d"), int(time.time()) - 1)
    t0 = time.perf_counter()
    ok("lk_d", pwd, "10.0.9.9")
    assert time.perf_counter() - t0 < 0.4


def test_sources_are_counted_per_username_even_with_like_wildcards():
    """用户名里的下划线是 LIKE 的单字通配：按前缀数「不同来源」时必须转义，lkxf 的失败不能算到 lk_f 头上。"""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(security, "DIST_DELAY_SEC", 0.0)
    try:
        seed_user("lk_f")
        fail_n("lk_f", "10.0.6.1", 1)
        fail_n("lk_f", "10.0.6.2", 1)
        fail_n("lkxf", "10.0.6.3", 1)                          # 另一个（不存在的）用户名，前缀只差一个字符
        assert security.dist_key("lk_f") not in [r[0] for r in lock_rows()]
        fail_n("lk_f", "10.0.6.4", 1)                          # lk_f 自己的第 3 个来源
        assert security.dist_key("lk_f") in [r[0] for r in lock_rows()]
        assert security.dist_key("lkxf") not in [r[0] for r in lock_rows()]
    finally:
        monkey.undo()


def test_unknown_username_gets_throttled_but_no_notification():
    for ip in ("10.0.4.1", "10.0.4.2", "10.0.4.3"):
        denied("lk_ghost", new_pwd(), ip, 401)
    assert security.dist_key("lk_ghost") in [r[0] for r in lock_rows()]   # 枚举账号同样被放慢
    assert not notif_rows("lk_ghost")                                     # 但不给不存在的账号留通知
    events = [r for r in audit_rows() if r[0] == "login_dist_bruteforce"]
    assert len(events) == 1 and events[0][2]["ips"] == 3                  # 喷账号名照样是审计员要看的事件


# ---------- 旧数据 ----------
def test_legacy_rows_never_lock_anyone_and_get_swept():
    pwd = seed_user("lk_e")

    async def legacy():
        async with async_session() as s:
            # 旧口径的数据：主键是纯用户名；一条锁期还在未来、一条只是计数
            s.add(LoginFail(username="lk_e", count=0, lock_until=int(time.time()) + 600))
            s.add(LoginFail(username="lk_old", count=3, lock_until=0))
            await s.commit()
    run(legacy())
    assert ok("lk_e", pwd, "10.0.5.1")["user"]["username"] == "lk_e"      # 旧的全局锁不再生效
    fail_n("lk_e", "10.0.5.2", security.MAX_FAILS)                       # 新口径：只有这一个来源被锁
    denied("lk_e", pwd, "10.0.5.2", 429)
    names = [r[0] for r in lock_rows()]
    assert "lk_e" not in names and "lk_old" not in names                 # 旧键行落库时顺手清掉
    assert all("|" in n for n in names)
    assert ok("lk_e", pwd, "10.0.5.3")["user"]["username"] == "lk_e"


# ---------- 删号连带回收 ----------
def test_user_delete_sweeps_lock_and_throttle_rows():
    seed_user("lk_g")
    for ip in ("10.0.7.1", "10.0.7.2", "10.0.7.3", "10.0.7.4"):
        fail_n("lk_g", ip, 1)
    assert {r[0] for r in lock_rows()} == {
        security.lock_key("lk_g", ip) for ip in ("10.0.7.1", "10.0.7.2", "10.0.7.3", "10.0.7.4")
    } | {security.dist_key("lk_g")}

    async def go():
        async with async_session():
            await admin.user_delete("lk_g", u=User(username="sec_actor", display_name="s", role="sec"))
    run(go())
    assert lock_rows() == []                                              # 同名重建的账号不继承前任的锁定与节流
    assert [r[0] for r in audit_rows() if r[0] == "account_delete"]       # 删号本身照旧入链


# ---------- 同秒重复通知（2026-12-04 修的缺陷）----------
def test_dist_notification_claimed_once_within_the_same_second(monkeypatch):
    """同一秒内两次达到多来源阈值：通知与事件审计都只认领一次。

    缺陷（今早全量单测红过一次：第 4 个来源又发了一条「4 个不同来源」）：此前用 upsert 的
    returning 当「本次刚发」标记——count 既表示「上次发通知的时刻」又是标记，同一秒内第二次
    调用时 now 相等，冷却判定 count+900<=now 为假，返回值却等于 now 被误判成刚发。
    修法：同一事务内两步——① upsert 只保证行存在并续期节流（冲突不动 count）；
    ② 条件 UPDATE 认领（rowcount==1 才算本次）。这里用同一个 now 直呼 _dist_arm 两次钉住。"""
    name = "lk_claim"
    seed_user(name)                                   # 通知只发给真实存在的账号（与 record_fail 口径一致）
    now = int(time.time())

    async def scenario():
        async with async_session() as s:
            for i in range(3):                    # 窗口内 3 个不同来源的失败流水
                s.add(RateHit(scope="login_fail", key=security.lock_key(name, f"10.8.0.{i}"),
                              ts_ms=now * 1000))
            await s.flush()
            first = await security._dist_arm(s, name, now)
            second = await security._dist_arm(s, name, now)      # 同一秒又达阈值（第 4 个来源）
            await s.commit()
            return first, second

    assert run(scenario()) == (3, 0)                      # 第二次不再认领
    assert len(notif_rows(name)) == 1                     # 通知只有一条（内容还是第 3 个来源那条）
    throttle = {r[0]: r for r in lock_rows()}[security.dist_key(name)]
    assert throttle[1] == now                                             # count = 上次发通知的时刻
    assert abs(throttle[2] - (now + security.DIST_THROTTLE_SEC)) <= 1     # 节流每次照常续期

    # 全链路口径：同一秒内两次真实 record_fail（冻结时钟），事件审计同样只有一条
    seed_user("lk_claim2")
    fail_n("lk_claim2", "10.8.2.1", 1)
    fail_n("lk_claim2", "10.8.2.2", 1)            # 真实时钟下 2 个来源：还不到阈值
    assert not notif_rows("lk_claim2")
    fixed = time.time()
    monkeypatch.setattr(security.time, "time", lambda: fixed)   # 两次失败落在同一秒
    run(security.record_fail("lk_claim2", "10.8.3.1", "pytest", "wrong_password"))
    run(security.record_fail("lk_claim2", "10.8.3.2", "pytest", "wrong_password"))
    assert len(notif_rows("lk_claim2")) == 1              # 同秒的第 4 个来源不再发第二条
    assert [r[0] for r in audit_rows()].count("login_dist_bruteforce") == 1
