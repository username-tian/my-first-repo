# -*- coding: utf-8 -*-
"""安全响应头与接口文档开关（D148，HH-03 / HH-04）。

- /healthz：200、带 version（与 FastAPI() 的版本同一常量），五个安全头齐全；
- 未命中的 /api/* 仍是 404 JSON（D138 行为不变），且同样带安全头；
- CORS 预检这类由中间件自己生成的响应也带头；响应自带的同名头不被覆盖；非 http 作用域原样放行；
- docs_urls(dev)：开发模式给 /docs /redoc /openapi.json，否则三项全 None。
（单测进程是开发模式，/openapi.json 在这里仍然开着——不断言它被隐藏。）"""
import re

import httpx
import pytest
from conftest import run_async

EXPECTED = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "SAMEORIGIN",
    "referrer-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
    "content-security-policy": "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'",
}


def _get(app, path, method="GET", **kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return await c.request(method, path, **kw)
    return run_async(go())


@pytest.fixture(scope="module")
def main():
    from hanhai_server import main
    return main


@pytest.fixture(scope="module")
def app(main):
    return main.app


def _assert_headers(r):
    for k, v in EXPECTED.items():
        assert r.headers.get(k) == v, k
        assert len(r.headers.get_list(k)) == 1, f"{k} 不应重复"


def test_healthz_ok_with_version_and_security_headers(app, main):
    r = _get(app, "/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["version"] == main.APP_VERSION == app.version      # /healthz 与 FastAPI() 同一常量
    assert re.fullmatch(r"\d+\.\d+\.\d+", body["version"])
    _assert_headers(r)


def test_unknown_api_route_is_404_json_with_security_headers(app):
    r = _get(app, "/api/__no_such_route__")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"detail": "Not Found"}                     # D138：不被 SPA 回退吞成 200 HTML
    _assert_headers(r)


def test_middleware_generated_response_carries_headers(app):
    # CORS 预检由 CORSMiddleware 自己生成响应，不经过任何路由：安全头照样要有
    # （来源是否放行取决于环境，200 / 400 都算这条响应已生成）
    r = _get(app, "/api/auth/login", method="OPTIONS",
             headers={"Origin": "http://unit.invalid", "Access-Control-Request-Method": "POST"})
    assert r.status_code in (200, 400)
    _assert_headers(r)


def test_spa_page_carries_headers(app):
    r = _get(app, "/")
    if r.status_code == 404:                                        # static/ 未构建：无 SPA，跳过
        pytest.skip("static/ 未构建")
    assert r.headers["content-type"].startswith("text/html")
    _assert_headers(r)


def test_existing_header_is_not_overridden(main):
    async def origin(scope, receive, send):                         # 响应自己带了 X-Frame-Options
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"x-frame-options", b"DENY"), (b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"ok"})
    r = _get(main.SecurityHeaders(origin), "/anything")
    assert r.status_code == 200
    assert r.headers["x-frame-options"] == "DENY"                  # 保留原值
    for k in ("x-content-type-options", "content-security-policy"):
        assert r.headers[k] == EXPECTED[k]                         # 其余照补


def test_non_http_scope_passes_through_untouched(main):
    seen = {}

    async def inner(scope, receive, send):
        seen["scope"] = scope
        await send({"type": "lifespan.startup.complete"})

    async def go():
        sent = []

        async def receive():
            return {"type": "lifespan.startup"}

        async def send(message):
            sent.append(message)
        await main.SecurityHeaders(inner)({"type": "lifespan"}, receive, send)
        return sent
    assert run_async(go()) == [{"type": "lifespan.startup.complete"}]  # send 没被包装


def test_docs_urls_follow_dev_mode(main):
    on, off = main.docs_urls(True), main.docs_urls(False)
    assert on == {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}
    assert off == {"docs_url": None, "redoc_url": None, "openapi_url": None}
    assert list(on) == list(off)


def test_app_uses_dev_mode_switch(main):
    # 应用实际挂了哪些文档路由，必须与 docs_urls(config.DEV_MODE) 一致（防两处各说各话）
    from hanhai_server import config
    wanted = set(v for v in main.docs_urls(config.DEV_MODE).values() if v)
    mounted = {getattr(r, "path", None) for r in main.app.router.routes}   # 含 FastAPI 内部的路由包装，未必有 path
    mounted &= {"/docs", "/redoc", "/openapi.json"}
    assert mounted == wanted
    assert main.app.title == "瀚海明微 API"
