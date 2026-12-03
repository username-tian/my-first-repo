# -*- coding: utf-8 -*-
"""端到端套件统一入口（本轮「一条命令统一跑 + 自动清理 + 测试口令集中」）。

自动发现 code/tests 下 *_e2e.py 套件，顺序执行（共用一个隔离实例与本地引擎，禁止并行），
逐套记录名称/耗时/退出码/它自己打印的「n 通过 / m 失败」/清理结果，落 Markdown 汇总表
到 out/run_all/<时间戳>.md；总退出码 = 有失败套件则 1。

用法（环境变量照 run_regress2.sh 口径，先备好隔离实例）：
  export BASE=http://127.0.0.1:8765 HANHAI_FORCE_SQLITE=1 HANHAI_ALLOW_DEV=1
  export HANHAI_DB_PATH=<隔离实例的临时库，Windows 路径>
  python -X utf8 run_all.py                       # 全量（黑名单除外，authz_gate 最后）
  python -X utf8 run_all.py --only d40_e2e,d41_e2e --skip d66_e2e
  python -X utf8 run_all.py --dry-run             # 只列套件 + 自检，不跑
  python -X utf8 run_all.py --list                # 只列发现的套件

自检（不通过直接退出码 2，一套都不跑）：
  1) /healthz 可达；2) BASE 指向 :8000 拒绝（本入口只对隔离实例开放）；
  3) HANHAI_FORCE_SQLITE=1 / HANHAI_ALLOW_DEV=1 / HANHAI_DB_PATH 必须显式给出，
     且库文件存在、不是仓库生产库 code/server/hanhai.db；
  4) 每个入选套件必须读 BASE 环境变量（写死目标的套件拒绝——D129 事故保险丝）。

黑名单（默认跳过，--only 可强制点名）：local_llm_e2e（改注册表且占真引擎）、
d81_e2e（依赖 8086 VL / 8087 imgserve / 8189 vidstub 生成引擎）。顺序规则：authz_gate_e2e
固定最后（它会清空对话模型注册表，排在前面会让后续套件空答，12-02 实锤）。
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

DIR = pathlib.Path(__file__).resolve().parent
OUT_DIR = DIR / "out" / "run_all"
DEFAULT_BLACKLIST = ("local_llm_e2e", "d81_e2e")
LAST_SUITE = "authz_gate_e2e"          # 必须最后跑（清空对话模型注册表）
PROD_DB = DIR.parent / "server" / "hanhai.db"
INPROCESS = {"d75_e2e", "d106_e2e", "think_guard_e2e"}   # 进程内直调，不发 HTTP，不读 BASE

PASS_RE = [
    # d42「13 通过 / 2 失败」 · d63「3 通过, 17 失败, 1 备注」 · d70「18 PASS / 0 FAIL」
    re.compile(r"(\d+)\s*(?:通过|PASS)\s*[/，,]\s*(\d+)\s*(?:失败|FAIL)"),
    # cross「共 44 项，通过 43，失败 1」
    re.compile(r"共\s*(\d+)\s*项[，,]\s*通过\s*(\d+)[，,]\s*失败\s*(\d+)"),
]


def discover():
    return sorted(p.stem for p in DIR.glob("*_e2e.py"))


def check_base_env(suite):
    """D129 保险丝：套件必须 os.environ.get("BASE"…) 取目标地址，写死则拒绝。"""
    if suite in INPROCESS:
        return None
    src = (DIR / (suite + ".py")).read_text(encoding="utf-8", errors="replace")
    if 'os.environ.get("BASE"' not in src and "os.environ.get('BASE'" not in src \
            and 'os.environ.get("E2E_BASE"' not in src:
        return "目标地址没有读 BASE 环境变量（写死则打到线上实例）"
    return None


def preflight():
    errs = []
    base = os.environ.get("BASE", "").rstrip("/")
    if not base:
        errs.append("BASE 未设置（例：BASE=http://127.0.0.1:8765）")
    elif base.rsplit(":", 1)[-1] == "8000":
        errs.append(f"BASE 指向 :8000（{base}）——本入口只对隔离实例开放，拒绝执行")
    if os.environ.get("HANHAI_FORCE_SQLITE") != "1":
        errs.append("HANHAI_FORCE_SQLITE=1 未设置")
    if os.environ.get("HANHAI_ALLOW_DEV") != "1":
        errs.append("HANHAI_ALLOW_DEV=1 未设置")
    dbp = os.environ.get("HANHAI_DB_PATH", "")
    if not dbp:
        errs.append("HANHAI_DB_PATH 未设置（隔离实例的临时库，Windows 路径）")
    else:
        if not pathlib.Path(dbp).is_file():
            errs.append(f"HANHAI_DB_PATH 库文件不存在：{dbp}")
        elif pathlib.Path(dbp).resolve() == PROD_DB.resolve():
            errs.append(f"HANHAI_DB_PATH 指向仓库生产库 {PROD_DB}，拒绝")
    # /healthz 可达
    if base and base.rsplit(":", 1)[-1] != "8000":
        try:
            with urllib.request.urlopen(base + "/healthz", timeout=10) as r:
                body = r.read(200).decode("utf-8", "replace")
            print(f"[preflight] /healthz 200: {body.strip()[:80]}")
        except urllib.error.HTTPError as e:
            errs.append(f"/healthz HTTP {e.code}")
        except Exception as e:
            errs.append(f"/healthz 不可达：{str(e)[:120]}")
    return errs


def parse_pass_fail(text):
    """解析套件自己打印的「n 通过 / m 失败」；解析不出返回 None。取输出里最后一条汇总行。"""
    last = None
    for line in text.splitlines():
        for rex in PASS_RE:
            m = rex.search(line)
            if m:
                g = m.groups()
                last = (int(g[-2]), int(g[-1])) if len(g) == 3 else (int(g[0]), int(g[1]))
    return last


def run_suite(suite, log_path):
    t0 = time.time()
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        proc = subprocess.run([sys.executable, "-X", "utf8", suite + ".py"],
                              cwd=str(DIR), stdout=log, stderr=subprocess.STDOUT)
    secs = round(time.time() - t0, 1)
    text = pathlib.Path(log_path).read_text(encoding="utf-8", errors="replace")[-20000:]
    return proc.returncode, secs, text


def main():
    ap = argparse.ArgumentParser(description="瀚海明微端到端套件统一入口（顺序执行）")
    ap.add_argument("--only", default="", help="只跑这些套件（逗号分隔，黑名单也会被点名放行）")
    ap.add_argument("--skip", default="", help="跳过这些套件（逗号分隔）")
    ap.add_argument("--base", default="", help="覆盖 BASE 环境变量（仍是隔离实例口径，:8000 拒绝）")
    ap.add_argument("--dry-run", action="store_true", help="列出将执行的套件并自检，不真跑")
    ap.add_argument("--list", action="store_true", help="只列出发现的套件")
    ap.add_argument("--tag", default="", help="汇总文件名附加标记")
    args = ap.parse_args()

    if args.base:
        os.environ["BASE"] = args.base
    all_suites = discover()
    only = [s.strip() for s in args.only.split(",") if s.strip()]
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}

    if args.list:
        print("\n".join(all_suites))
        return 0

    if only:
        bad = [s for s in only if s not in all_suites]
        for b in bad:
            print(f"REFUSE {b}: 不是 *_e2e.py 发现的套件")
        if bad:
            return 2
        suites = only                                    # 点名可越过黑名单（自担）
    else:
        suites = [s for s in all_suites if s not in DEFAULT_BLACKLIST and s not in skip]
    suites = [s for s in suites if s not in skip]
    # authz_gate 固定最后（它收尾清空对话模型注册表，排前会让后续套件全空答）
    if LAST_SUITE in suites and suites[-1] != LAST_SUITE:
        suites = [s for s in suites if s != LAST_SUITE] + [LAST_SUITE]

    print(f"[run_all] 套件 {len(suites)} 个：{', '.join(suites)}")
    errs = preflight()
    refuse = []
    for s in suites:
        why = check_base_env(s)
        if why:
            refuse.append((s, why))
    if refuse:
        for s, why in refuse:
            errs.append(f"REFUSE {s}: {why}")
    if errs:
        print("[run_all] 自检不通过，一套都不跑：")
        for e in errs:
            print("  - " + e)
        return 2

    if args.dry_run:
        print("[dry-run] 自检通过（healthz / 临时库 / BASE 熔丝均 OK），未执行任何套件。")
        return 0

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    import _cleanup
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S") + (("_" + args.tag) if args.tag else "")
    md_path = OUT_DIR / f"{ts}.md"
    rows, failed = [], []
    for i, s in enumerate(suites, 1):
        log_path = OUT_DIR / f"{ts}_{s}.log"
        print(f"\n==== [{i}/{len(suites)}] {s} ====", flush=True)
        rc, secs, text = run_suite(s, log_path)
        pf = parse_pass_fail(text)
        # 套件自清的痕迹：它自己的 run() 会打 [cleanup] 日志（run_all 随后的 run() 看到的是空登记）
        cl_ok = len(re.findall(r"\[cleanup\]\s+\S+\s+ok", text))
        cl_fail = len(re.findall(r"\[cleanup\]\s+\S+\s+FAIL", text))
        snap = _cleanup.snapshot(os.environ.get("HANHAI_DB_PATH", ""))
        cu = _cleanup.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
        fb = _cleanup.fallback(os.environ.get("HANHAI_DB_PATH", ""), snap) if snap else None
        ok_n, fail_n = pf if pf else ("未知", "未知")
        tot_fail = cl_fail + len(cu["fail"])
        if cl_ok or cu["ok"]:
            clean = ("自清" if cl_ok and not cu["ok"] else "已清")
            if tot_fail:
                clean = f"部分失败({tot_fail})"
        else:
            clean = "未登记"
        if fb and (fb["users_deleted"] or fb["rows_deleted"]):
            extra = f"兜底:{sum(fb['rows_deleted'].values())}行/{len(fb['users_deleted'])}号"
            clean += " " + extra
        left = sum((fb or {}).get("left", {}).values())
        rows.append({"suite": s, "secs": secs, "rc": rc, "pass": ok_n, "fail": fail_n,
                     "clean": clean, "left": left, "log": log_path.name})
        if rc != 0:
            failed.append(s)
        print(f"---- {s} exit={rc} {secs}s 通过={ok_n} 失败={fail_n} 清理={clean} 残留={left}")

    total_pf = sum(r["pass"] for r in rows if isinstance(r["pass"], int))
    total_ff = sum(r["fail"] for r in rows if isinstance(r["fail"], int))
    lines = [
        f"# 端到端回归汇总 {ts}",
        "",
        f"- 实例：`{os.environ.get('BASE')}`　库：`{os.environ.get('HANHAI_DB_PATH')}`",
        f"- 套件：{len(rows)}　失败套件：{len(failed)}　"
        f"检查点合计：通过 {total_pf if total_pf else '—'} / 失败 {total_ff if total_ff else '—'}"
        f"（解析不出的套件不计入）",
        f"- 生成时间：{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "| # | 套件 | 耗时s | 退出码 | 通过 | 失败 | 清理 | 残留行 |",
        "|---|------|-------|--------|------|------|------|--------|",
    ]
    for i, r in enumerate(rows, 1):
        lines.append(f"| {i} | {r['suite']} | {r['secs']} | {r['rc']} | {r['pass']} | "
                     f"{r['fail']} | {r['clean']} | {r['left']} |")
    lines += ["", "## 失败套件" if failed else "", ""]
    if failed:
        lines += [f"- {s}" for s in failed]
    else:
        lines += ["（无，全部退出码 0）"]
    lines += ["", "逐套完整日志：`out/run_all/" + ts + "_<套件>.log`", ""]
    md_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[run_all] 汇总表：{md_path}")
    print(f"[run_all] 失败套件 {len(failed)} 个：{', '.join(failed) if failed else '无'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
