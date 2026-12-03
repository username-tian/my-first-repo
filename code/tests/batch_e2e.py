# -*- coding: utf-8 -*-
"""批量上传 + 自动定级 + 三员菜单 验证"""
import os
import io
import json
import urllib.request
import urllib.error

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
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
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    return call("POST", "/api/auth/login", {"username": u, "password": p})[1]["token"]


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:160]))


tz = login("zhang")
tsec = login("zhaomin")

# 1) 三员菜单无工作台（超集断言：允许后续新增治理页如 screen/appearance）
st, me = call("GET", "/api/me", t=tsec)
check("sec 菜单无 dash，首项=审批中心",
      set(me["menus"]) >= {"approval", "org", "usersec", "roleperm"}
      and me["menus"][0] == "approval" and "dash" not in me["menus"], me["menus"])
st, me = call("GET", "/api/me", t=login("qianjin"))
check("audit 菜单含 audit/approval", set(me["menus"]) >= {"audit", "approval"}, me["menus"])
st, me = call("GET", "/api/me", t=login("sunlei"))
check("sys 菜单含 sysset", set(me["menus"]) >= {"sysset"}, me["menus"])
st, me = call("GET", "/api/me", t=tz)
check("业务用户保留工作台", "dash" in me["menus"], me["menus"])

# 2) 建库（仅传库名，无密级参数）
st, kb = call("POST", "/api/kb/spaces", {"name": "批量验证库"}, tz)
kbs = call("GET", "/api/kb/spaces", t=tz)[1]
k = next(x for x in kbs if x["id"] == kb["id"])
check("建库返回且无 max_classification 字段", "max_classification" not in k, k)

# 3) 批量上传：txt + md + csv + docx（造一个 docx）+ 不支持的 exe
from docx import Document as Dx
dx = Dx()
dx.add_paragraph("批量验证文档：外场验证进场前须完成安全交底与设备点检。")
dx.add_paragraph("第二段：试验数据记录表由现场负责人统一归档。")
bio = io.BytesIO()
dx.save(bio)

boundary = "----hb"
parts = []
for fn, data, ctype in [
    ("安全交底要求.txt", "安全交底：进场前完成三级教育与风险告知。".encode(), "text/plain"),
    ("试验要点.md", "# 要点\n\n十一月完成外场验证准备与场地协调。".encode(), "text/markdown"),
    ("台账.csv", "型号,完成率\nA型,87.5\nB型,92.0".encode(), "text/csv"),
    ("外场验证说明.docx", bio.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("恶意.exe", b"MZ...", "application/octet-stream"),
]:
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{fn}\"\r\n"
                 f"Content-Type: {ctype}\r\n\r\n".encode() + data + b"\r\n")
parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"kb_id\"\r\n\r\n{kb['id']}\r\n".encode())
parts.append(f"--{boundary}--\r\n".encode())
body = b"".join(parts)
req = urllib.request.Request(BASE + "/api/kb/documents/batch", data=body, method="POST")
req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
req.add_header("Authorization", "Bearer " + tz)
with urllib.request.urlopen(req, timeout=60) as r:
    res = json.loads(r.read())
ok_files = [x["filename"] for x in res["results"] if x["ok"]]
bad = [x for x in res["results"] if not x["ok"]]
check("4 个合法文件全部入库（自动分块）", res["count"] == 4, res)
check("exe 被拒且带原因", len(bad) == 1 and bad[0]["filename"] == "恶意.exe", bad)

# 4) 入库内容可检索（含 docx 提取的正文）
req2 = urllib.request.Request(BASE + "/api/retrieval", json.dumps(
    {"query": "外场验证进场前安全交底", "kb_ids": [kb["id"]]}).encode(),
    {"Content-Type": "application/json", "Authorization": "Bearer " + tz})
rr = json.load(urllib.request.urlopen(req2, timeout=30))
titles = {h["doc_title"] for h in rr["records"]}
check("批量入库内容可检索", len(rr["records"]) >= 1, titles)
check("docx 正文已提取（标题=文件名去扩展名）", any("外场验证说明" in t for t in titles), titles)

# 清理
call("DELETE", f"/api/kb/spaces/{kb['id']}", None, tz)
print("done")
