# -*- coding: utf-8 -*-
"""D71 专项 E2E：标书工作台——审查（提要求→逐条比对→偏离表导出）/ 制作（大纲→成稿→目录域）。

- 夹具：python-docx 合成《XX综合管理系统招标文件》（10 条明确要求，含 ★ 项）与
  《投标文件》（多数响应 + 1 处明确偏离 + 1 处未提及），经 /api/files 上传（临时解析口径）。
- 模型：自动强档（GLM）。外联不可达时管线会降级 4B——质量断言只对强档执行，
  降级运行仅断言"跑通+有结果"（SKIP≠通过，输出注明档位）。
- 账号：chateval。运行：python -X utf8 d71_e2e.py
"""
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
# 制作管线等待上限（秒）：大纲 + 5–9 章逐章生成。2026-11-26 自 900 放宽——开发机引擎是 CPU 推理，
# 忙时实测 8.5 字/秒，每章 1500–3000 字要 3–6 分钟，900 秒内跑不完（同一代码在 25 字/秒时 729 秒整套跑完）。
# 放宽的只是等待时间：仍须任务完成、大纲 ≥4 章、成稿下载成功、正文 ≥3000 字
# 2026-11-26 午间复测：单文件 7 章草案 15 分钟后才出稿（任务本身成功，等不到是套件的问题），再放到 2700。
DRAFT_WAIT = 2700
# 账号可换（隔离实例上另有套件在用 chateval 时，换一个业务号并行跑——D57：同账号登录会互顶）
USER = os.environ.get("USER_EVAL", "chateval")
PWD = creds.eval_pwd()
OK, FAIL = [], []
TOKEN = ""

TENDER_REQS = [
    ("资格", "投标人须具备有效的ISO9001质量管理体系认证", True),
    ("资格", "投标人注册资本不低于1000万元人民币", True),
    ("商务", "投标报价不得超过预算500万元", True),
    ("商务", "项目交付期为合同签订后60天内", True),
    ("商务", "★质保期不少于3年，含免费升级维护", True),
    ("技术", "系统须支持不少于500个并发用户", True),
    ("技术", "采用B/S架构，支持国产化操作系统与数据库适配", False),
    ("技术", "页面响应时间不超过2秒", False),
    ("服务", "提供7×24小时运维支持，故障响应不超过2小时", True),
    ("服务", "项目经理须具有PMP资质且驻场不少于6个月", True),
]

BID_PARAS = [
    "公司简介与资格声明",
    "我公司已通过ISO9001质量管理体系认证，证书编号CN-2024-881，在有效期内。",
    "我公司注册资本为3000万元人民币，满足招标要求。",
    "投标总报价为468万元，未超过项目预算。",
    "我方承诺合同签订后55天内完成系统交付上线。",
    "质保承诺：我公司提供自验收合格起2年的免费质保与升级维护服务。",   # 偏离（要求3年）
    "系统采用微服务架构，单节点支持1000并发用户，满足并超出要求。",
    "系统为B/S架构，已完成麒麟操作系统与达梦数据库的适配认证。",
    "首页与常用查询页面响应时间实测平均1.2秒。",
    "运维服务：提供全天候7×24小时支持，故障响应时间承诺1小时内到场远程处置。",
    "项目团队：项目经理持有PMP证书，计划驻场8个月，配置实施工程师3名。",
]


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:240]))


def call(m, p, b=None, t=None, raw=False, timeout=300):
    global TOKEN
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            if raw:
                return r.status, data, dict(r.headers)
            if (r.headers.get("Content-Type") or "").startswith("application/json"):
                return r.status, json.loads(data or b"{}"), {}
            return r.status, data, {}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read()), {}
        except Exception:
            return e.code, {}, {}


def make_docx(paras: list[str]) -> bytes:
    """无 python-docx 依赖也能造夹具：最小 docx（document.xml 段落）。"""
    body = "".join(f'<w:p><w:r><w:t xml:space="preserve">{p}</w:t></w:r></w:p>' for p in paras)
    items = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>',
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, c in items.items():
            z.writestr(n, c)
    return buf.getvalue()


def upload(token, name, data):
    bnd = "d71boundary"
    body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n" % (bnd, name)).encode()
            + data + ("\r\n--%s--\r\n" % bnd).encode())
    req = urllib.request.Request(BASE + "/api/files", data=body, method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=" + bnd)
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def audit_count(action: str) -> int:
    """审计链直读：本账号某动作的落链条数（审计 API 是管理员面，业务号 403 属预期）。
    D80：user 是 PG 保留字须加引号；账号经参数传入，不拼进 SQL。"""
    from _db import db_conn as _db_db_conn
    con = _db_db_conn()
    n = con.execute("select count(*) from audit_logs where action=? and \"user\"=?", (action, USER)).fetchone()[0]
    con.close()
    return n


def wait_task(token, tid, timeout_s=600):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        st, t, _ = call("GET", f"/api/bid/tasks/{tid}", t=token)
        if st == 200 and t["status"] in ("done", "failed"):
            return t
        time.sleep(3)
    return {"status": "timeout"}


def main():
    st, r, _ = call("POST", "/api/auth/login", {"username": USER, "password": PWD})
    tok = r["token"]

    # ===== 夹具上传 =====
    tender_doc = make_docx(
        ["XX单位综合管理系统项目招标文件（测试夹具）",
         "第一章 投标人须知：本项目对投标人提出如下要求，投标文件须逐条响应。"]
        + [f"{i + 1}. {'★' if must else ''}（{cat}）{text}" for i, (cat, text, must) in enumerate(TENDER_REQS, 1)]
        + ["第二章 评标办法：不满足★号条款的投标将被否决。"])
    bid_doc = make_docx(["XX单位综合管理系统投标文件（测试夹具）",
                         "针对招标文件各项要求，我方逐条响应如下。"] + BID_PARAS)
    tender = upload(tok, "招标文件-综合管理系统.docx", tender_doc)
    bid = upload(tok, "投标文件-响应版.docx", bid_doc)
    check("F1 夹具上传（招标/投标文字层>100）",
          tender.get("text_chars", 0) > 100 and bid.get("text_chars", 0) > 100,
          (tender, bid))

    # ===== 安全断言 =====
    st, r, _ = call("GET", "/api/bid/tasks")
    check("S1 未登录 401（预期拒绝）", st == 401, st)
    st, r, _ = call("POST", "/api/bid/review", {"tender_fid": tender["id"], "bid_fid": 99999}, t=tok)
    check("S2 不存在的附件 404", st == 404, (st, r))

    # ===== 审查管线 =====
    n_audit0 = audit_count("bid_review")          # 基线：R8 断言「本轮新增」，不被该账号的历史记录蒙混
    st, r, _ = call("POST", "/api/bid/review", {"tender_fid": tender["id"], "bid_fid": bid["id"]}, t=tok)
    check("R1 审查建档 200", st == 200 and r.get("id"), (st, r))
    t = wait_task(tok, r["id"])
    check("R2 审查完成非失败", t["status"] == "done", t.get("progress"))
    res = t.get("result") or {}
    rows = res.get("rows") or []
    strong = not res.get("degraded")
    print(f"    档位：{res.get('model')} degraded={res.get('degraded')} 要求 {len(rows)} 条"
          f" counts={res.get('counts')}")
    check("R3 提取要求 ≥8 条（10 条夹具）", len(rows) >= 8, len(rows))
    counts = res.get("counts") or {}
    check("R4 四类状态统计完整", all(s in counts for s in ("响应", "部分响应", "偏离", "未响应")), counts)
    if strong:
        # 夹具埋点1：质保 3年 vs 投标 2年 → 偏离
        zb = next((x for x in rows if "质保" in x["text"]), None)
        check("R5★ 埋点命中：质保3年 vs 响应2年 → 偏离", zb and zb["status"] == "偏离",
              zb and (zb["text"], zb["status"], zb.get("note")))
        # 埋点2：PMP 项目经理 → 响应
        pmp = next((x for x in rows if "PMP" in x["text"]), None)
        check("R6 埋点命中：PMP 驻场 → 响应", pmp and pmp["status"] == "响应",
              pmp and (pmp["text"], pmp["status"]))
        check("R7 证据字段非空占比过半", sum(1 for x in rows if x.get("evidence")) > len(rows) / 2,
              [x.get("evidence") for x in rows][:5])
    else:
        print("SKIP  R5-R7 质量断言仅对强档执行（本轮降级运行，跑通=管道可用）")
    # R8：审计链直读（审计 API 是管理员面，业务号 403 属预期）
    n_audit = audit_count("bid_review")
    check("R8 审计已写（bid_review 动作落链，本轮新增）", n_audit > n_audit0, (n_audit0, n_audit))

    # ===== 导出偏离表（审查成功才有意义）=====
    from docx import Document
    from docx.oxml.ns import qn
    if t["status"] != "done":
        check("E1 导出建档 200", False, "审查未完成：" + str(t.get("progress")))
    else:
        st, r, _ = call("POST", f"/api/bid/tasks/{t['id']}/export", t=tok)
        check("E1 导出建档 200", st == 200 and r.get("job_id"), (st, r))
        data = None
        for _ in range(10):
            time.sleep(1.5)
            st, data, hdrs = call("GET", f"/api/jobs/{r['job_id']}/artifact", t=tok, raw=True)
            if st == 200:
                break
        check("E2 偏离表下载 200（PK 头）", st == 200 and data[:2] == b"PK", st)
        tmp = os.path.join(os.environ.get("TEMP", "/tmp"), "d71_export.docx")
        open(tmp, "wb").write(data)
        d = Document(tmp)
        ea = d.styles["Normal"].element.rPr.rFonts.get(qn("w:eastAsia"))
        texts = [p.text for p in d.paragraphs]
        tbl_txt = " ".join(c.text for tb in d.tables for row in tb.rows for c in row.cells)
        check("E3 偏离表=公文版式（仿宋正文）", ea == "仿宋", ea)
        check("E4 偏离表含统计与清单结构",
              any("偏离" in x and "清单" in x for x in texts) and any("对照" in x for x in texts),
              texts[:6])
        check("E5 表格含招标要求原文与状态列", ("质保" in tbl_txt and "偏离" in tbl_txt), tbl_txt[:120])

    # ===== 制作管线 =====
    # D132 多文件夹具（澄清答疑 / 技术标 / 空稿）。多文件草案与单文件草案在这里一起建档：
    # 两份各占一个引擎槽位并行写（引擎 8 槽、本机 48 逻辑核），不必串行等两遍——
    # 每份 7 章逐章生成，CPU 引擎上一份就要 15 分钟以上。M10 / M11 在原位取结果。
    addendum = make_docx(["招标文件澄清答疑（二）",
                          "补充要求：投标人须提供近三年（2023-2025）类似项目业绩不少于5个，每个提供合同关键页复印件。",
                          "补充要求：本项目不接受联合体投标。"])
    bid_tech = make_docx(["技术标（测试夹具）", "近三年完成类似项目业绩共9个，合同关键页见附件册。",
                          "本次投标为独立投标，未组成联合体。"])
    a1 = upload(tok, "招标文件-澄清答疑.docx", addendum)
    a2 = upload(tok, "投标文件-技术标.docx", bid_tech)
    a3 = upload(tok, "空稿.docx", make_docx([]))             # 没有文字层的文件：应被跳过并说明
    st, r, _ = call("POST", "/api/bid/draft",
                    {"tender_fid": tender["id"], "project": "XX单位综合管理系统",
                     "company": "测试科技有限公司", "kb_ids": []}, t=tok)
    check("D1 制作建档 200", st == 200 and r.get("id"), (st, r))
    draft1 = r.get("id") if st == 200 else 0
    st_m, r_m, _ = call("POST", "/api/bid/draft",
                        {"tender_fids": [tender["id"], a1["id"]], "project": "XX单位综合管理系统",
                         "company": "测试科技有限公司", "kb_ids": []}, t=tok)
    t2 = wait_task(tok, draft1, timeout_s=DRAFT_WAIT) if draft1 else {"status": "n/a"}
    check("D2 制作完成非失败", t2["status"] == "done", t2.get("progress"))
    res2 = t2.get("result") or {}
    outline = res2.get("outline") or []
    print(f"    大纲 {len(outline)} 章 / 要求 {res2.get('req_count')} 条 / 模型 {res2.get('model')}")
    check("D3 大纲 ≥4 章", len(outline) >= 4, len(outline))
    check("D4 产物 DocJob 指针存在", bool(res2.get("artifact_job_id")), res2)
    if res2.get("artifact_job_id"):
        st, data, _ = call("GET", f"/api/jobs/{res2['artifact_job_id']}/artifact", t=tok, raw=True)
        check("D5 成稿下载 200（PK 头）", st == 200 and data[:2] == b"PK", st)
    else:
        st, data = 0, None
        check("D5 成稿下载 200（PK 头）", False, "无产物指针")
    if st == 200 and res2.get("artifact_job_id"):
        tmp2 = os.path.join(os.environ.get("TEMP", "/tmp"), "d71_draft.docx")
        open(tmp2, "wb").write(data)
        d2 = Document(tmp2)
        x2 = d2.element.xml
        h_count = sum(1 for p in d2.paragraphs if p.style.name.startswith("Heading"))
        body_chars = sum(len(p.text) for p in d2.paragraphs)
        check("D6 成稿含目录域（TOC instrText）", "TOC" in x2 and "instrText" in x2, None)
        check("D7 成稿章节数与大纲一致（Heading ≥ 大纲数）", h_count >= len(outline),
              (h_count, len(outline)))
        check("D8 成稿正文量 ≥3000 字（5 章×~800）", body_chars >= 3000, body_chars)
        if strong:
            zj = [p.text for p in d2.paragraphs if "质保" in p.text and ("3年" in p.text or "三年" in p.text)]
            check("D9★ 章节正文体现招标指标（质保3年）", len(zj) >= 1, zj[:2])

    # ===== D132 多文件：招标 / 投标各传多份（正文 + 澄清答疑；商务标 + 技术标）=====
    st, r, _ = call("POST", "/api/bid/review",
                    {"tender_fids": [tender["id"], a1["id"], a3["id"]], "bid_fids": [bid["id"], a2["id"]]}, t=tok)
    check("M1 多文件审查建档 200", st == 200 and r.get("id"), (st, r))
    t3 = wait_task(tok, r["id"]) if st == 200 else {"status": "n/a"}
    res3 = t3.get("result") or {}
    check("M2 多文件审查完成非失败", t3["status"] == "done", t3.get("progress"))
    check("M3 结果记录两侧文件清单（招标 3 份 / 投标 2 份，按上传先后）",
          res3.get("tender_files") == ["招标文件-综合管理系统.docx", "招标文件-澄清答疑.docx", "空稿.docx"]
          and res3.get("bid_files") == ["投标文件-响应版.docx", "投标文件-技术标.docx"],
          (res3.get("tender_files"), res3.get("bid_files")))
    skipped = res3.get("skipped") or []
    check("M4 读不出文字的那份被跳过并说明原因，其余照常审查",
          [s.get("name") for s in skipped] == ["空稿.docx"] and "读不出文字" in skipped[0].get("reason", ""),
          skipped)
    check("M6 夹具很短：不触发截断标注", res3.get("truncated") is False, res3.get("truncated"))
    if not res3.get("degraded"):
        rows3 = res3.get("rows") or []
        check("M5★ 澄清答疑里的补充要求被纳入审查（多份招标文件合并生效）",
              any("业绩" in x["text"] for x in rows3), [x["text"] for x in rows3][:16])
    else:
        print("SKIP  M5 质量断言仅对强档执行（本轮降级运行）")
    st, r, _ = call("POST", "/api/bid/review", {"tender_fids": [tender["id"]], "bid_fids": []}, t=tok)
    check("M7 缺一侧 → 400 并说明缺哪侧", st == 400 and "投标文件" in str(r.get("detail", "")), (st, r))
    st, r, _ = call("POST", "/api/bid/review", {"tender_fids": list(range(100001, 100022)), "bid_fids": [bid["id"]]}, t=tok)
    check("M8 超过 20 份 → 400 并说明上限", st == 400 and "20" in str(r.get("detail", "")), (st, r))
    st, r, _ = call("POST", "/api/bid/review", {"tender_fids": [tender["id"], 99998], "bid_fids": [bid["id"]]}, t=tok)
    check("M9 混入不存在的附件 → 404（整单拒绝，不建任务）", st == 404, (st, r))
    # 多文件草案已在「制作管线」开头与单文件草案一起建档（见上），这里取建档与完成结果
    check("M10 多文件制作建档 200", st_m == 200 and r_m.get("id"), (st_m, r_m))
    t4 = wait_task(tok, r_m["id"], timeout_s=DRAFT_WAIT) if st_m == 200 else {"status": "n/a"}
    res4 = t4.get("result") or {}
    check("M11 多文件制作完成且记录文件清单（2 份）",
          t4["status"] == "done" and len(res4.get("tender_files") or []) == 2,
          (t4.get("progress"), res4.get("tender_files")))

    # ===== 任务列表与幂等 =====
    st, lst, _ = call("GET", "/api/bid/tasks", t=tok)
    check("L1 任务列表含本轮两条且属主正确",
          st == 200 and {t['id'], draft1} <= {x['id'] for x in lst} and
          all(x['status'] in ('done', 'failed', 'running', 'queued') for x in lst), st)
    st, r2, _ = call("POST", f"/api/bid/tasks/{t['id']}/export", t=tok)
    st3, t_refetch, _ = call("GET", f"/api/bid/tasks/{t['id']}", t=tok)
    check("L2 导出幂等（复用同一 DocJob）",
          st == 200 and r2.get("job_id") == (t_refetch.get("result") or {}).get("artifact_job_id"),
          (r2, (t_refetch.get("result") or {}).get("artifact_job_id")))

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="chateval", since=_CU_T0)
        _cu.register("bid_tasks", owner="chateval", since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D71: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        sys.exit(1)


if __name__ == "__main__":
    main()
