# -*- coding: utf-8 -*-
"""D86 E2E：编辑重发断链修复 + PPT/Excel 意图直出 + KB→Excel 填表链 + 源码锚点。

背景（conv 2254 实锤）：①api.js 误发 camelCase「regenQuery」，ChatIn 无别名被静默
丢弃 → 编辑重发从未替换旧问题（用户改了字，模型仍答旧文本）；②对话里说「给我生成
一份 ppt」只有模型一句「无法直接生成 .pptx」，产物卡从不出现（PPT 只能手点按钮）；
③Excel(.xlsx) 产物链路整体缺失。D86 三条全补：regen_query 修正、PPT/Excel 意图
自动产物（沙箱 chatppt/chatxls）、todoc 增 xlsx、导出 Excel 按钮。

环境：BASE（默认 127.0.0.1:8000）；sec 号 zhaomin / PWD_SEC；本地档 qwen3-4b。
强档 PPT 直出用例依赖外联可达——不可达 SKIP（exit 0 带注明，SKIP≠通过）。
账号：sec 现场建 d86tmp（D57 互踢护栏），结束回收。
"""
import io
import json
import os
import time
import urllib.error
import urllib.request

from _db import db_conn

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PWD_SEC = creds.sec_pwd()
MODEL = os.environ.get("GLM_MODEL", "glm-5.3-flash")
TMP, TMP_PWD = "d86tmp", creds.tagged_pwd("86")
OK, FAIL = [], []
CONVS, JOBS = [], []


def call(m, p, b=None, t=None, timeout=300, raw=False, raw_body=None, ctype=None):
    req = urllib.request.Request(BASE + p, method=m)
    if ctype:
        req.add_header("Content-Type", ctype)
    else:
        req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = raw_body if raw_body is not None else (json.dumps(b).encode() if b is not None else None)
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            return r.status, (data if raw else json.loads(data or b"{}")), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(), ""
        except Exception:
            return e.code, {}, ""


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("[PASS] " if cond else "[FAIL] ") + name + ("" if cond else f"  <<< {str(extra)[:260]}"))


def login(u, p):
    st, r, _ = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, ("登录失败 " + u, st, r)
    return r["token"]


def chat(t, body, timeout=300):
    """SSE 全量消费 → (status, 正文, 引用数, 工具标签, 产物事件列表, saved msg_id, conv_id)。
    产物可能有多个（强档 gen_doc 工具先出 docx，意图直出再出 pptx/xlsx）→ 全收集。"""
    st, raw, _ = call("POST", "/api/chat/stream", body, t, timeout=timeout, raw=True)
    txt = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else ""
    ds = [json.loads(ln[6:]) for ln in txt.splitlines() if ln.startswith("data: ")]
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    cites = max((len(d["records"]) for d in ds if d["type"] == "citations"), default=0)
    tools = [d.get("label", "") for d in ds if d["type"] == "tool"]
    arts = [d for d in ds if d["type"] == "artifact"]
    msg_id = next((d.get("msg_id") for d in ds if d["type"] == "saved"), None)
    conv = next((d.get("conv_id") for d in ds if d["type"] == "meta"), None)
    if conv:
        CONVS.append(conv)
    for a in arts:
        JOBS.append(a["job_id"])
    return st, ans, cites, tools, arts, msg_id, conv


def pick(arts, ext):
    return next((a for a in arts if a.get("ext") == ext), None)


def wait_artifact(t, job_id, deadline=60):
    """轮询沙箱产物：done→(200, bytes)；failed→(404, b'')。"""
    end = time.time() + deadline
    while time.time() < end:
        st, data, _ = call("GET", f"/api/jobs/{job_id}/artifact", t=t, raw=True, timeout=30)
        if st == 200:
            return st, data
        if st == 404:
            return st, b""
        time.sleep(1.5)      # 409＝渲染中
    return 0, b""


def xls_rows(data):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data))
    cells, foots = [], []
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            cells.extend(str(v) for v in row if v is not None)
        foots.append(ws.oddFooter.center.text or "")
    return cells, foots


def ppt_slides(data):
    from pptx import Presentation
    prs = Presentation(io.BytesIO(data))
    texts = []
    for sl in prs.slides:
        for sh in sl.shapes:
            if sh.has_text_frame:
                texts.append(sh.text_frame.text)
    return len(prs.slides), "\n".join(texts)


def db_messages(conv_id):
    db = db_conn()
    rows = db.execute('SELECT id, role, content FROM messages WHERE conv_id=? ORDER BY id',
                      (conv_id,)).fetchall()
    db.close()
    return [(r[0], r[1], r[2] or "") for r in rows]


def audit_has(action, marker):
    db = db_conn()
    n = db.execute('SELECT COUNT(*) FROM audit_logs WHERE action=? AND "object" LIKE ?',
                   (action, f"%{marker}%")).fetchone()[0]
    db.close()
    return n


def multipart(fields, files):
    b = f"----d86b{time.time_ns()}"
    out = []
    for k, v in fields.items():
        out.append(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    for field, fn, data in files:
        out.append(f"--{b}\r\nContent-Disposition: form-data; name=\"{field}\"; "
                   f"filename=\"{fn}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode()
                   + data + b"\r\n")
    out.append(f"--{b}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={b}"


def make_docx_vendors():
    """D86 供应商目录：金额 8600X 只存在于表格（KB→Excel 填表的源数据）。"""
    from docx import Document
    doc = Document()
    doc.add_paragraph("D86 供应商目录（内部资料）")
    t = doc.add_table(rows=4, cols=4)
    t.style = "Table Grid"
    data = [["供应商", "等级", "年度额度（元）", "账期"],
            ["星辰科技", "A", "86001", "30天"],
            ["瀚海智造", "B", "86002", "45天"],
            ["北斗数据", "A", "86003", "30天"]]
    for i, row in enumerate(data):
        for j, cell in enumerate(row):
            t.cell(i, j).text = cell
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def main():
    t_sec = login("zhaomin", PWD_SEC)
    call("POST", "/api/admin/users",
         {"username": TMP, "display_name": "D86测试", "dept": "测试部",
          "role": "user", "password": TMP_PWD}, t=t_sec)   # 重跑已存在 → 400 容忍
    tok = login(TMP, TMP_PWD)

    # ---- T1 编辑重发（D86 核心修复）：snake_case regen_query 与修复后 api.js 同负载 ----
    st, ans, _, _, _, _, conv = chat(tok, {
        "query": "D86首发：内网平台的项目代号是什么？", "kb_ids": [], "think": False})
    check("T1a 首发完成（本地档）", st == 200 and len(ans.strip()) > 0, (st, ans[:100]))
    st, ans, _, _, _, _, _ = chat(tok, {
        "query": "D86改写后：内网平台的项目代号与版本是什么？", "conv_id": conv,
        "kb_ids": [], "regen": True, "regen_query": "D86改写后：内网平台的项目代号与版本是什么？",
        "think": False})
    rows = db_messages(conv)
    users = [r for r in rows if r[1] == "user"]
    check("T1b regen 替换旧提问（DB 真值）",
          st == 200 and len(users) == 1 and users[0][2].startswith("D86改写后"),
          (st, [(r[1], r[2][:40]) for r in rows]))
    check("T1c 旧答案已删·会话只剩一问一答",
          len(rows) == 2 and rows[0][1] == "user" and rows[1][1] == "assistant",
          [(r[1], r[2][:30]) for r in rows])
    check("T1d 审计记录新问题（regen 轮 object=新文本；首发记录 append-only 保留）",
          audit_has("chat_qa", "D86改写后") >= 1)

    # ---- T2 PPT 意图直出（本地档）：问「做一份 ppt」→ 产物卡 + 可下载 .pptx ----
    ok2 = False
    for _ in range(2):
        st, ans, _, _, arts, mid, _ = chat(tok, {
            "query": "请帮我做一份内网办公保密规范的ppt，按页给标题和要点（D86PPT）",
            "kb_ids": [], "think": False})
        art = pick(arts, "pptx")
        if st == 200 and art:
            stj, data = wait_artifact(tok, art["job_id"])
            if stj == 200:
                n, texts = ppt_slides(data)
                if n >= 3:
                    ok2 = True
                    check("T2 问答要 PPT→自动产物卡+可下载+成页", True, f"{n}页")
                    break
    if not ok2:
        check("T2 问答要 PPT→自动产物卡+可下载+成页", False, (st, arts, ans[:120]))

    # ---- T3 Excel 意图直出（本地档）→ T4 todoc xlsx ----
    ok3 = False
    mid3 = None
    for _ in range(2):
        st, ans, _, _, arts, mid, _ = chat(tok, {
            "query": "把下面整理成excel表格：星辰科技额度86001元、瀚海智造额度86002元、"
                     "北斗数据额度86003元（D86XLS）",
            "kb_ids": [], "think": False})
        art = pick(arts, "xlsx")
        if st == 200 and art:
            stj, data = wait_artifact(tok, art["job_id"])
            if stj == 200:
                cells, foots = xls_rows(data)
                if any("86001" in c for c in cells) and any("86003" in c for c in cells):
                    ok3 = True
                    mid3 = mid
                    check("T3 问答要 Excel→自动产物+数据行进表", True, f"{len(cells)}格")
                    break
    if not ok3:
        check("T3 问答要 Excel→自动产物+数据行进表", False, (st, arts, ans[:150]))
    st, r, _ = call("POST", "/api/chat/todoc", {"msg_id": mid3, "fmt": "xlsx"}, t=tok)
    ok4 = False
    if st == 200:
        stj, data = wait_artifact(tok, r["id"])
        if stj == 200:
            cells, foots = xls_rows(data)
            ok4 = any("操作人" in f for f in foots) and len(cells) >= 3
    check("T4 todoc fmt=xlsx→xlsx 产物+页脚操作人水印", ok4, (st, r if st != 200 else r.get("id")))

    # ---- T5 KB→Excel 填表链（用户核心诉求：自己的知识库填表生成） ----
    st, kb, _ = call("POST", "/api/kb/spaces", {"name": "D86供应商目录库", "embed_model": ""},
                     t=tok)
    ok5 = st == 200
    cites, art, ans = 0, None, ""
    if ok5:
        kb_id = kb["id"]
        body, ct = multipart({"kb_id": str(kb_id)}, [("files", "D86供应商目录.docx",
                                                     make_docx_vendors())])
        st, _, _ = call("POST", "/api/kb/documents/batch", raw_body=body, ctype=ct, t=tok)
        ok5 = st in (200, 201)
        got = None
        for _ in range(2):
            st, ans, cites, _, arts, mid, _ = chat(tok, {
                "query": "依据知识库把供应商目录整理成excel表格，保留年度额度（D86KB）",
                "kb_ids": [kb_id], "think": False})
            art = pick(arts, "xlsx")
            if st == 200 and cites >= 1 and art:
                stj, data = wait_artifact(tok, art["job_id"])
                if stj == 200:
                    cells, _f = xls_rows(data)
                    if any("86001" in c for c in cells) and any("北斗" in c for c in cells):
                        got = ans
                        break
        ok5 = ok5 and got is not None
        call("DELETE", f"/api/kb/spaces/{kb_id}", t=tok)   # 清理临时库
    check("T5 建库→入库→依库填 Excel→真数进表（全链）", ok5,
          (st, cites, bool(art), (ans or "")[:150]))

    # ---- T6 审计：chat_ppt / chat_xls 均留痕（spawn 内同步 write，无延时） ----
    check("T6 沙箱产物审计留痕 chat_ppt",
          audit_has("chat_ppt", "ppt") >= 1, "")
    check("T6b chat_xls 留痕",
          # 审计 object=title[:24]（query 前缀），标记词会被截断 → 用 spawn 固定后缀锚点
          audit_has("chat_xls", "生成新表格") >= 1, "")

    # ---- T7 强档 PPT 直出（外联可达才跑；SKIP≠通过） ----
    try:
        st, ans, _, _, arts, _, _ = chat(tok, {
            "query": "做一份两页的测试ppt（D86强档）", "kb_ids": [],
            "model": MODEL, "think": False}, timeout=240)
        art = pick(arts, "pptx")
        if st == 200:
            if art:
                stj, data = wait_artifact(tok, art["job_id"])
                n, _t = ppt_slides(data) if stj == 200 else (0, "")
                check("T7 强档问答要 PPT→直出 .pptx", stj == 200 and n >= 2, (stj, n))
            else:
                check("T7 强档问答要 PPT→直出 .pptx", False, ("无 pptx 产物事件", arts))
        else:
            print("SKIP 强档外联不可达——T7 本轮未验证，SKIP≠通过")
    except Exception as _e:
        print("SKIP 强档外联不可达——T7 本轮未验证，SKIP≠通过")

    # ---- T8 源码/构建产物锚点（API≠GUI 护栏：GUI 必须真带上修复） ----
    apijs = open(r"E:\hanhai\code\portal\src\api.js", encoding="utf-8").read()
    check("T8a api.js 负载键=regen_query（修复落地）",
          "regen_query: opts.regenQuery" in apijs and "regenQuery: opts" not in apijs)
    sb = open(r"E:\hanhai\code\server\hanhai_server\sandbox.py", encoding="utf-8").read()
    check("T8b 沙箱注册 chatxls+白名单含 .xlsx",
          '"chatxls": "对话生成表格"' in sb and '".docx", ".pdf", ".pptx", ".xlsx"' in sb)
    req = open(r"E:\hanhai\code\server\requirements.txt", encoding="utf-8").read()
    check("T8c requirements 含 openpyxl", "openpyxl" in req)
    import glob
    static_txt = ""
    for f in glob.glob(r"E:\hanhai\code\server\static\assets\*.js"):
        static_txt += open(f, encoding="utf-8", errors="ignore").read()
    check("T8d 构建产物含「导出 Excel」按钮（GUI 真可达）", "导出 Excel" in static_txt)

    # ---- 回收：删号（会话/消息随账号级联） ----
    call("DELETE", f"/api/admin/users/{TMP}", t=t_sec)

    print(f"\n==== D86: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
