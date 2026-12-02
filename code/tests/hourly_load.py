# -*- coding: utf-8 -*-
"""每小时并发巡检压测：每轮同时发出 N 个请求（默认 100），记录成功率 / p50 / p95 / 后端进程状态，趋势留档。

用法：
  python -X utf8 hourly_load.py                        # 档位 auto：配了账号走 browse，否则 public
  python -X utf8 hourly_load.py -n 100 --rounds 3      # 每轮 100 并发，打完一轮再打下一轮
  python -X utf8 hourly_load.py --profile chat -n 20   # 手动压对话接口（先读下面 chat 档的三条告警）

档位：
  public  免登录：首页 /、/healthz、入口 JS。零副作用——不碰库、不占账号、不碰模型引擎。
  browse  public + 登录后的只读接口：/api/me、/api/kb/spaces、/api/chat/history、/api/notifications，
          覆盖鉴权与数据库读路径。不含 /api/retrieval：它走单槽嵌入引擎 8082，会把同事的检索 / 入库饿死。
  chat    POST /api/chat/stream：默认快档 qwen3-4b、关工具、关思考。只适合有人盯着时手动跑——
          ① 占模型引擎；本地引擎排队 ≥3 即 429（设计内的背压，单列统计、不算失败）；
          ② 每个请求在该账号下新建一个会话，且平台没有删除会话的接口，跑完全留在库里；
          ③ 所选模型不在账号名单时后端会静默回落到账号默认档（本机是单槽 30B），所以开跑前先核对名单。

账号（browse / chat 需要），来源依次：
  命令行 --user/--pwd > 环境变量 LOAD_USER/LOAD_PWD > out/hourly_load/.env.hourly_load（两行 LOAD_USER=… / LOAD_PWD=…，
  已被 .gitignore 的 **/.env.* 覆盖，不会入库）。都没配时 auto 档退到 public。
  ⚠ D57：会话策略 max_sessions=1，脚本一登录就顶掉该账号当前的会话（界面上的，或别的套件正在用的）。
    无人值守的定时任务要配专用账号。chateval 是巡检号、别的套件也在用，被整点顶掉会造成假失败。
  所以 browse / chat 档遇到 E2E / 压测进程在跑会自动跳过本轮（退出码 3，日志记 SKIPPED）；确认互不相干加 --force。

实现：线程 + 标准库 http.client，不用 httpx。两个实测原因（2026-11-30，本机）：
  ① httpx 默认连 Windows 系统代理一起读，且不认 ProxyOverride 的 127.* 例外——开着系统代理时，
     打 127.0.0.1 的请求全部绕道代理再回来，量的是代理不是后端；
  ② httpcore 每次拿连接池锁都 import sniffio（httpcore/_synchronization.py），本机没装，失败的导入
     不缓存、每次重扫 sys.path——httpx 异步单请求约 7ms，这里是约 2ms。
  压测客户端不能自己成为瓶颈，否则 100 个请求会被它挤成细流，时延被放大数倍。

定时（Windows 任务计划，每小时第 5 分，无窗口）——安装 / 卸载：
  MSYS_NO_PATHCONV=1 schtasks /create /tn HanhaiHourlyLoad /f /sc hourly /mo 1 /st 00:05 /tr "C:\\Users\\LSNL\\AppData\\Local\\Programs\\Python\\Python312\\pythonw.exe -X utf8 E:\\hanhai\\code\\tests\\hourly_load.py"
  schtasks /delete /tn HanhaiHourlyLoad /f        停用不删：schtasks /change /tn HanhaiHourlyLoad /disable
  Linux 交付机用 cron：5 * * * * python3 -X utf8 /path/to/hourly_load.py

产出（都在 out/hourly_load/，.gitignore 的 *.log 已覆盖）：
  hourly_load.log   人读，每次运行追加一段
  trend.log         每次运行一行 JSON，逐小时对比用
退出码：0 达标 / 1 未达验收线 / 2 没跑起来（后端不通、没配账号、登录失败、模型不在名单）/ 3 本轮跳过。
"""
import argparse
import http.client
import json
import math
import os
import random
import re
import sys
import threading
import time
import traceback
from collections import Counter, namedtuple
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
UA = "hanhai-hourly-load"        # 登录审计里记 UA：审计员能把定时任务的登录和真人登录分开
OUT_DIR = Path(__file__).resolve().parent / "out" / "hourly_load"
LOG, TREND, CRED_FILE = OUT_DIR / "hourly_load.log", OUT_DIR / "trend.log", OUT_DIR / ".env.hourly_load"

T_IO, T_IO_CHAT = 30.0, 180.0    # 单次 socket 读写的超时（秒）；chat 按 llm_client 的读超时 180s
T_ROUND, T_ROUND_CHAT = 60.0, 900.0   # 一轮最长等多久（秒），到点后没回来的请求记「挂起未返回」

# (路径, 方法, 需要登录, 权重)：N 个并发请求按权重分给各接口
PUBLIC = [("/", "GET", False, 2), ("/healthz", "GET", False, 2)]
BROWSE = PUBLIC + [("/api/me", "GET", True, 2), ("/api/kb/spaces", "GET", True, 1),
                   ("/api/chat/history", "GET", True, 1), ("/api/notifications", "GET", True, 1)]
QUERIES = ["用一句话说明报销流程", "差旅标准是什么", "帮我拟一句内部通知开头",
           "保密期限有哪几种", "总结公文写作要点", "会议纪要的格式"]

# 一个请求的结果：first=首字耗时（普通请求即全程），total=全程；err 为错误键，None 表示成功
Res = namedtuple("Res", "name first total err limited model chars")

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)   # pythonw 下 stdout 为 None

_out: list[str] = []


def say(msg: str = "") -> None:
    """输出先攒在内存：屏幕打一份，收尾整段追加进 hourly_load.log（pythonw 下没有屏幕，只剩日志）。"""
    _out.append(msg)
    if sys.stdout:
        print(msg, flush=True)


def flush_log() -> None:
    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write("\n".join(_out).rstrip("\n") + "\n\n")
    except OSError:
        pass            # 日志盘都写不进去时没有别的地方可报；退出码仍然是真的


def append_trend(rec: dict) -> None:
    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        with TREND.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


class SetupError(Exception):
    """没跑起来（退出码 2）：后端不通 / 没配账号 / 登录失败 / 模型不在名单。"""


def pct(v: list[float], q: float) -> float:
    """最近秩分位数（v 须升序）；空表返回 -1。"""
    return v[math.ceil(q * len(v)) - 1] if v else -1.0


def ms(x: float) -> str:
    """秒 → 毫秒整数串；-1（无样本）显示为 —。"""
    return "—" if x < 0 else f"{x * 1000:.0f}ms"


def apportion(n: int, weights: list[int]) -> list[int]:
    """把 n 个请求按权重分给各目标（最大余数法），返回打乱后的目标下标——是混合负载，不是分段打。"""
    raw = [n * w / sum(weights) for w in weights]
    cnt = [int(x) for x in raw]
    for i in sorted(range(len(raw)), key=lambda k: raw[k] - cnt[k], reverse=True)[:n - sum(cnt)]:
        cnt[i] += 1
    idx = [i for i, c in enumerate(cnt) for _ in range(c)]
    random.shuffle(idx)
    return idx


def credentials(args) -> tuple[str, str, str]:
    """账号来源依次：命令行 > 环境变量 > 凭据文件。返回 (账号, 口令, 来源)；没配全返回三个空串。"""
    kv = {}
    if CRED_FILE.is_file():
        for ln in CRED_FILE.read_text(encoding="utf-8").splitlines():
            k, sep, v = ln.partition("=")
            if sep and not k.strip().startswith("#"):
                kv[k.strip()] = v.strip()
    for src, u, p in (("命令行", args.user, args.pwd),
                      ("环境变量", os.environ.get("LOAD_USER"), os.environ.get("LOAD_PWD")),
                      (f"凭据文件 {CRED_FILE.name}", kv.get("LOAD_USER"), kv.get("LOAD_PWD"))):
        if u and p:
            return u, p, src
    return "", "", ""


def backend_info(base: str) -> dict:
    """后端进程快照：按监听端口找 pid（按命令行筛会自匹配），取已运行时长与常驻内存——逐小时看
    「是否被重启过」与「内存是否一直涨」。非本机地址、端口上不是一个进程、没装 psutil 时返回空。"""
    u = urlsplit(base)
    if u.hostname not in ("127.0.0.1", "localhost", "::1") or not u.port:
        return {}
    try:
        import psutil
        pids = {c.pid for c in psutil.net_connections(kind="tcp")
                if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == u.port}
        pids.discard(None)
        if len(pids) != 1:
            return {}
        p = psutil.Process(pids.pop())
        return {"backend_pid": p.pid, "backend_up_s": round(time.time() - p.create_time()),
                "backend_rss_mb": round(p.memory_info().rss / 1e6)}
    except Exception:       # psutil 未装 / 进程刚退出：只是少一行辅助信息，不该让压测挂掉
        return {}


_TESTING = re.compile(r"_e2e\.py|evalharness|load_ramp|load_200|concurrency_test|run_suites")


def tests_running() -> list[str]:
    """此刻在跑的 E2E / 压测进程（看 python 进程的命令行；匹配串只在本文件里，不会匹配到自己的命令行）。
    护栏：套件在跑时，登录会顶掉它正在用的会话（D57），打对话会抢它正在用的引擎。psutil 未装时视为没有。"""
    try:
        import psutil
        out = []
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            cl = " ".join(p.info["cmdline"] or [])
            hit = _TESTING.search(cl) if (p.info["name"] or "").lower().startswith("python") else None
            if hit and p.pid != os.getpid():
                out.append(f"python#{p.info['pid']}（{hit.group(0)}）")
        return out
    except Exception:
        return []


# ---------- 请求层：线程 + 标准库 http.client ----------
def _err(e: BaseException) -> str:
    """异常 → 统计用的错误键。"""
    return "Timeout" if isinstance(e, TimeoutError) else type(e).__name__


def _conn(timeout: float) -> http.client.HTTPConnection:
    u = urlsplit(BASE)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    return cls(u.hostname, u.port, timeout=timeout)


def request(method: str, path: str, headers: dict | None = None, body: dict | None = None,
            timeout: float = T_IO) -> tuple[int, bytes]:
    """顺序调用用的同步请求（预检 / 登录 / 登出 / 读模型清单 / 读首页）。返回 (状态码, 正文)。"""
    hdr = {**(headers or {}), "User-Agent": UA}
    data = None
    if body is not None:
        hdr["Content-Type"] = "application/json"      # 缺这个头 FastAPI 把 body 当字符串，报 422
        data = json.dumps(body, ensure_ascii=False).encode()
    conn = _conn(timeout)
    try:
        conn.request(method, path, body=data, headers=hdr)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def one(target: tuple, H: dict, timeout: float) -> Res:
    """一个请求：建连 → 发出 → 读完整个响应（耗时含建连）。"""
    path, method = target[0], target[1]
    t0 = time.perf_counter()
    try:
        conn = _conn(timeout)
        try:
            conn.request(method, path, headers={**H, "User-Agent": UA})
            r = conn.getresponse()
            r.read()
        finally:
            conn.close()
        dt = time.perf_counter() - t0
        return Res(path, dt, dt, None if r.status == 200 else f"HTTP{r.status}", False, "", 0)
    except Exception as e:
        return Res(path, -1.0, time.perf_counter() - t0, _err(e), False, "", 0)


def one_chat(q: str, model: str, H: dict, timeout: float) -> Res:
    """一个对话请求，读到流关闭——本接口没有 done 事件也没有 [DONE] 哨兵，流关闭即结束。
    首字耗时取第一个 delta（等待期心跳 / 进度事件不算出字）。"""
    name = "/api/chat/stream"
    t0 = time.perf_counter()
    ttft, chars, used, err = None, 0, "", ""
    try:
        conn = _conn(timeout)
        try:
            body = {"query": q, "conv_id": None, "kb_ids": [], "model": model,
                    "think": False, "caps": {"agent": False}}
            conn.request("POST", name, body=json.dumps(body, ensure_ascii=False).encode(),
                         headers={**H, "Content-Type": "application/json", "User-Agent": UA})
            r = conn.getresponse()
            if r.status != 200:
                r.read()
                lim = r.status == 429
                return Res(name, -1.0, time.perf_counter() - t0,
                           None if lim else f"HTTP{r.status}", lim, "", 0)
            for line in r:                        # http.client 按行读，自己解 chunked 编码
                if not line.startswith(b"data:"):
                    continue
                try:
                    ev = json.loads(line[5:])
                except ValueError:
                    continue
                ty = ev.get("type")
                if ty == "delta":
                    ttft = ttft if ttft is not None else time.perf_counter() - t0
                    chars += len(ev.get("text") or "")
                elif ty == "error":
                    err = f"error:{ev.get('code') or '?'}"
                elif ty == "stats":
                    used = ev.get("model") or used
        finally:
            conn.close()
    except Exception as e:
        return Res(name, -1.0, time.perf_counter() - t0, _err(e), False, "", 0)
    total = time.perf_counter() - t0
    if err or ttft is None:
        return Res(name, -1.0, total, err or "error:NO_DELTA", False, "", 0)
    return Res(name, ttft, total, None, False, used or "?", chars)


def burst(n: int, worker, deadline_s: float) -> tuple[list[Res], float]:
    """n 个线程各发一个请求。全部线程到闸门后一起放行——放行那一刻起算墙钟，才是「同时发出」。
    返回 (每个线程的结果, 墙钟秒)；到 deadline_s 仍没回来的线程记「挂起未返回」，不再等。"""
    bar = threading.Barrier(n + 1)
    res: list[Res | None] = [None] * n

    def run(i: int) -> None:
        try:
            bar.wait()
            res[i] = worker(i)
        except Exception as e:                    # 闸门破裂之类：记成错误，不让线程悄悄死掉
            res[i] = Res("?", -1.0, -1.0, _err(e), False, "", 0)

    ts = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(n)]
    for t in ts:
        t.start()
    bar.wait(60)                                  # 主线程也到闸门：它被放行的一刻即 t0
    t0 = time.perf_counter()
    for t in ts:
        t.join(max(0.0, deadline_s - (time.perf_counter() - t0)))
    for i, r in enumerate(res):
        if r is None:
            res[i] = Res("?", -1.0, deadline_s, "挂起未返回", False, "", 0)
    return res, time.perf_counter() - t0


# ---------- 准备阶段 ----------
def preflight() -> None:
    try:
        st, _ = request("GET", "/healthz", timeout=10)
    except Exception as e:
        raise SetupError(f"后端 {BASE} 不通：{_err(e)}") from e
    if st != 200:
        raise SetupError(f"后端 {BASE} /healthz 返回 HTTP {st}")


def login(user: str, pwd: str) -> str:
    """只登一次、失败不重试：失败会记入 login_fails，连着错试会把账号锁死。"""
    st, body = request("POST", "/api/auth/login", body={"username": user, "password": pwd})
    if st != 200:
        raise SetupError(f"登录 {user} 失败：HTTP {st}（不重试，免得累计失败把账号锁住）")
    return json.loads(body)["token"]


def check_model(H: dict, model: str) -> None:
    st, body = request("GET", "/api/llm/models", headers=H)
    if st != 200:
        raise SetupError(f"读模型清单失败：HTTP {st}")
    d = json.loads(body)
    if model not in (d.get("models") or []):
        raise SetupError(f"模型 {model} 不在该账号的可用名单 {d.get('models')} 内——后端会静默回落到默认档"
                         f"（{d.get('default') or '未知'}），已中止；用 --model 指定名单内的快档模型")


def entry_asset(H: dict) -> str:
    """首页引用的入口脚本（带 hash 的 /assets/index-*.js）——浏览器打开站点真实会拉的文件。"""
    try:
        m = re.search(rb'src="(/assets/[^"]+\.js)"', request("GET", "/", headers=H)[1])
    except Exception:
        return ""
    return m.group(1).decode() if m else ""


def summarize(rows: list[Res], args) -> dict:
    """汇总并按验收线判定。p50 / p95 取成功请求（chat 档为首字）；被限流的不计入成功也不计入失败。"""
    ok = [r for r in rows if r.err is None and not r.limited]
    bad = [r for r in rows if r.err is not None]
    errs = Counter(r.err for r in bad)
    first = sorted(r.first for r in ok)
    tot = sorted(r.total for r in ok)
    err_pct = 100.0 * len(bad) / max(len(rows), 1)
    n5xx = sum(v for k, v in errs.items() if k.startswith("HTTP5"))
    p50, p95 = pct(first, .5), pct(first, .95)
    reasons = []
    if err_pct > args.max_err_pct:
        reasons.append(f"错误率 {err_pct:.1f}% > {args.max_err_pct}%")
    if n5xx:
        reasons.append(f"5xx ×{n5xx}")
    if args.max_p95 > 0 and (p95 < 0 or p95 > args.max_p95 / 1000):
        reasons.append(f"p95 {ms(p95)} > {args.max_p95:.0f}ms")
    return {"ok": len(ok), "bad": len(bad), "limited": len(rows) - len(ok) - len(bad), "oks": ok,
            "errs": dict(errs), "p50": p50, "p95": p95, "max": first[-1] if first else -1.0,
            "tot_p50": pct(tot, .5), "tot_max": tot[-1] if tot else -1.0,
            "err_pct": err_pct, "n5xx": n5xx, "reasons": reasons}


def run(args, ts: str, prof: str, user: str, pwd: str) -> int:
    is_chat = prof == "chat"
    rec = {"ts": ts, "profile": prof, "user": user or None, "n": args.n, "rounds": args.rounds}
    preflight()
    H, tok = {}, ""
    if prof != "public":
        tok = login(user, pwd)
        H = {"Authorization": "Bearer " + tok}
    targets = list(PUBLIC if prof == "public" else BROWSE)
    try:
        if is_chat:
            check_model(H, args.model)
        elif asset := entry_asset(H):
            targets.insert(2, (asset, "GET", False, 1))
        rec.update(backend_info(BASE))
        rows, wall = [], 0.0
        t_io, deadline = (T_IO_CHAT, T_ROUND_CHAT) if is_chat else (T_IO, T_ROUND)
        for rnd in range(args.rounds):
            idx = list(range(args.n)) if is_chat else apportion(args.n, [t[3] for t in targets])
            worker = ((lambda i: one_chat(QUERIES[i % len(QUERIES)], args.model, H, t_io)) if is_chat
                      else (lambda i: one(targets[idx[i]], H, t_io)))
            rs, w = burst(args.n, worker, deadline)
            rows.extend(rs)
            wall += w
            say(f"  第 {rnd + 1}/{args.rounds} 轮 · {len(idx)} 并发同时发出 · 墙钟 {w:.2f}s")
    finally:
        if tok:
            try:
                request("POST", "/api/auth/logout", headers=H)       # 用完即登出，不占这个账号的会话名额
            except Exception:
                pass

    s = summarize(rows, args)
    limited = f"  被限流(429) {s['limited']}" if is_chat else ""
    total = f"  全程 p50 {ms(s['tot_p50'])} max {ms(s['tot_max'])}" if is_chat else ""
    say(f"汇总    请求 {len(rows)}  完整成功 {s['ok']}  错误 {s['bad']}({s['err_pct']:.1f}%){limited}  "
        f"p50 {ms(s['p50'])}  p95 {ms(s['p95'])}  max {ms(s['max'])}{total}  "
        f"墙钟 {wall:.2f}s  吞吐 {len(rows) / wall:.1f} req/s")
    if not is_chat:
        for name, *_ in targets:
            rs = [r for r in rows if r.name == name]
            lat = sorted(r.first for r in rs if r.err is None)
            say(f"  {name:<22} n={len(rs):>4}  错误{len(rs) - len(lat):>3}  "
                f"p50 {ms(pct(lat, .5))}  p95 {ms(pct(lat, .95))}")
    elif s["ok"]:
        say(f"  实际模型 {dict(Counter(r.model for r in s['oks']))} · 共生成 {sum(r.chars for r in s['oks'])} 字 · "
            f"在账号 {user} 下新建了 {s['ok']} 个会话（平台无删除会话接口）")
    if s["errs"]:
        say(f"  错误分布 {s['errs']}")
    if "backend_pid" in rec:
        say(f"后端    pid {rec['backend_pid']} · 已运行 {rec['backend_up_s'] / 3600:.1f}h · "
            f"常驻内存 {rec['backend_rss_mb']}MB")
    verdict = "PASS" if not s["reasons"] else "FAIL"
    line = (f"验收线   错误率 ≤ {args.max_err_pct}%、无 5xx"
            + (f"、p95 ≤ {args.max_p95:.0f}ms" if args.max_p95 > 0 else "（chat 档不设时延线）"))
    say(f"判定    {verdict}（{line}" + (f"；未达：{'；'.join(s['reasons'])}" if s["reasons"] else "") + "）")
    rec.update(verdict=verdict, reasons=s["reasons"], ok=s["ok"], bad=s["bad"], limited=s["limited"],
               errs=s["errs"], err_pct=round(s["err_pct"], 2),
               p50_ms=round(s["p50"] * 1000), p95_ms=round(s["p95"] * 1000), max_ms=round(s["max"] * 1000),
               wall_s=round(wall, 3), rps=round(len(rows) / wall, 1) if wall else None)
    if is_chat:
        rec.update(models=dict(Counter(r.model for r in s["oks"])),
                   chars=sum(r.chars for r in s["oks"]),
                   tot_p50_ms=round(s["tot_p50"] * 1000))
    append_trend(rec)
    return 0 if verdict == "PASS" else 1


def parse_args():
    ap = argparse.ArgumentParser(description="每小时并发巡检压测：一轮里同时发出 N 个请求")
    ap.add_argument("-n", "--concurrency", dest="n", type=int, default=100,
                    help="每轮同时发出的请求数（默认 100）")
    ap.add_argument("--rounds", type=int, default=1, help="轮数，打完一轮再打下一轮（默认 1）")
    ap.add_argument("--base", default=BASE, help="后端地址（默认取环境变量 BASE，再默认 http://127.0.0.1:8000）")
    ap.add_argument("--profile", choices=["auto", "public", "browse", "chat"], default="auto",
                    help="auto=配了账号走 browse 否则 public（默认）；见模块头注释")
    ap.add_argument("--model", default="qwen3-4b", help="chat 档用的模型（默认快档；须在该账号名单内）")
    ap.add_argument("--user", default="", help="账号（browse / chat 档）；也可用环境变量 LOAD_USER")
    ap.add_argument("--pwd", default="", help="口令；也可用环境变量 LOAD_PWD 或凭据文件")
    ap.add_argument("--max-err-pct", type=float, default=1.0, help="验收线：错误率上限 %%（默认 1.0）")
    ap.add_argument("--max-p95", type=float, default=None,
                    help="验收线：p95 上限毫秒（chat 档按首字计）；默认 public 2000、browse 3000，chat 不设")
    ap.add_argument("--force", action="store_true",
                    help="有 E2E / 压测进程在跑时不跳过（默认：要登录或占引擎的档位遇到就跳过，退出码 3）")
    return ap.parse_args()


def main() -> int:
    global BASE
    args = parse_args()
    BASE = args.base.rstrip("/")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    shown = ""
    try:
        if args.n < 1 or args.rounds < 1:
            raise SetupError(f"并发数与轮数都须 ≥ 1（现为 {args.n} / {args.rounds}）")
        user, pwd, src = credentials(args)
        prof = args.profile
        if prof == "auto":
            prof = "browse" if user else "public"
        elif prof != "public" and not user:
            raise SetupError(f"{prof} 档需要账号：用 --user/--pwd、环境变量 LOAD_USER/LOAD_PWD，"
                             f"或写入 {CRED_FILE}")
        if args.max_p95 is None:      # 基线（2026-11-30，100 并发单轮）：public p95≈0.5s、browse≈1.2s，各留 2.5～4 倍余量
            args.max_p95 = {"public": 2000, "browse": 3000}.get(prof, 0)
        shown = prof if args.profile == prof else f"{args.profile}→{prof}"
        say(f"==== {ts} · {BASE} · 档位 {shown} · {args.n} 并发 × {args.rounds} 轮 · "
            + (f"账号 {user}（{src}）" if user else "免登录") + " ====")
        busy = tests_running() if prof != "public" and not args.force else []
        if busy:
            say(f"跳过本轮  有测试进程在跑——登录会顶掉它的会话（D57），打对话会抢它的引擎："
                f"{'、'.join(busy)}。确认互不相干可加 --force")
            append_trend({"ts": ts, "profile": prof, "user": user or None, "n": args.n,
                          "rounds": args.rounds, "verdict": "SKIPPED", "tests_running": busy})
            return 3
        return run(args, ts, prof, user, pwd)
    except SetupError as e:
        say(f"没跑起来  {e}" if shown else f"[{ts}] 没跑起来  {e}")
        append_trend({"ts": ts, "profile": shown or args.profile, "n": args.n, "rounds": args.rounds,
                      "verdict": "SETUP_ERROR", "error": str(e)})
        return 2


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        say("未预期异常：")
        say(traceback.format_exc().rstrip())
        rc = 2
    flush_log()
    sys.exit(rc)
