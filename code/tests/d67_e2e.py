# -*- coding: utf-8 -*-
"""D67 专项 E2E：开源技术栈吸收四件套——A 工具插件内核 / B 混合检索+重排 /
C 评测 harness / D MCP-lite 桥。

覆盖：内核注册表与熔断（进程内单测）→ 混合检索（BM25 精确词面 + RRF + 重排分
与分离度）→ 闸门 e2e（4B 无关问题仍确定性拒答）→ doc_read 新插件（GLM 工具链）
→ MCP 白名单配置 + demo server 经 GLM 对话端到端调用。账号：chateval（D57）；
MCP 配置用 sunlei（与 cross 同口径）。
"""
import asyncio
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PY = sys.executable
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
    ds = [json.loads(ln[6:]) for ln in raw.decode("utf-8", "replace").splitlines()
          if ln.startswith("data: ")] if isinstance(raw, bytes) else []
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    cites = max((len(d["records"]) for d in ds if d["type"] == "citations"), default=0)
    tools = [d.get("label", "") for d in ds if d["type"] == "tool"]
    conv = next((d.get("conv_id") for d in ds if d["type"] == "meta"), None)
    if conv:
        CONVS.append(conv)
    return st, ans, cites, tools


def main():
    # ===== K 工具插件内核（进程内单测：注册表/Schema/熔断/未知工具）=====
    os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "..", "server"))
    from hanhai_server.tools import REGISTRY, openai_schemas, run_tool, tool
    check("K1 内核注册 4 个内置插件（kb_search/list_kbs/doc_read/gen_doc）",
          {"kb_search", "list_kbs", "doc_read", "gen_doc"} <= set(REGISTRY),
          sorted(REGISTRY))
    sch = openai_schemas()
    check("K2 OpenAI Schema 与执行器同源（全部有 name/parameters）",
          len(sch) == len(REGISTRY) and all(t["function"].get("parameters") is not None
                                            for t in sch), len(sch))

    async def _kernel():
        out1 = await run_tool("no_such_tool", "{}", None)
        out2 = None
        @tool("_sleep_test", desc="测试熔断", params={"type": "object", "properties": {}},
              label="熔断测试", timeout=1)
        async def _sleeper(args, ctx):
            await asyncio.sleep(3)
            return {"result": "不应到达"}
        out2 = await run_tool("_sleep_test", "{}", None)
        REGISTRY.pop("_sleep_test")
        return out1, out2
    out1, out2 = asyncio.run(_kernel())
    check("K3 未知工具→错误文本（不炸）", "未知工具" in out1["result"], out1)
    check("K4 超时熔断（1s 熔断 3s 睡眠）", "熔断" in out2["result"], out2)

    # ===== B 混合检索 + 重排（经平台 API，账号 chateval）=====
    st, r = call("POST", "/api/auth/login", {"username": "chateval", "password": creds.eval_pwd()})
    tok = r["token"]
    st, r = call("POST", "/api/retrieval", {"query": "差旅住宿标准是多少", "kb_ids": [1]}, tok)
    top = r["records"][0] if r["records"] else {}
    check("R1 重排生效（scorer=rerank，正确文档 top1）",
          st == 200 and top.get("scorer") == "rerank"
          and top.get("doc_title") == "差旅管理办法", (st, top))
    check("R2 精确相关重排分 ≥0.5（标定基线 0.99/0.84）", top.get("score", 0) >= 0.5, top.get("score"))
    st, r = call("POST", "/api/retrieval", {"query": "红烧肉怎么做", "kb_ids": [1]}, tok)
    top2 = r["records"][0] if r["records"] else {}
    check("R3 无关问题重排分 ≤0.1（标定基线 0.0006）", top2.get("score", 1) <= 0.1, top2.get("score"))
    st, r = call("POST", "/api/retrieval", {"query": "《会议费管理办法》", "kb_ids": [1]}, tok)
    top3 = r["records"][0] if r["records"] else {}
    check("R4 BM25 精确词面（书名号精确命中该文档 top1）",
          st == 200 and top3.get("doc_title") == "会议费管理办法", (st, top3.get("doc_title")))
    t0 = time.time()
    call("POST", "/api/retrieval", {"query": "差旅住宿标准", "kb_ids": [1]}, tok)
    check("R5 混检延迟 <6s（含重排 12 候选）", time.time() - t0 < 6, round(time.time() - t0, 2))

    # ===== G 闸门 e2e（标准档 4B：无关问题仍确定性拒答）=====
    st, ans, cites, tools = chat(tok, {"query": "红烧肉怎么做", "kb_ids": [1], "think": False})
    check("G1 重排闸门下 4B 无关问题确定性拒答（平台口径）",
          st == 200 and "知识库中没有检索到" in ans and cites == 0, ans[:120])

    # ===== D doc_read 新插件（GLM 工具链；提示词复测 ≤2 次）=====
    st, ans, cites, tools = chat(tok, {
        "query": "检索《差旅管理办法》并读取原文，把住宿标准那一条完整抄出来",
        "kb_ids": [], "model": "glm-5.3-flash", "think": False})
    check("D1 doc_read 经 GLM 工具链可用（读原文成段引用）",
          st == 200 and len(ans) >= 120 and cites >= 1 and "450" in ans,
          (st, len(ans), cites, ans[:100]))

    # ===== M MCP-lite（sunlei 配白名单 → GLM 对话调用 demo 计算器 → 清理）=====
    st, r = call("POST", "/api/auth/login", {"username": "sunlei", "password": creds.sys_pwd()})
    if st != 200:
        note = "sunlei 登录失败，MCP 段跳过"
        print("NOTE " + note)
    else:
        tsu = r["token"]
        demo = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "..", "..", "tools", "mcp-demo", "calc_server.py"))
        st, r = call("PUT", "/api/mcp/servers",
                     {"servers": [{"name": "demo", "command": PY, "args": [demo],
                                   "note": "d67 计算器演示", "timeout": 15}]}, tsu)
        check("M1 MCP 白名单配置保存（sys 专属 + 审计）", st == 200 and r.get("ok"), (st, r))
        st, r = call("GET", "/api/mcp/servers", t=tsu)
        check("M2 白名单读取一致", st == 200 and r["servers"]
              and r["servers"][0]["name"] == "demo", r)
        m_ok = False
        for _ in range(2):
            st, ans, cites, tools = chat(tok, {
                "query": "请用计算器工具精确计算 (123+456)*2 等于多少",
                "kb_ids": [], "model": "glm-5.3-flash", "think": False})
            # 必须真调了 MCP 工具（demo·calc 状态行）——GLM 自己会算术，只验数字会假绿
            if st == 200 and "1158" in ans and any("demo" in t.lower() for t in tools):
                m_ok = True
                break
        check("M3 GLM 经 MCP 桥调用 demo 计算器（工具轮 + =1158）", m_ok,
              (st, tools, ans[:100]))
        st, r = call("PUT", "/api/mcp/servers", {"servers": []}, tsu)
        check("M4 白名单清空（特性休眠=零攻击面）", st == 200, (st, r))

    print(f"\n===== d67_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        if CONVS:
            from _db import db_conn   # D80 双库路由（qmark 由 _db 适配层转换）
            db = db_conn()
            db.execute("DELETE FROM messages WHERE conv_id IN (%s)" % ",".join("?" * len(CONVS)),
                       CONVS)
            db.execute("DELETE FROM conversations WHERE id IN (%s) AND username=?"
                       % ",".join("?" * len(CONVS)), [*CONVS, "chateval"])
            db.commit()
            db.close()
            print(f"清理巡检会话 {sorted(set(CONVS))}")
    raise SystemExit(code)
