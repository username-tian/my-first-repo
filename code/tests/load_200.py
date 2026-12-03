# -*- coding: utf-8 -*-
"""D103 · 200 人并发压测（生产验收口径）：异步打 /api/chat/stream
用法：python -X utf8 load_200.py [并发数，默认200] [每用户轮次，默认3] [账号数，默认40]
- 账号池：临时建 N 个 load{ts}_{i}（跑完自动删）
- 指标：请求成功率 / TTFB p50/p95 / 吞吐 tok/s / 端到端 p95 / 各档错误分布
- 通过线（生产验收）：成功率 ≥99%，TTFB p95 ≤8s（vLLM 连续批处理下），0 例 5xx
"""
import asyncio, json, os, sys, time, uuid
import httpx

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
N = int(sys.argv[1]) if len(sys.argv) > 1 else 200
ROUNDS = int(sys.argv[2]) if len(sys.argv) > 2 else 3
POOL = min(int(sys.argv[3]) if len(sys.argv) > 3 else 40, N)
PWD = creds.created_pwd()   # 压测临时账号口令（集中取数）

QUERIES = ["用一句话说明报销流程", "差旅标准是什么", "帮我拟一句内部通知开头",
           "保密期限有哪几种", "总结公文写作要点", "会议纪要的格式"]

async def admin():
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{BASE}/api/auth/login", json={
            "username": os.environ.get("SYSU", "sunlei"),
            "password": creds.sys_pwd()})
        return r.json()["token"]

async def main():
    t_admin = await admin()
    tag = uuid.uuid4().hex[:6]
    users = [f"load{tag}_{i}" for i in range(POOL)]
    async with httpx.AsyncClient(timeout=60) as c:
        for u in users:
            await c.post(f"{BASE}/api/admin/users", json={
                "username": u, "display_name": u, "dept": "压测", "role": "user",
                "password": PWD}, headers={"Authorization": f"Bearer {t_admin}"})
    toks = []
    async with httpx.AsyncClient(timeout=30) as c:
        for u in users:
            r = await c.post(f"{BASE}/api/auth/login", json={"username": u, "password": PWD})
            toks.append(r.json()["token"])

    stats = {"ok": 0, "fail": 0, "ttfb": [], "dur": [], "toks": 0, "err": {}}
    lock = asyncio.Lock()

    async def one(uid: int, rnd: int):
        u = users[uid % POOL]; t = toks[uid % POOL]
        q = QUERIES[(uid + rnd) % len(QUERIES)]
        t0 = time.time()
        try:
            async with httpx.AsyncClient(timeout=180) as c:
                async with c.stream("POST", f"{BASE}/api/chat/stream",
                        json={"query": q, "conv_id": None, "kb_ids": [], "think": False},
                        headers={"Authorization": f"Bearer {t}"}) as r:
                    if r.status_code != 200:
                        async with lock:
                            stats["fail"] += 1
                            stats["err"][f"HTTP{r.status_code}"] = stats["err"].get(f"HTTP{r.status_code}", 0) + 1
                        return
                    ttfb = None; chars = 0
                    async for line in r.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        if '"delta"' in line:
                            if ttfb is None:
                                ttfb = time.time() - t0
                            chars += 8
                    if ttfb is None:
                        ttfb = time.time() - t0
            async with lock:
                stats["ok"] += 1
                stats["ttfb"].append(ttfb)
                stats["dur"].append(time.time() - t0)
                stats["toks"] += chars / 2  # 中文≈2字符/tok 粗估
        except Exception as e:
            async with lock:
                stats["fail"] += 1
                stats["err"][type(e).__name__] = stats["err"].get(type(e).__name__, 0) + 1

    async def user_task(uid: int):
        for rnd in range(ROUNDS):
            await one(uid, rnd)
            await asyncio.sleep(2 + (uid % 5))   # 错峰，模拟真人节奏

    t0 = time.time()
    await asyncio.gather(*[user_task(i) for i in range(N)])
    wall = time.time() - t0

    def p95(v):
        v = sorted(v); return v[int(len(v) * 0.95)] if v else -1
    print(f"==== {N} 用户 × {ROUNDS} 轮 · {wall:.0f}s ====")
    print(f"成功 {stats['ok']} / 失败 {stats['fail']}  成功率 {stats['ok']/(stats['ok']+stats['fail'])*100:.1f}%")
    print(f"TTFB p50 {sorted(stats['ttfb'])[len(stats['ttfb'])//2]:.2f}s  p95 {p95(stats['ttfb']):.2f}s")
    print(f"端到端 p95 {p95(stats['dur']):.1f}s  系统吞吐 ≈{stats['toks']/wall:.0f} tok/s")
    if stats["err"]:
        print("错误分布:", stats["err"])
    # 清理临时账号
    async with httpx.AsyncClient(timeout=30) as c:
        for u in users:
            await c.request("DELETE", f"{BASE}/api/admin/users/{u}",
                            headers={"Authorization": f"Bearer {t_admin}"})
    ok = stats["fail"] == 0 and p95(stats["ttfb"]) <= 8
    print("验收线：成功率100%且TTFB p95≤8s →", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)

asyncio.run(main())
