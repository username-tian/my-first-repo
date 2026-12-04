# -*- coding: utf-8 -*-
"""D127 探针：网页端同形态（4B + think 关 + caps.agent=false）逐轮事件时间线。
看每轮「首字 / 末字 / 流关闭」三个时刻——末字到流关闭之间的尾巴就是回答之后
还在同步占引擎的部分（追问建议等）。账号：d127tmp（d127 套件建的临时号）。"""
import os
import json
import sys
import time
import urllib.error
import urllib.request
import _creds as creds  # 测试口令集中取数（见 _creds.py）

B = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen3-4b"


def call(m, p, b=None, t=None):
    req = urllib.request.Request(B + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=600) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def turn(tok, q, conv, tools):
    body = {"query": q, "conv_id": conv, "kb_ids": [], "think": False, "model": MODEL,
            "caps": {"agent": tools}}
    req = urllib.request.Request(B + "/api/chat/stream", json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + tok)
    t0 = time.time()
    marks, chars, conv_id = {}, 0, conv
    with urllib.request.urlopen(req, timeout=600) as r:
        for raw in r:
            s = raw.decode("utf-8", "ignore").strip()
            if not s.startswith("data: ") or s[6:] == "[DONE]":
                continue
            try:
                e = json.loads(s[6:])
            except ValueError:
                continue
            t = e.get("type")
            if t == "delta":
                marks.setdefault("first", time.time() - t0)
                marks["last"] = time.time() - t0
                chars += len(e.get("text", ""))
            elif t == "meta":
                conv_id = e["conv_id"]
            else:
                marks.setdefault(t, time.time() - t0)
    marks["closed"] = time.time() - t0
    f, last, c = marks.get("first", -1), marks.get("last", -1), marks["closed"]
    an = marks.get("answered", -1)        # D128：回答落库即解锁界面（流尾的追问建议不再锁住输入）
    tag = "工具开" if tools else "快路径"
    print(f"  [{tag}] {q[:16]:<16} 首字 {f:6.2f}s | 末字 {last:6.2f}s | 解锁 {an:6.2f}s | 流关闭 {c:6.2f}s | "
          f"解锁后尾巴 {c - an:5.2f}s | {chars} 字 | suggest={'suggest' in marks}")
    return conv_id


def main():
    tok = call("POST", "/api/auth/login", {"username": "d127tmp", "password": creds.tagged_pwd("127")})[1]["token"]
    qs = ["用三句话介绍一下什么是差旅费。",
          "1+1等于多少？直接给答案",
          "2+2等于多少？直接给答案",
          "用一段话说明什么是增值税。"]
    for tools in (False, True):
        conv = None
        for q in qs:
            conv = turn(tok, q, conv, tools)


if __name__ == "__main__":
    main()
