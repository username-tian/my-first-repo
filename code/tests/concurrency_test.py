# -*- coding: utf-8 -*-
"""并发压测（D30）：静态 / 登录 / 检索 @200 并发 + LLM 对话 @20 并发，输出 p50/p95/错误率。"""
import os
import asyncio
import json
import time
import urllib.request

import httpx

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）


def login_sync(u, p):
    req = urllib.request.Request(BASE + "/api/auth/login",
                                 data=json.dumps({"username": u, "password": p}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=30).read())["token"]


def stats(name, times, errs, extra=""):
    times.sort()
    p50 = times[len(times) // 2] if times else -1
    p95 = times[int(len(times) * .95)] if times else -1
    print(f"{name:<14} 并发{len(times) + errs:>4}  成功{len(times):>4}  错误{errs:>3}"
          f"  p50 {p50*1000:6.0f}ms  p95 {p95*1000:6.0f}ms  max {times[-1]*1000 if times else 0:6.0f}ms  {extra}")
    return len(times), errs


async def scenario(name, n, fn):
    conn = httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=n + 20))
    t0 = time.time()
    async def one(i):
        s = time.time()
        try:
            await fn(conn, i)
            return time.time() - s, None
        except Exception as e:
            return time.time() - s, repr(e)[:80]
    res = await asyncio.gather(*[one(i) for i in range(n)])
    wall = time.time() - t0
    times = [t for t, e in res if not e]
    errs = [e for t, e in res if e]
    stats(name, times, len(errs), f"总耗时 {wall:.1f}s" + (f"  首错={errs[0]}" if errs else ""))
    await conn.aclose()
    return wall


async def main():
    tok = login_sync("zhang", creds.seed_pwd("zhang"))
    H = {"Authorization": "Bearer " + tok}

    async def s_static(c, i):
        r = await c.get(BASE + "/", headers=H)
        r.raise_for_status()

    async def s_login(c, i):
        r = await c.post(BASE + "/api/auth/login",
                         json={"username": "zhang", "password": creds.seed_pwd("zhang")})
        r.raise_for_status()

    async def s_retr(c, i):
        r = await c.post(BASE + "/api/retrieval", headers=H,
                         json={"query": "处级住宿限额", "kb_ids": [8], "top_k": 3})
        r.raise_for_status()
        assert r.json()["records"], "空结果"

    async def s_llm(c, i):
        async with c.stream("POST", BASE + "/api/chat/stream", headers=H,
                            json={"query": "一句话说明差旅报销时限", "kb_ids": [1],
                                  "model": "glm-5.3-flash", "think": False}) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if line.startswith("data: ") and '"type": "done"' in line:
                    return

    print("===== 并发压测（本机演示环境）=====")
    await scenario("静态首页", 200, s_static)
    await scenario("登录接口", 200, s_login)
    await scenario("知识检索", 200, s_retr)
    await scenario("LLM 对话", 20, s_llm)


asyncio.run(main())
