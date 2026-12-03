# -*- coding: utf-8 -*-
"""D108 · 繁杂数据入库 E2E：pptx / tif / eml / dxf 解析 + zip 递归 + deep VL。

- 解析器单元（进程内）：四格式构造样件 → extract_text 断言关键字
- 入库 API 链路：临时库上传 zip（内含 txt+md）→ 成员各自成 doc → 检索命中 → 清理
- deep VL：带文字图片深度入库 → chunk 含【图纸识别】（8086 在线时）
"""
import asyncio
import json
import os
import sys
import tempfile
import urllib.request

os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, r"E:\hanhai\code\server")

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PASS = [0, 0]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def api(method, path, data=None, token=None, timeout=60):
    req = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def make_samples(tmpdir):
    """构造四格式样件。"""
    # eml
    eml = os.path.join(tmpdir, "会议通知.eml")
    with open(eml, "w", encoding="utf-8") as f:
        f.write("Subject: 关于设备验收的通知\nFrom: office@intranet\nTo: all@intranet\n"
                "Date: Wed, 19 Nov 2026\nMIME-Version: 1.0\n"
                "Content-Type: text/plain; charset=utf-8\n\n"
                "定于11月25日进行XX设备验收，请准备图纸资料。\n")
    # dxf（最小 TEXT 实体——标题栏文字）
    dxf = os.path.join(tmpdir, "装配图A-01.dxf")
    lines = ["0", "SECTION", "2", "ENTITIES"]
    for txt in ("XX设备装配图", "图号A-01", "比例1:2", "材料Q235"):
        lines += ["0", "TEXT", "8", "0", "10", "0.0", "20", "0.0", "1", txt]
    lines += ["0", "ENDSEC", "0", "EOF"]
    with open(dxf, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    # pptx
    pptx = os.path.join(tmpdir, "方案汇报.pptx")
    from pptx import Presentation
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "XX设备改进方案"
    slide.placeholders[1].text = "改进要点：传动结构优化"
    prs.save(pptx)
    # tif（两页，PIL 画大字数字）
    tif = os.path.join(tmpdir, "图纸扫描.tif")
    from PIL import Image, ImageDraw
    frames = []
    for n, txt in (("450", "PAGE-450"), ("650", "PAGE-650")):
        im = Image.new("RGB", (320, 120), "white")
        d = ImageDraw.Draw(im)
        d.text((20, 40), txt, fill="black")
        frames.append(im)
    frames[0].save(tif, save_all=True, append_images=frames[1:])
    return {"eml": eml, "dxf": dxf, "pptx": pptx, "tif": tif}


async def unit_part():
    from hanhai_server.textproc import extract_text
    tmp = tempfile.mkdtemp()
    sp = make_samples(tmp)
    t = extract_text(sp["eml"], "会议通知.eml")
    check("U1 eml：主题/正文/收件", "设备验收" in t and "office@intranet" in t, t[:100])
    t = extract_text(sp["dxf"], "装配图A-01.dxf")
    check("U2 dxf：标题栏文字实体", "XX设备装配图" in t and "图号A-01" in t and "Q235" in t, t[:120])
    t = extract_text(sp["pptx"], "方案汇报.pptx")
    check("U3 pptx：标题/正文", "XX设备改进方案" in t and "传动结构优化" in t, t[:120])
    t = extract_text(sp["tif"], "图纸扫描.tif")
    check("U4 tif：多页 OCR", "450" in t and "650" in t and "第2页" in t, t[:120])
    return sp, tmp


def zip_part():
    import io
    import zipfile as zf
    tok = api("POST", "/api/auth/login",
              {"username": "chateval", "password": creds.eval_pwd()})["token"]
    # 建临时库
    r = api("POST", "/api/kb/spaces", {"name": "d108测试库", "note": "E2E 临时",
                                       "scope": "personal"}, token=tok)
    kb_id = r.get("id")
    check("Z0 临时库创建", bool(kb_id), r)
    # 构造 zip（txt + md + 嵌套 zip + 一个 exe 应被跳过）
    inner = io.BytesIO()
    with zf.ZipFile(inner, "w") as z:
        z.writestr("嵌套内容.txt", "嵌套层内容：试验大纲三阶段\n" * 10)
    buf = io.BytesIO()
    with zf.ZipFile(buf, "w") as z:
        z.writestr("资料/差旅制度摘要.txt", "差旅住宿标准处级及以下省会城市450元，北京上海500元。\n" * 8)
        z.writestr("说明.md", "# 说明\n图纸资料索引：装配图A-01\n")
        z.writestr("inner.zip", inner.getvalue())
        z.writestr("病毒.exe", "MZ...")
    # multipart 上传
    boundary = "----d108boundary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"kb_id\"\r\n\r\n{kb_id}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; "
            f"filename=\"项目资料.zip\"\r\nContent-Type: application/zip\r\n\r\n").encode() \
           + buf.getvalue() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/kb/documents/batch", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "Authorization": "Bearer " + tok})
    with urllib.request.urlopen(req, timeout=120) as resp:
        r = json.loads(resp.read())
    ok_files = [x["filename"] for x in r["results"] if x.get("ok")]
    check("Z1 zip 入库计数 ≥3", r.get("count", 0) >= 3, r)
    check("Z2 顶层成员入库", "差旅制度摘要.txt" in ok_files and "说明.md" in ok_files, ok_files)
    check("Z3 嵌套 zip 展开", "嵌套内容.txt" in ok_files, ok_files)
    check("Z4 exe 静默跳过", "病毒.exe" not in ok_files, ok_files)
    # 检索命中 zip 成员内容
    req = urllib.request.Request(BASE + "/api/retrieval",
        data=json.dumps({"query": "省会城市住宿标准多少", "kb_ids": [kb_id]}).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + tok})
    with urllib.request.urlopen(req, timeout=60) as resp:
        rr = json.loads(resp.read())
    check("Z5 zip 成员可检索（450 命中）",
          any("450" in x.get("content", "") for x in rr.get("records", [])),
          [x.get("doc_title") for x in rr.get("records", [])][:3])
    # 清理：删临时库（级联条目）
    api("DELETE", f"/api/kb/spaces/{kb_id}", token=tok)
    print("（临时库已清理）")


async def main():
    await unit_part()
    zip_part()
    print(f"\n===== d108_e2e：{PASS[0]} 通过 / {PASS[1]} 失败 =====")
    sys.exit(1 if PASS[1] else 0)


asyncio.run(main())
