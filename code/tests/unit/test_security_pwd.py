# -*- coding: utf-8 -*-
"""密码哈希强度（security.hash_pwd / verify_pwd / needs_rehash + auth.login 的登录时重哈希）。

2026-11-26：PBKDF2 迭代数 12 万 → 60 万（OWASP 对 PBKDF2-HMAC-SHA256 的现行建议）。
钉住三件事：新哈希按当前强度出；旧强度的哈希仍可验证；旧哈希在登录成功后被换成新强度，
且不改动 pwd_changed_at（那是旧会话的吊销时间界——重哈希不是改密，在线会话不受影响）。"""
import hashlib

import pytest
from fastapi import HTTPException

from conftest import run_async

from hanhai_server import auth, security

_PWD = "Eval#Chat123"


def _hash_at(iterations: int) -> str:
    salt = bytes(range(16))
    dk = hashlib.pbkdf2_hmac("sha256", _PWD.encode(), salt, iterations)
    return f"pbkdf2${iterations}${salt.hex()}${dk.hex()}"


def test_new_hash_uses_current_iteration_count():
    stored = security.hash_pwd(_PWD)
    assert stored.split("$")[1] == str(security._ITER) and security._ITER >= 600_000
    assert security.verify_pwd(_PWD, stored) and not security.verify_pwd("wrong", stored)
    assert not security.needs_rehash(stored) and len(stored) <= 128     # users.pwd 列宽 128


def test_legacy_hash_still_verifies_and_is_flagged_for_rehash():
    old = _hash_at(120_000)
    assert security.verify_pwd(_PWD, old) and not security.verify_pwd("wrong", old)
    assert security.needs_rehash(old)
    assert not security.needs_rehash("") and not security.needs_rehash("pbkdf2$x$$y") \
        and not security.needs_rehash("garbage")


def test_login_rehashes_legacy_hash_without_revoking_sessions(clean_db):
    from sqlalchemy import select

    from hanhai_server.db import LoginSession, User, async_session

    async def _setup():
        async with async_session() as s:
            s.add(User(username="rehash_user", display_name="重哈希", role="user",
                       pwd=_hash_at(120_000), pwd_changed_at=1_700_000_000_000))
            await s.commit()

    async def _stored():
        async with async_session() as s:
            u = (await s.execute(
                select(User).where(User.username == "rehash_user"))).scalar_one()
            return u.pwd, u.pwd_changed_at

    async def _session_still_valid(token: str) -> bool:
        import jwt
        from hanhai_server.config import JWT_SECRET
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"], options={"verify_iat": False})
        async with async_session() as s:
            return bool((await s.execute(select(LoginSession).where(
                LoginSession.username == payload["sub"],
                LoginSession.revoked == False,             # noqa: E712
                LoginSession.token_hash == auth._thash(token)))).scalar_one_or_none())

    run_async(_setup())
    first = run_async(auth.login("rehash_user", _PWD))
    pwd, changed_at = run_async(_stored())
    assert pwd.split("$")[1] == str(security._ITER) and pwd != _hash_at(120_000)   # 已换成新强度（换了盐）
    assert changed_at == 1_700_000_000_000 and run_async(_session_still_valid(first["token"]))
    assert run_async(auth.login("rehash_user", _PWD))["user"]["username"] == "rehash_user"   # 新哈希可继续登录
    with pytest.raises(HTTPException) as ei:
        run_async(auth.login("rehash_user", "wrong"))                                       # 错密码仍拒绝
    assert ei.value.status_code == 401
