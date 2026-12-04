# -*- coding: utf-8 -*-
"""D118 · 产品补全 E2E：对话附件编辑 + 智能任务页配套 + 站内通知消费。

- attach_convert/md：上传 .md 附件 → 对话流内模型自主调用 → md 全文回；
  attach_edit 全链产物在 _tmp/d118_inproc.py T6 验证（CPU 30B 改写分钟级，套件内
  走 convert 短链避免超时）
- agent 任务 API：run（calc 目标）→ 轮询 done → steps 有工具步 → 通知未读+1 →
  read 全部已读 → unread 归零
- 未授权浅断言（权限深水区由 d63_* 覆盖）
- chateval 专用号（D57：勿用演示号）
- 教训（SSE 读取）：r.read(1).decode('utf-8','ignore') 逐字节解码，多字节中文首
  字节 decode 成空串＝iter 哨兵，第一个中文字符就掐断流——必须字节缓冲 + 增量解码。
"""
import codecs
import json
import os
import time
import urllib.error  # noqa: F401  (D1 异常类)
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
PASS = [0, 0]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def api(method, path, data=None, token=None, timeout=60, raw=None, ctype="application/json"):
    req = urllib.request.Request(BASE + path, method=method,
        data=raw if raw is not None else (
            json.dumps(data).encode() if data is not None else None),
        headers={"Content-Type": ctype,
                 **({"Authorization": "Bearer " + token} if token else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def sse_events(query, token, file_id=None, timeout=420):
    """对话流：收齐事件列表。字节缓冲 + 增量 UTF-8 解码（逐字节 decode 会把
    多字节中文首字节变空串＝iter 哨兵，流被第一个中文字符掐断）。"""
    body = {"query": query, "kb_ids": [], "caps": {"agent": True}}
    if file_id:
        body["file_id"] = file_id
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + token})
    evs, dec, buf = [], codecs.getincrementaldecoder("utf-8")(), ""
    with urllib.request.urlopen(req, timeout=timeout) as r:
        while True:
            b = r.read(256)
            if not b:
                break
            buf += dec.decode(b)
            while "\n\n" in buf:
                p, buf = buf.split("\n\n", 1)
                line = next((ln for ln in p.split("\n") if ln.startswith("data: ")), None)
                if line:
                    try:
                        evs.append(json.loads(line[6:]))
                    except ValueError:
                        pass
    return evs


def main():
    tok = api("POST", "/api/auth/login", {"username": "chateval", "password": creds.eval_pwd()})["token"]

    # ---- A. 对话附件编辑（convert 短链；edit 全链见 d118_inproc T6） ----
    src = "# 通知\n\n各部门：明日 9:00 例会。\n\n落款：综合办\n2026-11-19"
    boundary = "----d118boundary"
    part = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"d118通知.md\"\r\nContent-Type: text/markdown\r\n\r\n{src}\r\n--{boundary}--\r\n")
    up = api("POST", "/api/files", raw=part.encode("utf-8"), token=tok, timeout=120,
             ctype=f"multipart/form-data; boundary={boundary}")
    check("A1 附件上传", up.get("id") and up.get("filename"), up)

    evs = sse_events("把这个附件原样转成 Markdown 全文给我（用工具）", tok, file_id=up["id"])
    tools = [e for e in evs if e.get("type") == "tool"]
    deltas = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
    check("A2 流事件非空（解析器护栏）", len(evs) >= 3, f"{len(evs)} events")
    check("A3 模型调了附件工具", any("附件" in e.get("label", "") for e in tools),
          [e.get("label") for e in tools])
    check("A4 全文回到对话", "明日 9:00 例会" in deltas, deltas[:150])

    # ---- B. 智能任务 API（calc 目标：快、确定） ----
    r = api("POST", "/api/agent/run", {"goal": "用计算器算 12345*67 并汇报结果"}, token=tok)
    tid = r.get("id")
    check("B1 任务创建", tid and r.get("status") == "running", r)
    status, detail = "running", {}
    for _ in range(90):            # 90×3s = 4.5min 上限（30B CPU）
        time.sleep(3)
        detail = api("GET", f"/api/agent/tasks/{tid}", token=tok)
        status = detail["status"]
        if status != "running":
            break
    check("B2 任务收口", status in ("done", "failed"), status)
    tool_steps = [s for s in detail.get("steps", []) if s.get("tool") not in ("artifact",)]
    check("B3 有工具步", len(tool_steps) >= 1,
          [(s.get("tool"), s.get("ok")) for s in detail.get("steps", [])][:6])
    check("B4 产物步带下载 id（新字段兼容旧任务）",
          all(("art" in s) for s in detail.get("steps", []) if s.get("tool") == "artifact"),
          [s for s in detail.get("steps", []) if s.get("tool") == "artifact"])

    lst = api("GET", "/api/agent/tasks?limit=5", token=tok)
    check("B5 列表含新任务", any(t["id"] == tid for t in lst), [t.get("id") for t in lst][:5])

    # ---- C. 站内通知（消费端：unread / read） ----
    n = api("GET", "/api/notifications", token=tok)
    items = n.get("items", [])
    check("C1 通知结构 {unread,items}", isinstance(n.get("unread"), int) and isinstance(items, list), list(n)[:5])
    check("C2 任务完成落通知", any(f"#{tid}" in (i.get("title", "")) for i in items),
          [i.get("title", "")[:40] for i in items[:4]])
    before_unread = n["unread"]
    api("POST", "/api/notifications/read", {"ids": []}, token=tok)
    n2 = api("GET", "/api/notifications", token=tok)
    check("C3 全部已读归零", n2["unread"] == 0, f"{before_unread} -> {n2['unread']}")
    api("POST", "/api/notifications/read", {"ids": [items[0]["id"]]} if items else {"ids": []}, token=tok)
    n3 = api("GET", "/api/notifications", token=tok)
    check("C4 单条已读幂等", n3["unread"] == 0, n3["unread"])

    # ---- D. 未授权浅断言 ----
    try:
        api("GET", "/api/agent/tasks")
        check("D1 未登录拒绝", False, "居然 200")
    except urllib.error.HTTPError as e:
        check("D1 未登录拒绝", e.code == 401, e.code)

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="chateval", since=_CU_T0)
        _cu.register("files", owner="chateval", since=_CU_T0)
        _cu.register("agent_tasks", owner="chateval", since=_CU_T0F)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n== {PASS[0]} PASS / {PASS[1]} FAIL ==")
    raise SystemExit(1 if PASS[1] else 0)


main()
