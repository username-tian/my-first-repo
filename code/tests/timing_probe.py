# -*- coding: utf-8 -*-
"""D126 探针：真实 chat 流式 API 的首字/总耗时（快档 vs 质量档 × 思考开关）。"""
import os
import json
import sys
import time
import urllib.request
import _creds as creds  # 测试口令集中取数（见 _creds.py）

B = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例


def timed(tok, model, think=False, q="1+1等于多少？直接给答案", agent=True):
    body = {"query": q, "kb_ids": [], "model": model, "think": think, "scene": "qa",
            "caps": {"agent": agent}}
    req = urllib.request.Request(B + "/api/chat/stream", json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + tok)
    t0 = time.time()
    ttfb = None
    chars = 0
    ev = {}
    with urllib.request.urlopen(req, timeout=180) as r:
        for raw in r:
            s = raw.decode("utf-8", "ignore").strip()
            if not s.startswith("data: ") or s[6:] == "[DONE]":
                continue
            try:
                e = json.loads(s[6:])
            except Exception:
                continue
            t = e.get("type")
            ev[t] = ev.get(t, 0) + 1
            if t == "delta":
                if ttfb is None:
                    ttfb = time.time() - t0
                chars += len(e.get("text", ""))
    print(f"[{model} think={think}] 首字 {(ttfb if ttfb else -1):.2f}s | "
          f"总 {(time.time() - t0):.2f}s | 回答 {chars} 字 | {ev}")


def main():
    import urllib.error
    body = json.dumps({"username": "chateval", "password": creds.eval_pwd()}).encode()
    print("body repr:", repr(body))
    req = urllib.request.Request(B + "/api/auth/login", body, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        tok = json.loads(urllib.request.urlopen(req, timeout=15).read())["token"]
    except urllib.error.HTTPError as e:
        print("HTTP", e.code, "body:", e.read().decode("utf-8", "replace")[:400])
        print("headers:", dict(e.headers))
        raise SystemExit(2)
    timed(tok, "qwen3-4b", think=False, agent=True)     # 快路径（think 关）：无工具+瘦身附录
    timed(tok, "qwen3-4b", think=False, agent=True)     # 同形态二次（暖缓存对照）
    timed(tok, "qwen3-30b-a3b", think=False, agent=True)  # 质量档快路径冷预填
    timed(tok, "qwen3-4b", think=True, agent=True)      # 深度思考开：全能力（工具+思考）


if __name__ == "__main__":
    main()
