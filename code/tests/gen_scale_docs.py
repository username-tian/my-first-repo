# -*- coding: utf-8 -*-
"""三级规模示例知识库：生成 10 / 100 / 1000 页制度文体 PDF → 建库入库 → 检索探针报告。

用途（D27）：
- 给门户提供可浏览的真实规模示例库（差旅办法 / 制度汇编 / 制度全典）；
- 每份文档埋入可核验事实（唯一数字/编号），供 Recall@5 检索回归；
- 字体仅用自托管 Noto Sans SC（SIL OFL），零商用字体；
- 事实文本一律不用数字两侧空格（pypdf 抽取会合并空格，避免探针误判）。

用法：python code/tests/gen_scale_docs.py [--skip-gen]（--skip-gen 复用已生成的 PDF）
"""
import io
import json
import os
import random
import re
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "_tmp", "scale-docs")
FONT = os.path.join(ROOT, "code", "portal", "public", "fonts", "NotoSansSC-VF.ttf")
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）


def nospace(s):
    return re.sub(r"\s+", "", s or "")


# ---------------- 内容引擎（确定性模板扩展） ----------------
DEPTS = ["综合处", "财务处", "人事处", "保密办", "信息中心", "后勤中心", "审计处",
         "采购办", "法务办", "档案室", "安委会办公室", "纪检监察室"]
TOPICS = ["经费预算与执行", "审批权限与流程", "采购需求归口", "合同订立与履约",
          "差旅审批与报销", "会议培训管理", "印章使用登记", "证照档案保管",
          "涉密载体管理", "信息系统权限", "账号口令管理", "机房进出管理",
          "消防安全检查", "车辆调度使用", "办公用品领用", "固定资产盘点",
          "公务接待标准", "加班值班管理", "请销假管理", "绩效考核办法",
          "信访事项办理", "督办事项销号", "信息公开审查", "对外宣传口径",
          "科研项目立项", "成果归档与署名", "供应商准入评价", "评标专家管理",
          "质量体系内审", "应急演练组织", "值班信息报送", "文件传阅时限",
          "保密教育培训", "泄密事件处置", "数据备份恢复", "终端安全防护",
          "移动介质管控", "打印复印登记", "废旧载体销毁", "外协人员管理"]
ACTIONS = ["组织实施", "归口审核", "监督检查", "登记备案", "督促整改", "汇总报告",
           "拟定方案", "复核确认", "牵头协调", "验收把关", "台账管理", "定期通报"]
TIMES = ["3个工作日", "5个工作日", "7个工作日", "10个工作日", "15个工作日",
         "当日内", "24小时内", "48小时内", "每月5日前", "每季度首月10日前"]
PENAL = ["《问责办法》", "《督查工作规则》", "《内部控制手册》", "《奖惩细则》"]


def clause(rng, i, fact=None):
    dept = rng.choice(DEPTS)
    topic = rng.choice(TOPICS)
    act = rng.choice(ACTIONS)
    t = rng.choice(TIMES)
    pen = rng.choice(PENAL)
    k = rng.randint(3, 42)
    amt = rng.choice([200, 500, 1000, 2000, 5000, 10000, 50000, 200000])
    if fact:
        return f"第{i}条 【{topic}】{dept}负责{act}，{t}内办结；{fact}违反上述规定的，按{pen}第{k}条处理。"
    return (f"第{i}条 【{topic}】{dept}负责{act}，{t}内办结；涉及金额{amt}元以上的事项"
            f"须经分管领导审批并留存书面记录，违反上述规定的，按{pen}第{k}条处理。")


def sectioned_text(rng, sections, facts, total_clauses):
    """按分册/篇章切分条款；事实依序放在各分节第 2、3 条。返回 (text, used_facts)。"""
    per = max(4, total_clauses // len(sections))
    parts, out_facts, n, fi = [], [], 0, 0
    for si, sec in enumerate(sections):
        parts.append(f"\n{sec}")
        for j in range(1, per + 1):
            n += 1
            if fi < len(facts) and j in (2, 3) and (fi // 2) == si:
                parts.append(clause(rng, n, facts[fi]))
                out_facts.append(facts[fi])
                fi += 1
            else:
                parts.append(clause(rng, n))
    return "\n".join(parts), out_facts


# ---------------- PDF 渲染 + 自适应页数 ----------------
def render_pdf(path, title, subtitle, text, tables=None):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer,
                                    Table, TableStyle)

    pdfmetrics.registerFont(TTFont("NotoSC", FONT))
    ink = colors.HexColor("#221c15")
    mut = colors.HexColor("#5e5245")
    st_title = ParagraphStyle("t", fontName="NotoSC", fontSize=20, leading=30,
                              textColor=ink, spaceAfter=4)
    st_sub = ParagraphStyle("s", fontName="NotoSC", fontSize=10.5, leading=16,
                            textColor=mut, spaceAfter=14)
    st_h2 = ParagraphStyle("h", fontName="NotoSC", fontSize=13, leading=20,
                           textColor=ink, spaceBefore=10, spaceAfter=4)
    st_body = ParagraphStyle("b", fontName="NotoSC", fontSize=10.5, leading=17,
                             textColor=ink, spaceAfter=3)
    story = [Paragraph(title, st_title), Paragraph(subtitle, st_sub)]
    rows = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if not ln.startswith("第") and len(ln) < 30 and ("（" in ln or "（" in ln):
            if rows:
                story.extend(rows)
                rows = []
            story.append(Paragraph(ln, st_h2))
        else:
            rows.append(Paragraph(ln.replace("<", "＜").replace(">", "＞"), st_body))
    story.extend(rows)
    for tb in (tables or []):
        story.append(Spacer(1, 8))
        story.append(Table(tb, style=TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), "NotoSC"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#efe9dc")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c9beac")),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ])))
    doc = SimpleDocTemplate(path, pagesize=A4,
                            leftMargin=54, rightMargin=54, topMargin=56, bottomMargin=56,
                            title=title)
    doc.build(story)


def pdf_pages(path):
    from pypdf import PdfReader
    return len(PdfReader(path).pages)


def pdf_text_probe(path, needle):
    from pypdf import PdfReader
    nd = nospace(needle)
    for p in PdfReader(path).pages:
        if nd in nospace(p.extract_text() or ""):
            return True
    return False


def render_to_target(path, title, subtitle, make_text, target_pages, tables=None):
    """两轮逼近目标页数（约 19 条/页）。"""
    n = int(target_pages * 19)
    text = make_text(n)
    render_pdf(path, title, subtitle, text, tables)
    pages = pdf_pages(path)
    if pages < target_pages * 0.92 or pages > target_pages * 1.10:
        n = max(10, int(n * target_pages / max(1, pages)))
        text = make_text(n)
        render_pdf(path, title, subtitle, text, tables)
        pages = pdf_pages(path)
    return pages


# ---------------- 三份文档 ----------------
def gen_all():
    os.makedirs(OUT, exist_ok=True)
    info = {}

    # ① 10 页
    rng = random.Random(20261001)
    facts10 = [
        "部级及相当职务人员住宿限额为每人每天900元。",
        "处级人员住宿限额为每人每天480元，厅局级为600元。",
        "伙食补助费按每人每天100元包干使用。",
        "市内交通费按每人每天80元包干使用。",
        "差旅费报销须在返岗后30个工作日内完成单据传递。",
        "机票折扣高于5折的，须书面说明事由并经部门负责人签字。",
    ]
    secs10 = ["第一章 总则", "第二章 住宿与交通标准", "第三章 伙食补助",
              "第四章 审批与报销", "第五章 附则"]
    p10 = os.path.join(OUT, "差旅费管理办法-10页.pdf")
    pages = render_to_target(
        p10, "瀚海明微单位差旅费管理办法（2026年修订）",
        "瀚海明微发〔2026〕47号 · 自2026年10月1日起施行",
        lambda n: sectioned_text(random.Random(20261001), secs10, facts10, n)[0], 10,
        tables=[["职级", "住宿限额（元/天）", "伙食（元/天）", "市内交通（元/天）"],
                ["部级", "900", "100", "80"], ["厅局级", "600", "100", "80"],
                ["处级", "480", "100", "80"], ["其他人员", "400", "100", "80"]])
    info["示例库·10页"] = {"path": p10, "facts": facts10, "queries": [
        "部级住宿限额多少元", "处级住宿限额", "伙食补助标准", "市内交通费包干",
        "报销时限多少个工作日", "机票折扣审批要求"], "pages": pages}

    # ② 100 页
    names = ["财务管理", "采购管理", "合同管理", "人事考勤", "印章证照", "档案管理",
             "信息安全", "保密管理", "安全生产", "后勤物业", "车辆管理", "信访维稳"]
    facts100 = [
        "单项采购预算50万元以下由部门审批，超过的报采购办集体审议。",
        "合同标的20万元以上的须经法务办出具书面审查意见。",
        "月度考勤异常3次以上的，取消当月绩效系数上浮资格。",
        "用印审批须在2个工作日内完成，紧急用印可先登记后补批。",
        "会计档案保管期限为30年，到期销毁须两人以上监销。",
        "核心系统权限复核每年不少于2次，复核记录留存备查。",
        "机房实行24小时值守，进出登记保存期不少于180天。",
        "消防设施每月检查一次，演练每半年组织一次。",
        "公务用车市内派车5公里内原则上统筹拼车。",
        "保密教育培训每人每年不少于1次，考核不合格暂停涉密岗位权限。",
        "移动涉密介质实行台账管理，外带须经保密办审批。",
        "信访事项办理期限为60日，情况复杂可延长不超过30日。",
    ]
    secs100 = [f"{nm}制度（第{i}篇）" for i, nm in enumerate(names, 1)]
    p100 = os.path.join(OUT, "综合管理制度汇编-100页.pdf")
    pages = render_to_target(
        p100, "瀚海明微单位综合管理制度汇编（第一辑）",
        "含财务/采购/合同/人事/印章/档案/信息/保密/安全/后勤/车辆/信访十二篇 · 2026年版",
        lambda n: sectioned_text(random.Random(20261002), secs100, facts100, n)[0], 100,
        tables=[["制度", "牵头部门", "复核频次"],
                ["采购管理", "采购办", "每季度"], ["档案管理", "档案室", "每年"],
                ["信息安全", "信息中心", "每半年"]])
    info["示例库·100页"] = {"path": p100, "facts": facts100, "queries": [
        "采购预算多少万元以下部门审批", "合同多少万元以上要法务审查", "考勤异常几次取消绩效上浮",
        "用印审批几个工作日", "会计档案保管多少年", "权限复核每年几次", "机房值守与登记保存",
        "消防演练频次", "公务用车拼车里程", "保密教育每年几次", "涉密移动介质外带审批", "信访办理期限"], "pages": pages}

    # ③ 1000 页
    vols = ["综合协同", "财务资产", "采购供应链", "合同法务", "人事人才", "教育培训",
            "科研管理", "保密安全", "信息化", "档案知识", "审计监督", "后勤保障",
            "安全生产", "应急值守", "公共关系", "纪检监察", "党务工会", "离退休服务",
            "基本建设", "外事接待"]
    facts1000, queries1000 = [], []
    for v, vol in enumerate(vols, 1):
        facts1000.append(f"{vol}专项资金年度上限为{v * 37}万元，跨年结余自动收回。")
        facts1000.append(f"{vol}业务台账编号规则为QD-{2026 + v % 2}-{v:02d}-117，保存期{10 + v}年。")
        queries1000.append(f"{vol}专项资金年度上限")
        queries1000.append(f"{vol}业务台账编号规则")
    secs1000 = [f"{vol}分册（第{v}册）" for v, vol in enumerate(vols, 1)]
    p1000 = os.path.join(OUT, "制度全典-1000页.pdf")
    pages = render_to_target(
        p1000, "瀚海明微单位制度全典（全二十册）",
        "2026年版 · 综合协同至外事接待二十分册 · 内部资料注意保存",
        lambda n: sectioned_text(random.Random(20261003), secs1000, facts1000, n)[0], 1000,
        tables=[["分册", "专项资金上限（万元）", "台账保存期（年）"],
                ["综合协同（一）", "37", "11"], ["财务资产（二）", "74", "12"],
                ["保密安全（八）", "296", "18"], ["外事接待（二十）", "740", "30"]])
    info["示例库·1000页"] = {"path": p1000, "facts": facts1000, "queries": queries1000, "pages": pages}

    meta = {k: {"file": os.path.basename(v["path"]), "queries": v["queries"],
                "facts": v["facts"], "pages": v["pages"]} for k, v in info.items()}
    io.open(os.path.join(OUT, "facts.json"), "w", encoding="utf-8").write(
        json.dumps(meta, ensure_ascii=False, indent=1))
    for k, v in info.items():
        ok = pdf_text_probe(v["path"], v["facts"][0]) and pdf_text_probe(v["path"], v["facts"][1])
        print(f"[gen] {k}: {v['pages']} 页, {os.path.getsize(v['path']) // 1024} KB, "
              f"事实抽验 {'OK' if ok else 'FAIL'}")
    return info


# ---------------- API ----------------
def call(method, path, body=None, tok=None, timeout=300):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + tok} if tok else {})})
    r = urllib.request.urlopen(req, timeout=timeout)
    return json.loads(r.read())


def upload(tok, kb_id, path):
    import uuid
    bnd = uuid.uuid4().hex
    fn = os.path.basename(path)
    with open(path, "rb") as f:
        payload = f.read()
    body = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"kb_id\"\r\n\r\n{kb_id}\r\n"
            f"--{bnd}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{fn}\"\r\n"
            f"Content-Type: application/pdf\r\n\r\n").encode() + payload + f"\r\n--{bnd}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/kb/documents/batch", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={bnd}",
                                          "Authorization": "Bearer " + tok})
    t0 = time.time()
    r = json.loads(urllib.request.urlopen(req, timeout=900).read())
    return r, time.time() - t0


def main():
    skip_gen = "--skip-gen" in sys.argv
    fj = os.path.join(OUT, "facts.json")
    if skip_gen and os.path.exists(fj):
        meta = json.loads(io.open(fj, encoding="utf-8").read())
        info = {k: {"path": os.path.join(OUT, v["file"]), "queries": v["queries"],
                    "facts": v["facts"]} for k, v in meta.items()}
    else:
        info = gen_all()

    tok = call("POST", "/api/auth/login", {"username": "zhang", "password": creds.seed_pwd("zhang")})["token"]
    spaces = call("GET", "/api/kb/spaces", tok=tok)
    report = []
    for name, v in info.items():
        kb = next((s for s in spaces if s["name"] == name), None)
        if not kb:
            kb = call("POST", "/api/kb/spaces", {"name": name}, tok=tok)
            print(f"[kb] 创建 {name} → id={kb['id']}")
        kb_id = kb["id"]
        docs = call("GET", f"/api/kb/documents?kb_id={kb_id}", tok=tok)
        for d in docs:
            if d["title"] == os.path.splitext(os.path.basename(v["path"]))[0]:
                call("DELETE", f"/api/kb/documents/{d['id']}", None, tok)
        r, dt = upload(tok, kb_id, v["path"])
        item = r["results"][0]
        if not item.get("ok"):
            print(f"[upload] {name} 失败: {item.get('error')}")
            continue
        hit, ranks, tms = 0, [], []
        for q, fact in zip(v["queries"], v["facts"]):
            t0 = time.time()
            rr = call("POST", "/api/retrieval",
                      {"query": q, "kb_ids": [kb_id], "top_k": 5}, tok=tok)
            tms.append((time.time() - t0) * 1000)
            nd = nospace(fact[:14])
            pos = next((i for i, h in enumerate(rr["records"])
                        if nd in nospace(h["content"])), -1)
            if pos >= 0:
                hit += 1
                ranks.append(pos + 1)
        pages = v.get("pages") or pdf_pages(v["path"])
        report.append((name, pages, item["chunks"], dt, hit, len(v["queries"]),
                       sum(tms) / len(tms), ranks))
    print("\n===== 三级规模示例库报告 =====")
    print(f"{'库':<12}{'页数':>6}{'切片':>7}{'入库耗时':>10}{'Recall@5':>11}{'检索均耗时':>12}")
    for name, pages, chunks, dt, hit, tot, avg, ranks in report:
        print(f"{name:<12}{pages:>6}{chunks:>7}{dt:>8.1f}s{hit:>6}/{tot:<4}{avg:>9.0f}ms")
    print("命中排名明细:", {r[0]: r[7] for r in report})


if __name__ == "__main__":
    main()
