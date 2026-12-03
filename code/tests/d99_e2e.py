# -*- coding: utf-8 -*-
"""D99 F-C 知识库 Agent 化 + F7 Excel 入库 + F-A③ query_data（进程内直调 handler，d75 范式）。

覆盖：textproc xlsx/csv markdown 表化 · kb_create/kb_ingest/kb_classify/kb_health 四工具 ·
query_data 行级过滤/聚合数字正确性（「根据数据库填写表格」的取数底座）。
需要：PG（.env.pg）与 8082 嵌入引擎在线。"""
import asyncio
import json
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, r"E:\hanhai\code\server")

PASS = [0, 0]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


# ===== 1. 源码锚点 =====
def src_contains(path, needle):
    try:
        with open(path, encoding="utf-8") as f:
            return needle in f.read()
    except OSError:
        return False


SRV = r"E:\hanhai\code\server\hanhai_server"
check("kb_agent_tools 四工具", all(src_contains(SRV + r"\tools\kb_agent_tools.py", k)
      for k in ('@tool("kb_create"', '@tool("kb_ingest"', '@tool("kb_classify"', '@tool("kb_health"')))
check("工具域注册", src_contains(SRV + r"\tools\__init__.py", "kb_agent_tools"))
check("textproc 表化", src_contains(SRV + r"\textproc.py", "_sheets_to_md"))
check("query_data 注册", src_contains(SRV + r"\tools\data_tools.py", '@tool("query_data"'))

# ===== 2. F7：xlsx / csv → markdown 表 =====
from openpyxl import Workbook                       # noqa: E402
from hanhai_server.textproc import extract_text     # noqa: E402

wb = Workbook()
ws = wb.active
ws.title = "台账"
ws.append(["项目", "金额", "部门"])
ws.append(["差旅", 1200, "办公室"])
ws.append(["会议", 800, "办公室"])
ws.append(["培训", 2000, "人事"])
xlsx_path = os.path.join(tempfile.mkdtemp(prefix="d99_"), "测试台账.xlsx")
wb.save(xlsx_path)
txt = extract_text(xlsx_path, "测试台账.xlsx")
check("xlsx→markdown 表头", "## 台账" in txt and "| 项目 | 金额 | 部门 |" in txt, txt[:200])
check("xlsx→数据行", "| 差旅 | 1200 | 办公室 |" in txt, txt[:200])

# 大表行组：85 行 / 组 40 → 表头随组重复 3 次（检索可命中行、query_data 可拼回全表）
wbig = Workbook()
wsb = wbig.active
wsb.title = "大表"
wsb.append(["项目", "金额", "部门"])
for i in range(85):
    wsb.append([f"事项{i}", 100 + i, "测试"])
big_path = os.path.join(os.path.dirname(xlsx_path), "大表.xlsx")
wbig.save(big_path)
btxt = extract_text(big_path, "大表.xlsx")
check("xlsx→大表行组（表头×3 随组重复）",
      btxt.count("| 项目 | 金额 | 部门 |") == 3, btxt.count("| 项目 | 金额 | 部门 |"))

csv_path = xlsx_path.replace(".xlsx", ".csv")
with open(csv_path, "w", encoding="utf-8") as f:
    f.write("项目,金额,部门\n差旅,1200,办公室\n会议,800,办公室\n")
txt2 = extract_text(csv_path, "测试台账.csv")
check("csv→markdown 表", "| 项目 | 金额 | 部门 |" in txt2 and "| 差旅 | 1200 | 办公室 |" in txt2, txt2[:200])

# ===== 3. 进程内工具链（kb_create → kb_ingest → query_data → classify/health） =====
CTX = SimpleNamespace(user=SimpleNamespace(username="chateval", display_name="评测号", role="user"))


async def run(name, args):
    from hanhai_server.tools import run_tool
    return await run_tool(name, json.dumps(args, ensure_ascii=False), CTX)


async def main():
    kb_name = "d99测试Agent库"
    # 3.1 建库（护栏：个人库）
    r = await run("kb_create", {"name": kb_name, "note": "d99 临时"})
    d = json.loads(r["result"])
    check("kb_create 个人库", d.get("ok") and d.get("scope") == "personal", d)
    kb_id = d.get("id")
    # 3.2 入库（Markdown 表 + 段落）
    content = ("# 测试台账\n\n| 项目 | 金额 | 部门 |\n| --- | --- | --- |\n"
               "| 差旅 | 1200 | 办公室 |\n| 会议 | 800 | 办公室 |\n| 培训 | 2000 | 人事 |\n\n"
               "本表为 d99 测试数据。")
    r = await run("kb_ingest", {"kb_name": kb_name, "title": "d99测试台账",
                                "content": content, "kind": "doc"})
    d = json.loads(r["result"])
    check("kb_ingest 入库成片", d.get("ok") and d.get("chunks", 0) >= 1, d)
    doc_title = "d99测试台账"
    # 3.3 query_data：过滤 + 聚合（数字正确性——用户硬需求的取数底座）
    r = await run("query_data", {"doc_title": doc_title,
                                 "agg": {"col": "金额", "fn": "sum"}})
    d = json.loads(r["result"])
    check("query_data 全表 sum=4000", d.get("agg", {}).get("value") == 4000, d)
    r = await run("query_data", {"doc_title": doc_title,
                                 "where": [{"col": "部门", "op": "=", "value": "办公室"}],
                                 "agg": {"col": "金额", "fn": "avg"}})
    d = json.loads(r["result"])
    check("query_data 过滤后 avg=1000、2 行", d.get("agg", {}).get("value") == 1000
          and d.get("total") == 2, d)
    r = await run("query_data", {"doc_title": doc_title,
                                 "where": [{"col": "金额", "op": ">", "value": 900}],
                                 "columns": ["项目", "金额"]})
    d = json.loads(r["result"])
    check("query_data 数值比较>900 得 2 行", d.get("total") == 2
          and d.get("columns") == ["项目", "金额"], d)
    # 3.4 分类建议与体检（形态断言）
    r = await run("kb_classify", {"kb_name": kb_name})
    d = json.loads(r["result"])
    check("kb_classify 分组结构", isinstance(d.get("groups"), list) and len(d["groups"]) >= 1, d)
    r = await run("kb_health", {})
    d = json.loads(r["result"])
    check("kb_health 体检结构", kb_name in d.get("per_kb", {})
          and d["per_kb"][kb_name]["docs"] >= 1, list(d.get("per_kb", {}).items())[:1])
    # 3.5 护栏：向他人库写入被拒（制度库 owner=''，非本人可写）
    r = await run("kb_ingest", {"kb_name": "制度库", "title": "越权测试",
                                "content": "不应入库的内容"})
    d = json.loads(r["result"])
    check("公共库越权入库被拒", "error" in d, d)
    return kb_id


kb_id = asyncio.run(main())

# ===== 4. 清理（HTTP 走真实删除级联 + 审计） =====
import urllib.request                                # noqa: E402
import urllib.error                                  # noqa: E402
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）


def call(m, p, b=None, t=None):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


try:
    tok = call("POST", "/api/auth/login",
               {"username": "chateval", "password": creds.eval_pwd()})[1]["token"]
    st, _ = call("DELETE", f"/api/kb/spaces/{kb_id}", None, tok)
    check("清理 d99 库（HTTP 级联删除）", st == 200, st)
except Exception as e:
    check("清理 d99 库（HTTP 级联删除）", False, repr(e))

print(f"\n{PASS[0]} PASS / {PASS[1]} FAIL")
exit(1 if PASS[1] else 0)
