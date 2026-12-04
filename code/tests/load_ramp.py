# -*- coding: utf-8 -*-
"""上线前爬坡压测：真实多账号模拟 + SSE 对话专项 + 登录风暴 + 资源采样。

用法（确保 E2E 已跑完、无其他压测并行）：
  python load_ramp.py            # 全流程
  python load_ramp.py --skip-chat  # 跳过对话专项
产出：控制台各阶段指标 + 最终汇总（含承载结论数据）。
"""
import os
import argparse
import asyncio
import json
import random
import sys
import time
import urllib.request

import httpx
import psutil

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PWD = creds.created_pwd()   # 压测临时账号口令（集中取数）
PREFIX = "ld"          # 压测账号前缀，收尾可整体清理
LEVELS = [20, 50, 100, 200, 300, 500]   # 浏览混合负载爬坡（虚拟用户数）
CHAT_LEVELS = [5, 10, 20, 30]           # SSE 对话并发
LEVEL_SECONDS = 30.0
STORM_N = 200                          # 登录风暴

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)


def call(m, p, body=None, tok=None, timeout=30):
    req = urllib.request.Request(BASE + p, method=m,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}
    except Exception as e:
        return -1, {"detail": repr(e)[:120]}


def login_sync(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    if st != 200:
        raise SystemExit(f"登录 {u} 失败: {st} {r}")
    return r["token"]


# ---------- 资源采样 ----------
class Sampler:
    def __init__(self):
        self.server = self._find("uvicorn")
        self.llama = self._find(("llama", "8081"))
        self.ncores = psutil.cpu_count()
        self.samples = []
        self._stop = False
        self._t = None

    @staticmethod
    def _find(hint):
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                cl = " ".join(p.info["cmdline"] or []).lower()
                nm = (p.info["name"] or "").lower()
                key = hint if isinstance(hint, str) else hint[0]
                if key in cl or key in nm:
                    return psutil.Process(p.info["pid"])
            except Exception:
                continue
        return None

    def start(self):
        psutil.cpu_percent(interval=None)
        self._t = time.strftime("%H:%M:%S")
        import threading

        def loop():
            for p in (self.server, self.llama):        # 预热 cpu_percent 基线：首读从此算增量（原为赋值给未用的 prev）
                if p:
                    p.cpu_percent(interval=None)
            while not self._stop:
                time.sleep(3)
                try:
                    syscpu = psutil.cpu_percent(interval=None)
                    row = {"t": time.strftime("%H:%M:%S"), "sys": syscpu}
                    for tag, p in (("srv", self.server), ("llm", self.llama)):
                        if not p:
                            continue
                        row[tag] = p.cpu_percent(interval=None) / self.ncores  # 占整机%
                        row[tag + "_mb"] = p.memory_info().rss / 1e6
                    self.samples.append(row)
                except Exception:
                    pass

        threading.Thread(target=loop, daemon=True).start()

    def stop(self):
        self._stop = True
        time.sleep(0.1)
        if not self.samples:
            return "（无采样）"
        peak_sys = max(s["sys"] for s in self.samples)
        srv = [s for s in self.samples if "srv" in s]
        llm = [s for s in self.samples if "llm" in s]
        out = [f"系统CPU峰值 {peak_sys:.0f}%"]
        if srv:
            out.append(f"后端进程 CPU峰值 {max(s['srv'] for s in srv):.0f}% · 内存峰值 {max(s['srv_mb'] for s in srv):.0f}MB")
        if llm:
            out.append(f"LLM进程 CPU峰值 {max(s['llm'] for s in llm):.0f}% · 内存峰值 {max(s['llm_mb'] for s in llm):.0f}MB")
        return "；".join(out)


# ---------- 指标 ----------
class Meter:
    def __init__(self):
        self.data = {}      # endpoint -> [latencies]
        self.errs = {}      # endpoint -> [messages]

    def rec(self, ep, dt, err=None):
        if err:
            self.errs.setdefault(ep, []).append(err)
        else:
            self.data.setdefault(ep, []).append(dt)

    def line(self, name=""):
        all_lat = [x for v in self.data.values() for x in v]
        nerr = sum(len(v) for v in self.errs.values())
        n = len(all_lat) + nerr
        if not n:
            return f"{name:<10} 无请求"
        rate = 100.0 * nerr / n
        if not all_lat:
            return (f"{name:<10} 请求{n:>6}  错误{nerr:>4}({rate:4.1f}%)  全部失败  "
                    f"首错={next(iter(self.errs.values()))[0][:70]}")
        all_lat.sort()
        p50 = all_lat[len(all_lat) // 2]
        p95 = all_lat[int(len(all_lat) * .95)] if len(all_lat) > 1 else all_lat[-1]
        out = (f"{name:<10} 请求{n:>6}  错误{nerr:>4}({rate:4.1f}%)  "
               f"p50 {p50*1000:5.0f}ms  p95 {p95*1000:6.0f}ms  max {all_lat[-1]*1000:7.0f}ms")
        if self.errs:
            first = next(iter(self.errs.values()))[0]
            out += f"  首错={first[:70]}"
        return out


async def one_browse(conn: httpx.AsyncClient, tok: str, meter: Meter, stop_at: float):
    """单虚拟用户：随机间隔发起浏览动作直到该档位结束。"""
    H = {"Authorization": "Bearer " + tok}
    actions = [
        ("/api/me", "GET", None, 2),
        ("/api/kb/spaces", "GET", None, 2),
        ("/api/chat/history", "GET", None, 1),
        ("/api/notifications", "GET", None, 1),
        ("/api/retrieval", "POST", {"query": "处级住宿限额是多少", "kb_ids": [], "top_k": 3}, 1),
        ("/", "GET", None, 1),
    ]
    pool = [a for a in actions for _ in range(a[3])]
    while time.time() < stop_at:
        path, method, body, _ = random.choice(pool)
        t0 = time.time()
        try:
            if method == "GET":
                r = await conn.get(BASE + path, headers=H)
            else:
                r = await conn.post(BASE + path, headers=H, json=body)
            if r.status_code == 200:
                meter.rec(path, time.time() - t0)
            else:
                meter.rec(path, time.time() - t0, f"HTTP{r.status_code}:{r.text[:50]}")
        except Exception as e:
            meter.rec(path, time.time() - t0, repr(e)[:60])
        await asyncio.sleep(random.uniform(0.2, 1.0))


async def prelogin(accounts: list, conc: int = 5) -> list:
    """并发 5 预登录（登录端点并发 >8 会雪崩，预登录只拿 token 不测登录）。"""
    toks = {}
    sem = asyncio.Semaphore(conc)

    async def one(u_p):
        u, p = u_p
        async with sem:
            for attempt in range(3):
                try:
                    async with httpx.AsyncClient(timeout=40) as c:
                        r = await c.post(BASE + "/api/auth/login",
                                         json={"username": u, "password": p})
                    if r.status_code == 200:
                        toks[u] = r.json()["token"]
                        return
                except Exception:
                    pass
                await asyncio.sleep(1)

    t0 = time.time()
    await asyncio.gather(*[one(x) for x in accounts])
    ok = len(toks)
    print(f"预登录 {ok}/{len(accounts)}（{time.time()-t0:.0f}s）")
    return toks


async def ramp_level(vu: int, accounts: list, toks: dict):
    conn = httpx.AsyncClient(timeout=25, limits=httpx.Limits(max_connections=vu + 60))
    stop_at = time.time() + LEVEL_SECONDS
    meter = Meter()

    async def run(i: int):
        u, _ = accounts[i]
        tok = toks.get(u)
        if not tok:
            return
        await one_browse(conn, tok, meter, stop_at)

    t0 = time.time()
    await asyncio.gather(*[run(i) for i in range(vu)])
    wall = max(time.time() - t0, 0.001)
    total_req = sum(len(v) for v in meter.data.values()) + sum(len(v) for v in meter.errs.values())
    print(f"\n----- 档位 {vu} 并发用户 · {LEVEL_SECONDS:.0f}s -----")
    print(meter.line("汇总"))
    for ep in sorted(meter.data):
        lats = sorted(meter.data[ep])
        n = len(lats) + len(meter.errs.get(ep, []))
        print(f"  {ep:<18} n={n:>5}  p50 {lats[len(lats)//2]*1000:5.0f}ms  "
              f"p95 {lats[int(len(lats)*.95)]*1000:6.0f}ms")
    print(f"  吞吐 ≈ {total_req/wall:.1f} req/s")
    await conn.aclose()
    nerr = sum(len(v) for v in meter.errs.values())
    return nerr / max(total_req, 1)


async def chat_level(vu: int, accounts: list, toks: dict):
    conn = httpx.AsyncClient(timeout=180, limits=httpx.Limits(max_connections=vu + 20))

    async def one(i: int):
        u, _ = accounts[i]
        try:
            tok = toks[u]
            t0 = time.time()
            ttft = None
            done = False
            async with conn.stream("POST", BASE + "/api/chat/stream",
                                   headers={"Authorization": "Bearer " + tok},
                                   json={"query": "用一句话说明差旅报销时限", "kb_ids": []}) as resp:
                if resp.status_code != 200:
                    return None, None, False, f"HTTP{resp.status_code}"
                async for line in resp.aiter_lines():
                    if line.startswith("data:"):
                        if ttft is None:
                            ttft = time.time() - t0
                        if '"type": "done"' in line or '"type":"done"' in line:
                            done = True
                            break
            return ttft, time.time() - t0, done, None
        except Exception as e:
            return None, None, False, repr(e)[:60]

    t0 = time.time()
    res = await asyncio.gather(*[one(i) for i in range(vu)])
    wall = time.time() - t0
    ttfts = sorted(t for t, _, d, e in res if t is not None and e is None)
    total = sorted(t for _, t, d, e in res if t is not None and e is None)
    ok = [r for r in res if r[3] is None and r[2]]
    errs = [r[3] for r in res if r[3]]
    line = (f"并发{vu:>3} · 墙钟{wall:5.1f}s · 完整回答 {len(ok)}/{vu}")
    if ttfts:
        line += (f" · 首字 p50 {ttfts[len(ttfts)//2]*1000:.0f}ms p95 {ttfts[int(len(ttfts)*.95)]*1000:.0f}ms"
                 f" · 全程 p50 {total[len(total)//2]:.1f}s max {total[-1]:.1f}s")
    if errs:
        line += f" · 错误 {len(errs)}（首例 {errs[0][:60]}）"
    print(line)
    await conn.aclose()


async def storm(accounts: list, n: int):
    conn = httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=n + 40))
    sel = accounts[-n:] if len(accounts) >= n else accounts

    async def one(u_p):
        u, p = u_p
        t0 = time.time()
        try:
            r = await conn.post(BASE + "/api/auth/login", json={"username": u, "password": p})
            return (time.time() - t0, None) if r.status_code == 200 else (time.time() - t0, f"HTTP{r.status_code}")
        except Exception as e:
            return time.time() - t0, repr(e)[:60]

    res = await asyncio.gather(*[one(x) for x in sel])
    lat = sorted(t for t, e in res if not e)
    errs = [e for t, e in res if e]
    if lat:
        print(f"登录风暴 {len(sel)} 并发: 成功 {len(lat)}  p50 {lat[len(lat)//2]*1000:.0f}ms  "
              f"p95 {lat[int(len(lat)*.95)]*1000:.0f}ms  max {lat[-1]*1000:.0f}ms  "
              + (f"错误 {len(errs)} 首例={errs[0][:60]}" if errs else ""))
    else:
        print(f"登录风暴全部失败: {errs[:3]}")
    await conn.aclose()


async def main():
    global LEVEL_SECONDS
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-chat", action="store_true")
    ap.add_argument("--seconds", type=float, default=LEVEL_SECONDS)
    args = ap.parse_args()
    LEVEL_SECONDS = args.seconds

    sec_tok = login_sync("zhaomin")

    # ---------- 准备压测账号 ----------
    need = max(max(LEVELS), max(CHAT_LEVELS), STORM_N) + 20
    print(f"== 准备 {need} 个压测账号（前缀 {PREFIX}，已存在则跳过）==", flush=True)
    t0 = time.time()

    async def create_range(conn, i_from, i_to):
        async def cu(i):
            try:
                r = await conn.post(BASE + "/api/admin/users",
                                    headers={"Authorization": "Bearer " + sec_tok},
                                    json={"username": f"{PREFIX}{i:03d}",
                                          "display_name": f"压测{i:03d}",
                                          "dept": "压测", "role": "user", "password": PWD})
                return 1 if r.status_code == 200 else 0
            except Exception:
                return 0
        return sum(await asyncio.gather(*[cu(i) for i in range(i_from, i_to)]))

    async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=16)) as conn:
        made = await create_range(conn, 1, need + 1)
    print(f"新建 {made} 个（{time.time()-t0:.0f}s）", flush=True)
    accounts = []
    for i in range(1, need + 1):
        accounts.append((f"{PREFIX}{i:03d}", PWD))
    st, r = call("POST", "/api/auth/login", {"username": accounts[0][0], "password": PWD})
    print("校验登录:", "OK" if st == 200 else f"失败 {st} {r}", flush=True)

    sampler = Sampler()
    sampler.start()

    print("\n===== 阶段1：预登录（并发5，登录端点单独在阶段3压）=====")
    toks = await prelogin(accounts[:max(max(LEVELS), max(CHAT_LEVELS))])

    print("\n===== 阶段2：浏览混合负载爬坡（浏览+检索+通知+静态，持token）=====")
    breaking = None
    for vu in LEVELS:
        err_rate = await ramp_level(vu, accounts, toks)
        await asyncio.sleep(5)
        st, _ = call("GET", "/healthz")
        print(f"  间歇 healthz: {st}")
        if err_rate > 0.05 and breaking is None:
            breaking = vu
        if err_rate > 0.50:
            print(f"  错误率 {err_rate:.0%}，中止后续档位")
            break

    if not args.skip_chat:
        print("\n===== 阶段3：SSE 对话专项（本地 qwen2.5-1.5b CPU 推理）=====")
        for vu in CHAT_LEVELS:
            await chat_level(vu, accounts, toks)
            await asyncio.sleep(5)

    print("\n===== 阶段4：登录风暴（不同账号并发登录）=====")
    await storm(accounts, STORM_N)

    print("\n== 资源峰值 ==")
    print(sampler.stop())
    print("\n压测完成。")


if __name__ == "__main__":
    asyncio.run(main())
