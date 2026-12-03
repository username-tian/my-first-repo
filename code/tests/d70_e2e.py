# -*- coding: utf-8 -*-
"""D70 专项 E2E：产物公文版式渲染器 + 下载链路加固。

- W 组（确定性，不碰 LLM）：直接跑沙箱 worker 子进程渲染测试 Markdown，断言
  公文版式落盘事实（GB/T 9704 口径：仿宋三号正文/黑体·楷体分级标题/28 磅固定
  行距/首行缩进 2 字符/公文页边距/页码 PAGE 域/表头灰底加粗/**真加粗**）。
  （W4 anno 修订批注随 D79 标注模块下线移除）
- A 组（真实管道）：chateval 经 /api/chat/todoc 导出历史回答，轮询下载后同源断言。

账号：chateval（D57 专用巡检账号）。运行：python -X utf8 d70_e2e.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
OK, FAIL = [], []
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
os.environ.setdefault("HANHAI_ALLOW_DEV", "1")

MD = """**关于规范差旅报销测试的通知**
为加强管理，现就差旅报销事项**通知如下**：
一、住宿标准
差旅住宿费用实行城市分档管理。
（一）城市分档
| 城市 | 级别 | 标准（元/天） |
| --- | --- | --- |
| 北京 | 局级 | 650 |
| 省会 | 处级及以下 | 450 |
1. 省会城市450元
- 北京、上海500元
> 注：本通知自发布之日起施行。
## 附则
本通知由财务部负责解释。"""


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:240]))


def call(m, p, b=None, t=None, timeout=60):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            if (r.headers.get("Content-Type") or "").startswith("application/json"):
                return r.status, json.loads(data or b"{}")
            return r.status, data
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def run_worker(params, extra_files=None):
    """跑沙箱 worker 子进程（与 _run_job 同机制：sandbox.worker_command + worker_env），返回 (产物路径, stderr)。"""
    from hanhai_server.sandbox import _pdf_font, worker_command, worker_env
    wd = tempfile.mkdtemp(prefix="d70_")
    for name, data in (extra_files or {}).items():
        with open(os.path.join(wd, name), "wb") as f:
            f.write(data)
    p = params | {"font": _pdf_font()}
    r = subprocess.run(worker_command(), cwd=wd, env=worker_env(wd),
                       input=json.dumps(p).encode(), capture_output=True, timeout=60)
    if r.returncode != 0:
        return None, r.stderr.decode(errors="replace")
    return os.path.join(wd, r.stdout.decode().strip().splitlines()[-1]), ""


def main():
    from docx import Document
    from docx.oxml.ns import qn

    # ===== W1 docx 公文版式（确定性渲染）=====
    base = {"job_id": 990001, "job_type": "chatdoc", "input_name": "差旅报销测试问句",
            "owner": "tester", "job_names": {}}
    path, err = run_worker(base | {"extra": {"mode": "new", "content": MD, "fmt": "docx"}})
    check("W1 worker 渲染无异常", path is not None, err)
    d = Document(path)
    n = d.styles["Normal"]
    ea = n.element.rPr.rFonts.get(qn("w:eastAsia"))
    check("W2 Normal=仿宋三号", ea == "仿宋" and n.font.size.pt == 16,
          (ea, n.font.size.pt if n.font.size else None))
    s = d.sections[0]
    check("W3 公文页边距 3.7/3.5/2.8/2.6",
          all(abs(x - y) < 0.05 for x, y in ((s.top_margin.cm, 3.7), (s.bottom_margin.cm, 3.5),
                                             (s.left_margin.cm, 2.8), (s.right_margin.cm, 2.6))),
          (s.top_margin.cm, s.left_margin.cm))
    tp = next(p for p in d.paragraphs if p.text.startswith("关于规范差旅报销测试"))
    tr = tp.runs[0]
    check("W4 文头=二号宋体加粗居中（内容自取，非用户问句）",
          tr.bold and tr.font.size.pt == 22 and tr._element.rPr.rFonts.get(qn("w:eastAsia")) == "宋体"
          and str(tp.alignment) == "CENTER (1)", (tr.bold, tr.font.size.pt))
    tidx = next(i for i, p in enumerate(d.paragraphs)
                if p.text.startswith("关于规范差旅报销测试"))
    check("W5 文头行不在正文重复",
          not [p for i, p in enumerate(d.paragraphs)
               if i != tidx and p.text.strip() == "关于规范差旅报销测试的通知"])
    h1 = next(p for p in d.paragraphs if p.text.startswith("一、住宿标准"))
    h2 = next(p for p in d.paragraphs if p.text.startswith("（一）"))
    h3 = next(p for p in d.paragraphs if p.text.startswith("1. 省会城市"))
    check("W6 中文序号升级：一、→H1 /（一）→H2 / 1.→H3",
          h1.style.name == "Heading 1" and h2.style.name == "Heading 2"
          and h3.style.name == "Heading 3", (h1.style.name, h2.style.name, h3.style.name))
    h1s = d.styles["Heading 1"]
    check("W7 H1=黑体黑字（去模板蓝）",
          h1s.element.rPr.rFonts.get(qn("w:eastAsia")) == "黑体"
          and str(h1s.font.color.rgb) == "000000")
    check("W7b 标题去 keepNext/keepLines（公文连续排版，防页尾大片空白）",
          h1s.paragraph_format.keep_with_next is False
          and h1s.paragraph_format.keep_together is False,
          (h1s.paragraph_format.keep_with_next, h1s.paragraph_format.keep_together))
    bp = next(p for p in d.paragraphs if "通知如下" in p.text)
    check("W8 **加粗**真渲染成粗体 run",
          [r.text for r in bp.runs if r.bold] == ["通知如下"],
          [(r.text, r.bold) for r in bp.runs])
    pf, ind = bp.paragraph_format, bp._p.pPr.ind
    check("W9 固定行距 28 磅 EXACT + 首行缩进 2 字符",
          pf.line_spacing.pt == 28 and str(pf.line_spacing_rule) == "EXACTLY (4)"
          and ind.get(qn("w:firstLineChars")) == "200", (pf.line_spacing, ind.xml[:80]))
    t0 = d.tables[0]
    shd = t0.rows[0].cells[0]._tc.tcPr.find(qn("w:shd"))
    hr = t0.rows[0].cells[0].paragraphs[0].runs[0]
    br = t0.rows[1].cells[0].paragraphs[0].runs[0]
    check("W10 表头灰底加粗五号宋体、表体同号、表格居中",
          shd is not None and shd.get(qn("w:fill")) == "D9D9D9" and hr.bold
          and hr.font.size.pt == 10.5 and not br.bold and br.font.size.pt == 10.5
          and str(t0.alignment) == "CENTER (1)",
          (shd.get(qn("w:fill")) if shd is not None else None, hr.bold, t0.alignment))
    fxml = d.sections[0].footer.paragraphs[0]._p.xml
    ftext = d.sections[0].footer.paragraphs[0].text
    check("W11 页脚：水印行 + PAGE 域页码「— N —」（水印不混正文）",
          "PAGE" in fxml and "—" in fxml and "水印" in ftext
          and not [p for p in d.paragraphs if p.text.startswith("水印：")])
    check("W12 引用行剥 > 前缀",
          any(p.text.startswith("注：本通知") for p in d.paragraphs))

    # ===== W2 标题回退：内容首行是长句时用产物名 =====
    path2, err2 = run_worker(base | {"job_id": 990002, "extra": {
        "mode": "new", "content": "这是一段很长的正文句子而不是标题，因此文头应回退产物名。\n二、正文",
        "fmt": "docx"}})
    d2 = Document(path2)
    check("W13 无标题行时回退产物名（用户问句）",
          any(p.text.startswith("差旅报销测试问句") for p in d2.paragraphs))

    # ===== W3 PDF 同口径 =====
    path3, err3 = run_worker(base | {"job_id": 990003, "extra": {"mode": "new", "content": MD,
                                                                 "fmt": "pdf"}})
    head = open(path3, "rb").read(5) if path3 else b""
    check("W14 PDF 渲染成功（%PDF + ≥3KB）",
          path3 is not None and head == b"%PDF-" and os.path.getsize(path3) >= 3000, err3)

    # ===== W4 anno（修订批注）随 D79 标注模块下线：W15 断言移除 =====

    # ===== A 组：真实管道（chateval）=====
    st, r = call("POST", "/api/auth/login", {"username": "chateval", "password": creds.eval_pwd()})
    tok = r["token"]
    st, convs = call("GET", "/api/chat/history", t=tok)
    am = None
    for c in convs:
        st, h = call("GET", f"/api/chat/history/{c['id']}", t=tok)
        for m in (h.get("messages") or [])[::-1]:
            if m.get("role") == "assistant" and len(m.get("content") or "") > 200:
                am = m
                break
        if am:
            break
    if not am:
        print("SKIP  A 组需要 ≥200 字历史回答（chateval 无历史会话时跳过，须注明）")
    else:
        st, art = call("POST", "/api/chat/todoc", {"msg_id": am["id"], "file_id": None,
                                                   "fmt": "docx"}, tok)
        check("A1 todoc 建档 200", st == 200 and art.get("id"), (st, art))
        data, code = None, None
        for _ in range(10):
            time.sleep(1.4)
            code, data = call("GET", f"/api/jobs/{art['id']}/artifact", t=tok)
            if code == 200:
                break
        check("A2 产物轮询下载 200（PK 头）", code == 200 and data[:2] == b"PK", code)
        tmp = os.path.join(tempfile.gettempdir(), "d70_api.docx")
        open(tmp, "wb").write(data)
        da = Document(tmp)
        ea2 = da.styles["Normal"].element.rPr.rFonts.get(qn("w:eastAsia"))
        bolds = sum(1 for p in da.paragraphs for r in p.runs if r.bold)
        check("A3 真实管道产物=公文版式（仿宋/页边距/有粗体）",
              ea2 == "仿宋" and abs(da.sections[0].top_margin.cm - 3.7) < 0.05 and bolds >= 1,
              (ea2, da.sections[0].top_margin.cm, bolds))

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="chateval", since=_CU_T0)
        _cu.register("doc_jobs", owner="chateval", since=_CU_T0H)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D70: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        sys.exit(1)


if __name__ == "__main__":
    import urllib.error
    main()
