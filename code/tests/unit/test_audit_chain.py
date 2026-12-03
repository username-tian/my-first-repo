# -*- coding: utf-8 -*-
"""审计链签名（audit.py）：新写入的记录 hash = HMAC-SHA256(key, prev_hash + 规范化内容)；
签名起点 audit_sig_since 之前的旧行按旧 sha256 规则校验；校验定位第一条坏记录。

覆盖：(a) 正常链 ok；(b) 改中间一条 → 从那条起失败；(c) 拿到库的人按旧 sha256 规则把后面整条链
重算 → 仍失败；(d) 删中间一条 → 指出位置；(e) 起点之前的旧行按旧规则、之后按 HMAC；
(f) 没设 HANHAI_AUDIT_KEY 时由 JWT 密钥派生，两套 JWT 密钥校验结果不同。
另有：起点标记被改 / 被删、中间被插入、密钥过短的启动闸、接口层（仅审计员、返回字段）。
库是单元测试的临时 SQLite。"""
import hashlib
import httpx
import jwt
import logging
import secrets
import sqlalchemy as sa
import time

import pytest
from conftest import run_async

from hanhai_server import audit, db
from hanhai_server.auth import JWT_SECRET, _thash

K1 = "audit-chain-key-one-" + "a" * 40       # ≥ 32 字节
K2 = "audit-chain-key-two-" + "b" * 40
J1, J2 = "jwt-secret-" + "1" * 40, "jwt-secret-" + "2" * 40
SINCE = "audit_sig_since"
LEGACY_SEED = [("system", "init", "database"), ("zhang", "retrieval", "制度库"), ("wang", "ingest", "差旅管理办法")]


async def _wipe(s):
    for q in (sa.select(db.AuditLog), sa.select(db.LoginSession), sa.select(db.User),
              sa.select(db.Setting).where(db.Setting.key == SINCE)):
        for r in (await s.execute(q)).scalars().all():
            await s.delete(r)


@pytest.fixture
def chain(monkeypatch, clean_db):
    """空链 + 固定签名密钥。settings 不在 clean_db 清的表里，起点标记要自己清。"""
    monkeypatch.setenv("HANHAI_AUDIT_KEY", K1)
    monkeypatch.delenv("HANHAI_JWT_SECRET", raising=False)
    audit._key_cache = None

    async def setup():
        async with db.async_session() as s:
            await _wipe(s)
            await s.commit()
    run_async(setup())
    yield

    async def teardown():
        async with db.async_session() as s:
            await _wipe(s)
            await s.commit()
        audit._key_cache = None
    run_async(teardown())


def _w(user, action, obj="o", detail=None, bg=False):
    """服务端正常写入（write / write_bg 两条路）。"""
    if bg:
        run_async(audit.write_bg(user, action, obj, detail))
        return

    async def go():
        async with db.async_session() as s:
            await audit.write(s, user, action, obj, detail)
    run_async(go())


def _verify():
    async def go():
        async with db.async_session() as s:
            return await audit.verify_chain(s)
    return run_async(go())


def _rows():
    async def go():
        async with db.async_session() as s:
            return [dict(r.__dict__) for r in (await s.execute(
                sa.select(db.AuditLog).order_by(db.AuditLog.id))).scalars().all()]
    return run_async(go())


def _since_rows():
    async def go():
        async with db.async_session() as s:
            return [dict(r.__dict__) for r in (await s.execute(
                sa.select(db.Setting).where(db.Setting.key == SINCE))).scalars().all()]
    return run_async(go())


def _attack(tamper):
    """拿到库写权限的人直接改表（绕过 audit.write）。"""
    async def go():
        async with db.async_session() as s:
            await tamper(s)
            await s.commit()
    run_async(go())


def _legacy_ok(rows, prev=""):
    """按升级前的规则（无密钥 sha256）逐条验——攻击者重算之后，这个验证会被骗过。
    prev 给片段用（链中间开始验时的前序哈希）。"""
    for r in rows:
        want = hashlib.sha256((prev + audit._payload(
            r["user"], r["action"], r["object"], r["detail"] or {}, r["ts"])).encode()).hexdigest()
        if r["prev_hash"] != prev or r["hash"] != want:
            return False
        prev = r["hash"]
    return True


def _legacy(spec):
    """升级前的旧行：与 seed.py 的种子行同一写法（无密钥 sha256 + 旧格式内容串）。"""
    async def go():
        async with db.async_session() as s:
            prev = ""
            ts = "2026-11-01 09:00:00"
            for user, action, obj in spec:
                h = audit._hash(prev, audit._payload(user, action, obj, {}, ts))
                s.add(db.AuditLog(ts=ts, user=user, action=action, object=obj, detail={},
                                  prev_hash=prev, hash=h))
                prev = h
            await s.commit()
    run_async(go())


def _recompute_with_legacy_rule(first_id):
    """攻击：把 #first_id 的动作改成「没导出过」，再按旧 sha256 规则把它和后面整条链重算。"""
    async def tamper(s):
        prev = ""
        for r in (await s.execute(sa.select(db.AuditLog).order_by(db.AuditLog.id))).scalars().all():
            if r.id == first_id:
                prev, r.action = r.prev_hash, "login"
            if r.id >= first_id:
                r.prev_hash = prev
                r.hash = audit._hash(prev, audit._payload(r.user, r.action, r.object, r.detail or {}, r.ts))
            prev = r.hash
    return tamper


def _set_since(value):
    async def tamper(s):
        for r in (await s.execute(sa.select(db.Setting).where(db.Setting.key == SINCE))).scalars().all():
            r.value = value
    return tamper


async def _drop_since(s):
    for r in (await s.execute(sa.select(db.Setting).where(db.Setting.key == SINCE))).scalars().all():
        await s.delete(r)


# ---------- 密钥 ----------

def test_hkdf_matches_rfc5869_test_case_3():
    okm = audit._hkdf(b"\x0b" * 22, b"", 42)        # RFC 5869 测试向量 3：空 salt、空 info、L=42
    assert okm.hex() == ("8da4e775a563c18f715f802a063c5a31b8a11f5c5ee1879ec3454e5f3c738d2d"
                         "9d201395faa4b61a96c8")
    assert len(audit._hkdf(b"any-secret", audit._KDF_INFO)) == 32


def test_short_audit_key_refused_outside_dev_mode(monkeypatch):
    monkeypatch.setattr(audit.cfg, "DEV_MODE", False)
    monkeypatch.setenv("HANHAI_AUDIT_KEY", "too-short")
    with pytest.raises(RuntimeError, match="HANHAI_AUDIT_KEY"):
        audit._check_audit_key_env()
    monkeypatch.setenv("HANHAI_AUDIT_KEY", K1)
    audit._check_audit_key_env()                   # 够长：放行
    monkeypatch.setenv("HANHAI_AUDIT_KEY", "short")
    monkeypatch.setattr(audit.cfg, "DEV_MODE", True)
    audit._check_audit_key_env()                   # 开发模式放行（与 JWT 弱密钥闸同口径）


# ---------- (a) 正常链 ----------

def test_a_healthy_signed_chain_verifies_ok(chain):
    for i in range(5):
        _w("u1", "login" if i % 2 else "export", f"doc={i}", {"n": i, "kb": "制度库"}, bg=bool(i % 2))
    rows = _rows()
    assert len(rows) == 5 and all(len(r["hash"]) == 64 and set(r["hash"]) <= set("0123456789abcdef")
                                  for r in rows)                     # 仍是 64 个十六进制字符
    assert all(nxt["prev_hash"] == cur["hash"] for cur, nxt in zip(rows, rows[1:])) and rows[0]["prev_hash"] == ""
    assert not _legacy_ok(rows)                    # 不再是无密钥 sha256：按旧规则验不过
    v = _verify()
    assert v["ok"] and v["checked"] == v["total"] == 5 and v["broken"] == 0, v
    assert v["signed_from"] == rows[0]["id"] and v["first_bad_id"] is None and v["first_bad_reason"] == "", v
    since = _since_rows()
    assert len(since) == 1 and since[0]["value"] == audit._since_value(rows[0]["id"])   # 值 = 第一条带签名记录的 id
    assert len(SINCE) <= 64


def test_canonical_payload_has_no_field_ambiguity():
    """旧格式靠 | 分隔对象与详情：对象里带 | 时，同一串内容可以对应两组不同的「对象 / 详情」，
    一条合法哈希能挪到别的记录上。签名段把整条记录编成一个 JSON 数组，边界没有歧义。"""
    det_a = {"b": "x|SECRET'"}
    s = "a|" + str(det_a)                          # 旧格式里「对象|详情」这一段
    cut = s.index("|", 2)                          # 在真正的边界之外再找一个 |
    obj_b, det_b = s[:cut], s[cut + 1:]            # 同一串的另一种拆法：对象变长，详情换成一段字符串
    assert audit._payload("u", "export", "a", det_a, "t") == audit._payload("u", "export", obj_b, det_b, "t")
    assert audit._canon("u", "export", "a", det_a, "t") != audit._canon("u", "export", obj_b, det_b, "t")
    assert audit._canon("u", "a", "o", {"b": 1, "a": [2, 3]}, "t") == \
        audit._canon("u", "a", "o", {"a": [2, 3], "b": 1}, "t")       # 键序无关
    assert audit._canon("u", "a", "o", {1: "x", "t": (1, 2)}, "t") == \
        audit._canon("u", "a", "o", {"1": "x", "t": [1, 2]}, "t")     # 按落库后的形态算


# ---------- (b) 改内容 ----------

def test_b_tampered_middle_row_fails_from_that_row(chain):
    for i in range(5):
        _w("u1", "export", f"doc={i}", {"n": i})
    rows = _rows()
    mid = rows[2]["id"]

    async def tamper(s):
        for r in (await s.execute(sa.select(db.AuditLog).where(db.AuditLog.id == mid))).scalars().all():
            r.object = "doc=改过的"                  # 改内容、不动 hash
    _attack(tamper)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == mid and "签名不符" in v["first_bad_reason"], v
    assert v["checked"] == 2 and v["broken"] == 1 and v["total"] == 5, v
    assert f"#{mid}" in v["first_bad_reason"]


@pytest.mark.parametrize("field, value", [("detail", {"n": 99}), ("ts", "2026-12-03 23:59:59"),
                                          ("user", "someone-else"), ("action", "login")])
def test_b2_detail_time_user_and_action_are_all_covered_by_the_signature(chain, field, value):
    _w("u1", "export", "doc=0", {"n": 0})
    _w("u1", "export", "doc=1", {"n": 1})
    first = _rows()[0]["id"]

    async def tamper(s):
        for r in (await s.execute(sa.select(db.AuditLog).where(db.AuditLog.id == first))).scalars().all():
            setattr(r, field, value)
    _attack(tamper)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == first and "签名不符" in v["first_bad_reason"], v


# ---------- (c) 按旧规则重算 ----------

def test_c_legacy_sha256_recompute_of_tail_still_fails(chain):
    """升级后的库：前两条是旧行，后面是带签名的。攻击者把第 2 条带签名记录改成「没导出过」，
    再按旧 sha256 规则把它和后面整条链重算——重算出来的尾巴按旧规则看是完好的。"""
    _legacy(LEGACY_SEED[:2])
    for i in range(4):
        _w("u1", "export", f"doc={i}", {"n": i})
    rows = _rows()
    first = rows[3]["id"]
    _attack(_recompute_with_legacy_rule(first))
    after = _rows()
    assert [r["action"] for r in after] == ["init", "retrieval", "export", "login", "export", "export"]
    assert _legacy_ok(after[3:], after[2]["hash"]) and _legacy_ok(after[:2]) \
        and not _legacy_ok(after[2:3]), after                     # 重算的尾巴按旧规则完好；未动的 #3 仍是 HMAC
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == first and "签名不符" in v["first_bad_reason"], v
    assert v["checked"] == 3 and v["broken"] == 3 and v["signed_from"] == rows[2]["id"], v


def test_c0_entire_signed_segment_rewritten(chain):
    """更彻底的重算：从签名起点起整段按旧规则重写——按旧规则看整条链完好，签名校验从起点起失败。"""
    _legacy(LEGACY_SEED[:2])
    for i in range(3):
        _w("u1", "export", f"doc={i}")
    rows = _rows()
    _attack(_recompute_with_legacy_rule(rows[2]["id"]))
    assert _legacy_ok(_rows())                     # 升级前的校验（只认 sha256）会把这条链判为完好
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == rows[2]["id"] and "签名不符" in v["first_bad_reason"], v
    assert v["checked"] == 2 and v["broken"] == 3, v


def test_c2_moving_or_forging_the_boundary_does_not_help(chain):
    """改库的人从签名起点起把整段按旧规则重算之后，再动起点标记——标记本身带签名：往后挪、往前挪、
    只留裸 id 都不可信；只有原标记能让校验走到真正被改的那条。"""
    _legacy(LEGACY_SEED[:2])
    for i in range(4):
        _w("u1", "export", f"doc={i}")
    rows = _rows()
    first, since, last = rows[2]["id"], rows[2]["id"], rows[-1]["id"]
    genuine = _since_rows()[0]["value"]
    _attack(_recompute_with_legacy_rule(first))
    assert _legacy_ok(_rows())

    _attack(_set_since(f"{last + 1}|{'0' * 64}"))      # 往后挪到链尾之后
    v = _verify()
    assert not v["ok"] and "签名起点标记" in v["first_bad_reason"] and "密钥" in v["first_bad_reason"], v
    assert v["first_bad_id"] == last + 1 and v["signed_from"] == last + 1 and v["checked"] == 0, v

    _attack(_set_since(f"{since - 1}|{'0' * 64}"))     # 往前挪（签名不对）
    v = _verify()
    assert not v["ok"] and "签名起点标记" in v["first_bad_reason"] and v["first_bad_id"] == since - 1, v

    _attack(_set_since(str(last + 1)))                 # 只剩裸 id（没有签名）同样不可信
    v = _verify()
    assert not v["ok"] and "不是「id|签名」" in v["first_bad_reason"] and v["first_bad_id"] is None, v

    _attack(_set_since(genuine))                       # 换回原标记：定位到真正被改的那条
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == first and "签名不符" in v["first_bad_reason"], v


def test_c3_deleting_the_boundary_marker_does_not_fall_back_to_legacy(chain):
    """整条链按旧规则重算 + 删标记：校验不能默认退回「全按旧规则」。"""
    for i in range(5):
        _w("u1", "export", f"doc={i}")
    _attack(_recompute_with_legacy_rule(1))
    assert _legacy_ok(_rows())                      # 升级前的校验下这就是一条「完好」的链
    _attack(_drop_since)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] is None and "缺少签名起点标记" in v["first_bad_reason"], v


def test_c4_deleting_only_the_marker_still_fails_after_the_next_write(chain):
    """只删标记、不动记录：下一次写入在新链头重新建立起点后，原先带签名的记录落在起点之前、
    按旧规则验不过——仍然失败。"""
    for i in range(3):
        _w("u1", "export", f"doc={i}")
    _attack(_drop_since)
    assert "缺少签名起点标记" in _verify()["first_bad_reason"]
    _w("u1", "login", "u1")
    v = _verify()
    assert not v["ok"] and "哈希不符" in v["first_bad_reason"], v


def test_c5_known_limit_full_legacy_rewrite_plus_marker_deletion_then_a_new_write(chain, caplog):
    """已知限制（README 写明，要外部锚点才补得上）：整条链按旧规则重算 + 删标记之后，下一次正常
    写入会在新链头重新建立起点，被改过的记录就按旧规则通过。库里留不下这个痕迹，所以服务日志
    必须有一行 warning。"""
    for i in range(3):
        _w("u1", "export", f"doc={i}")
    head = _rows()[-1]["id"]
    _attack(_recompute_with_legacy_rule(1))
    _attack(_drop_since)
    assert "缺少签名起点标记" in _verify()["first_bad_reason"]
    with caplog.at_level(logging.WARNING, logger="hanhai_server.audit"):
        _w("u1", "login", "u1")
    since = _since_rows()
    assert len(since) == 1 and since[0]["value"] == audit._since_value(head + 1)
    assert _verify()["ok"]
    assert any("没有签名起点标记" in rec.getMessage() and f"#{head + 1}" in rec.getMessage()
               for rec in caplog.records), [rec.getMessage() for rec in caplog.records]


# ---------- (d) 删 / 插 ----------

def test_d_deleted_middle_row_is_located(chain):
    for i in range(5):
        _w("u1", "export", f"doc={i}")
    rows = _rows()
    gone = rows[2]["id"]

    async def tamper(s):
        for r in (await s.execute(sa.select(db.AuditLog).where(db.AuditLog.id == gone))).scalars().all():
            await s.delete(r)
    _attack(tamper)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == rows[3]["id"], v        # 坏的是被删那条的下一条
    assert f"上一条 #{rows[1]['id']} 与本条 #{rows[3]['id']} 之间有记录被删除" in v["first_bad_reason"], v
    assert v["checked"] == 2 and v["broken"] == 1 and v["total"] == 4, v


def test_d2_deleted_rows_around_the_boundary_are_located(chain):
    _legacy(LEGACY_SEED[:2])
    for i in range(2):
        _w("u1", "export", f"doc={i}")
    rows = _rows()

    async def drop_first(s):                       # 删掉链首（一条旧行）
        for r in (await s.execute(sa.select(db.AuditLog).where(db.AuditLog.id == rows[0]["id"]))
                 ).scalars().all():
            await s.delete(r)
    _attack(drop_first)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == rows[1]["id"] and "prev_hash 应为空" in v["first_bad_reason"], v
    assert v["checked"] == 0, v

    async def drop_boundary(s):                    # 把链首补回来，改删「签名起点」那一条
        s.add(db.AuditLog(id=rows[0]["id"], ts=rows[0]["ts"], user=rows[0]["user"], action=rows[0]["action"],
                          object=rows[0]["object"], detail={}, prev_hash="", hash=rows[0]["hash"]))
        for r in (await s.execute(sa.select(db.AuditLog).where(db.AuditLog.id == rows[2]["id"]))
                 ).scalars().all():
            await s.delete(r)
    _attack(drop_boundary)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == rows[2]["id"] and "不在链上" in v["first_bad_reason"], v


def test_d3_inserted_row_is_located(chain):
    """服务端写的链 id 不连续（PG 序列有空洞是常态）；攻击者在中间插一条「没导出过」的记录。"""
    async def go():
        async with db.async_session() as s:
            prev = ""
            for rid, act in ((10, "login"), (20, "export"), (30, "login")):
                ts = "2026-12-03 10:00:00"
                h = audit._sign(prev, audit._canon("u1", act, f"doc={rid}", {}, ts))
                s.add(db.AuditLog(id=rid, ts=ts, user="u1", action=act, object=f"doc={rid}", detail={},
                                  prev_hash=prev, hash=h))
                prev = h
            s.add(db.Setting(key=SINCE, value=audit._since_value(10), updated_by="system"))
            await s.commit()
    run_async(go())
    v = _verify()
    assert v["ok"] and v["checked"] == v["total"] == 3, v

    async def tamper(s):
        head = ""
        for r in (await s.execute(sa.select(db.AuditLog).order_by(db.AuditLog.id))).scalars().all():
            if r.id == 10:
                head = r.hash
        s.add(db.AuditLog(id=15, ts="2026-12-03 10:00:01", user="u1", action="export", object="doc=机密",
                          detail={}, prev_hash=head, hash=hashlib.sha256(b"forged").hexdigest()))
    _attack(tamper)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == 15 and "签名不符" in v["first_bad_reason"], v
    assert v["checked"] == 1 and v["broken"] == 2 and v["signed_from"] == 10, v     # 插入的这条 + 接不上的 #20


# ---------- (e) 旧行兼容 ----------

def test_e_legacy_rows_before_boundary_pass_with_old_rule(chain):
    _legacy(LEGACY_SEED)
    old = _rows()
    assert _legacy_ok(old)
    v = _verify()                                   # 升级后、第一次写入之前：没有起点标记，不放行
    assert not v["ok"] and "缺少签名起点标记" in v["first_bad_reason"], v

    for i in range(3):
        _w("u1", "export", f"doc={i}", {"n": i}, bg=bool(i % 2))
    rows = _rows()
    v = _verify()
    assert v["ok"] and v["checked"] == v["total"] == 6 and v["broken"] == 0, v
    assert v["signed_from"] == rows[3]["id"] == old[-1]["id"] + 1, v
    assert rows[3]["prev_hash"] == old[-1]["hash"]                # 衔接处的 prev_hash 照常链接
    assert _legacy_ok(rows[:3]) and not _legacy_ok(rows[3:], rows[2]["hash"])   # 前段旧规则、后段 HMAC


@pytest.mark.parametrize("idx, word", [(1, "哈希不符"), (4, "签名不符")])
def test_e2_each_side_fails_by_its_own_rule(chain, idx, word):
    _legacy(LEGACY_SEED)
    for i in range(3):
        _w("u1", "export", f"doc={i}")
    rows = _rows()

    async def tamper(s):
        for r in (await s.execute(sa.select(db.AuditLog).where(db.AuditLog.id == rows[idx]["id"]))
                 ).scalars().all():
            r.object = "改过的"
    _attack(tamper)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == rows[idx]["id"] and word in v["first_bad_reason"], v


def test_e3_signed_segment_cut_off_while_marker_remains(chain):
    _legacy(LEGACY_SEED[:1])
    _w("u1", "export", "doc=0")
    _w("u1", "export", "doc=1")
    rows = _rows()

    async def tamper(s):                            # 把带签名的两段删掉，起点标记留着
        for r in (await s.execute(sa.select(db.AuditLog).where(db.AuditLog.id >= rows[1]["id"]))
                 ).scalars().all():
            await s.delete(r)
    _attack(tamper)
    v = _verify()
    assert not v["ok"] and v["first_bad_id"] == rows[1]["id"] and "不在链上" in v["first_bad_reason"], v


# ---------- (f) JWT 派生 ----------

def test_f_key_derived_from_jwt_secret_when_audit_key_unset(chain, monkeypatch):
    monkeypatch.delenv("HANHAI_AUDIT_KEY")
    monkeypatch.setenv("HANHAI_JWT_SECRET", J1)
    assert audit._key() == audit._hkdf(J1.encode(), b"hanhai-audit-chain-v1")
    _w("u1", "export", "doc=1")
    _w("u1", "login", "u1", bg=True)
    assert _verify()["ok"]

    monkeypatch.setenv("HANHAI_JWT_SECRET", J2)             # 换一套 JWT 密钥来校验同一条链
    assert audit._key() == audit._hkdf(J2.encode(), b"hanhai-audit-chain-v1")
    v = _verify()
    assert not v["ok"] and "密钥" in v["first_bad_reason"], v

    monkeypatch.setenv("HANHAI_JWT_SECRET", J1)             # 换回来
    assert _verify()["ok"]


def test_f2_audit_key_takes_precedence_over_jwt_secret(chain, monkeypatch):
    _w("u1", "export", "doc=1")
    monkeypatch.setenv("HANHAI_JWT_SECRET", J2)             # 配了审计密钥：轮换 JWT 密钥不影响已签名的链
    assert audit._key() == K1.encode() and _verify()["ok"]
    monkeypatch.setenv("HANHAI_AUDIT_KEY", K2)              # 换审计密钥才影响
    v = _verify()
    assert not v["ok"] and "密钥" in v["first_bad_reason"], v


def test_f3_no_key_material_leaks_into_rows_or_reasons(chain):
    _w("u1", "export", "doc=1")
    _attack(_recompute_with_legacy_rule(1))
    v = _verify()
    blob = repr(_rows()) + repr(_since_rows()) + repr(v)
    assert K1 not in blob and audit._key().hex() not in blob and K1 not in v["first_bad_reason"]


# ---------- 接口层 ----------

def test_verify_api_is_audit_only_and_reports_first_bad(chain):
    now, toks = int(time.time()), {}

    async def setup():
        async with db.async_session() as s:
            for name, role in (("aud1", "audit"), ("u1", "user")):
                s.add(db.User(username=name, display_name=name, role=role, pwd="x", status="active"))
                tok = jwt.encode({"sub": name, "role": role, "iat": now * 1000, "exp": now + 3600,
                                  "jti": secrets.token_hex(4)}, JWT_SECRET, algorithm="HS256")
                s.add(db.LoginSession(username=name, token_hash=_thash(tok), iat=now * 1000, exp=now + 3600))
                toks[name] = tok
            await s.commit()
    run_async(setup())
    from hanhai_server.main import app

    async def call(path, tok):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get(path, headers={"Authorization": "Bearer " + tok})
            return r.status_code, r.json()

    st, body = run_async(call("/api/audit/verify", toks["u1"]))
    assert st == 403                                           # 仅审计管理员
    for i in range(3):
        _w("u1", "export", f"doc={i}")
    first = _rows()[0]["id"]
    st, body = run_async(call("/api/audit/verify", toks["aud1"]))
    assert st == 200 and body["ok"] is True and body["checked"] == body["total"] == 3, body
    assert set(body) >= {"ok", "checked", "signed_from", "first_bad_id", "first_bad_reason"}
    assert body["first_bad_id"] is None and body["broken"] == 0 and body["signed_from"] == first, body
    assert _verify()["ok"]                                     # 校验动作自己写的 audit_verify 也在链上

    _attack(_recompute_with_legacy_rule(first + 1))
    st, body = run_async(call("/api/audit/verify", toks["aud1"]))
    assert st == 200 and body["ok"] is False and body["first_bad_id"] == first + 1, body
    assert "签名不符" in body["first_bad_reason"] and body["checked"] == 1, body
    audits = [r for r in _rows() if r["action"] == "audit_verify"]
    assert len(audits) == 2 and f"first_bad=#{first + 1}" in audits[-1]["object"]
    assert "first_bad" not in audits[0]["object"]
