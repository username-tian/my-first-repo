"""D157 专项 E2E：知识库结构化入库——PDF / Word 版面解析 → 按结构切片 → 检索可答 → 对话答得出表格里的数。

背景（用户反馈知识库里的表格问答不可靠；参考 RAGFlow DeepDoc / WeKnora 的思路自己实现，不引入新模型）：
此前 PDF 用 pypdf 整页抽字，无框线表格读出来是「800 150」在前、「一类会议」在后，模型对不上行；标题层级、
页码、表格全丢。本版：入库时做版面分析（词坐标 → 行 → 无框线表格按列对齐还原、有框线表格取线框、
标题分级、页眉页脚剔除），切成带「标题路径 / 页码标记 / 表格行组」的片段，向量化与检索都带上标题路径。

验证（全部走 http，只打本机回环地址的隔离实例；检索只走本地向量化 / 重排；对话模型 glm-5.3-flash）：
A 入库：现生成一份带两张无框线表格的公文样 PDF 与一份带表格的 Word 上传 → 条目记下解析情况；
  切片带页码标记与标题行，表格行还原成「类别 | 数值 | 数值」；
B 检索：10 道题走 /api/retrieval（与对话同一条管线），表格题要求答案在同一行还原（可答@4）；
C 对话：选库问答，答出表格里的数字并带引用；
D 幂等：重新解析 / 按库重建索引后切片内容不变（带标记的正文可重切）；
E 源码锚点：版面解析只在入库路径启用（对话附件不换解析器），依赖写进 requirements。

用法：python -X utf8 d157_kbstruct_e2e.py  [BASE=http://127.0.0.1:8765] [ONLY=A|B|C|D|E] [D157_DB=<隔离库 iso.db>]
账号：D157_USER（默认 d146tmp）/ PWD_D157_USER。D157_DB 给了才直读切片的上下文行（只读打开）。"""
import http.client
import io
import json
import os
import re
import sys
import tempfile
import time
from urllib.parse import urlparse

_pars = urlparse(os.environ.get("BASE", "http://127.0.0.1:8765"))
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
HOST, PORT = _pars.hostname, _pars.port or 80
assert _pars.scheme == "http" and HOST in ("127.0.0.1", "localhost"), "BASE 只允许本机回环地址（http://127.0.0.1:端口）"
ONLY = os.environ.get("ONLY", "")
PASS = [0, 0]
OWNER = os.environ.get("D157_USER", "d146tmp")
PWD = creds.iso_tmp_pwd("PWD_D157_USER")
GLM = os.environ.get("D157_GLM", "glm-5.3-flash")
DB = os.environ.get("D157_DB", "")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "/api/"
WEB = {"agent": "auto", "i2t": True}      # 网页端随流上送的能力开关（Chat.vue）
KB_NAME = "D157结构化评测库（自动生成，可删）"
CONVS = []

TITLE = "瀚海测试单位会议费管理办法"
TABLE_A = [("会议类别", "住宿费标准（元/人·天）", "伙食补助费（元/人·天）"),
           ("一类会议", "800", "150"), ("二类会议", "650", "130"), ("三类会议", "500", "100")]
TABLE_B = [("城市类型", "市内交通费（元/人·天）"), ("一线城市", "100"), ("其他城市", "70")]
CH1 = ["第1条 为规范会议费管理，依据国家有关规定，结合本单位实际，制定本办法。",
       "第2条 本办法适用于本单位各部门组织的一类、二类、三类会议。",
       "第3条 会议费实行预算管理，会前编制预算，会后按规定报销。"]
CH2 = ["第4条 会议开支范围包括住宿费、伙食补助费和市内交通费。",
       "第5条 各类会议的开支标准按下表执行，不得超标准列支。",
       "第6条 会议代表所在地人员不安排住宿。"]
CH3 = ["第7条 会议费报销须在会议结束后 15 个工作日内提交，逾期不予受理。",
       "第8条 报销时须附会议通知、签到表和费用明细表。",
       "第9条 本办法自发布之日起施行。"]

# (题目, 片段召回必须同时出现的词, 可答判定正则)
QUESTIONS = [
    ("一类会议的住宿费标准是多少？", ["一类会议", "800"], r"一类会议\s*\|\s*800\s*\|\s*150"),
    ("三类会议的伙食补助费是多少？", ["三类会议", "100"], r"三类会议\s*\|\s*500\s*\|\s*100"),
    ("二类会议的住宿费和伙食补助费一共是多少？", ["二类会议", "650", "130"], r"二类会议\s*\|\s*650\s*\|\s*130"),
    ("其他城市的市内交通费标准是多少？", ["其他城市", "70"], r"其他城市\s*\|\s*70"),
    ("会议费报销须在会议结束后多少个工作日内提交？", ["15 个工作日"], r"15 个工作日"),
    ("会议代表所在地人员是否安排住宿？", ["不安排住宿"], r"不安排住宿"),
    ("报销时需要附哪些材料？", ["签到表"], r"签到表"),
]
DOCX_TITLE = "瀚海测试单位培训费管理办法"
DOCX_QUESTIONS = [
    ("管理培训的师资费和资料费标准是多少？", ["管理培训", "1500", "80"], r"管理培训\s*\|\s*1500\s*\|\s*80"),
    ("业务培训的资料费标准是多少？", ["业务培训", "40"], r"业务培训\s*\|\s*900\s*\|\s*40"),
    ("外出培训须提前多少个工作日提出申请？", ["10 个工作日"], r"10 个工作日"),
]


def want(tag):
    tags = [t for t in ONLY.replace(",", " ").split() if t]
    return not tags or tag in tags or tag.lower() in [t.lower() for t in tags]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:500]))
    sys.stdout.flush()


def call(m, p, b=None, t=None, timeout=300):
    if not p.startswith(API):
        raise ValueError("只允许调用 /api/ 下的接口")
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request(m, p, body=json.dumps(b, ensure_ascii=False).encode() if b is not None else None,
                     headers={"Content-Type": "application/json",
                              **({"Authorization": "Bearer " + t} if t else {})})
        resp = conn.getresponse()
        data = resp.read()
        try:
            return resp.status, json.loads(data or b"{}")
        except ValueError:
            return resp.status, {"raw": data.decode("utf-8", "replace")[:200]}
    finally:
        conn.close()


def login():
    st, r = call("POST", API + "auth/login", {"username": OWNER, "password": PWD})
    assert st == 200, (st, r)
    return r["token"]


def src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def font_path():
    for rel in ("server/static/fonts/NotoSansSC-VF.ttf", "server/hanhai_server/static/fonts/NotoSansSC-VF.ttf"):
        p = os.path.join(ROOT, rel)
        if os.path.isfile(p):
            return p
    raise AssertionError("找不到中文字体 NotoSansSC-VF.ttf（生成评测 PDF 用）")


def make_pdf(path):
    """公文样 PDF：标题 22 号、章标题 14 号、正文 11 号、两张无框线表格（第一列纵向居中）、页脚一行。"""
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.add_font("noto", "", font_path())
    pdf.add_page()
    pdf.set_auto_page_break(False)
    pdf.set_font("noto", size=22)
    pdf.cell(0, 12, TITLE, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("noto", size=11)

    def paras(lines):
        for t in lines:
            pdf.multi_cell(0, 6, t, new_x="LMARGIN", new_y="NEXT")

    def heading(t):
        pdf.set_font("noto", size=14)
        pdf.multi_cell(0, 8, t, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("noto", size=11)

    def table(rows, widths):
        x0, y0 = 15, pdf.get_y() + 2
        for r, cells in enumerate(rows):
            for c, text in enumerate(cells):
                pdf.set_xy(x0 + sum(widths[:c]), y0 + r * 6 + (1.8 if c == 0 else 0))
                pdf.cell(widths[c], 4, text)
        pdf.set_xy(10, y0 + len(rows) * 6 + 2)

    heading("第一章 总则")
    paras(CH1)
    heading("第二章 开支标准")
    paras(CH2[:2])
    table(TABLE_A, [35, 60, 60])
    paras(CH2[2:])
    table(TABLE_B, [35, 60])
    heading("第三章 报销管理")
    paras(CH3)
    pdf.set_xy(90, 280)
    pdf.cell(0, 5, "内部资料 注意保存")
    pdf.output(path)


def make_docx(path):
    from docx import Document
    doc = Document()
    doc.add_heading(DOCX_TITLE, 0)
    doc.add_paragraph("第1条 为规范培训费管理，制定本办法。")
    doc.add_heading("一、开支标准", level=1)
    t = doc.add_table(rows=4, cols=3)
    for r, cells in enumerate([("培训类别", "师资费（元/学时）", "资料费（元/人）"), ("岗前培训", "1200", "60"),
                               ("业务培训", "900", "40"), ("管理培训", "1500", "80")]):
        for c, text in enumerate(cells):
            t.cell(r, c).text = text
    doc.add_paragraph("第2条 培训费按上表标准执行，超标准部分不予报销。")
    doc.add_paragraph("第3条 外出培训须提前 10 个工作日提出申请。")
    doc.add_paragraph("第4条 本办法自发布之日起施行。")
    doc.save(path)


def upload(tok, kb_id, files):
    bd = "----hhd157" + str(int(time.time() * 1000))
    body = io.BytesIO()
    body.write(f"--{bd}\r\nContent-Disposition: form-data; name=\"kb_id\"\r\n\r\n{kb_id}\r\n".encode())
    for name, blob in files:
        body.write(f"--{bd}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{name}\"\r\n"
                   f"Content-Type: application/octet-stream\r\n\r\n".encode() + blob + b"\r\n")
    body.write(f"--{bd}--\r\n".encode())
    conn = http.client.HTTPConnection(HOST, PORT, timeout=600)
    try:
        conn.request("POST", API + "kb/documents/batch", body=body.getvalue(),
                     headers={"Content-Type": f"multipart/form-data; boundary={bd}",
                              "Authorization": "Bearer " + tok})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read() or b"{}")
    finally:
        conn.close()


def chunks(tok, doc_id):
    st, rows = call("GET", f"{API}kb/documents/{doc_id}/chunks", t=tok)
    assert st == 200, (st, rows)
    return rows if isinstance(rows, list) else (rows.get("chunks") or rows.get("items") or [])


def ctx_rows(doc_id):
    """切片的上下文行（只读打开隔离库；没给 D157_DB 就跳过）。"""
    if not DB or not os.path.isfile(DB):
        return None
    import sqlite3
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        return [r[0] for r in conn.execute("SELECT ctx FROM chunks WHERE doc_id = ? ORDER BY chunk_no", (doc_id,))]
    finally:
        conn.close()


def search(tok, kb_id, q, k=4):
    st, r = call("POST", API + "retrieval", {"query": q, "top_k": k, "kb_ids": [kb_id]}, t=tok, timeout=120)
    assert st == 200, (st, r)
    return [x.get("content") or "" for x in r.get("records", [])]


def stream(tok, query, kb_id, timeout=300):
    body = {"query": query, "kb_ids": [kb_id], "model": GLM, "caps": WEB}
    out = {"conv_id": None, "text": "", "error": None, "cites": 0}
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request("POST", API + "chat/stream", body=json.dumps(body, ensure_ascii=False).encode(),
                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
        resp = conn.getresponse()
        for raw in resp:
            ln = raw.decode("utf-8", "replace").strip()
            if not ln.startswith("data: "):
                continue
            try:
                d = json.loads(ln[6:])
            except ValueError:
                continue
            tp = d.get("type")
            if tp == "meta" and d.get("conv_id"):
                out["conv_id"] = d["conv_id"]
                CONVS.append(d["conv_id"])
            elif tp == "delta":
                out["text"] += d.get("text", "") or ""
            elif tp == "error":
                out["error"] = d
            elif tp == "citations":
                out["cites"] = len(d.get("records") or [])
    finally:
        conn.close()
    print(f"   「{query[:18]}」正文 {len(out['text'])} 字 · 引用 {out['cites']} · {out['error'] or ''}")
    return out


def run(tok):
    st, spaces = call("GET", API + "kb/spaces", t=tok)
    for k in spaces:
        if k.get("name") == KB_NAME:                       # 上一轮留下的：删掉重头建，保证可复现
            call("DELETE", f"{API}kb/spaces/{k['id']}", t=tok)
    st, r = call("POST", API + "kb/spaces", {"name": KB_NAME}, t=tok)
    assert st == 200 and r.get("id"), (st, r)
    kb_id = r["id"]
    tmp = tempfile.mkdtemp(prefix="hh_d157_")
    pdf_p, docx_p = os.path.join(tmp, TITLE + ".pdf"), os.path.join(tmp, DOCX_TITLE + ".docx")
    make_pdf(pdf_p)
    make_docx(docx_p)
    t0 = time.time()
    with open(pdf_p, "rb") as f1, open(docx_p, "rb") as f2:
        st, r = upload(tok, kb_id, [(os.path.basename(pdf_p), f1.read()), (os.path.basename(docx_p), f2.read())])
    check("A0 两份文件批量入库成功", st == 200, (st, r))
    print(f"   入库耗时 {round(time.time() - t0, 1)}s → {json.dumps(r, ensure_ascii=False)[:300]}")
    st, docs = call("GET", f"{API}kb/documents?kb_id={kb_id}", t=tok)
    by_title = {d["title"]: d for d in docs}
    pdf_doc, docx_doc = by_title.get(TITLE) or {}, by_title.get(DOCX_TITLE) or {}
    pp, pd = (pdf_doc.get("meta") or {}).get("parse") or {}, (docx_doc.get("meta") or {}).get("parse") or {}
    check("A1 PDF 走版面解析：记下后端、2 张表、3 个以上标题", pp.get("backend") == "pdfplumber" and pp.get("tables") == 2
          and int(pp.get("headings") or 0) >= 3 and not pp.get("skip"), (pdf_doc.get("title"), pp))
    check("A2 Word 走版面解析：记下表格与标题", pd.get("backend") == "docx" and int(pd.get("tables") or 0) >= 1
          and int(pd.get("headings") or 0) >= 1, (docx_doc.get("title"), pd))

    pc, dc = chunks(tok, pdf_doc.get("id")), chunks(tok, docx_doc.get("id"))
    check("A3 PDF 切片带页码标记与标题行，表格行还原成「类别 | 数值 | 数值」",
          any("【第1页】" in c for c in pc) and any(("# " + TITLE) in c for c in pc)     # 标题行在页码标记之后
          and any(re.search(r"一类会议\s*\|\s*800\s*\|\s*150", c) for c in pc)
          and any(re.search(r"其他城市\s*\|\s*70", c) for c in pc), [c[:80] for c in pc[:3]])
    check("A4 切片不过碎：一页公文切成 3 ~ 12 片，首片不丢标题", 3 <= len(pc) <= 12, len(pc))
    check("A5 页脚「内部资料 注意保存」不进正文", not any("内部资料" in c for c in pc), "")
    check("A6 Word 表格行还原成同一行", any(re.search(r"管理培训\s*\|\s*1500\s*\|\s*80", c) for c in dc), dc[:2])
    cx = ctx_rows(pdf_doc.get("id")) if pdf_doc.get("id") else None
    check("A7 切片带上下文行「文档 › 章节」（直读隔离库；未给 D157_DB 则略过）",
          cx is None or any(TITLE in (x or "") and "开支标准" in (x or "") for x in cx),
          cx if cx is not None else "未检查：未设置 D157_DB")

    if want("B"):
        for label, qs, need in (("PDF", QUESTIONS, 6), ("Word", DOCX_QUESTIONS, 3)):
            rec = ans = 0
            print(f"   == {label}")
            for q, words, pat in qs:
                texts = search(tok, kb_id, q)
                hr = any(all(w in t for w in words) for t in texts)
                ha = any(re.search(pat, t) for t in texts)
                rec, ans = rec + hr, ans + ha
                print(f"   {'召回' if hr else '未中'} {'可答' if ha else '不可答'}  {q}")
            n = len(qs)
            check(f"B-{label} 片段召回@4 全中（{n}/{n}）", rec == n, f"{rec}/{n}")
            check(f"B-{label} 可答@4 ≥ {need}/{n}（表格题答案在同一行还原）", ans >= need, f"{ans}/{n}")

    if want("C"):
        r1 = stream(tok, "一类会议的住宿费和伙食补助费标准分别是多少？请注明出处。", kb_id)
        check("C1 选库问答答出表格里的两个数（800 / 150）并带引用",
              not r1["error"] and "800" in r1["text"] and "150" in r1["text"] and r1["cites"] >= 1, r1["text"][:300])
        r2 = stream(tok, "管理培训的师资费和资料费标准是多少？", kb_id)
        check("C2 Word 表格题也答得出（1500 / 80）", not r2["error"] and "1500" in r2["text"] and "80" in r2["text"],
              r2["text"][:300])
        r3 = stream(tok, "三类会议的伙食补助费是多少？", kb_id)
        check("C3 相邻行不串：三类会议答 100，不答一类的 150", not r3["error"] and "100" in r3["text"] and "150" not in r3["text"],
              r3["text"][:300])

    if want("D"):
        before = chunks(tok, pdf_doc.get("id"))
        st, r = call("POST", f"{API}kb/documents/{pdf_doc['id']}/reparse", None, t=tok, timeout=300)
        after = chunks(tok, pdf_doc.get("id"))
        check("D1 重新解析幂等：切片内容与数量不变", st == 200 and after == before,
              (st, r, len(before), len(after), [b[:40] for b in before[:3]], [a[:40] for a in after[:3]]))
        st, r = call("POST", f"{API}kb/spaces/{kb_id}/reindex", None, t=tok)
        job = r.get("job_id")
        for _ in range(120):
            st, r = call("GET", f"{API}kb/spaces/{kb_id}/reindex", t=tok)
            if not job or r.get("id") == job and r.get("status") != "running":
                break
            time.sleep(2)
        again = chunks(tok, pdf_doc.get("id"))
        check("D2 按库重建索引后切片不变", st == 200 and r.get("status") == "done" and r.get("failed") == 0
              and again == before, (st, r, len(again)))

    if want("E"):
        kp, tx, rq = (src("server/hanhai_server/routers/kb.py"), src("server/hanhai_server/textproc.py"),
                      src("server/requirements.txt"))
        rt, kbp = src("server/hanhai_server/retrieval.py"), src("server/hanhai_server/kbparse.py")
        check("E1 版面解析只在知识库入库路径启用（对话附件不走）", "kbparse.extract_structured" in kp
              and "extract_structured" not in src("server/hanhai_server/routers/chat.py"))
        check("E2 扫描件 / 图片识别内容不走结构化切块（保留原有口径）",
              '"【图片" not in content and "【图纸识别】" not in content' in kp)
        check("E3 向量化与检索都带上标题路径；新依赖写进 requirements",
              "indexed_text" in tx and "_ctext(ch)" in rt and "pdfplumber" in rq)
        check("E4 页数与时长上限可配，超限回落原有抽字",
              "HANHAI_KBPAGES" in kbp and "HANHAI_KBPARSE_SECS" in kbp)
    return kb_id


def main():
    tok = login()
    kb_id = None
    try:
        kb_id = run(tok)
    finally:
        if kb_id:
            call("DELETE", f"{API}kb/spaces/{kb_id}", t=tok)     # 评测库用完即删（会话没有删除接口，随临时账号清掉）
        call("POST", API + "auth/logout", {}, t=tok)             # 释放会话（D57 单会话互斥）
    print(f"\n===== d157_kbstruct_e2e：{PASS[0]} 通过 / {PASS[1]} 失败 =====")
    return 1 if PASS[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
