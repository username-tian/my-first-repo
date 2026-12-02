"""SPA 回退的 /api 边界（D138，Web E2E 测试报告 BUG-2）。

线上 /api/* 没命中任何接口路由时会落到 SPA 挂载点，被回退成 200 的 index.html（text/html）——
前端 api() 以 r.ok 判成功，拼错 / 已下线的接口会把 HTML 当 JSON 解析、错误被掩盖。
钉住：/api/... 未命中 → 404 JSON（与 FastAPI 默认 404 同形）；普通前端路由仍回 index.html。"""
import pathlib

import httpx
import pytest
from conftest import run_async

SERVER = pathlib.Path(__file__).resolve().parents[2] / "server"


def _get(app, path):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return await c.get(path)
    return run_async(go())


@pytest.fixture(scope="module")
def app():
    if not (SERVER / "static" / "index.html").is_file():
        pytest.skip("static/ 未构建")
    from hanhai_server.main import app
    return app


@pytest.mark.parametrize("path", ["/api/__no_such_route__", "/api/auth/__nope__", "/api"])
def test_unknown_api_is_404_json(app, path):
    r = _get(app, path)
    assert r.status_code == 404, r.text
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"detail": "Not Found"}


def test_spa_route_still_falls_back_to_index(app):
    r = _get(app, "/dash")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert '<div id="app"' in r.text
