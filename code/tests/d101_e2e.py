# -*- coding: utf-8 -*-
"""D101 D99 批守卫：F-A⑦ 图表 SVG（转义/三形态）· F-A⑥ PDF 列宽 · L8 限流 DB 化 ·
L6 B1/M7 锚点 · 8082 探针入位。进程内 + 源码锚点混合。"""
import asyncio
import json
import os
import sys

os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, r"E:\hanhai\code\server")

PASS = [0, 0]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def src_contains(path, needle):
    try:
        with open(path, encoding="utf-8") as f:
            return needle in f.read()
    except OSError:
        return False


SRV = r"E:\hanhai\code\server\hanhai_server"

# ===== 1. 源码锚点 =====
check("B1 审计链 advisory 锁", src_contains(SRV + r"\audit.py", "pg_advisory_xact_lock"))
check("M7 调度 leader 锁", src_contains(SRV + r"\routers\sched.py", "pg_try_advisory_lock(97007)"))
check("L8 限流 DB 化", src_contains(SRV + r"\routers\account.py", "async def _rate_ok_db")
      and src_contains(SRV + r"\db.py", "class RateHit"))
check("F-A⑥ PDF 列宽", src_contains(SRV + r"\sandbox.py", "widths=_widths"))
check("F-A⑦ SSE 图表事件", src_contains(SRV + r"\routers\chat.py", "'type': 'chart'")
      and src_contains(SRV + r"\tools\chart_tools.py", "def svg_chart"))
check("8082 探针入位", src_contains(r"E:\hanhai\tools\local-llm\start-llm.ps1",
                                    "8082/v1/embeddings"))

# ===== 2. 图表 SVG（进程内：三形态 + 转义） =====
from hanhai_server.tools.chart_tools import svg_chart  # noqa: E402

cats = ["一月", "二月", "三月", "四月"]
series = [{"name": '销售额<注入>"', "values": [12, 25, 18, 30]},
          {"name": "成本", "values": [8, 15, 11, 20]}]
for kind in ("bar", "line"):
    sv = svg_chart(kind, '月度<对比>', cats, series, "d101")
    check(f"{kind} SVG 骨架", sv.startswith("<svg") and "</svg>" in sv
          and f'viewBox="0 0 560 320"' in sv, sv[:80])
    check(f"{kind} 转义（注入安全）", "<注入>" not in sv and "&lt;注入&gt;" in sv
          and '销售额&lt;注入&gt;&quot;' in sv, sv[:200])
pie = svg_chart("pie", "占比", cats[:3], [{"name": "份额", "values": [3, 2, 5]}])
check("pie 扇形路径", pie.count("<path") >= 3 and "%" in pie, pie[:120])

# ===== 3. L8 限流 DB（真实走表 + 清零口径） =====
import urllib.request                     # noqa: E402
import urllib.error                       # noqa: E402
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")


def call(m, p, b=None, t=None, timeout=30):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


from _db import db_conn                    # noqa: E402
with db_conn() as c:
    c.execute("DELETE FROM rate_hits WHERE scope='d101'")
codes = []
for i in range(7):                          # 窗口 5 单：第 6 起应 429（DB 计数）
    st, _ = call("POST", "/api/account-requests",
                 {"username": f"d101x{i}", "display_name": "x", "dept": "t",
                  "reason": "d101 限流回归"}, None)
    codes.append(st)
check("限流 DB 化（第 6 单起 429）", codes[:5] == [200] * 5 and all(x == 429 for x in codes[5:]), codes)
with db_conn() as c:                       # 还原（护栏：DB 计数重启不清，测后必清；
    n = c.execute("SELECT COUNT(*) FROM rate_hits WHERE scope='apply'").fetchone()[0]
    c.execute("DELETE FROM rate_hits")     # scope 实记为 'apply'（不是 'd101'）
    c.execute("DELETE FROM account_requests WHERE username LIKE 'd101x%'")
check("计数落表并清理（scope=apply）", n >= 5, n)

# ===== 4. F3 真渲染产物留痕（job 27 已验：任务态 done + PNG 魔数） =====
with db_conn() as c:
    row = c.execute("SELECT status, artifact FROM gen_jobs WHERE id=27").fetchone()
check("F3 t2i 产物留痕（done+png）", row and row[0] == "done" and str(row[1]).endswith(".png"), row)

print(f"\n{PASS[0]} PASS / {PASS[1]} FAIL")
exit(1 if PASS[1] else 0)
