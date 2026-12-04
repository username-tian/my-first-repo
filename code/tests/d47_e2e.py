# -*- coding: utf-8 -*-
"""D47 专项 E2E：① 模型用量计量（chat 流式 usage 帧捕获 → usage_logs → 大屏聚合）；
② 会话与账号策略（并发上限挤旧+顶替即失效、不活跃自动停用+sec 恢复、sec 配置接口与越权）；
③ 真向量库端到端（embed_model 配置 → 入库真向量化 → 检索维度对齐命中；端点不可用回退伪向量不报错）。
直接跑在 dev 后端 127.0.0.1:8000（需 llama-server 8081 在线才有真向量路径）。"""
import os
import json
from _db import db_conn as _db_db_conn  # D80 双库路由
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
DB = r"E:\hanhai\code\server\hanhai.db"
OK, FAIL = [], []


def call(m, p, b=None, t=None, timeout=90):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw or b"{}")
            except Exception:
                return r.status, {"_raw": raw[:200]}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}
    except Exception as e:
        return -1, {"err": str(e)[:120]}


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def sse_chat(tok, q, timeout=120):
    """跑一轮完整对话 SSE，返回是否收到 saved 帧（回答落库）"""
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + tok)
    body = json.dumps({"query": q, "kb_ids": []}).encode()
    got_saved = False
    with urllib.request.urlopen(req, body, timeout=timeout) as r:
        for line in r.read().decode().splitlines():
            if '"type": "saved"' in line or "'type': 'saved'" in line:
                got_saved = True
    return got_saved


def main():
    tz = login("zhang")
    tsec = login("zhaomin")

    # ========== U 模型用量计量（D47a） ==========
    st, before = call("GET", "/api/screen/metrics", t=tsec)
    b0 = (before.get("usage") or {}).get("today_total", 0)
    ok = sse_chat(tz, "用一句话说明什么是知识库")
    check("U1 对话 SSE 完整跑完（saved 帧）", ok)
    time.sleep(1.2)     # 计量行在 finally 异步落库
    st, after = call("GET", "/api/screen/metrics", t=tsec)
    u = after.get("usage") or {}
    check("U2 大屏 usage 聚合出现/增长", u.get("today_total", 0) >= b0 and u.get("today_total", 0) > 0, u)
    check("U3 计量口径字段在位（api_ratio 0-1 / 调用数>0）",
          0 <= (u.get("api_ratio") or 0) <= 1 and (u.get("calls_today") or 0) > 0, u)
    check("U4 按模型分布非空且只含合法字段",
          bool(u.get("by_model")) and all(set(r) == {"name", "v", "p", "c"} for r in u["by_model"][:1]), u.get("by_model"))
    conn = _db_db_conn()
    row = conn.execute("SELECT source, total_tokens FROM usage_logs ORDER BY id DESC LIMIT 1").fetchone()
    check("U5 usage_logs 落库（source=api/est，total>0）",
          row is not None and row[0] in ("api", "est") and row[1] > 0, row)
    conn.close()

    # ========== S 会话与账号策略（D47b） ==========
    st, pol = call("GET", "/api/session/policy", t=tsec)
    check("S1 sec 读策略 200（D57 默认单点在线=1/不活跃关）",
          st == 200 and pol.get("max_sessions") == 1 and pol.get("inactive_days") == 0 and pol.get("active_sessions", 0) >= 1, pol)
    st, r = call("GET", "/api/session/policy", t=tz)
    check("S2 业务账号读策略 403", st == 403, st)
    check("S3a 非法上限 400", call("POST", "/api/session/policy", {"max_sessions": 99, "inactive_days": 0}, t=tsec)[0] == 400)
    check("S3b 非法天数 400", call("POST", "/api/session/policy", {"max_sessions": 3, "inactive_days": 45}, t=tsec)[0] == 400)

    # 并发上限：设为 2 → zhang 连登 3 次 → 第 1 个 token 应被顶替（401），最新 token 可用
    st, _ = call("POST", "/api/session/policy", {"max_sessions": 2, "inactive_days": 0}, t=tsec)
    check("S4 设置并发上限=2 成功", st == 200, st)
    t1 = login("zhang")
    login("zhang")                     # t2 被顶替，令牌本身不再使用
    t3 = login("zhang")
    time.sleep(0.3)
    st1, _ = call("GET", "/api/chat/history", t=t1)
    st3, _ = call("GET", "/api/chat/history", t=t3)
    check("S5 超限最旧会话被顶替（t1 → 401）", st1 == 401, st1)
    check("S6 最新会话可用（t3 → 200）", st3 == 200, st3)
    # 恢复上限 1（D57 新默认：单点在线互斥）；被顶替的 t2 也应已失效，重新登录即恢复
    call("POST", "/api/session/policy", {"max_sessions": 1, "inactive_days": 0}, t=tsec)
    tz = login("zhang")
    check("S7 恢复上限后重新登录可用", call("GET", "/api/chat/history", t=tz)[0] == 200)

    # 不活跃停用：sec 建临时账号 → 登录 → 回拨 last_active 到 40 天前 → 登录应 403 自动停用 → sec 恢复 → 可登录
    st, _ = call("POST", "/api/admin/users", {"username": "t_idle47", "display_name": "临时测试", "dept": "测试", "role": "user", "password": creds.created_pwd()}, t=tsec)
    check("S8 sec 建临时账号", st == 200, st)
    tt = login("t_idle47", creds.created_pwd())
    check("S9 临时账号可登录", bool(tt))
    call("POST", "/api/session/policy", {"max_sessions": 3, "inactive_days": 30}, t=tsec)
    conn = _db_db_conn()
    conn.execute("UPDATE users SET last_active = ? WHERE username = 't_idle47'",
                 (int((time.time() - 40 * 86400) * 1000),))
    conn.commit()
    conn.close()
    st, r = call("POST", "/api/auth/login", {"username": "t_idle47", "password": creds.created_pwd()})
    check("S10 连续40天未活跃 → 登录 403 自动停用", st == 403 and "自动停用" in str(r.get("detail", "")), (st, r))
    st, _ = call("GET", "/api/chat/history", t=tt)
    check("S11 旧 token 同步失效（401/403）", st in (401, 403), st)
    conn = _db_db_conn()
    stat = conn.execute("SELECT status FROM users WHERE username='t_idle47'").fetchone()[0]
    conn.close()
    check("S12 账号状态已停用（disabled）", stat == "disabled", stat)
    st, _ = call("POST", "/api/admin/users/patch", {"username": "t_idle47", "active": True}, t=tsec)
    tt2 = login("t_idle47", creds.created_pwd())
    check("S13 sec 恢复后可再登录", st == 200 and bool(tt2), st)
    # 清理：策略复位 + 删临时账号
    call("POST", "/api/session/policy", {"max_sessions": 1, "inactive_days": 0}, t=tsec)
    call("DELETE", "/api/admin/users/t_idle47", t=tsec)

    # ========== V 真向量端到端（D47c） ==========
    # 2026-11-14：embedding 端点独立为 8082（Qwen3-Embedding-0.6B）
    emb_up = False
    try:
        rq = urllib.request.Request("http://127.0.0.1:8082/v1/embeddings",
                                    data=json.dumps({"model": "x", "input": ["probe"]}).encode(),
                                    headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(rq, timeout=8) as r2:
            emb_up = "data" in json.load(r2)
    except Exception:
        emb_up = False
    print(f"     （embedding 端点在线：{emb_up}）")

    DOC = ("公司差旅管理制度试行条款如下。第一条 差旅住宿：员工出差住宿按城市分档，"
           "一线城市每晚不超过450元，其他城市每晚不超过350元，凭发票实报实销。"
           "第二条 会议费：各类会议人均定额550元每天，超支需事前审批。"
           "第三条 交通补贴：员工因公市内出行按每公里0.8元补贴，自驾加油凭票报销。"
           "第四条 业务招待：工作餐人均不超过150元，禁止高档消费场所。"
           "第五条 加班交通：晚九点后加班打车回家，打车费全额报销。"
           "第六条 通讯补贴：每人每月通讯补贴100元，随工资发放。")

    st, ra = call("POST", "/api/kb/spaces", {"name": "D47伪向量对照库", "embed_model": ""}, t=tz)
    st, rb = call("POST", "/api/kb/spaces", {"name": "D47真向量对照库", "embed_model": "qwen3-emb-0.6b"}, t=tz)
    ka, kb_ = ra["id"], rb["id"]
    for kid in (ka, kb_):
        call("POST", "/api/kb/documents", {"kb_id": kid, "kind": "doc", "title": "差旅与费用制度", "content": DOC}, t=tz)
    st, ha = call("POST", f"/api/kb/spaces/{ka}/test", {"query": "差旅住宿标准是多少", "top_k": 5}, t=tz)
    check("V1 伪向量库检索命中", st == 200 and len(ha.get("records", [])) > 0, (st, ha))
    st, hb = call("POST", f"/api/kb/spaces/{kb_}/test", {"query": "差旅住宿标准是多少", "top_k": 5}, t=tz)
    if emb_up:
        check("V2 真向量库端到端命中（入库+检索维度对齐）", st == 200 and len(hb.get("records", [])) > 0, (st, hb))
    else:
        check("V2 真向量端点离线时检索空但不报错（宁缺毋错）", st == 200 and hb.get("records") == [], (st, hb))
    # 维度证据：真向量库 chunk 应为 1536 维（llama.cpp 当前模型），伪向量库 2048
    conn = _db_db_conn()
    dims = {}
    for kid, tag in ((ka, "pseudo"), (kb_, "true")):
        rows = conn.execute(
            "SELECT embedding FROM chunks WHERE doc_id IN (SELECT id FROM documents WHERE kb_id=?) LIMIT 1",
            (kid,)).fetchall()
        if rows:
            import base64
            dims[tag] = len(base64.b64decode(rows[0][0])) // 4
    conn.close()
    check("V3 伪向量库维度 2048", dims.get("pseudo") == 2048, dims)
    if emb_up:
        check("V4 真向量库维度非 2048（走真端点）", dims.get("true") not in (None, 2048), dims)
    # 清理对照库
    for kid in (ka, kb_):
        call("DELETE", f"/api/kb/spaces/{kid}", t=tz)

    print(f"\n==== D47: {len(OK)} 通过, {len(FAIL)} 失败 ====")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
