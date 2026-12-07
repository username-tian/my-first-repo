# -*- coding: utf-8 -*-
"""小模型差距量化（D164 验收 §6）：同一组需求，分别用 glm-5.3-flash / qwen3-4b / qwen3-30b-a3b / qianwe27b 各出一份，
录「耗时 / 产物 / 源」；校验器指标由 docstudio_quant_eval.py 离线算（校验错误数、骨架命中、字数、章数）。
只登隔离实例（SMOKE_PORT，默认 8765，拒 8000），模型串行。

输出目录：HANHAI_QUANT_OUT（默认系统临时目录下的 docstudio_quant）；
源目录：HANHAI_QUANT_SOURCES（隔离实例的 uploads/sources；没给就不收源，产物照常收）。
"""
import http.client
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

P = int(os.environ.get("SMOKE_PORT", "8765"))
if P == 8000:
    sys.exit("这个脚本只用于隔离实例")
USER, PWD = "chateval", "Eval#Chat123"
BASE = Path(os.environ.get("HANHAI_QUANT_OUT", os.path.join(os.path.expanduser("~"), ".hanhai_quant"))).resolve()
SRC_BASE = Path(os.environ["HANHAI_QUANT_SOURCES"]).resolve() if os.environ.get("HANHAI_QUANT_SOURCES") else None

BRIEFS = [
    ("zhidu", "docx", "写一份《实验室危险化学品管理制度》Word 文档，包含总则、采购与存放、领用与归还、废弃物处理、监督与考核、附则"),
    ("huibao", "pptx", "做一份 10 页的《2027 年一季度工作汇报》PPT，含结论摘要、指标完成情况、重点项目进展、问题与风险、下季度计划"),
    ("fangan", "docx", "写一份《机房 UPS 供电系统改造方案》Word 文档，包含背景与现状、改造目标、技术方案、实施计划、预算估算、风险与应对"),
    ("huizong", "docx", "写一份《2026 年度客户服务工作总结》Word 文档，包含总体情况、主要做法、典型案例、存在不足、明年工作思路"),
    ("peixun", "docx", "写一份《新员工保密培训教材》Word 文档，包含保密制度总则、涉密载体管理、计算机与网络保密、涉外活动保密、违规与追责"),
    ("zhidu2", "docx", "写一份《公务用车管理办法》Word 文档，包含总则、车辆调度、油料与维修、驾驶员管理、违规与追责、附则"),
]
MODELS = ["glm-5.3-flash", "qwen3-4b", "qwen3-30b-a3b", "qianwe27b"]


def _safe(base: Path, name: str) -> Path:
    if not re.fullmatch(r"(?:sources/)?[A-Za-z0-9_.-]+", name):
        raise ValueError(f"文件名不合法：{name!r}")
    p = (base / name).resolve()
    if not str(p).startswith(str(base)):
        raise ValueError("路径越界")
    return p


def call(m, p, body=None, tok=None, timeout=60):
    c = http.client.HTTPConnection("127.0.0.1", P, timeout=timeout)
    c.request(m, p, body=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
              headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + tok} if tok else {})})
    r = c.getresponse()
    d = r.read()
    c.close()
    return r.status, (json.loads(d) if d[:1] == b"{" else {})


def ask(tok, model, brief, timeout=900):
    t0 = time.monotonic()
    o = {"text": "", "artifact": None, "error": None, "stats": None}
    c = http.client.HTTPConnection("127.0.0.1", P, timeout=timeout)
    c.request("POST", "/api/chat/stream", body=json.dumps(
        {"query": brief, "kb_ids": [], "model": model, "model_auto": False, "think": False,
         "caps": {"agent": False}}, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
    r = c.getresponse()
    for raw in r:
        for part in raw.decode("utf-8", "replace").split("\n\n"):
            line = next((ln for ln in part.split("\n") if ln.startswith("data: ")), None)
            if not line or line[6:] == "[DONE]":
                continue
            try:
                d = json.loads(line[6:])
            except ValueError:
                continue
            if d.get("type") == "artifact":
                o["artifact"] = d
            elif d.get("type") == "error":
                o["error"] = d.get("message")
            elif d.get("type") == "stats":
                o["stats"] = d.get("model")
    c.close()
    o["total"] = round(time.monotonic() - t0, 1)
    return o


def fetch(tok, art, wait=600):
    jid = art.get("job_id")
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait:
        c = http.client.HTTPConnection("127.0.0.1", P, timeout=60)
        c.request("GET", f"/api/jobs/{jid}/artifact", headers={"Authorization": "Bearer " + tok})
        r = c.getresponse()
        if r.status == 200:
            d = r.read()
            c.close()
            return d
        ra = r.getheader("Retry-After")
        c.close()
        if r.status != 409:
            return None
        time.sleep(min(float(ra or 3), 5))
    return None


def main():
    BASE.mkdir(parents=True, exist_ok=True)
    (BASE / "sources").mkdir(exist_ok=True)
    st, r = call("POST", "/api/auth/login", {"username": USER, "password": PWD})
    tok = r["token"]
    results = []
    for model in MODELS:
        for tag, ext, brief in BRIEFS:
            print(f"=== {model} · {tag}", flush=True)
            o = ask(tok, model, brief)
            a = o["artifact"] or {}
            row = {"model": model, "brief": tag, "ext": ext, "secs": o["total"],
                   "error": o["error"], "job": a.get("job_id") or 0, "stats_model": o["stats"]}
            jid = str(int(a.get("job_id") or 0))
            if jid.isdigit() and SRC_BASE is not None:
                sp = (SRC_BASE / (jid + ".json")).resolve()
                if sp.is_file() and str(sp).startswith(str(SRC_BASE)):
                    dst = _safe(BASE, "sources/" + jid + ".json")
                    shutil.copyfile(sp, dst)
                    row["source"] = "sources/" + jid + ".json"
            if jid.isdigit():
                data = fetch(tok, a)
                if data:
                    p = _safe(BASE, f"{re.sub(r'[^A-Za-z0-9_.-]', '_', model)}_{tag}.{ext}")
                    p.write_bytes(data)
                    row["file"] = p.name
            print("   ", {k: row.get(k) for k in ("secs", "error", "job", "source")}, flush=True)
            results.append(row)
            _safe(BASE, "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("完成：", len(results), "次运行；产物与 results.json 在", BASE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
