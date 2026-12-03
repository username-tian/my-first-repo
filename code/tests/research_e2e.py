# -*- coding: utf-8 -*-
"""D123 科研工作台 E2E：立项审查（信息卡+五维意见）/ 结题审查（承诺对照）/ 申报成册（多材料汇编）。

- 受控开关：默认关（T0）→ sec 快照-开-测-还原（d87 范式）；账号 chateval（D57 护栏）。
- 夹具埋点：立项申请书缺「风险分析」且设备费占比畸高 → 完整性/预算维度应给保守档；
  结题对照埋 1 条未完成（研究报告未提及）→ 结论应触发「整改后复审/不予通过」。
- 模型：自动强档（strong_chain）；降级运行仅断言"跑通+有结果"（SKIP≠通过，注明档位）。
- 运行：python -X utf8 research_e2e.py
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
OK, FAIL = [], []
PWD_SEC = creds.sec_pwd()
USER, PASS = "chateval", creds.eval_pwd()

LX_PARAS = [
    "面向涉密内网的智能检索关键技术研究项目立项申请书（测试夹具）",
    "项目负责人：张三；项目周期：24个月；申请经费总额：80万元。",
    "一、研究目标：攻克涉密内网环境下的无外联检索关键技术，建成原型系统并通过测评。",
    "二、研究内容：1）轻量索引压缩；2）中文语义检索；3）权限感知的检索过滤；4）原型系统集成。",
    "三、技术路线：基于本地化向量与词法混检架构，采用 RRF 融合与重排，全链路内网闭环。",
    "四、进度安排：第1-6月调研与方案，第7-18月技术攻关，第19-24月集成与测评。",
    "五、团队构成：负责人1名，研究骨干3名，工程人员2名。",
    "六、预算明细：设备费75万元（购置服务器），材料费1万元，测试化验费1万元，差旅费3万元。",
    "七、预期成果：发表论文2篇，申请发明专利1项，提交原型系统1套。",
]
JT_PLAN_PARAS = [        # 立项书（对照基准）：4 条可核验承诺
    "面向涉密内网的智能检索关键技术研究立项任务书（测试夹具）",
    "项目负责人：张三；周期：24个月；总预算：80万元。",
    "考核指标：1）发表高水平论文2篇；2）申请发明专利1项；3）提交研究报告1份；4）培养研究生2名。",
]
JT_FINAL_PARAS = [       # 结题报告：论文/专利完成，研究生少 1 名，研究报告未提及
    "面向涉密内网的智能检索关键技术研究结题报告（测试夹具）",
    "项目按期完成技术攻关，现报告结题情况如下。",
    "一、论文成果：已在《内网信息技术学报》发表论文2篇，题目为《轻量索引压缩研究》与《权限感知检索过滤》。",
    "二、专利成果：发明专利《一种涉密内网语义检索方法》已获受理，申请号 2026XX0001。",
    "三、人员培养：培养硕士在读研究生1名参与本项目研究。",
    "四、经费执行：设备费、材料费按预算执行完毕，执行率约 96%。",
]
CC_FILES = [
    ("申报材料-项目申请书.docx", LX_PARAS),
    ("申报材料-经费预算表.docx", ["经费预算表（测试夹具）", "设备费 75 万元；材料费 1 万元；测试化验费 1 万元；差旅费 3 万元；合计 80 万元。"]),
    ("申报材料-专家推荐信.docx", ["专家推荐信（测试夹具）", "本人推荐该项目申报年度重点科研计划，项目方案扎实，团队具备承担能力。推荐人：李教授"]),
]


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("  <<< " + str(extra)[:240] if not cond else ""))


def call(m, p, b=None, t=None, raw=False, timeout=300):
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


def login(u, p):
    st, r, _ = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def make_docx(paras: list[str]) -> bytes:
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
    bnd = "d123boundary"
    body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n" % (bnd, name)).encode()
            + data + ("\r\n--%s--\r\n" % bnd).encode())
    req = urllib.request.Request(BASE + "/api/files", data=body, method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=" + bnd)
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def wait_task(token, tid, timeout_s=900):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        st, t, _ = call("GET", f"/api/research/tasks/{tid}", t=token)
        if st == 200 and t["status"] in ("done", "failed"):
            return t
        time.sleep(3)
    return {"status": "timeout"}


def main():
    t_sec = login("zhaomin", PWD_SEC)
    st, mx, _ = call("GET", "/api/roleperm/matrix", t=t_sec)
    user_menus = [r_["menu"] for r_ in mx["rows"] if r_["cells"].get("user")]
    # D125 修订：「默认关」是出厂态不是运行态（用户实机已自行开放）——断言改为
    # 产品不变量「矩阵存在 assignable 行」（D104 护栏：运行态配置不硬编码进断言）；
    # 开通按快照差集、结束还原快照，环境态不动。
    row = next((r_ for r_ in mx["rows"] if r_["menu"] == "research"), None)
    check("T0 research 为矩阵可分配行（受控开关落位；开/关随管理员配置）",
          row is not None and row.get("assignable") is True, bool(row))
    target = user_menus if "research" in user_menus else user_menus + ["research"]
    st, r, _ = call("POST", "/api/roleperm/menus",
                    {"role": "user", "menus": target}, t=t_sec)
    assert st == 200, ("菜单开通失败", st, r)
    try:
        _suite(tok := login(USER, PASS))
    finally:
        call("POST", "/api/roleperm/menus", {"role": "user", "menus": user_menus}, t=t_sec)
        print("  [restore] user 菜单已还原")


def _suite(tok):
    # ===== 夹具上传 =====
    lx_doc = upload(tok, "立项申请书-智能检索关键技术.docx", make_docx(LX_PARAS))
    jt_plan = upload(tok, "立项任务书-智能检索.docx", make_docx(JT_PLAN_PARAS))
    jt_final = upload(tok, "结题报告-智能检索.docx", make_docx(JT_FINAL_PARAS))
    cc = [upload(tok, n, make_docx(paras)) for n, paras in CC_FILES]
    check("F1 夹具上传（审查件文字层>100；成册小件只需就位）",
          all(x.get("text_chars", 0) > 100 for x in (lx_doc, jt_plan, jt_final))
          and all(x.get("id") for x in cc),
          [x.get("text_chars") for x in (lx_doc, jt_plan, jt_final, *cc)])

    # ===== 安全断言 =====
    st, r, _ = call("GET", "/api/research/tasks")
    check("S1 未登录 401（预期拒绝）", st == 401, st)
    st, r, _ = call("POST", "/api/research/review", {"kind": "jieti", "main_fid": jt_final["id"]}, t=tok)
    check("S2 结题缺立项书 400 且文案可懂", st == 400 and "立项" in str(r.get("detail", "")), (st, r))
    st, r, _ = call("POST", "/api/research/review", {"kind": "bad", "main_fid": 1}, t=tok)
    check("S3 非法 kind 400", st == 400, (st, r))
    st, r, _ = call("POST", "/api/research/compile", {"title": "单材料", "fids": [cc[0]["id"]]}, t=tok)
    check("S4 成册少于 2 份被拒（422）", st == 422, (st, r))
    st, r, _ = call("POST", "/api/research/review", {"kind": "lixiang", "main_fid": 99999}, t=tok)
    check("S5 不存在的附件 404", st == 404, (st, r))
    st, r, _ = call("POST", "/api/research/review",
                    {"kind": "lixiang", "main_fid": lx_doc["id"], "model": "不存在的模型"}, t=tok)
    check("S6 指定不在名单的模型 400（D125）", st == 400 and "不可用" in str(r.get("detail", "")), (st, r))

    # ===== 立项审查管线（D125：指定 4B 快档模型跑通指定链路） =====
    st, r, _ = call("POST", "/api/research/review",
                    {"kind": "lixiang", "main_fid": lx_doc["id"], "model": "qwen3-4b"}, t=tok)
    check("L1 立项审查建档 200", st == 200 and r.get("id"), (st, r))
    t = wait_task(tok, r["id"])
    check("L2 立项审查完成非失败", t["status"] == "done", t.get("progress"))
    res = t.get("result") or {}
    rows, strong = res.get("rows") or [], not res.get("degraded")
    print(f"    档位：{res.get('model')} degraded={res.get('degraded')} 结论：{res.get('conclusion')}")
    check("L3 五维齐全", [x["dim"] for x in rows] == ["完整性", "合规性", "一致性", "预算合理性", "风险与查重"],
          [x.get("dim") for x in rows])
    check("L4 信息卡提取到项目名", "智能检索" in str((res.get("info") or {}).get("title", "")),
          (res.get("info") or {}).get("title"))
    counts = res.get("counts") or {}
    check("L5 四档统计完整且总数=5",
          all(s in counts for s in ("符合", "基本符合", "需补充", "不符合"))
          and sum(counts.values()) == 5, counts)
    check("L6 结论建议在三类之内", res.get("conclusion") in
          ("同意立项（建议）", "退回补充后受理（建议）", "不予受理（建议）"), res.get("conclusion"))
    check("L10 指定模型生效（全程 qwen3-4b，非降级）",
          res.get("model") == "qwen3-4b" and res.get("degraded") is False,
          (res.get("model"), res.get("degraded")))
    if strong:
        integ = next((x for x in rows if x["dim"] == "完整性"), {})
        budget = next((x for x in rows if x["dim"] == "预算合理性"), {})
        check("L7★ 埋点命中：缺风险分析 → 完整性保守档", integ.get("status") in ("需补充", "不符合"),
              (integ.get("status"), integ.get("findings")))
        check("L8★ 埋点命中：设备费 75/80 畸高 → 预算维度保守档", budget.get("status") in ("需补充", "不符合"),
              (budget.get("status"), budget.get("findings")))
    else:
        print("SKIP  L7/L8 质量断言仅对强档执行（本轮降级运行，跑通=管道可用）")
    st, notifs, _ = call("GET", "/api/notifications", t=tok)
    check("L9 完成站内通知（真实使用不盯页面）",
          any("立项审查完成" in n.get("title", "") for n in (notifs.get("items") or [])),
          [n.get("title") for n in (notifs.get("items") or [])][:5])

    # ===== 意见表导出（审查成功才有意义）=====
    if t["status"] == "done":
        st, r, _ = call("POST", f"/api/research/tasks/{t['id']}/export", t=tok)
        check("E1 意见表建档 200", st == 200 and r.get("job_id"), (st, r))
        data = None
        for _ in range(10):
            time.sleep(1.5)
            st, data, _ = call("GET", f"/api/jobs/{r['job_id']}/artifact", t=tok, raw=True)
            if st == 200:
                break
        check("E2 意见表下载 200（PK 头）", st == 200 and data[:2] == b"PK", st)
        try:
            from docx import Document
            tmp = os.path.join(os.environ.get("TEMP", "/tmp"), "d123_opinion.docx")
            open(tmp, "wb").write(data)
            d = Document(tmp)
            texts = [p.text for p in d.paragraphs] + \
                    [c.text for tb in d.tables for row in tb.rows for c in row.cells]
            check("E3 意见表含总览结构与结论",
                  any("立项审查意见表" in x for x in texts) and
                  any(res.get("conclusion", "")[:4] in x for x in texts) and
                  any("完整性" in x for x in texts), texts[:6])
        except ImportError:
            print("SKIP  E3 python-docx 不可用，仅验字节级")
        st, r2, _ = call("POST", f"/api/research/tasks/{t['id']}/export", t=tok)
        check("E4 导出幂等（复用同一 DocJob）", st == 200 and r2.get("job_id") == r.get("job_id"),
              (r.get("job_id"), r2.get("job_id")))

    # ===== 结题审查管线 =====
    st, r, _ = call("POST", "/api/research/review",
                    {"kind": "jieti", "main_fid": jt_final["id"], "ref_fid": jt_plan["id"]}, t=tok)
    check("J1 结题审查建档 200", st == 200 and r.get("id"), (st, r))
    t2 = wait_task(tok, r["id"], 600)
    check("J2 结题审查完成非失败", t2["status"] == "done", t2.get("progress"))
    res2 = t2.get("result") or {}
    rows2 = res2.get("rows") or []
    print(f"    承诺 {len(rows2)} 条 counts={res2.get('counts')} 结论：{res2.get('conclusion')}")
    check("J3 承诺清单 ≥3 条（夹具 4 条指标）", len(rows2) >= 3, len(rows2))
    check("J4 三档统计完整", all(s in (res2.get("counts") or {})
          for s in ("完成", "部分完成", "未完成")), res2.get("counts"))
    check("J5 维度意见两条（经费执行/材料完整性）",
          {x.get("dim") for x in (res2.get("dims") or [])} >= {"经费执行", "材料完整性"},
          [x.get("dim") for x in (res2.get("dims") or [])])
    check("J6 结论在三类之内", res2.get("conclusion") in
          ("同意结题（建议）", "整改后复审（建议）", "不予通过（建议）"), res2.get("conclusion"))
    if strong:
        unfin = [x for x in rows2 if x["status"] == "未完成"]
        check("J7★ 埋点命中：研究报告/研究生缺口 → 未完成≥1 或 部分完成≥1",
              any(x["status"] in ("未完成", "部分完成") for x in rows2),
              [(x["text"][:30], x["status"]) for x in rows2])
        check("J8★ 有缺口 → 不判「同意结题」", res2.get("conclusion") != "同意结题（建议）",
              res2.get("conclusion"))

    # ===== 申报成册管线 =====
    st, r, _ = call("POST", "/api/research/compile",
                    {"title": "2026年度重点科研计划申报材料", "fids": [x["id"] for x in cc]}, t=tok)
    check("C1 成册建档 200", st == 200 and r.get("id"), (st, r))
    t3 = wait_task(tok, r["id"], 600)
    check("C2 成册完成非失败", t3["status"] == "done", t3.get("progress"))
    res3 = t3.get("result") or {}
    files3 = res3.get("files") or []
    print(f"    成册 {len(files3)} 份 / 类型 {[x.get('type') for x in files3]}")
    check("C3 材料清单 3 份且摘要卡齐全",
          len(files3) == 3 and all(x.get("type") for x in files3), files3)
    check("C4 产物 DocJob 指针存在", bool(res3.get("artifact_job_id")), res3.get("artifact_job_id"))
    if res3.get("artifact_job_id"):
        st, data, _ = call("GET", f"/api/jobs/{res3['artifact_job_id']}/artifact", t=tok, raw=True)
        check("C5 汇编下载 200（PK 头）", st == 200 and data[:2] == b"PK", st)
        try:
            from docx import Document
            tmp = os.path.join(os.environ.get("TEMP", "/tmp"), "d123_book.docx")
            open(tmp, "wb").write(data)
            d = Document(tmp)
            texts = [p.text for p in d.paragraphs]
            tbl = " ".join(c.text for tb in d.tables for row in tb.rows for c in row.cells)
            check("C6 汇编含清单标题、清单表与推荐信全文",
                  "材料清单" in " ".join(texts) and "申报材料-经费预算表" in tbl
                  and "推荐人：李教授" in " ".join(texts),
                  (texts[:5], tbl[:80]))
        except ImportError:
            print("SKIP  C6 python-docx 不可用，仅验字节级")
    # 重名材料拒绝（同名上传两份 → 400）
    dup = upload(tok, "申报材料-项目申请书.docx", make_docx(LX_PARAS))
    st, r, _ = call("POST", "/api/research/compile",
                    {"title": "重名材料测试", "fids": [cc[0]["id"], dup["id"]]}, t=tok)
    check("C7 重名材料 400 且文案可懂", st == 400 and "重名" in str(r.get("detail", "")), (st, r))

    # ===== 任务列表与审计 =====
    st, lst, _ = call("GET", "/api/research/tasks", t=tok)
    check("X1 任务列表含本轮三条",
          st == 200 and {t["id"], t2["id"], t3["id"]} <= {x["id"] for x in lst}, st)
    try:
        from _db import db_conn
        con = db_conn()
        n = con.execute("select count(*) from audit_logs where action='research_lixiang' "
                        "and \"user\"='chateval'").fetchone()[0]
        con.close()
        check("X2 审计已写（research_lixiang 落链）", n >= 1, n)
    except Exception as e:
        print("SKIP  X2 审计直读不可用：", str(e)[:120])

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("research_tasks", owner=USER, since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D123 research: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f_ in FAIL:
            print("  FAIL:", f_)
        sys.exit(1)


if __name__ == "__main__":
    main()
