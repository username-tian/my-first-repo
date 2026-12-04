# -*- coding: utf-8 -*-
"""出稿分工设置接口的「存着但不在名单」（D163）。

离线部署整库迁移后，settings.docgen_models 里可能还写着外联模型（如 glm-5.4 / glm-5.3-flash），而注册表里它们
已被离线基线阻断、或根本没迁过来。这种值不生效——选链时跳过（选链口径见 test_docgen_pipeline 的
test_stage_chain_falls_back_when_setting_not_allowed）。这里钉设置接口这一侧：

- GET /api/admin/docgen-settings 回 effective（按存着的值此刻实际会用的模型）与 missing（哪一项不在名单），
  设置页据实提示，不让下拉里挂着一个并不生效的名字；
- POST 把库里存着的旧值原样提交回来（设置页回传）不算新选：不再 400，这一项按默认落库；
  新选一个不在名单的模型仍然 400、库不变。

运行：cd code && python -X utf8 -m pytest tests/unit/test_docgen_settings_api.py -p no:cacheprovider -q -W ignore
"""
import asyncio
import secrets

import httpx
import pytest
from conftest import run_async
from sqlalchemy import select

from hanhai_server import audit, config as cfg, security
from hanhai_server.db import (AuditLog, LoginFail, LoginSession, Notification, RateHit, Setting, User,
                              async_session)
from hanhai_server.docgen import models

APP = None
TABLES = (LoginFail, RateHit, Notification, LoginSession, AuditLog, User, Setting)
PATH = "/api/admin/docgen-settings"


def new_pwd():
    return "Ss" + secrets.token_urlsafe(10) + "3c"


def run(coro):
    async def inner():
        audit._wlock = asyncio.Lock()
        return await coro
    return run_async(inner())


async def _wipe():
    async with async_session() as s:
        for row in (await s.execute(select(User).where(User.username.in_(("dg_sys", "dg_biz"))))).scalars().all():
            await s.delete(row)
        for row in (await s.execute(select(Setting))).scalars().all():      # 出稿分工存在 settings 表：两头都清
            await s.delete(row)
        await s.commit()


def _add_user(name, role, pwd):
    async def go():
        async with async_session() as s:
            s.add(User(username=name, display_name=name, role=role,
                       pwd=security.hash_pwd(pwd), status="active"))
            await s.commit()
    run(go())


@pytest.fixture
def env(monkeypatch, clean_db):
    """临时库 + 一个系统管理员（dg_sys）与一个业务账号（dg_biz）；回 {"sys": 口令, "biz": 口令}。"""
    global APP
    from hanhai_server.main import app
    APP = app
    run(_wipe())
    pwd = {"sys": new_pwd(), "biz": new_pwd()}
    _add_user("dg_sys", "sys", pwd["sys"])
    _add_user("dg_biz", "user", pwd["biz"])
    yield pwd
    run(_wipe())


def call(method, path, tok=None, body=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url="http://t") as c:
            headers = {"Authorization": "Bearer " + tok} if tok else {}
            r = await c.request(method, path, json=body, headers=headers)
            return r.status_code, r.json()
    return run(go())


def login(pwd):
    st, r = call("POST", "/api/auth/login", body={"username": "dg_sys", "password": pwd})
    assert st == 200, r
    return r["token"]


def registry(monkeypatch, names=("A", "B"), default="B"):
    """注册表桩：names 依次是启用的对话模型；名单里只有这些名字（名单外的模型视同未注册 / 离线被阻断）。"""
    monkeypatch.setattr(cfg, "LLM_MODEL_ENTRIES",
                        [{"name": n, "type": "chat", "enabled": True, "is_default": n == default} for n in names])
    monkeypatch.setattr(cfg, "LLM_MODEL", default)
    monkeypatch.setattr(cfg, "model_blocked_offline", lambda m: False)
    monkeypatch.setattr(cfg, "llm_target", lambda n: ("http://127.0.0.1:9/v1", "") if n in names else ("", ""))


def seed(**saved):
    """把一份分工设置直接落库（模拟整库迁移带来的旧值）：模型名不必在名单里。"""
    run(models.set_stage_models(saved, set(saved.values())))


def test_get_reports_models_saved_but_missing(env, monkeypatch):
    """库里有 glm-5.4 / glm-5.3-flash，名单里只有本地 A / B（账号默认 B）：存着的值照实回，
    missing 指出两项都不在名单，effective 给出此刻实际会用的模型（规划 → 账号默认，撰写 → 名单首项）。"""
    registry(monkeypatch, ("A", "B"), default="B")
    seed(complex="glm-5.4", fast="glm-5.3-flash")
    st, r = call("GET", PATH, login(env["sys"]))
    assert st == 200
    assert (r["complex"], r["fast"]) == ("glm-5.4", "glm-5.3-flash")
    assert r["options"] == ["A", "B"]
    assert r["missing"] == {"complex": True, "fast": True}
    assert r["effective"] == {"complex": "B", "fast": "A"}


def test_get_reports_configured_models_in_list_as_effective(env, monkeypatch):
    """两项都在名单里：missing 全 False，effective 就是设置值本身。"""
    registry(monkeypatch, ("A", "B", "C"), default="B")
    seed(complex="C", fast="A")
    st, r = call("GET", PATH, login(env["sys"]))
    assert st == 200 and r["missing"] == {"complex": False, "fast": False}
    assert r["effective"] == {"complex": "C", "fast": "A"}


def test_stale_value_echoed_back_does_not_block_save(env, monkeypatch):
    """设置页原样回传旧值 + 新选的复杂项：不再 400；回传的旧值那一项按默认落库，回包里的实际生效模型跟着更新。
    新选一个不在名单的模型仍然 400，且库不变。"""
    registry(monkeypatch, ("A", "B"), default="B")
    seed(complex="glm-5.4", fast="glm-5.3-flash")
    tok = login(env["sys"])
    st, r = call("POST", PATH, tok, {"complex": "B", "fast": "glm-5.3-flash", "enabled": True})
    assert st == 200, r
    assert (r["complex"], r["fast"], r["enabled"]) == ("B", "", True)
    assert r["missing"] == {"complex": False, "fast": False}
    assert r["effective"] == {"complex": "B", "fast": "A"}
    st, r = call("GET", PATH, tok)
    assert st == 200 and (r["complex"], r["fast"]) == ("B", "") and r["missing"]["fast"] is False
    st, r = call("POST", PATH, tok, {"complex": "nope", "fast": "", "enabled": None})
    assert st == 400 and "不在对话模型名单" in r["detail"]
    st, r = call("GET", PATH, tok)
    assert r["complex"] == "B" and r["enabled"] is True                 # 被拒的请求不改库、也不动开关


def test_saving_other_field_with_both_stale_values_restores_defaults(env, monkeypatch):
    """只拨开关、两项旧值原样回传：200；两项恢复默认（此后 effective 与 defaults 一致），开关按提交的落库。"""
    registry(monkeypatch, ("A", "B"), default="B")
    seed(complex="glm-5.4", fast="glm-5.3-flash")
    tok = login(env["sys"])
    st, r = call("POST", PATH, tok, {"complex": "glm-5.4", "fast": "glm-5.3-flash", "enabled": False})
    assert st == 200, r
    assert (r["complex"], r["fast"], r["enabled"]) == ("", "", False)
    assert r["effective"] == {"complex": "B", "fast": "A"} and not any(r["missing"].values())
    st, r = call("GET", PATH, tok)
    assert r["effective"] == r["defaults"] == {"complex": "B", "fast": "A"}       # 恢复默认后实际生效 = 不设时的默认
    assert run(models.pipeline_enabled()) is False


def test_business_account_cannot_read_or_write(env, monkeypatch):
    """出稿分工是系统管理员的设置：业务账号读写都是 403。"""
    registry(monkeypatch, ("A", "B"), default="B")
    st, r = call("POST", "/api/auth/login", body={"username": "dg_biz", "password": env["biz"]})
    assert st == 200, r
    biz_tok = r["token"]
    assert call("GET", PATH, biz_tok)[0] == 403
    assert call("POST", PATH, biz_tok, {"complex": "A", "fast": "B"})[0] == 403
    assert run(models.get_stage_models()) == {"complex": "", "fast": ""}      # 被拒的写入没有落库
