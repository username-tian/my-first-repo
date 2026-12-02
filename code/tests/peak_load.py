# -*- coding: utf-8 -*-
"""高峰压测：模拟若干用户在一段时间内连续操作（闭环模型：发一个请求 → 等一段「思考时间」→ 再发），
负载按 爬坡 → 峰值平台 → 退潮 的曲线变化，记录每分钟时间线、分接口时延与逐小时趋势。

用法：
  python -X utf8 peak_load.py                                   # 40 用户 · 平台 600s · 思考 3～8s ≈ 4000～5000 次请求
  python -X utf8 peak_load.py --users 80 --duration 900          # 更高更长的峰
  python -X utf8 peak_load.py --base http://127.0.0.1 --max-p95 20000   # 交付机经 front:80（练机口径）
  python -X utf8 peak_load.py --journal                         # 另存逐请求 JSONL（out/peak_load/journal.jsonl）

用户动作（只读，按权重随机）：/、入口 JS、/api/me、/api/kb/spaces、/api/chat/history、/api/notifications、/api/llm/models。
不含：对话（占引擎；chat 档规则同 hourly_load——只许有人盯着时手动跑）、登录风暴（D57 会话策略 max_sessions=1，
同一账号再登录会顶掉前一个会话，虚拟用户会集体 401；要模拟登录峰须先建多个账号）、一切写路径。
与 hourly_load 的区别：那个是「100 个请求同一瞬间发出」测峰值时延；这个是「多少人、持续多久」测持续吞吐与爬坡。

账号：复用 hourly_load 的来源（--user/--pwd > LOAD_USER/LOAD_PWD > out/hourly_load/.env.hourly_load）。
有 E2E / 压测进程在跑时自动跳过（退出码 3），--force 忽略。

定时（交付机 cron，每小时第 35 分——与 hourly_load 的 :05 错开，窗口 ≈ ramp+duration+ramp 秒）：
  35 * * * * python3 -X utf8 /home/ubuntu/soak/peak_load.py --base http://127.0.0.1 --max-p95 20000 >> /home/ubuntu/soak/out/peak_load/cron.log 2>&1

产出（out/peak_load/）：peak_load.log 人读，每次运行追加一段；peak_trend.log 每次运行一行 JSON。
退出码：0 达标 / 1 未达验收线 / 2 没跑起来（后端不通、没配账号、登录失败）/ 3 本轮跳过。
"""
import argparse
import json
import random
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hourly_load as hl       # 复用请求层 / 登录 / 分位数 / 凭据 / 测试进程探测——压测客户端只维护一份

OUT_DIR = Path(__file__).resolve().parent / "out" / "peak_load"
LOG, TREND, JOURNAL = OUT_DIR / "peak_load.log", OUT_DIR / "peak_trend.log", OUT_DIR / "journal.jsonl"

# (路径, 权重)："asset" 在登录后替换成首页真实引用的入口脚本
ACTIONS = [("/", 1), ("asset", 1), ("/api/me", 3), ("/api/kb/spaces", 2),
           ("/api/chat/history", 3), ("/api/notifications", 2), ("/api/llm/models", 1)]

_out: list[str] = []


def say(msg: str = "") -> None:
    _out.append(msg)
    if sys.stdout:
        print(msg, flush=True)


def flush_log() -> None:
    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write("\n".join(_out).rstrip("\n") + "\n\n")
    except OSError:
        pass


def append_trend(rec: dict) -> None:
    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        with TREND.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def vu_loop(i: int, start_at: float, end_at: float, paths: list[str], H: dict, think: tuple[float, float],
            seed: int, rows: list, lock: threading.Lock, jf) -> None:
    """一个虚拟用户：到点上线，循环「选动作 → 发请求 → 思考」，到 end_at 下线。所有结果带墙钟时间戳进 rows。"""
    rnd = random.Random(seed + i)
    time.sleep(max(0.0, start_at - time.perf_counter()))
    while time.perf_counter() < end_at:
        path = rnd.choice(paths)
        r = hl.one((path, "GET"), H, hl.T_IO)
        with lock:
            rows.append((time.time(), r))
            if jf:
                jf.write(json.dumps({"ts": round(time.time(), 3), "vu": i, "path": path, "ms": round(r.total * 1000),
                                     "err": r.err}, ensure_ascii=False) + "\n")
        time.sleep(rnd.uniform(*think))


def run(args, ts: str, user: str, pwd: str) -> int:
    rec = {"ts": ts, "base": hl.BASE, "user": user, "users": args.users, "duration_s": args.duration, "ramp_s": args.ramp}
    jf = None
    if args.journal:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        jf = JOURNAL.open("a", encoding="utf-8")
    tok = hl.login(user, pwd)
    H = {"Authorization": "Bearer " + tok}
    rows: list = []
    lock = threading.Lock()
    try:
        asset = hl.entry_asset(H) or "/"
        paths: list[str] = []
        for name, w in ACTIONS:
            paths += [asset if name == "asset" else name] * w
        # 用户 i 在 ramp 内线性错峰上线，在 [duration, duration+ramp] 内随机错峰下线 → 爬坡 / 平台 / 退潮
        starts = [args.ramp * i / args.users for i in range(args.users)]
        ends = [args.duration + args.ramp * random.Random(args.seed + 1000 + i).random() for i in range(args.users)]
        t0, t0_wall = time.perf_counter(), time.time()
        ts_ = [threading.Thread(target=vu_loop, args=(i, t0 + starts[i], t0 + ends[i], paths, H, tuple(args.think),
                                                      args.seed, rows, lock, jf), daemon=True) for i in range(args.users)]
        for t in ts_:
            t.start()
        for t in ts_:
            t.join(args.duration + 2 * args.ramp + hl.T_IO + 30)   # 最后一个请求也要回来；超时线程为 daemon
        window = time.perf_counter() - t0
    finally:
        if jf:
            jf.close()
        try:
            hl.request("POST", "/api/auth/logout", headers=H)      # 用完即登出，不占这个账号的会话名额
        except Exception:
            pass

    # ---- 汇总 ----
    s = hl.summarize([r for _, r in rows], args)
    reasons = list(s["reasons"])
    # 每分钟时间线：请求数 / 错误 / p95 / 在线用户数（按该分钟中点统计）
    buckets: dict[int, list] = {}
    for t, r in rows:
        buckets.setdefault(int(t - t0_wall) // 60, []).append(r)
    lines, rps_peak = [], 0.0
    for b in sorted(buckets):
        rs = buckets[b]
        lat = sorted(r.first for r in rs if r.err is None)
        mid = b * 60 + min(30.0, max(0.5, (window - b * 60) / 2))     # 该分钟的中点（不足一分钟按实际时长取中点）
        active = sum(1 for i in range(args.users) if starts[i] <= mid < ends[i])
        rps_peak = max(rps_peak, len(rs) / 60)
        lines.append(f"  {b:>3}–{b + 1:>3}min  请求 {len(rs):>5}  错误 {len(rs) - len(lat):>3}  "
                     f"p50 {hl.ms(hl.pct(lat, .5)):>7}  p95 {hl.ms(hl.pct(lat, .95)):>7}  在线 {active:>3} 人")
    say(f"汇总    请求 {len(rows)}  成功 {s['ok']}  错误 {s['bad']}({s['err_pct']:.1f}%)  p50 {hl.ms(s['p50'])}  "
        f"p95 {hl.ms(s['p95'])}  max {hl.ms(s['max'])}  窗口 {window:.0f}s  平均 {len(rows) / window:.1f} req/s  "
        f"峰值分钟均 {rps_peak:.1f} req/s")
    for name in dict.fromkeys(paths):
        rs = [r for _, r in rows if r.name == name]
        lat = sorted(r.first for r in rs if r.err is None)
        say(f"  {name[:40]:<40} n={len(rs):>5}  错误{len(rs) - len(lat):>3}  p50 {hl.ms(hl.pct(lat, .5))}  p95 {hl.ms(hl.pct(lat, .95))}")
    if s["errs"]:
        say(f"  错误分布 {s['errs']}")
    say("时间线（每分钟）")
    say("\n".join(lines))
    verdict = "PASS" if not reasons else "FAIL"
    say(f"判定    {verdict}（错误率 ≤ {args.max_err_pct}%、无 5xx" + (f"、p95 ≤ {args.max_p95:.0f}ms" if args.max_p95 > 0 else "、不设时延线")
        + ("；未达：" + "；".join(reasons) if reasons else "") + "）")
    rec.update(verdict=verdict, reasons=reasons, requests=len(rows), ok=s["ok"], bad=s["bad"], errs=s["errs"],
               err_pct=round(s["err_pct"], 2), p50_ms=round(s["p50"] * 1000), p95_ms=round(s["p95"] * 1000),
               max_ms=round(s["max"] * 1000), window_s=round(window), rps_avg=round(len(rows) / window, 2),
               rps_peak=round(rps_peak, 2), timeline=lines)
    append_trend(rec)
    return 0 if verdict == "PASS" else 1


def parse_args():
    ap = argparse.ArgumentParser(description="高峰压测：N 个虚拟用户按思考时间连续操作，爬坡→平台→退潮")
    ap.add_argument("--users", type=int, default=40, help="虚拟用户数，即峰值并发（默认 40）")
    ap.add_argument("--duration", type=int, default=600, help="峰值平台时长秒（默认 600）")
    ap.add_argument("--ramp", type=int, default=0, help="爬坡 / 退潮各用时秒（默认 duration/3，最少 30）")
    ap.add_argument("--think", nargs=2, type=float, default=(3.0, 8.0), metavar=("MIN", "MAX"),
                    help="两次操作之间的思考时间秒（默认 3 8）")
    ap.add_argument("--base", default=hl.BASE, help="后端地址（默认同 hourly_load：环境变量 BASE 或 http://127.0.0.1:8000）")
    ap.add_argument("--user", default="", help="账号；也可用环境变量 LOAD_USER")
    ap.add_argument("--pwd", default="", help="口令；也可用环境变量 LOAD_PWD 或凭据文件")
    ap.add_argument("--max-err-pct", type=float, default=1.0, help="验收线：错误率上限 %%（默认 1.0）")
    ap.add_argument("--max-p95", type=float, default=0, help="验收线：p95 上限毫秒（默认不设；练机经 front 用 20000）")
    ap.add_argument("--seed", type=int, default=20261201, help="随机种子（默认 20261201，同参数可复现）")
    ap.add_argument("--journal", action="store_true", help="另存逐请求 JSONL 到 out/peak_load/journal.jsonl")
    ap.add_argument("--force", action="store_true", help="有 E2E / 压测进程在跑时不跳过（默认跳过，退出码 3）")
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    hl.BASE = args.base.rstrip("/")
    hl.UA = "hanhai-peak-load"
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    say(f"==== {ts} · {hl.BASE} · {args.users} 用户 · 平台 {args.duration}s · 思考 {args.think[0]}–{args.think[1]}s ====")
    try:
        if args.users < 1 or args.duration < 10 or not 0 <= args.think[0] <= args.think[1]:
            raise hl.SetupError(f"参数不合法：users={args.users} duration={args.duration} think={args.think}")
        args.ramp = args.ramp or max(30, args.duration // 3)
        user, pwd, src = hl.credentials(args)
        if not user:
            raise hl.SetupError(f"需要账号：用 --user/--pwd、环境变量 LOAD_USER/LOAD_PWD，或写入 {hl.CRED_FILE}")
        st, _ = hl.request("GET", "/api/llm/models")        # 不带 token：走通 nginx→app→鉴权，且证明不是 SPA 回落
        if st not in (401, 403):
            raise hl.SetupError(f"预检失败：GET /api/llm/models 未带 token 应为 401/403，实得 HTTP {st}"
                                + ("（像 SPA 回落——--base 指错了端口或路径）" if st == 200 else ""))
        busy = [] if args.force else hl.tests_running()
        if busy:
            say(f"跳过本轮  有测试进程在跑——登录会顶掉它的会话（D57）：{'、'.join(busy)}。确认互不相干可加 --force")
            append_trend({"ts": ts, "verdict": "SKIPPED", "tests_running": busy})
            return 3
        say(f"账号    {user}（{src}）· 爬坡/退潮各 {args.ramp}s · 预计请求 ≈ "
            f"{int(args.users * (args.duration + args.ramp) / (sum(args.think) / 2 + 0.3)):d}")
        return run(args, ts, user, pwd)
    except hl.SetupError as e:
        say(f"没跑起来  {e}")
        append_trend({"ts": ts, "verdict": "SETUP_ERROR", "error": str(e)})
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
