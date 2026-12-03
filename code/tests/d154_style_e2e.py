"""D154 专项 E2E：对话里改格式（用户反馈「改了很多次格式还是没改；要内置能改文件的工具，离线可用」）。

验证（全部走 http，产物下载回来用 python-docx / python-pptx / openpyxl 看文件里的真实格式）：
A 平台出的 PPT：追问「换成炫彩科技」「加个淡入动画」「标题改成金色」「换成科技蓝」都不调模型（秒回）、
  产物是可下载的文件、文字一字不动、配色 / 动效 / 字色真落到文件；同一套包再说一次只说明不出产物；
  本地模型档同样秒回（改格式不依赖模型）；
B 上传的 Word：「字体换成仿宋，行距改成28磅，加页码」→ 字体 / 行距 / 页码真改了；「换成商务深蓝」整包套用；
  之后「把北京改成上海」仍是原地文字替换（两条直通互不影响）；转出 PDF 后提格式要求 → 如实拒绝；
C 上传的 Excel：「加边框，冻结表头」；D 上传的 PPT：「标题改成金色，改成16:9」；
E 强档模型路径（说得不那么标准的格式要求）：模型调用 apply_style 在文件上改、不重新出稿；
F 和内容修改混在一起说的格式项：产物卡如实说明没应用。

用法：python -X utf8 d154_style_e2e.py  [BASE=http://127.0.0.1:8000] [ONLY=A|B|C|D|E]
只打本机回环地址（BASE 的主机必须是 127.0.0.1 / localhost）——这是测试脚本，不对外发请求。
账号：D154_USER（默认 d146tmp）/ PWD_D154_USER；模型用实例的默认对话模型（测试一律 glm-5.3-flash）。"""
import http.client
import io
import json
import os
import re
import sys
import tempfile
import time
import uuid
from urllib.parse import urlparse

_pars = urlparse(os.environ.get("BASE", "http://127.0.0.1:8000"))
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
HOST, PORT = _pars.hostname, _pars.port or 80
assert _pars.scheme == "http" and HOST in ("127.0.0.1", "localhost"), "BASE 只允许本机回环地址（http://127.0.0.1:端口）"
ONLY = os.environ.get("ONLY", "")
PASS = [0, 0]
OWNER = os.environ.get("D154_USER", "d146tmp")
PWD = creds.iso_tmp_pwd("PWD_D154_USER")
LOCAL_MODEL = os.environ.get("D154_LOCAL_MODEL", "qwen3-4b")
API = "/api/"


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:400]))
    sys.stdout.flush()


def send(method, path, body=None, tok=None, ctype="application/json", timeout=90):
    """本机实例上的一次请求；path 只认 /api/ 下的接口。返回 (状态码, 响应字节)。"""
    if not path.startswith(API):
        raise ValueError("只允许调用 /api/ 下的接口")
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers={"Content-Type": ctype,
                                                       **({"Authorization": "Bearer " + tok} if tok else {})})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, data
    finally:
        conn.close()


def call(m, p, b=None, t=None, timeout=90, raw=False, ctype="application/json"):
    st, data = send(m, p, json.dumps(b).encode() if b is not None else None, t, ctype=ctype, timeout=timeout)
    if raw:
        return st, data
    try:
        return st, json.loads(data or b"{}")
    except ValueError:
        return st, data[:200]


def login():
    st, r = call("POST", API + "auth/login", {"username": OWNER, "password": PWD})
    assert st == 200, (st, r)
    return r["token"]


def stream(tok, query, conv_id=None, extra=None, timeout=420):
    """发一轮，收齐事件；返回 {conv_id, artifact, text, error, tools, secs, model}。"""
    body = {"query": query, "kb_ids": [], "think": False}
    if conv_id:
        body["conv_id"] = conv_id
    body.update(extra or {})
    out = {"conv_id": conv_id, "artifact": None, "text": "", "error": None, "tools": [], "secs": 0.0, "model": "",
           "t_tool": None}
    t0 = time.time()
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request("POST", API + "chat/stream", body=json.dumps(body).encode(),
                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
        resp = conn.getresponse()
        while True:
            ln = resp.readline()
            if not ln:
                break
            ln = ln.decode("utf-8", "replace").strip()
            if not ln.startswith("data: "):
                continue
            try:
                d = json.loads(ln[6:])
            except ValueError:
                continue
            tp = d.get("type")
            if tp == "meta":
                out["conv_id"] = d.get("conv_id")
            elif tp == "artifact":
                out["artifact"] = d
            elif tp == "delta":
                out["text"] += d.get("text", "") or ""
            elif tp == "tool":
                out["t_tool"] = out["t_tool"] or round(time.time() - t0, 1)
                out["tools"].append(d.get("label", ""))
            elif tp == "error":
                out["error"] = d
            elif tp == "stats" and d.get("model"):
                out["model"] = d["model"]
    finally:
        conn.close()
    out["secs"] = round(time.time() - t0, 1)
    print(f"   [{query[:16]}] 首个工具事件 {out['t_tool']}s · 总 {out['secs']}s")
    return out


def upload(tok, path, name):
    bnd = "----hh" + uuid.uuid4().hex
    with open(path, "rb") as f:
        payload = f.read()
    body = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n").encode() + payload + f"\r\n--{bnd}--\r\n".encode()
    st, data = send("POST", API + "files", body, tok, ctype=f"multipart/form-data; boundary={bnd}")
    r = json.loads(data or b"{}")
    assert st == 200, (st, r)
    return r["id"] if isinstance(r, dict) and "id" in r else r


def job_bytes(tok, jid, tries=120):
    for _ in range(tries):
        st, blob = call("GET", f"{API}jobs/{jid}/artifact", t=tok, raw=True)
        if st == 200:
            return blob
        if st != 409:
            raise AssertionError(f"artifact {jid} → {st} {blob[:120]}")
        time.sleep(1.5)
    raise AssertionError(f"artifact {jid} 一直 409")


def file_bytes(tok, fid):
    st, blob = call("GET", f"{API}files/{fid}", t=tok, raw=True)
    assert st == 200, (st, blob[:120])
    return blob


def pptx_facts(blob):
    """幻灯片 XML 里出现的 6 位色值、是否有切换动效、页面比例、各页文字。"""
    import zipfile

    from pptx import Presentation

    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        xml = "".join(z.read(n).decode("utf-8") for n in sorted(z.namelist()) if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
    prs = Presentation(io.BytesIO(blob))
    texts = [[sh.text_frame.text for sh in sl.shapes if sh.has_text_frame] for sl in prs.slides]
    return {"colors": set(re.findall(r'<a:srgbClr val="([0-9A-F]{6})"', xml)), "transition": "<p:transition" in xml,
            "size": (prs.slide_width, prs.slide_height), "texts": texts}


def ppt_runs(blob):
    """每个文字 run 的 (字号, 字色, 文字)；字号 / 字色没设的用 None。"""
    from pptx import Presentation
    out = []
    for sl in Presentation(io.BytesIO(blob)).slides:
        for sh in sl.shapes:
            if not sh.has_text_frame:
                continue
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    if r.text.strip():
                        c = r.font.color
                        out.append((r.font.size.pt if r.font.size else None, str(c.rgb) if c.type is not None else None,
                                    r.text.strip()))
    return out


def docx_facts(blob):
    from docx import Document
    from docx.oxml.ns import qn
    d = Document(io.BytesIO(blob))

    def ea(run):
        rpr = run._element.rPr
        rf = rpr.find(qn("w:rFonts")) if rpr is not None else None
        return rf.get(qn("w:eastAsia")) if rf is not None else None
    body = next(p for p in d.paragraphs if p.text.startswith("为做好"))
    pf = body.paragraph_format
    return {"font": ea(body.runs[0]), "line": (str(pf.line_spacing_rule), pf.line_spacing.pt if pf.line_spacing else None),
            "page": "PAGE" in d.sections[0].footer._element.xml, "text": [p.text for p in d.paragraphs]}


def make_docx(d):
    from docx import Document
    doc = Document()
    doc.add_paragraph("关于加强安全生产工作的通知")
    doc.add_paragraph("各部门、各单位：")
    doc.add_paragraph("为做好安全生产工作，现将有关事项通知如下，请北京各单位遵照执行。")
    p = os.path.join(d, "通知.docx")
    doc.save(p)
    return p


def make_xlsx(d):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["单位", "预算（万元）", "备注"])
    ws.append(["综合科", 120, "含设备"])
    ws.append(["财务科", 80.5, ""])
    p = os.path.join(d, "预算.xlsx")
    wb.save(p)
    return p


def make_pptx(d):
    from pptx import Presentation
    prs = Presentation()
    sl = prs.slides.add_slide(prs.slide_layouts[0])
    sl.shapes.title.text_frame.text = "人工智能发展历程"
    sl.placeholders[1].text_frame.text = "从符号推理到通用智能"
    p = os.path.join(d, "演示.pptx")
    prs.save(p)
    return p


def _want(only):
    # ONLY=B 或 ONLY=B,D（逗号 / 空格分隔，大小写不限）；不设则全跑
    return not ONLY or only in [x for x in re.split(r"[,\s]+", ONLY.upper()) if x]


def _fid(up):
    return up if isinstance(up, int) else up.get("file", {}).get("id") or up.get("id")


def seg_a(tok, tmp):
    print("== A 平台出的 PPT：换版式 / 动效 / 字色，不调模型 ==")
    r1 = stream(tok, "做一份关于设备测试流程的培训PPT")
    a1 = r1["artifact"] or {}
    check("A0 出 PPT：有产物任务", a1.get("job_id") and a1.get("ext") == "pptx", r1["error"] or a1 or r1["text"][:80])
    if not a1.get("job_id"):
        return None
    check("A0 用的模型是 glm-5.3-flash", r1["model"] == "glm-5.3-flash", r1["model"])
    orig = pptx_facts(job_bytes(tok, a1["job_id"]))
    conv = r1["conv_id"]
    style1 = a1.get("style", "")
    print("   原稿版式 =", style1, "| 颜色 =", sorted(orig["colors"]), "| 页数 =", len(orig["texts"]))

    r2 = stream(tok, "换成炫彩科技", conv)
    a2 = r2["artifact"] or {}
    check("A1 「换成炫彩科技」→ 文件型产物 + 版式 tech-dark", a2.get("file_id") and a2.get("style") == "tech-dark", a2 or r2["text"][:80])
    check("A1 不调模型（秒回）", r2["secs"] < 20 and r2["model"] == "", (r2["secs"], r2["model"]))
    check("A1 工具事件写明套用的版式", any("套用版式" in x for x in r2["tools"]), r2["tools"])
    if a2.get("file_id"):
        d2 = pptx_facts(file_bytes(tok, a2["file_id"]))
        check("A1 文件里是深色底 + 霓虹青", "0B1020" in d2["colors"] and "00C2FF" in d2["colors"], sorted(d2["colors"]))
        check("A1 旧配色不剩", not ({"F5F8FC", "1F5AA8", "5A6B7B"} & d2["colors"]) if style1 == "tech-blue" else True,
              sorted(d2["colors"]))
        check("A1 文字一字不动", d2["texts"] == orig["texts"])
        check("A1 回复说明换了版式、内容没动", "炫彩科技" in r2["text"] and "没动" in r2["text"], r2["text"][:120])

    r3 = stream(tok, "加个淡入动画", conv)
    a3 = r3["artifact"] or {}
    check("A2 「加个淡入动画」→ 文件型产物", bool(a3.get("file_id")) and r3["model"] == "", a3 or r3["text"][:80])
    if a3.get("file_id"):
        d3 = pptx_facts(file_bytes(tok, a3["file_id"]))
        check("A2 每页都有淡入切换", d3["transition"], "无 transition")
        check("A2 版式仍是炫彩科技、文字不动", a3.get("style") == "tech-dark" and d3["texts"] == orig["texts"], a3.get("style"))

    r4 = stream(tok, "标题改成金色", conv)
    a4 = r4["artifact"] or {}
    check("A3 「标题改成金色」→ 文件型产物", bool(a4.get("file_id")) and r4["model"] == "", a4 or r4["text"][:80])
    if a4.get("file_id"):
        check("A3 文件里有金色标题", "BF9000" in pptx_facts(file_bytes(tok, a4["file_id"]))["colors"])

    r5 = stream(tok, "换成科技蓝", conv)
    a5 = r5["artifact"] or {}
    check("A4 「换成科技蓝」→ 文件型产物 + tech-blue", a5.get("file_id") and a5.get("style") == "tech-blue", a5 or r5["text"][:80])
    if a5.get("file_id"):
        d5 = pptx_facts(file_bytes(tok, a5["file_id"]))
        check("A4 文件里是浅底 + 蓝", "F5F8FC" in d5["colors"] and "1F5AA8" in d5["colors"] and "0B1020" not in d5["colors"],
              sorted(d5["colors"]))
        check("A4 点名改过的金色标题保留", "BF9000" in d5["colors"], sorted(d5["colors"]))
        check("A4 动效保留、文字不动", d5["transition"] and d5["texts"] == orig["texts"])

    r6 = stream(tok, "换成科技蓝", conv)
    check("A5 同一套包再说一次：只说明、不出产物", not r6["artifact"] and "现在就是《科技蓝》版式" in r6["text"],
          (r6["artifact"], r6["text"][:80]))

    r7 = stream(tok, "换成商务深蓝", conv, {"model": LOCAL_MODEL, "caps": {"agent": False}})
    a7 = r7["artifact"] or {}
    check(f"A6 本地模型档（{LOCAL_MODEL}）同样不调模型",
          a7.get("style") == "business-navy" and r7["model"] == "" and r7["secs"] < 20, (a7, r7["model"], r7["secs"]))

    r8 = stream(tok, "标题再大一点", conv)
    a8 = r8["artifact"] or {}
    check("A8 「标题再大一点」→ 相对字号直通（不调模型）", bool(a8.get("file_id")) and r8["model"] == "" and r8["secs"] < 20,
          (a8, r8["model"], r8["secs"]))
    if a8.get("file_id"):
        runs = ppt_runs(file_bytes(tok, a8["file_id"]))
        check("A8 内容页标题 26 → 30 磅、封面标题 40 → 46 磅，其余字号不变",
              sorted({s for s, _, _ in runs if s and s >= 26}) == [30, 46]
              and sorted({s for s, _, _ in runs if s and s < 26}) == sorted({s for s, _, _ in ppt_runs(job_bytes(tok, a1["job_id"]))
                                                                           if s and s < 26}),
              sorted({s for s, _, _ in runs if s}))
        check("A8 回复 / 产物卡写明实际改成了多少", "标题字号 26 → 30 磅" in r8["text"] + (a8.get("note") or ""), r8["text"][:120])

    r9 = stream(tok, "配色改成金色", conv)
    a9 = r9["artifact"] or {}
    runs9 = ppt_runs(file_bytes(tok, a9["file_id"])) if a9.get("file_id") else []
    runs8 = ppt_runs(file_bytes(tok, a8["file_id"])) if a8.get("file_id") else []
    marks = [(c, t) for _, c, t in runs9 if t in ("•", "▪", "▍")]
    titles = {c for s, c, _ in runs9 if s and s >= 30}
    titles0 = {c for s, c, _ in runs8 if s and s >= 30}
    check("A9 「配色改成金色」→ 强调色（项目符号）金色，没点的标题色不动",
          bool(marks) and {c for c, _ in marks} == {"BF9000"} and titles == titles0 and "BF9000" in titles0
          and a9.get("style") == "business-navy" and r9["model"] == "", (a9, marks, titles0, titles))
    # （标题在 A3 被点名改成了金色，换包、放大都保留着；这里只点强调色，标题保持金色）

    _st, hs = call("GET", f"{API}chat/history/{conv}", t=tok)
    metas = [m.get("meta") or {} for m in (hs.get("messages") or []) if m.get("role") == "assistant"]
    f = next((m for m in metas if m.get("artifact_file_id") == a2.get("file_id")), {})
    check("A7 历史 meta：文件型产物带版式 / 水印 / 工具留痕",
          f.get("artifact_src") == "file" and f.get("artifact_style") == "tech-dark" and "apply_style" in (f.get("tools") or []), f)
    return conv


def seg_b(tok, tmp):
    print("== B 上传的 Word ==")
    fid = _fid(upload(tok, make_docx(tmp), "通知.docx"))
    r1 = stream(tok, "字体换成仿宋，行距改成28磅，加页码", None, {"file_id": fid})
    a1 = r1["artifact"] or {}
    check("B1 「字体换成仿宋，行距改成28磅，加页码」→ 文件型产物",
          bool(a1.get("file_id")) and r1["model"] == "", a1 or r1["text"][:120])
    if a1.get("file_id"):
        d1 = docx_facts(file_bytes(tok, a1["file_id"]))
        check("B1 正文仿宋", d1["font"] == "仿宋", d1["font"])
        check("B1 固定行距 28 磅", "EXACTLY" in d1["line"][0] and d1["line"][1] == 28.0, d1["line"])
        check("B1 页脚有页码域", d1["page"])
    conv = r1["conv_id"]
    r2 = stream(tok, "换成商务深蓝", conv)
    a2 = r2["artifact"] or {}
    check("B2 「换成商务深蓝」→ 整包套用", a2.get("style") == "business-navy" and r2["model"] == "", a2 or r2["text"][:80])
    r3 = stream(tok, "把北京改成上海", conv)
    a3 = r3["artifact"] or {}
    check("B3 「把北京改成上海」仍是原地文字替换", bool(a3.get("file_id")) and any("原地修改" in x for x in r3["tools"]),
          (a3, r3["tools"]))
    if a3.get("file_id"):
        check("B3 文件里「北京」已换成「上海」", any("上海各单位" in t for t in docx_facts(file_bytes(tok, a3["file_id"]))["text"]))
    r4 = stream(tok, "转成PDF", conv)
    a4 = r4["artifact"] or {}
    blob = job_bytes(tok, a4["job_id"]) if a4.get("job_id") else (file_bytes(tok, a4["file_id"]) if a4.get("file_id") else b"")
    check("B4 「转成PDF」→ PDF 产物", a4.get("ext") == "pdf" and blob[:4] == b"%PDF", a4)
    if blob:
        r5 = stream(tok, "字体换成黑体", conv)
        check("B5 PDF 上提格式要求 → 如实拒绝、不出产物、不调模型",
              not r5["artifact"] and "PDF 成稿不能原地改格式" in r5["text"] and r5["model"] == "", r5["text"][:120])


def seg_c(tok, tmp):
    print("== C 上传的 Excel ==")
    from openpyxl import load_workbook
    fid = _fid(upload(tok, make_xlsx(tmp), "预算.xlsx"))
    r1 = stream(tok, "加边框，冻结表头", None, {"file_id": fid})
    a1 = r1["artifact"] or {}
    check("C1 「加边框，冻结表头」→ 文件型产物", bool(a1.get("file_id")) and r1["model"] == "", a1 or r1["text"][:120])
    if a1.get("file_id"):
        ws = load_workbook(io.BytesIO(file_bytes(tok, a1["file_id"]))).active
        check("C1 文件里有边框、冻结首行", ws["B2"].border.left.style == "thin" and ws.freeze_panes == "A2",
              (ws["B2"].border.left.style, ws.freeze_panes))


def seg_d(tok, tmp):
    print("== D 上传的 PPT ==")
    fid = _fid(upload(tok, make_pptx(tmp), "演示.pptx"))
    r1 = stream(tok, "标题改成金色，改成16:9", None, {"file_id": fid})
    a1 = r1["artifact"] or {}
    check("D1 「标题改成金色，改成16:9」→ 文件型产物", bool(a1.get("file_id")) and r1["model"] == "", a1 or r1["text"][:120])
    if a1.get("file_id"):
        d1 = pptx_facts(file_bytes(tok, a1["file_id"]))
        check("D1 文件里标题金色、比例 16:9", "BF9000" in d1["colors"] and d1["size"] == (12192000, 6858000),
              (sorted(d1["colors"]), d1["size"]))


def seg_e(tok, tmp):
    print("== E 强档模型路径：说法不标准的格式要求 → apply_style ==")
    r0 = stream(tok, "做一份关于新员工入职培训的PPT")
    a0 = r0["artifact"] or {}
    check("E0 出 PPT", a0.get("job_id"), a0 or r0["text"][:80])
    if not a0.get("job_id"):
        return
    job_bytes(tok, a0["job_id"])
    conv = r0["conv_id"]
    r1 = stream(tok, "标题再大一点，配色换成金色", conv)
    a1 = r1["artifact"] or {}
    check("E1 「标题再大一点，配色换成金色」→ 直通（不调模型）+ 文件型产物",
          bool(a1.get("file_id")) and r1["model"] == "" and r1["secs"] < 20, (a1, r1["model"], r1["secs"], r1["text"][:160]))
    if a1.get("file_id"):
        runs = ppt_runs(file_bytes(tok, a1["file_id"]))
        check("E1 文件里标题放大了（26 → 30 磅）、项目符号金色",
              30 in {s for s, _, _ in runs} and 26 not in {s for s, _, _ in runs}
              and {c for _, c, t in runs if t in ("•", "▪", "▍")} == {"BF9000"},
              sorted({(s, c) for s, c, _ in runs}))
    # 平台直通接不住的说法（「弄大一点」「金色系」）→ 模型自己换算成参数调 apply_style：以前 PPT 上模型的参数全被丢掉、
    # 工具连报两次「没有可应用的格式参数」（2026-12-03 隔离实例实锤）
    r2 = stream(tok, "把标题弄大一点，整体换个金色系", conv)
    a2 = r2["artifact"] or {}
    check("E2 模型路径：apply_style 成功、有文件型产物、没有重新出稿",
          any(x.startswith("改格式《") for x in r2["tools"]) and bool(a2.get("file_id")) and not a2.get("job_id"),
          (r2["tools"], a2, r2["text"][:160]))
    check("E2 回复里没有「异常 / 没能生效」", not re.search(r"异常|没能|未能|失败了", r2["text"]), r2["text"][:160])
    if a2.get("file_id") and a1.get("file_id"):
        runs = file_bytes(tok, a2["file_id"])
        prev = pptx_facts(file_bytes(tok, a1["file_id"]))
        facts = pptx_facts(runs)
        check("E2 文件确实变了（字号或颜色与上一份不同）",
              facts["colors"] != prev["colors"]
              or {s for s, _, _ in ppt_runs(runs)} != {s for s, _, _ in ppt_runs(file_bytes(tok, a1["file_id"]))},
              (sorted(facts["colors"]), sorted({s for s, _, _ in ppt_runs(runs)})))
        check("E2 文字没动", facts["texts"] == pptx_facts(job_bytes(tok, a0["job_id"]))["texts"])
    r3 = stream(tok, "补充一页关于考核方式的内容，字体换成宋体", conv)
    a3 = r3["artifact"] or {}
    check("E3 和内容修改混在一起：照旧出稿，产物卡说明格式项没应用",
          bool(a3) and "格式要求没有应用" in (a3.get("note") or ""), (a3, r3["text"][:100]))
    check("E3 回复不冒充格式已改（没有「按宋体呈现」这类说法）",
          not re.search(r"宋体呈现|按宋体|已.{0,6}换成?.{0,4}宋体|字体.{0,4}已.{0,4}宋体", r3["text"]), r3["text"][:200])


def main():
    tok = login()
    print(f"BASE = http://{HOST}:{PORT} | user = {OWNER}")
    tmp = tempfile.mkdtemp(prefix="hh_d154_")
    if _want("A"):
        seg_a(tok, tmp)
    if _want("B"):
        seg_b(tok, tmp)
    if _want("C"):
        seg_c(tok, tmp)
    if _want("D"):
        seg_d(tok, tmp)
    if _want("E"):
        seg_e(tok, tmp)
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("files", owner=OWNER, since=_CU_T0)
        _cu.register("convs", owner=OWNER, since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n== D154 结果：{PASS[0]} 通过 / {PASS[1]} 失败 ==")
    sys.exit(1 if PASS[1] else 0)


if __name__ == "__main__":
    main()
