# -*- coding: utf-8 -*-
"""三技能评审测试轨（authorization-testing / api-negative-testing / rag-retrieval-testing 方法论）。
A 授权矩阵：主体×资源×动作，含越权直连高危单元格
B 负向 API：字段约束与拒绝路径（ANT-## 编号）
C RAG 检索质量：相关度分离度与越权召回
每条断言保留证据状态（PASS/FAIL + 实际响应），遵循"未执行不得记通过"。"""
import os
import json
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
PASS = [0, 0]


def call(m, p, b=None, t=None, timeout=60):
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
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def login(u):
    return call("POST", "/api/auth/login", {"username": u, "password": creds.seed_pwd(u)})[1]["token"]


def check(name, cond, ev):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(ev)[:200]))


tz = login("zhang")          # user：制度编写组(编辑制度库)+标书编制组组长
tw = login("wang")           # scene：试验评审组组长(编辑科研课题库)
ts = login("zhaomin")        # sec
tq = login("qianjin")        # audit
tsx = login("sunlei")        # sys
# wang 拿科研课题库的一个文档 id（zhang 看不到该库）
_, wkbs = call("GET", "/api/kb/spaces", t=tw)
KY = next(k for k in wkbs if k["name"] == "科研课题库")          # id=3，zhang 未授权
_, wdocs = call("GET", f"/api/kb/documents?kb_id={KY['id']}", t=tw)
KY_DOC = wdocs[0]["id"]

print("== A 授权矩阵（主体 × 资源 × 动作）==")
# A1 越权直连检索：zhang 直接传 kb_ids=[3]
st, r = call("POST", "/api/retrieval", {"query": "试验阶段", "kb_ids": [KY["id"]]}, t=tz)
leak = [x for x in r.get("records", []) if x.get("doc_title") == wdocs[0]["title"]]
check("A1 越权 kb_ids 检索科研课题库被拦", st == 200 and not leak, (st, r.get("records", [])[:1]))
# A2 越权上传
st, r = call("POST", "/api/kb/documents", {"kb_id": KY["id"], "title": "x", "content": "y"}, t=tz)
check("A2 越权上传 403", st == 403, (st, r))
# A3 越权运维（停用他人库文档）
st, r = call("POST", f"/api/kb/documents/{KY_DOC}/toggle", {"enabled": False}, t=tz)
check("A3 越权停用他人文档 403", st == 403, (st, r))
# A4 越权导出
req = urllib.request.Request(BASE + "/api/kb/export",
                             json.dumps({"doc_ids": [KY_DOC]}).encode(),
                             {"Content-Type": "application/json", "Authorization": "Bearer " + tz})
try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        blob = resp.read()
    check("A4 越权导出被拦", False, "竟然 200，%dB" % len(blob))
except urllib.error.HTTPError as e:
    check("A4 越权导出 403", e.code == 403, e.code)
# A5 合法对照：wang（编辑授权）可停用再启用
st, _ = call("POST", f"/api/kb/documents/{KY_DOC}/toggle", {"enabled": False}, t=tw)
st2, _ = call("POST", f"/api/kb/documents/{KY_DOC}/toggle", {"enabled": True}, t=tw)
check("A5 合法对照：授权组长可停用/启用", st == 200 and st2 == 200, (st, st2))
# A6 sec 无业务：上传制度库
st, r = call("POST", "/api/kb/documents", {"kb_id": 1, "title": "x", "content": "y"}, t=ts)
check("A6 sec 上传业务库 403", st == 403, (st, r))
# A7 业务账号碰治理端点
st, _ = call("GET", "/api/audit/logs", t=tz)
check("A7 业务查审计 403", st == 403, st)
st, _ = call("POST", "/api/llm/config", {"base_url": "", "models": []}, t=tz)
check("A8 业务改模型配置 403", st == 403, st)
# A9 无 token / 伪造 token
st, _ = call("GET", "/api/kb/spaces")
check("A9 无 token 401/403", st in (401, 403), st)
st, _ = call("GET", "/api/kb/spaces", t="fake-token")
check("A10 伪造 token 401/403", st in (401, 403), st)
# A11 组长守卫（删 wang）
st, r = call("DELETE", "/api/admin/users/wang", None, t=ts)
check("A11 删组长被拒 400", st == 400, (st, r))

print("== B 负向 API（ANT-##）==")
# B1 建库空名/超长名
st, r = call("POST", "/api/kb/spaces", {"name": ""}, t=tz)
check("ANT-1 空库名被拒", st in (400, 422), (st, r))
st, r = call("POST", "/api/kb/spaces", {"name": "x" * 80}, t=tz)
check("ANT-2 超长库名被拒", st in (400, 422), (st, r))
# B2 空内容文档
st, r = call("POST", "/api/kb/documents", {"kb_id": 1, "title": "t", "content": ""}, t=tz)
check("ANT-3 空内容文档被拒", st in (400, 422), (st, r))
# B3 授权给不存在的团队
st, r = call("POST", "/api/org/kb-grants", {"kb_id": 1, "team_id": 9999, "can_edit": False}, t=ts)
check("ANT-4 授权不存在团队被拒", st in (400, 404), (st, r))
# B4 重复处理已结审批
_, aps = call("GET", "/api/approvals", t=ts)
done = next((a for a in aps if a["kind"] == "kbspace_pub" and a.get("stage") == 2), None)
if done:
    st, r = call("POST", "/api/approvals/verdict", {"id": done["id"], "approve": True}, t=ts)
    check("ANT-5 重审已结单被拒或幂等", st in (200, 400, 404), (st, r))
else:
    print("SKIP ANT-5 无待审单")
# B5 对话传不存在的 kb_ids（不应 500）
req = urllib.request.Request(BASE + "/api/chat/stream",
                             json.dumps({"query": "测试", "kb_ids": [999]}).encode(),
                             {"Content-Type": "application/json", "Authorization": "Bearer " + tz})
try:
    with urllib.request.urlopen(req, timeout=90) as resp:
        sse = resp.read().decode("utf-8", "replace")
        st = resp.status
except urllib.error.HTTPError as e:
    st, sse = e.code, ""
check("ANT-6 非法 kb_ids 不炸（200 完整 SSE）", st == 200 and sse.count("data: ") >= 3, (st, sse[:80]))
# B6 上传非法类型文件
import uuid
b = uuid.uuid4().hex
body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"x.exe\"\r\n"
         "Content-Type: application/octet-stream\r\n\r\nMZ") % b).encode() + ("\r\n--%s--\r\n" % b).encode()
req = urllib.request.Request(BASE + "/api/files", data=body, method="POST",
                             headers={"Content-Type": "multipart/form-data; boundary=" + b,
                                      "Authorization": "Bearer " + tz})
try:
    with urllib.request.urlopen(req, timeout=20) as resp:
        check("ANT-7 .exe 附件被拒", False, "竟然 200")
except urllib.error.HTTPError as e:
    check("ANT-7 .exe 附件被拒", e.code == 400, e.code)
# B7 错误密码登录
st, r = call("POST", "/api/auth/login", {"username": "zhang", "password": "wrong"})
check("ANT-8 错误密码 401", st == 401, st)

print("== C RAG 检索质量（分数分离度）==")
def top_score(q, kb=1, t=tz):
    st, r = call("POST", "/api/retrieval", {"query": q, "kb_ids": [kb]}, t=t)
    recs = r.get("records", [])
    return (recs[0].get("score") or 0) if recs else 0, len(recs)


s_rel, n_rel = top_score("差旅住宿标准是多少")
s_irr, n_irr = top_score("红烧肉怎么做好吃")
print("    相关查询 top=%.4f（%d 条）｜无关查询 top=%.4f（%d 条）" % (s_rel, n_rel, s_irr, n_irr))
check("C1 相关查询命中", n_rel >= 1 and s_rel > 0, (n_rel, s_rel))
sep = s_rel - s_irr
print("    分数分离度 = %.4f" % sep)
check("C2 相关/无关有分离度", sep > 0.05, sep)
if n_irr > 0:
    print("    [发现] 无关查询仍返回 %d 条『命中』（无相关度下限）" % n_irr)

# ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
try:
    _cu.register("convs", owner="zhang", since=_CU_T0)
    _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
except Exception as _e:
    print("清理异常（不影响判定）：", str(_e)[:120])

print("\n%d PASS / %d FAIL" % (PASS[0], PASS[1]))
exit(1 if PASS[1] else 0)
