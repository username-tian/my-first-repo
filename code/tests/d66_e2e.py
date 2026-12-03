# -*- coding: utf-8 -*-
"""D66 专项 E2E：强模型编排松绑 + 托管工具（外联旗舰档 · glm-*）。

覆盖：①自由对话松绑（不再被「无法核实」紧箍咒捆死）②模型自主 kb_search 检索
（默认不选库也能查到库内制度，引用事件合并送达）③无关问题免平台罐头拒答
（交模型如实作答，不再由服务端代答「知识库中没有检索到」）④对话直出 PDF
（gen_doc 工具 / 自然语言 pdf 双路径）⑤chat_qa 审计携带 tools 字段
⑥/llm/models 返回 agent 强档名单。

前置：开发机 HANHAI_ALLOW_EXTERNAL=1 且 .llm_keys 有 ZHIPU_CODING_API_KEY——
外联不可达时整套 SKIP（exit 0 带注明），涉密离线部署环境本就不该跑外联用例。
账号：专用巡检账号 chateval（D57：绝不占用演示账号）。
"""
import json
import sqlite3
from _db import db_conn  # D80 双库路由
import time
import urllib.error
import urllib.request

import os
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
USER, PASS = "chateval", creds.eval_pwd()
MODEL = "glm-5.3-flash"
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
            if r.headers.get("Content-Type", "").startswith("application/json"):
                return r.status, json.loads(data or b"{}")
            return r.status, data        # SSE 等非 JSON：原样返回字节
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
    txt = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else ""
    ds = [json.loads(l[6:]) for l in txt.splitlines() if l.startswith("data: ")]
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    cites = max((len(d["records"]) for d in ds if d["type"] == "citations"), default=0)
    tools = [d.get("label", "") for d in ds if d["type"] == "tool"]
    art = next((d for d in ds if d["type"] == "artifact"), None)
    conv = next((d.get("conv_id") for d in ds if d["type"] == "meta"), None)
    if conv:
        CONVS.append(conv)
    return st, ans, cites, tools, art


def main():
    # P0 外联可达性闸门：不可达 = 整套 SKIP（离线部署本就不该跑外联用例）
    st, r = call("POST", "/api/auth/login", {"username": USER, "password": PASS})
    assert st == 200, ("chateval 登录失败", st, r)
    tok = r["token"]
    try:
        st, ans, _, _, _ = chat(tok, {"query": "1+1等于几？只答数字", "kb_ids": [],
                                      "model": MODEL, "think": False})
    except Exception as e:
        print(f"SKIP 外联端点不可达（{str(e)[:80]}）——涉密离线环境属预期，d66 整套跳过")
        return 0
    if st != 200 or not ans.strip():
        print(f"SKIP 外联模型无有效回包（st={st} ans={ans[:60]}）——d66 整套跳过")
        return 0

    # ===== A 强档编排松绑 + 托管工具 =====
    # A1 自由对话松绑：实质回答且不得出现 4B 紧箍咒话术（那是指令强加的口径）
    st, ans, cites, tools, art = chat(tok, {"query": "用三句话介绍RAG技术",
                                            "kb_ids": [], "model": MODEL, "think": False})
    check("A1 强档自由对话实质回答（≥60字）", st == 200 and len(ans) >= 60
          and "未提供相关制度依据" not in ans and "无法核实" not in ans, ans[:120])

    # A2 默认不选库 + 制度问题：模型应自主 kb_search（提示词复测 ≤2 次，防偶发不调工具）
    a2 = False
    for _ in range(2):
        st, ans, cites, tools, art = chat(
            tok, {"query": "知识库里差旅住宿标准是多少？请先查库再回答",
                  "kb_ids": [], "model": MODEL, "think": False})
        if st == 200 and tools and cites >= 1 and any(n in ans for n in ("450", "500", "550", "650")):
            a2 = True
            break
    check("A2 默认无库→模型自主检索（工具轮+引用+真数）", a2,
          (st, tools, cites, ans[:150]))

    # A3 选库+无关问题：强档免平台罐头拒答（不再服务端代答），交模型如实处理
    st, ans, cites, tools, art = chat(tok, {"query": "红烧肉怎么做", "kb_ids": [1],
                                            "model": MODEL, "think": False})
    check("A3 强档无关问题免罐头拒答（非平台代答文案，实质作答）",
          st == 200 and "知识库中没有检索到" not in ans and len(ans) >= 30, ans[:150])

    # A4 对话直出 PDF（自然语言 pdf → gen_doc 工具或自动出稿双路径，产物必须可下载）
    st, ans, cites, tools, art = chat(
        tok, {"query": "把知识库里的差旅报销要点整理成一份PDF文档",
              "kb_ids": [], "model": MODEL, "think": False})
    ok_art = bool(art and art.get("ext") == "pdf")
    check("A4 对话直出 PDF（artifact ext=pdf）", st == 200 and ok_art, (st, art, ans[:120]))
    if ok_art:
        blob = None
        for _ in range(24):            # 产物是异步任务：轮询到可下载（D42 口径）
            time.sleep(1.5)
            try:
                req = urllib.request.Request(f"{BASE}/api/jobs/{art['job_id']}/artifact")
                req.add_header("Authorization", "Bearer " + tok)
                with urllib.request.urlopen(req, timeout=30) as resp:
                    blob = resp.read()
                break
            except Exception:
                continue
        check("A5 PDF 产物可下载（%PDF 头 + ≥3KB）",
              blob is not None and blob[:4] == b"%PDF" and len(blob) >= 3072,
              len(blob) if blob else None)

    # A6 chat_qa 审计携带 tools 字段（D66：模型托管工具入审计链）
    db = db_conn()
    rows = db.execute("SELECT detail FROM audit_logs WHERE action='chat_qa' "
                      "AND \"user\"=? ORDER BY id DESC LIMIT 8", (USER,)).fetchall()  # D80：user 是 PG 保留字须加引号
    db.close()
    # D80：PG 的 JSON 列回读为 dict（SQLite 是字符串）——统一转字符串再做子串断言
    import json as _json
    def _s(v):
        return _json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else (v or "")
    has_tools = any("tools" in _s(r[0]) and "kb_search" in _s(r[0]) for r in rows)
    check("A6 审计链携带模型工具调用（tools 字段含 kb_search）", has_tools,
          [_s(r[0])[:80] for r in rows[:3]])

    # A7 /llm/models 强档名单（前端「·工具」徽标的数据源）
    st, m = call("GET", "/api/llm/models", t=tok)
    check("A7 /llm/models 返回 agent 强档名单（含 glm）",
          st == 200 and any("glm" in a for a in m.get("agent", [])), m.get("agent"))

    print(f"\n===== d66_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        if CONVS:      # 清理巡检会话（只删 chateval 自己的）
            db = db_conn()
            db.execute("DELETE FROM messages WHERE conv_id IN (%s)" % ",".join("?" * len(CONVS)),
                       CONVS)
            db.execute("DELETE FROM conversations WHERE id IN (%s) AND username=?"
                       % ",".join("?" * len(CONVS)), [*CONVS, USER])
            db.commit()
            db.close()
            print(f"清理巡检会话 {sorted(set(CONVS))}")
    raise SystemExit(code)
