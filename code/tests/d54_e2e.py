# -*- coding: utf-8 -*-
"""D54 专项 E2E：代码工坊多语言运行时——语言不锁死。
① /runtimes 自动探测（python 恒在，node 探测便携/PATH）；
② Node 草稿与文件入口真跑（console.log 输出）；③ Python 回归不动；
④ 未接入语言（如 .go）400 且文案讲清当前支持范围；⑤ 沙箱约束（TTL/工作区）不随语言放宽。"""
import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
OK, FAIL = [], []


def call(m, p, b=None, t=None, timeout=90):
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


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def main():
    st, r = call("POST", "/api/auth/login", {"username": "zhang", "password": "hanhai123"})
    tok = r["token"]

    st, rts = call("GET", "/api/codelab/runtimes", t=tok)
    ids = {x["id"]: x for x in rts}
    check("R1 runtimes 探测：python 恒可用", st == 200 and ids.get("python", {}).get("ready") is True, rts)
    node_ready = ids.get("node", {}).get("ready") is True
    print(f"     （node 运行时：{'在线' if node_ready else '未探测到（后续 Node 项按跳过断言）'}）")

    # Python 草稿回归（D16 口径不动）
    st, r = call("POST", "/api/codelab/run", {"code": "print('py-ok', 6*7)", "lang": "python"}, t=tok)
    check("R2 Python 草稿回归", st == 200 and r["exit"] == 0 and "py-ok 42" in r["stdout"], (st, r))

    if node_ready:
        st, r = call("POST", "/api/codelab/run",
                     {"code": "console.log('js-ok', 6*7); ", "lang": "node"}, t=tok)
        check("R3 Node 草稿运行", st == 200 and r["exit"] == 0 and "js-ok 42" in r["stdout"], (st, r))
        st, r = call("POST", "/api/codelab/run",
                     {"code": "const x = require('path'); console.log('entry-js-ok', typeof x.join);",
                      "entry": "d54/main.js"}, t=tok)
        check("R4 Node 文件入口（子目录 + 写回即跑）",
              st == 200 and r["exit"] == 0 and "entry-js-ok function" in r["stdout"], (st, r))
        st, r = call("POST", "/api/codelab/run",
                     {"code": "while(true){}", "lang": "node"}, t=tok)
        check("R5 Node 同受 TTL 强杀（沙箱约束不随语言放宽）",
              st == 200 and r["killed"] and r["exit"] == -1, (st, r))
    else:
        check("R3-R5 Node 未探测到，跳过", True)

    # 未接入语言
    st, r = call("POST", "/api/codelab/run", {"code": "package main", "entry": "main.go"}, t=tok)
    check("R6 未接入语言 400 且文案讲清支持范围",
          st == 400 and "未接入" in str(r.get("detail", "")), (st, r))
    st, r = call("POST", "/api/codelab/run", {"code": "x", "lang": "ruby"}, t=tok)
    check("R7 未知草稿语言回落 Python（不炸）", st == 200, (st, r))

    print(f"\n==== D54: {len(OK)} 通过, {len(FAIL)} 失败 ====")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
