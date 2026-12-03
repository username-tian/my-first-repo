# -*- coding: utf-8 -*-
"""D107 · Agent 能力补全 E2E：轮次保护 / 投机检索 / calc / 长程后台任务。

- calc/date_calc：进程内直调（精确值/百分比/日期差/注入拒绝/除零）
- 投机检索缓存：put/精确命中/改写不命中（宽松匹配是错误设计——改写=模型意图）
- 长程任务 API：run → 轮询 done → 五步链断言 → answer 真数 → 站内通知
  （真实跑一轮 ~2 分钟；chateval 专用号）
- 轮次 8 + 失控保护三闸：代码路径由 d66/d82 编排回归覆盖（真实触发重复/
  连续失败需构造病态目标，收益低不固化——人工验证项）。
"""
import asyncio
import json
import os
import sys
import time
import urllib.request
from types import SimpleNamespace

os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, r"E:\hanhai\code\server")

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
PASS = [0, 0]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def api(method, path, data=None, token=None, timeout=60):
    req = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


async def unit_part():
    from hanhai_server.routers.admin import load_llm_settings
    await load_llm_settings()
    from hanhai_server.tools import run_tool
    import hanhai_server.tools.calc_tools      # noqa: F401
    ctx = SimpleNamespace(user=None)

    o = await run_tool("calc", json.dumps({"expr": "450*12"}), ctx)
    check("C1 calc 四则精确", '"5400"' in o["result"], o["result"])
    o = await run_tool("calc", json.dumps({"expr": "(8600-4500)/4500*100"}), ctx)
    check("C2 calc 百分比", '"91.1111"' in o["result"], o["result"])
    o = await run_tool("date_calc", json.dumps({"date1": "2026-11-19", "date2": "2027-02-01"}), ctx)
    check("C3 日期差 74 天", '"days": 74' in o["result"], o["result"])
    o = await run_tool("calc", json.dumps({"expr": "__import__('os').listdir('.')"}), ctx)
    check("C4 代码注入拒绝", "error" in o["result"], o["result"])
    o = await run_tool("calc", json.dumps({"expr": "1/0"}), ctx)
    check("C5 除零拒绝", "error" in o["result"], o["result"])
    o = await run_tool("calc", json.dumps({"expr": "10**10**10"}), ctx)
    check("C6 乘方炸弹拦截", "error" in o["result"], o["result"])

    # D129：缓存转正为 speccache 模块，键=账号+问题，命中须可见库未变
    from hanhai_server import speccache
    fake = {"result": "[]", "cites": []}
    speccache.put("zhang", "差旅住宿标准是多少", fake, {1, 2})
    check("S1 投机缓存精确命中", speccache.get("zhang", "差旅住宿标准是多少", {2, 1}) is fake)
    check("S2 改写不命中（模型意图保护）", speccache.get("zhang", "高铁二等座标准", {1, 2}) is None)
    check("S3 他人同问不命中（结果因可见库而异）", speccache.get("lisi", "差旅住宿标准是多少", {1, 2}) is None)
    check("S4 授权收回（可见库变了）即作废", speccache.get("zhang", "差旅住宿标准是多少", {1}) is None)


def agent_task_part():
    tok = api("POST", "/api/auth/login",
              {"username": "chateval", "password": creds.eval_pwd()})["token"]
    t0 = time.time()
    r = api("POST", "/api/agent/run", {"goal":
        "查知识库差旅住宿标准处级及以下省会城市标准，按每年12次出差算全年住宿总额，"
        "生成Word说明"}, token=tok)
    tid = r["id"]
    check("A1 任务创建 running", r.get("status") == "running", r)
    while time.time() - t0 < 360:
        r = api("GET", f"/api/agent/tasks/{tid}", token=tok)
        if r["status"] != "running":
            break
        time.sleep(12)
    tools = [s.get("tool") for s in (r.get("steps") or [])]
    check("A2 任务完成", r["status"] == "done", (r["status"], r.get("err")))
    check("A3 自主链含检索", "kb_search" in tools, tools)
    check("A4 自主链含精确计算", "calc" in tools, tools)
    check("A5 自主链含产物", "artifact" in tools or "gen_doc" in tools, tools)
    ans = r.get("answer") or ""
    calc_briefs = " ".join(str(s.get("brief", "")) for s in (r.get("steps") or [])
                           if s.get("tool") == "calc")
    # D107 修订：真数断言以 calc 工具结果为准（数字正确性的硬载体）；answer 文风
    # 非确定（30B 温度 0.4 总结详略随轮变化），不作为数字断言载体
    check("A6 计算真数 5400（calc 结果为准）", "5400" in calc_briefs or "5400" in ans,
          (calc_briefs[:120], ans[:100]))
    n = api("GET", "/api/notifications", token=tok)
    items = n if isinstance(n, list) else n.get("items", [])
    hit = [x for x in items if f"#{tid}" in json.dumps(x, ensure_ascii=False)]
    check("A7 完成站内通知", bool(hit), [str(x)[:80] for x in items[:3]])


asyncio.run(unit_part())
agent_task_part()
# ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
try:
    _cu.register("agent_tasks", owner="chateval", since=_CU_T0F)
    _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
except Exception as _e:
    print("清理异常（不影响判定）：", str(_e)[:120])

print(f"\n===== d107_e2e：{PASS[0]} 通过 / {PASS[1]} 失败 =====")
sys.exit(1 if PASS[1] else 0)
