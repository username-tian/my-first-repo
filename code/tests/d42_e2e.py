# -*- coding: utf-8 -*-
"""D42 专项 E2E：产物直出——回答一键导出 PDF（fpdf2+思源字体+操作人水印）/ 导出 Word 回归 /
归纳与依库起草任务自动出 Word 卡（不再手动转档）/ 拒答不产物 / 409 生成中口径。
直接跑在 dev 后端 127.0.0.1:8000。"""
import io
import json
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
OK, FAIL = [], []


def call(m, p, b=None, t=None, timeout=180, raw=False):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            ct = r.headers.get("Content-Type", "")
            return r.status, (data if raw else json.loads(data or b"{}")), ct
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read()), ""
        except Exception:
            return e.code, {}, ""


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def login(u, p="hanhai123"):
    st, r, _ = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def chat(t, body):
    st, raw, _ = call("POST", "/api/chat/stream", body, t, raw=True)
    raw = raw.decode("utf-8", "replace")
    ds = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith("data: ")]
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    saved = next((d for d in ds if d["type"] == "saved"), {})
    meta = next((d for d in ds if d["type"] == "meta"), {})
    art = next((d for d in ds if d["type"] == "artifact"), None)
    return st, ans, saved.get("msg_id"), art, meta.get("conv_id")


def poll_artifact(t, job_id, tries=10):
    """镜像前端下载口径：409=生成中间隔重试，终态返回 (status, bytes, content_type)"""
    for i in range(tries):
        req = urllib.request.Request(BASE + f"/api/jobs/{job_id}/artifact")
        req.add_header("Authorization", "Bearer " + t)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            if e.code == 409 and i < tries - 1:
                time.sleep(1.2)
                continue
            return e.code, e.read(), ""


def main():
    tz = login("zhang")

    # 先造一条回答（自由对话，不依赖模型输出内容）：标题=问题前缀是确定性的
    q = "导出格式验证差旅费说明"
    st, ans, mid, _, _ = chat(tz, {"query": q, "kb_ids": []})
    check("F0 准备回答（落库可转档）", st == 200 and mid and ans.strip(), (st, ans[:80]))

    # ===== 一键导出 PDF =====
    st, r, _ = call("POST", "/api/chat/todoc", {"msg_id": mid, "fmt": "pdf"}, tz)
    check("F1 todoc fmt=pdf 建任务", st == 200 and r.get("id") and r.get("ext") == "pdf", r)
    st2, data, ct = poll_artifact(tz, r["id"])
    check("F2 PDF 产物可下载（%PDF 头 + pdf 媒体类型 + ≥3KB）",
          st2 == 200 and data[:5] == b"%PDF-" and "application/pdf" in ct and len(data) > 3000,
          (st2, ct, len(data)))
    try:
        from pypdf import PdfReader
        txt = "".join(pg.extract_text() for pg in PdfReader(io.BytesIO(data)).pages)
        hits = all(p in txt for p in ("瀚海明微 · 自动生成", f"水印：zhang", q))
        check("F3 PDF 内容：页眉 + 操作人水印 + 标题", hits, txt[:200])
    except ImportError:
        check("F3 PDF 内容：页眉 + 操作人水印 + 标题", False, "pypdf 不可用")

    # ===== 导出 Word 回归 + 409 口径 =====
    st, r2, _ = call("POST", "/api/chat/todoc", {"msg_id": mid, "fmt": "docx"}, tz)
    check("F4 todoc fmt=docx（默认档回归）", st == 200 and r2.get("ext") == "docx", r2)
    # 立刻打一次下载接口：任务刚建必是 409（生成中）或已完成 200，不允许 404「不存在」
    stq, dq, ctq = poll_artifact(tz, r2["id"], tries=1)
    check("F5 生成中口径：409 或 200，不误报 404", stq in (200, 409), (stq, dq[:120]))
    st3, data3, ct3 = poll_artifact(tz, r2["id"])
    check("F6 docx 产物仍是 Word（zip 头 + docx 媒体类型）",
          st3 == 200 and data3[:2] == b"PK" and "wordprocessingml" in ct3, (st3, ct3))

    # ===== 非法格式 / 修订模式仅 docx =====
    st, r, _ = call("POST", "/api/chat/todoc", {"msg_id": mid, "fmt": "xlsx"}, tz)
    check("F7 非法格式 400", st == 400, (st, r))
    from docx import Document as _D
    buf = io.BytesIO(); _D().save(buf)
    bnd = "----d42"
    body = (f'--{bnd}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="原件.docx"\r\nContent-Type: application/vnd.openxmlformats-'
            f'officedocument.wordprocessingml.document\r\n\r\n').encode() + buf.getvalue() \
        + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/files", method="POST", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={bnd}")
    req.add_header("Authorization", "Bearer " + tz)
    with urllib.request.urlopen(req, timeout=60) as rr:
        fid = json.loads(rr.read())["id"]
    st, r, _ = call("POST", "/api/chat/todoc", {"msg_id": mid, "file_id": fid, "fmt": "pdf"}, tz)
    check("F8 修订模式仅 docx（pdf → 400）", st == 400, (st, r))

    # ===== 归纳任务自动出 Word 卡（D42 直出） =====
    st, ans, mid2, art, cid2 = chat(tz, {"query": "总结这个知识库的主要内容", "kb_ids": [1]})
    check("F9 库级总结回答正常", st == 200 and len(ans.strip()) > 60, ans[:120])
    check("F10 总结任务自动出 Word 卡（artifact 事件 + ext=docx）",
          bool(art) and art.get("ext") == "docx", art)
    if art:
        st4, data4, _ = poll_artifact(tz, art["job_id"])
        check("F11 自动产物可下载（zip 头）", st4 == 200 and data4[:2] == b"PK", (st4, len(data4)))
        # meta 持久化：历史会话里也能看到产物卡（前端 loadHistory 靠 meta 渲染）
        st5, conv, _ = call("GET", f"/api/chat/history/{cid2}", None, tz)
        m2 = next((m for m in conv.get("messages", []) if m["id"] == mid2), {})
        check("F12 产物 meta 持久化（job_id/name/ext 进历史）",
              m2.get("meta", {}).get("artifact_job_id") == art["job_id"]
              and m2["meta"].get("artifact_ext") == "docx", m2.get("meta"))
    # ===== 拒答不自动产物 =====
    st, ans, mid3, art3, _ = chat(tz, {"query": "根据知识库起草一份量子物理实验规程文件", "kb_ids": [1]})
    check("F13 无关起草被闸门拒答（确定性直答）",
          st == 200 and ans.startswith("知识库中没有检索到"), ans[:100])
    check("F14 拒答不自动出产物（无 artifact 事件）", art3 is None, art3)

    print(f"\n===== d42_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
