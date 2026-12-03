# -*- coding: utf-8 -*-
"""D68 专项 E2E：网页版对话内核模式吸收——编辑重发（regen_query）/ 追问建议
（suggest 事件，强档模型生成+标准档规则式）/ 工具步骤落库（meta.tools 回溯）。

前端体验件（多行输入/步骤折叠卡/代码块复制）走 GUI 实测，不在本套件。
账号：chateval（D57 专用巡检账号）。
"""
import json
import os
import sqlite3
from _db import db_conn  # D80 双库路由
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
OK, FAIL = [], []
CONVS = []


def call(m, p, b=None, t=None, timeout=300):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            if (r.headers.get("Content-Type") or "").startswith("application/json"):
                return r.status, json.loads(data or b"{}")
            return r.status, data
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:240]))


def chat(t, body):
    st, raw = call("POST", "/api/chat/stream", body, t, timeout=300)
    ds = [json.loads(l[6:]) for l in raw.decode("utf-8", "replace").splitlines()
          if l.startswith("data: ")] if isinstance(raw, bytes) else []
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    sug = next((d.get("items") for d in ds if d["type"] == "suggest"), None)
    tools = [d.get("label") for d in ds if d["type"] == "tool"]
    conv = next((d.get("conv_id") for d in ds if d["type"] == "meta"), None)
    if conv:
        CONVS.append(conv)
    return st, ans, sug, tools, conv


def main():
    st, r = call("POST", "/api/auth/login", {"username": "chateval", "password": creds.eval_pwd()})
    tok = r["token"]

    # ===== E 编辑重发（regen_query）=====
    st, ans, sug, tools, conv = chat(tok, {"query": "差旅住宿标准是多少", "kb_ids": [1],
                                            "think": False})
    check("E1 原问题回答就绪（450）", st == 200 and "450" in ans, ans[:100])
    # 编辑成另一个问题重发：复用同会话 regen
    st, ans2, _, _, _ = chat(tok, {"query": "会议费定额标准是多少", "kb_ids": [1],
                                   "conv_id": conv, "regen": True,
                                   "regen_query": "会议费定额标准是多少", "think": False})
    check("E2 编辑重发按新问题回答（340）", st == 200 and "340" in ans2, ans2[:120])
    st, h = call("GET", f"/api/chat/history/{conv}", t=tok)
    users = [m for m in h["messages"] if m["role"] == "user"]
    asst = [m for m in h["messages"] if m["role"] == "assistant"]
    check("E3 会话只有 1 条用户消息且为编辑后内容",
          len(users) == 1 and users[0]["content"] == "会议费定额标准是多少",
          [m["content"][:20] for m in users])
    check("E4 旧回答已删（1 user + 1 assistant）", len(asst) == 1, len(asst))
    # 编辑空串 → 400（不合法替换）
    st, _ = call("POST", "/api/chat/stream", {"query": "x", "conv_id": conv, "regen": True,
                                              "regen_query": "  ", "kb_ids": [1]}, tok)
    check("E5 编辑空问题 400 拒绝", st == 400, st)

    # ===== S 追问建议（suggest 事件）=====
    st, ans, sug, tools, conv2 = chat(tok, {"query": "差旅住宿标准是多少", "kb_ids": [1],
                                            "think": False})
    check("S1 标准档规则式建议（≥2 条）", st == 200 and sug and len(sug) >= 2, sug)
    st, ans, sug, tools, conv3 = chat(tok, {"query": "知识库里差旅住宿标准是多少？查一下再答",
                                             "kb_ids": [], "model": "glm-5.3-flash",
                                             "think": False})
    check("S2 强档模型生成建议（1-3 条）", st == 200 and sug and 1 <= len(sug) <= 3, sug)
    st, h = call("GET", f"/api/chat/history/{conv3}", t=tok)
    last_a = next((m for m in reversed(h["messages"]) if m["role"] == "assistant"), {})
    check("S3 工具步骤落库（meta.tools 含 kb_search）",
          "kb_search" in (last_a.get("meta") or {}).get("tools", []),
          last_a.get("meta"))

    print(f"\n===== d68_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        if CONVS:
            db = db_conn()
            db.execute("DELETE FROM messages WHERE conv_id IN (%s)" % ",".join("?" * len(CONVS)),
                       CONVS)
            db.execute("DELETE FROM conversations WHERE id IN (%s) AND username=?"
                       % ",".join("?" * len(CONVS)), [*CONVS, "chateval"])
            db.commit()
            db.close()
            print(f"清理巡检会话 {sorted(set(CONVS))}")
    raise SystemExit(code)
