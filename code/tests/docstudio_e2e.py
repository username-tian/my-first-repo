# -*- coding: utf-8 -*-
"""新出稿路径（D164）在隔离实例上的端到端验收（只打 127.0.0.1 上的隔离实例；线上 :8000 拒跑）。

八组：① 对话新稿（docx）② 换模板（接口=产物卡按钮）③ 导出 PDF ④ 改内容 ⑤ 对话换模板 ⑥ 反问
⑦ 旧产物被拒 ⑧ PPT 新稿。前置：镜像 + 重启隔离实例后，把隔离库的 docstudio_enabled 打开。
用法：SMOKE_PORT=8765 python -X utf8 docstudio_e2e.py   （SMOKE_ONLY=docx,restyle,export,revise,chatrestyle,ask,legacy,ppt）
"""
import http.client
import io
import json
import os
import re
import sys
import time

P = int(os.environ.get("SMOKE_PORT", "8765"))
if P == 8000:
    sys.exit("这个脚本只用于隔离实例")
USER = os.environ.get("SMOKE_USER", "chateval")
PWD = os.environ.get("SMOKE_PWD", "Eval#Chat123")
ONLY = [x.strip() for x in os.environ.get("SMOKE_ONLY", "docx,restyle,export,revise,chatrestyle,ask,legacy,ppt").split(",") if x.strip()]
OK, BAD = [], []


def check(name, cond, extra=None):
    (OK if cond else BAD).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or extra is None else f"  <<< {extra}"))


def call(m, p, body=None, tok=None, raw=False, timeout=60):
    c = http.client.HTTPConnection("127.0.0.1", P, timeout=timeout)
    c.request(m, p, body=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
              headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + tok} if tok else {})})
    r = c.getresponse()
    d = r.read()
    c.close()
    return (r.status, d) if raw else (r.status, (json.loads(d) if d[:1] == b"{" else {}))


def ask(tok, body, timeout=600):
    t0 = time.monotonic()
    o = {"text": "", "evs": [], "artifact": None, "stats": None, "tools": [], "error": None,
         "conv_id": None, "suggest": None, "progress": []}
    c = http.client.HTTPConnection("127.0.0.1", P, timeout=timeout)
    c.request("POST", "/api/chat/stream", body=json.dumps(body, ensure_ascii=False).encode(),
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
            o["evs"].append(d)
            t = d.get("type")
            if t == "delta":
                o["text"] += d.get("text", "")
            elif t == "artifact":
                o["artifact"] = d
            elif t == "stats":
                o["stats"] = d
            elif t == "tool":
                o["tools"].append(d.get("label"))
            elif t == "error":
                o["error"] = d.get("message")
            elif t == "meta":
                o["conv_id"] = d.get("conv_id")
            elif t == "suggest":
                o["suggest"] = d.get("items")
            elif t == "progress":
                o["progress"].append(d.get("text"))
    c.close()
    o["total"] = round(time.monotonic() - t0, 1)
    return o


def fetch(tok, art, wait=420):
    jid = art.get("job_id")
    t0 = time.monotonic()
    while True:
        c = http.client.HTTPConnection("127.0.0.1", P, timeout=60)
        c.request("GET", f"/api/jobs/{jid}/artifact", headers={"Authorization": "Bearer " + tok})
        r = c.getresponse()
        if r.status == 200:
            d = r.read()
            c.close()
            return d
        if r.status != 409 or time.monotonic() - t0 > wait:
            c.close()
            return None
        ra = r.getheader("Retry-After")
        c.close()
        time.sleep(min(float(ra or 2), 5))


def docx_text(data):
    from docx import Document
    from docx.oxml.ns import qn
    doc = Document(io.BytesIO(data))
    # 目录装在 pandoc 的内容控件（w:sdt）里，python-docx 的 doc.paragraphs 读不到它——正文与目录条目都从 XML 遍历
    texts = []
    for p in doc.element.body.iter(qn("w:p")):
        t = "".join(n.text or "" for n in p.iter(qn("w:t"))).strip()
        if t:
            texts.append(t)
    heads = [t for p, t in _head_paras(doc)]
    xml = doc.element.body.xml if hasattr(doc.element.body, "xml") else ""
    return {"text": [re.sub(r"[\s\u3000]+", "", t) for t in texts], "heads": heads,
            "has_toc": "TOC \\o" in xml and "目录" in xml}


def _head_paras(doc):
    from docx.oxml.ns import qn
    out = []
    for p in doc.element.body.iter(qn("w:p")):
        sty = ""
        ps = p.find(qn("w:pPr"))
        if ps is not None:
            s = ps.find(qn("w:pStyle"))
            if s is not None:
                sty = s.get(qn("w:val")) or ""
        if sty.lower().startswith(("heading", "标题")):
            out.append((p, "".join(n.text or "" for n in p.iter(qn("w:t"))).strip()))
    return out


def main():
    st, hz = call("GET", "/healthz")
    check("/healthz 200", st == 200, (st, hz))
    print("    实例版本:", (hz or {}).get("version"))
    st, r = call("POST", "/api/auth/login", {"username": USER, "password": PWD})
    tok = r.get("token")
    check(f"{USER} 登录 200", st == 200 and bool(tok), (st, str(r)[:120]))
    if not tok:
        return summary()
    st, sw = call("GET", "/api/admin/docstudio-settings", tok=tok)
    if st == 200:
        print("    新出稿开关:", sw.get("enabled"))
    else:
        print("    开关查询不可见（业务号 403 属正常）:", st)

    base = {"kb_ids": [], "model_auto": True, "think": False, "caps": {"agent": False}}
    job1, md1, conv1 = 0, None, 0

    # ① 对话新稿（docx）
    if "docx" in ONLY:
        print("\n===== ① 新稿：「写一份《员工差旅管理制度》Word 文档…」")
        o = ask(tok, {**base, "query": "写一份《员工差旅管理制度》Word 文档，包含总则、出差审批、交通与住宿标准、费用报销、附则"})
        a = o["artifact"] or {}
        job1 = a.get("job_id") or 0
        conv1 = int(o.get("conv_id") or 0)
        check("[新稿 docx] 无 error、出了产物", not o["error"] and a.get("src") == "job" and a.get("ext") == "docx", (o["error"], a))
        check("[新稿 docx] 产物带 source_kind=docstudio", a.get("source_kind") == "docstudio", a)
        check("[新稿 docx] 走的是新出稿（不是旧流水线）", o["tools"] and "出稿流水线" not in o["tools"], o["tools"][:4])
        check("[新稿 docx] 对话里给骨架不给全文", o["text"].startswith("已生成《") and "章节" in o["text"], o["text"][:120])
        check("[新稿 docx] 下一句建议给「导出成 PDF」", (o["suggest"] or [""])[0] == "导出成 PDF", o["suggest"])
        print(f"    用时 {o['total']}s · 进度尾部 {(o['progress'] or ['-'])[-1]}")
        data = fetch(tok, a) if job1 else None
        check("[新稿 docx] 文件取回", data is not None)
        if data:
            md1 = docx_text(data)
            check("[新稿 docx] 有标题层级（≥ 4）与目录", len(md1["heads"]) >= 4 and md1["has_toc"],
                  (len(md1["heads"]), md1["has_toc"]))

    # ② 换模板（接口 = 产物卡按钮）
    if "restyle" in ONLY and job1:
        print("\n===== ② 换模板：POST /api/docstudio/restyle（baogao）")
        st, r = call("POST", "/api/docstudio/restyle", {"job_id": job1, "template": "baogao"}, tok=tok)
        j = (r or {}).get("job") or {}
        check("[换模板] 提交 200、返回 job", st == 200 and j.get("id"), (st, r))
        data = fetch(tok, {"job_id": j.get("id")}) if j else None
        md2 = docx_text(data) if data else None
        check("[换模板] 文件取回且模板生效（内容逐段相同）",
              data is not None and md2 is not None and md2["text"] == md1["text"] and len(md2["heads"]) == len(md1["heads"]),
              (len(md2["text"]) if md2 else 0, len(md1["text"]) if md1 else 0))
        st3, tpl = call("GET", "/api/docstudio/templates?format=docx", tok=tok)
        check("[换模板] 模板清单可读（≥ 4 套）", st3 == 200 and len((tpl or {}).get("templates") or []) >= 4, (st3, tpl))

    # ③ 导出 PDF
    if "export" in ONLY and job1:
        print("\n===== ③ 导出：POST /api/docstudio/export（pdf）")
        st, r = call("POST", "/api/docstudio/export", {"job_id": job1, "format": "pdf"}, tok=tok)
        j = (r or {}).get("job") or {}
        check("[导出] 提交 200、返回 job", st == 200 and j.get("id") and j.get("ext") == "pdf", (st, r))
        data = fetch(tok, {"job_id": j.get("id")}, wait=420) if j else None
        import pymupdf
        pages = len(pymupdf.open(stream=data, filetype="pdf")) if data else 0
        check("[导出] PDF 取回、页数 ≥ 4", pages >= 4, pages)

    # ④ 改内容
    if "revise" in ONLY and job1:
        print("\n===== ④ 改内容：POST /api/docstudio/revise")
        st, r = call("POST", "/api/docstudio/revise", {"job_id": job1, "feedback": "在附则里加一条：本制度由行政部负责解释"},
                     tok=tok, timeout=120)
        j = (r or {}).get("job") or {}
        check("[改内容] 提交 200、返回 job", st == 200 and j.get("id"), (st, r))
        data = fetch(tok, {"job_id": j.get("id")}, wait=420) if j else None
        txt = " ".join(docx_text(data)["text"]) if data else ""
        check("[改内容] 新版本带了意见点到的字句", "行政部负责解释" in txt, txt[:80])

    # ⑤ 对话换模板
    if "chatrestyle" in ONLY and conv1:
        print("\n===== ⑤ 对话换模板：「换成手册模板」")
        o = ask(tok, {**base, "query": "换成手册模板", "conv_id": conv1})
        a = o["artifact"] or {}
        check("[对话换模板] 出了新产物、ext=docx", a.get("src") == "job" and a.get("ext") == "docx" and a.get("job_id") != job1,
              (a, o["error"]))
        check("[对话换模板] 不调写稿模型（秒级、统计里没有分工模型）",
              o["total"] <= 60 and "+" not in str(((o["stats"] or {}).get("model") if isinstance(o["stats"], dict) else "") or ""),
              (o["tools"][:3], o["total"], (o["stats"] or {}).get("model")))
        check("[对话换模板] 工具记的是换模板", any("换模板" in t for t in o["tools"]), o["tools"][:3])
        check("[对话换模板] 回复说内容没变", "内容没变" in o["text"], o["text"][:100])

    # ⑥ 反问
    if "ask" in ONLY and conv1:
        print("\n===== ⑥ 定不下来的说法：「帮我把那份 Word 再弄一下」")
        o = ask(tok, {**base, "query": "帮我把那份 Word 再弄一下", "conv_id": conv1})
        check("[反问] 不出产物、回了反问与选项", (o["artifact"] is None and o["suggest"] and len(o["suggest"]) >= 2),
              (o["artifact"], o["suggest"], o["text"][:80]))

    # ⑦ 旧产物被拒
    if "legacy" in ONLY:
        print("\n===== ⑦ 旧产物：拿一份旧版产物调换模板")
        old = int(os.environ.get("SMOKE_LEGACY_JOB") or 0)
        if not old:
            st, h = call("GET", "/api/chat/history", tok=tok)
            convs = h if isinstance(h, list) else (h.get("conversations") or [])
            for c in convs:
                st, hh = call("GET", f"/api/chat/history/{c.get('id')}", tok=tok)
                if st != 200:
                    continue
                for m in hh.get("messages", []):
                    mt = m.get("meta") or {}
                    if mt.get("artifact_job_id") and not mt.get("artifact_source_kind") and int(mt["artifact_job_id"]) != job1:
                        old = int(mt["artifact_job_id"])
                        break
                if old:
                    break
        if not old:
            print("    · 历史里没有旧版产物（跳过）")
        else:
            st, r = call("POST", "/api/docstudio/restyle", {"job_id": old, "template": "baogao"}, tok=tok)
            check("[旧产物] 换模板被拒（400 + 中文说明提到旧版）", st == 400 and "旧版" in str((r or {}).get("detail") or r), (st, r))

    # ⑧ PPT 新稿
    if "ppt" in ONLY:
        print("\n===== ⑧ PPT 新稿：「做一份 8 页的 2027 销售规划 PPT」")
        o = ask(tok, {**base, "query": "做一份 8 页的 2027 年销售规划 PPT，含结论摘要、市场机会、销售策略、财务规划"})
        a = o["artifact"] or {}
        check("[PPT] 出了 pptx 产物", a.get("src") == "job" and a.get("ext") == "pptx", (a, o["error"]))
        data = fetch(tok, a, wait=420) if a.get("job_id") else None
        n = 0
        if data:
            from pptx import Presentation
            n = len(Presentation(io.BytesIO(data)).slides)
        check("[PPT] 页数 ≥ 6", n >= 6, n)
    return summary()


def summary():
    print(f"\n============ 结果：{len(OK)} 通过 / {len(BAD)} 失败")
    for x in BAD:
        print("FAIL -", x)
    return 0 if not BAD else 1


if __name__ == "__main__":
    sys.exit(main())
