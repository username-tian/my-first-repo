# -*- coding: utf-8 -*-
"""D123 真实场景模拟：科研/标书/代码工坊三模块按"真实用户会怎么用"走一遍。

覆盖 E2E 断言之外的旅程与边缘：
- 科研：扫描件（空文字层）审查 → 失败文案可懂；成册收 txt 材料。
- 标书：空文字层 → 失败 + 新增的失败站内通知（D123 修复项）。
- 代码工坊：文件删除 / 项目删除（D123 新增能力）+ 穿越/不存在负向 + 审计。
- 大屏：failed_jobs 全任务域合并（D123 修复项）——科研+标书失败都应出现在下钻明细。
- 生成：引擎离线态的负向文案（真实部署冷启动会遇到）。
账号：chateval（D57 护栏）；菜单 sec 快照-开-测-还原（d87 范式）。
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
MENUS = ["research", "bid", "codelab"]      # 本轮三模块


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("  <<< " + str(extra)[:240] if not cond else ""))


def call(m, p, b=None, t=None, timeout=120):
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
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def login(u, p):
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def make_docx(paras):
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


EMPTY_DOCX = make_docx([])        # 模拟扫描件：结构合法但零文字层


def upload_raw(token, name, data):
    bnd = "d123wb"
    body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n" % (bnd, name)).encode()
            + data + ("\r\n--%s--\r\n" % bnd).encode())
    req = urllib.request.Request(BASE + "/api/files", data=body, method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=" + bnd)
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def upload_zip(token, filename, payload):
    bnd = "d123zb"
    body = (f'--{bnd}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: application/zip\r\n\r\n').encode() + payload \
           + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/codelab/import", method="POST", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={bnd}")
    req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, {}


def wait_task(kind, token, tid, timeout_s=420):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        st, t = call("GET", f"/api/{kind}/tasks/{tid}", t=token)
        if st == 200 and t["status"] in ("done", "failed"):
            return t
        time.sleep(3)
    return {"status": "timeout"}


def main():
    t_sec = login("zhaomin", PWD_SEC)
    st, mx = call("GET", "/api/roleperm/matrix", t=t_sec)
    user_menus = [r_["menu"] for r_ in mx["rows"] if r_["cells"].get("user")]
    # D125 修订：出厂默认关 ≠ 运行态（用户实机已自行开放）——断言产品不变量
    # 「三模块均为可分配行」，开通按快照差集、结束还原快照（D104 护栏）。
    rows = {r_["menu"]: r_ for r_ in mx["rows"]}
    check("T0 三模块均为矩阵可分配行（受控开关落位；开/关随管理员配置）",
          all(rows.get(m, {}).get("assignable") is True for m in MENUS),
          {m: rows.get(m, {}).get("assignable") for m in MENUS})
    add = [m for m in MENUS if m not in user_menus]
    st, r = call("POST", "/api/roleperm/menus",
                 {"role": "user", "menus": user_menus + add}, t=t_sec)
    assert st == 200, ("菜单开通失败", st, r)
    try:
        _suite(tok := login(USER, PASS), t_sec)
    finally:
        call("POST", "/api/roleperm/menus", {"role": "user", "menus": user_menus}, t=t_sec)
        print("  [restore] user 菜单已还原")


def _suite(tok, t_sec):
    # ===== A 科研：扫描件失败文案 + txt 成册 =====
    scan = upload_raw(tok, "扫描件-立项申请书.docx", EMPTY_DOCX)
    st, r = call("POST", "/api/research/review", {"kind": "lixiang", "main_fid": scan["id"]}, t=tok)
    check("A1 扫描件立项审查建档", st == 200 and r.get("id"), (st, r))
    t = wait_task("research", tok, r["id"])
    check("A2 扫描件失败且文案讲清（文字层过少）",
          t["status"] == "failed" and "文字层" in (t.get("progress") or ""),
          t.get("progress"))
    txt = upload_raw(tok, "申报材料-情况说明.txt", "情况说明：本项目前期已完成预研论证，材料齐备。".encode("utf-8"))
    cc1 = upload_raw(tok, "申报材料-主报告.docx",
                     make_docx(["主报告（测试夹具）", "本项目按计划完成全部研究内容，达到考核指标。"] * 3))
    st, r = call("POST", "/api/research/compile",
                 {"title": "混合格式成册", "fids": [cc1["id"], txt["id"]]}, t=tok)
    check("A3 混合格式（docx+txt）成册建档", st == 200 and r.get("id"), (st, r))
    t3 = wait_task("research", tok, r["id"], 420)
    check("A4 混合格式成册完成", t3["status"] == "done", t3.get("progress"))

    # ===== B 标书：失败通知（D123 修复项）=====
    f1 = upload_raw(tok, "招标-扫描件.docx", EMPTY_DOCX)
    f2 = upload_raw(tok, "投标-扫描件.docx", EMPTY_DOCX)
    st, r = call("POST", "/api/bid/review", {"tender_fid": f1["id"], "bid_fid": f2["id"]}, t=tok)
    check("B1 扫描件标书审查建档", st == 200 and r.get("id"), (st, r))
    tb = wait_task("bid", tok, r["id"], 240)
    check("B2 扫描件标书审查失败且文案可懂",
          tb["status"] == "failed" and "文字层" in (tb.get("progress") or ""), tb.get("progress"))
    st, notifs = call("GET", "/api/notifications", t=tok)
    titles = [n.get("title", "") for n in (notifs.get("items") or [])]
    check("B3 标书失败站内通知（D123 修复）", any("标书审查失败" in x for x in titles), titles[:6])
    check("A5 科研失败也应有站内通知", any("科研立项审查失败" in x for x in titles), titles[:6])

    # ===== C 代码工坊：删除能力（D123 新增）=====
    call("POST", "/api/codelab/save", {"name": "d123_tmp/one.py", "content": "print(1)\n"}, t=tok)
    call("POST", "/api/codelab/save", {"name": "d123_tmp/two.py", "content": "print(2)\n"}, t=tok)
    st, r = call("DELETE", "/api/codelab/file?name=d123_tmp/one.py", t=tok)
    check("C1 删除单个文件", st == 200, (st, r))
    st, fl = call("GET", "/api/codelab/files", t=tok)
    names = {f["name"] for f in fl}
    check("C2 删除后文件树更新（one 没了 two 还在）",
          "d123_tmp/one.py" not in names and "d123_tmp/two.py" in names, sorted(names)[:6])
    st, r = call("DELETE", "/api/codelab/file?name=d123_tmp/one.py", t=tok)
    check("C3 重复删除 404", st == 404, (st, r))
    st, r = call("DELETE", "/api/codelab/file?name=../x.py", t=tok)
    check("C4 删除穿越路径 400", st == 400, (st, r))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("d123proj/main.py", "print('proj')\n")
        z.writestr("d123proj/util.py", "x = 1\n")
    st, r = upload_zip(tok, "d123proj.zip", buf.getvalue())
    check("C5 项目导入", st == 200 and r.get("project", "").startswith("d123proj"), (st, r))
    st, r = call("DELETE", "/api/codelab/project?name=d123proj", t=tok)
    check("C6 整项目删除（回报文件数）", st == 200 and r.get("files") == 2, (st, r))
    st, fl = call("GET", "/api/codelab/files", t=tok)
    names = {f["name"] for f in fl}
    check("C7 项目删除后文件树无残留",
          not any(n.startswith("d123proj") for n in names), sorted(names)[:6])
    st, r = call("DELETE", "/api/codelab/project?name=d123_tmp/..", t=tok)
    check("C8 项目名路径注入 400", st == 400, (st, r))
    call("DELETE", "/api/codelab/file?name=d123_tmp/two.py", t=tok)   # 清理

    # ===== D 大屏：failed_jobs 全任务域（D123 修复项）=====
    # metrics 是治理面（D17 仅管理账号）——用 sec 侧会话取数，普通账号 403 另行断言
    st, m = call("GET", "/api/screen/metrics", t=t_sec)
    st_u, m_u = call("GET", "/api/screen/metrics", t=tok)
    check("D0 大屏治理面：普通账号 403（预期拒绝）", st_u == 403, (st_u, m_u))
    fj = m.get("failed_jobs") or []
    kinds = {x.get("kind") for x in fj}
    check("D1 失败下钻含科研与标书任务（全任务域合并）",
          "立项审查" in kinds and "标书审查" in kinds, sorted(kinds))
    check("D2 失败明细只含元数据四字段（分保口径）",
          all(set(x.keys()) == {"id", "kind", "name", "user", "ts"} for x in fj),
          [sorted(x.keys()) for x in fj[:3]])
    check("D3 jobs_fail KPI 与明细非零一致",
          (m.get("kpis") or {}).get("jobs_fail", 0) >= 2 and len(fj) >= 2,
          ((m.get("kpis") or {}).get("jobs_fail"), len(fj)))

    # ===== E 生成：引擎离线负向（真实部署冷启动）=====
    st, r = call("GET", "/api/llm/models?type=image_gen", t=tok)
    models = (r.get("models") or []) if st == 200 else []
    st, r = call("POST", "/api/gen/t2i", {"prompt": "测试：内网机房一角", "size": "512x512"}, t=tok)
    if not models:
        # 引擎离线：菜单未开 → 403；已开 → 400「未注册可用端点」——两者都是明确拒绝
        check("E1 引擎离线时提交被明确拒绝（不进假队列）",
              st in (400, 403, 422, 503) and str(r.get("detail", "")), (st, r))
    else:
        print(f"SKIP  E1 图像引擎在线（{len(models)} 个端点），离线负向不适用")

    # ===== F 审计直读（删除动作落链）=====
    try:
        from _db import db_conn
        con = db_conn()
        n = con.execute("select count(*) from audit_logs where action='codelab_delete' "
                        "and \"user\"='chateval'").fetchone()[0]
        con.close()
        check("F1 删除动作已写审计", n >= 3, n)
    except Exception as e:
        print("SKIP  F1 审计直读不可用：", str(e)[:120])

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="chateval", since=_CU_T0)
        _cu.register("files", owner="chateval", since=_CU_T0)
        _cu.register("research_tasks", owner="chateval", since=_CU_T0)
        _cu.register("bid_tasks", owner="chateval", since=_CU_T0)
        _cu.register("gen_jobs", owner="chateval", since=_CU_T0)
        _cu.register("codelab", owner="chateval", name="d123_tmp")
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D123 realworld: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f_ in FAIL:
            print("  FAIL:", f_)
        sys.exit(1)


if __name__ == "__main__":
    main()
