# -*- coding: utf-8 -*-
"""上传链路 E2E（2026-11-25 上传改造：拖放 + 老格式「先解析后定论」）。

- W  白名单两端一致：后端 textproc（KB_EXTS / TENDER_EXTS / UNSUPPORTED_HINTS）↔ 前端 portal/src/upload.js
- U  进程内解析器：样本逐个 extract_text_detail，断言关键字取到、垃圾没漏进来
- K  知识库入库 API：各格式入库后切片内容正确；读不出内容的逐文件给原因；zip GBK 文件名与非文档成员
- A  对话附件 /api/files：上传即解析，text_chars 与 reason
- S  扫描件（Word 里只有图片）：自动识别图里的文字；图里没字 / 没有图的照旧拒绝并说明（2026-11-26）
账号：chateval / Eval#Chat123（专用号；D57 会顶掉同账号的其它会话）。样本在 tests/fixtures_upload/
（生成脚本同目录）。临时库用完即删，退出码干净。
用法：cd code/tests && python -X utf8 upload_formats_e2e.py
"""
import io
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib

os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, r"E:\hanhai\code\server")

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
USER = os.environ.get("USER_EVAL", "chateval")
PWD = creds.eval_pwd()
HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "fixtures_upload")
PORTAL_SRC = os.path.join(os.path.dirname(HERE), "portal", "src")
PASS = [0, 0]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:240]))


def rd(name):
    with open(os.path.join(FX, name), "rb") as f:
        return f.read()


def call(method, path, data=None, token=None, timeout=120):
    """JSON 接口；非 2xx 返回 (状态码, 响应体)。"""
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def upload(path, fields, files, token, timeout=300):
    """multipart 表单：files=[(字段名, 文件名, 字节)]，文件名按 UTF-8 原样写（与浏览器一致）。"""
    boundary = "----upfmtboundary"
    body = bytearray()
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for field, name, data in files:
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{name}\"\r\n"
                 "Content-Type: application/octet-stream\r\n\r\n").encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(BASE + path, data=bytes(body), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                          "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


# ---------------- W. 白名单两端一致 ----------------
def whitelist_part():
    from hanhai_server import textproc as tp
    src = open(os.path.join(PORTAL_SRC, "upload.js"), encoding="utf-8").read()

    def js_list(var):
        m = re.search(r"export const " + var + r" = \[(.*?)\]", src, re.S)
        return re.findall(r"'(\.[a-z0-9]+)'", m.group(1) if m else "")

    check("W1 知识库白名单：前后端逐项一致", js_list("KB_EXTS") == list(tp.KB_EXTS),
          f"前端多={set(js_list('KB_EXTS')) - set(tp.KB_EXTS)} 前端少={set(tp.KB_EXTS) - set(js_list('KB_EXTS'))}")
    check("W2 标书/科研白名单：前后端逐项一致", js_list("TENDER_EXTS") == list(tp.TENDER_EXTS), js_list("TENDER_EXTS"))
    check("W3 对话附件白名单 = 知识库白名单去掉 zip", set(tp.ATTACH_EXTS) == set(tp.KB_EXTS) - {".zip"})
    block = src[src.index("const HINTS"):]
    hints = set(re.findall(r"'(\.[a-z0-9]+)':", block[:block.index("\n}")]))
    check("W4 前端提示的类型都在后端提示表里", hints <= set(tp.UNSUPPORTED_HINTS), hints - set(tp.UNSUPPORTED_HINTS))
    check("W5 存量格式一个没少", {".pdf", ".docx", ".txt", ".md", ".csv", ".json", ".jpg", ".jpeg", ".png", ".bmp",
                                 ".webp", ".xlsx", ".xlsm", ".pptx", ".tif", ".tiff", ".eml", ".dxf", ".zip"} <= set(tp.KB_EXTS))


# ---------------- 样本 ----------------
TXT = "设备维护记录\n\n2026-11-20 更换机房空调滤网，巡检正常。\n2026-11-21 备份数据库，校验通过。"
SAMPLES = [  # (上传名, 字节, 必须出现, 不得出现)
    ("policy.docx", lambda: rd("policy.docx"), ["差旅费管理办法", "处级及以下 | 500 | 130"], []),
    ("制度.doc", lambda: rd("policy97.doc"), ["差旅费管理办法", "司局级 | 650 | 130", "内部资料 注意保存"], ["\x00"]),
    ("travel_en.doc", lambda: rd("travel_en.doc"), ["Travel Expense Policy", "650 RMB per night"], []),
    ("fields.doc", lambda: rd("fields.doc"), ["打开门户", "正文最后一段"], ["PAGE", "NUMPAGES"]),
    ("制度_改名.docx", lambda: rd("policy97.doc"), ["差旅费管理办法"], []),
    ("budget97.xls", lambda: rd("budget97.xls"), ["HX2026001", "2026-12-31 00:00:00", "253.75"], []),
    ("预算_改名.xls", lambda: rd("budget.xlsx"), ["HX2026001", "2026-12-31 00:00:00", "253.75"], []),
    ("bigtable97.xls", lambda: rd("bigtable97.xls"), ["第400号项目", "大于二", "#DIV/0!", "FALSE"], []),
    ("report97.ppt", lambda: rd("report97.ppt"), ["【第1页】", "【第3页】", "汇报时长控制在 15 分钟"], []),
    ("policy.odt", lambda: rd("policy.odt"), ["差旅费管理办法", "处级及以下 | 500 | 130"], []),
    ("budget.ods", lambda: rd("budget.ods"), ["HX2026001", "2026-12-31 00:00:00"], []),
    ("report.odp", lambda: rd("report.odp"), ["项目 | 进度 | 负责人", "汇报时长控制在 15 分钟"], ["<编号>"]),
    ("policy_libo.rtf", lambda: rd("policy_libo.rtf"), ["差旅费管理办法", "处级及以下 | 500 | 130"], []),
    ("policy_wordstyle.rtf", lambda: rd("policy_wordstyle.rtf"),
     ["关于加强机房管理的通知", "点此查看制度原文", "文本框里的文字"], ["HYPERLINK", "shapeType", "正文属性"]),
    ("minutes.html", lambda: rd("minutes.html"), ["项目周例会纪要", "议题 | 结论"], ["<td>", "不应出现"]),
    ("export_mhtml.doc", lambda: rd("export_mhtml.doc"), ["系统导出的文档", "金额 | 500"], ["=E7", "<td>"]),
    ("export_html.xls", lambda: rd("export_html.xls"), ["设备编号 | 名称 | 数量", "A-01 | 交换机 | 12"], ["<td>"]),
    ("export_csv.xls", lambda: rd("export_csv.xls"), ["姓名,部门,电话", "张三,综合处,0101"], []),
    ("utf16.txt", lambda: TXT.encode("utf-16-le"), ["备份数据库，校验通过"], ["\x00"]),
    ("utf16bom.txt", lambda: b"\xff\xfe" + TXT.encode("utf-16-le"), ["更换机房空调滤网"], ["\x00"]),
    ("utf8bom.txt", lambda: b"\xef\xbb\xbf" + TXT.encode("utf-8"), ["设备维护记录"], ["\ufeff"]),
    ("gbk.txt", lambda: TXT.encode("gbk"), ["巡检正常"], []),
]
BAD = [  # (上传名, 字节, 原因里必须出现)
    ("方案.wps", lambda: b"\xd0\xcf\x11\xe0" + bytes(600), "另存为"),
    ("资料.rar", lambda: b"Rar!" + bytes(64), "压缩包"),
    ("图纸.vsdx", lambda: b"PK\x03\x04" + bytes(300), "不支持"),
    ("假文本.txt", lambda: bytes(range(256)) * 8, "二进制"),
]


def scanned_pdf():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (600, 800), "white").save(buf, format="PDF")
    return buf.getvalue()


def fake_encrypted_docx():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("EncryptionInfo", "x")
        z.writestr("EncryptedPackage", "y")
    return buf.getvalue()

_FONT = os.path.join(os.path.dirname(HERE), "portal", "public", "fonts", "NotoSansSC-VF.ttf")


def _scan_png(lines, size=(1000, 320)):
    """现场渲染一张「扫描页」图片（白底黑字，仓库入库的思源黑体；不依赖测试机字体）。"""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", size, "white")
    font = ImageFont.truetype(_FONT, 40)
    try:
        font.set_variation_by_axes([400])            # 可变字体默认细体：调到常规字重，贴近印刷扫描件
    except Exception:
        pass
    d = ImageDraw.Draw(im)
    for i, line in enumerate(lines):
        d.text((40, 40 + i * 80), line, fill=(10, 10, 10), font=font)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def docx_of_pictures(pictures):
    """只有图片、没有文字层的 Word（扫描件的常见形态：每张图一页）。"""
    from docx import Document
    from docx.shared import Inches
    doc = Document()
    for i, blob in enumerate(pictures):
        doc.add_picture(io.BytesIO(blob), width=Inches(5))
        if i < len(pictures) - 1:
            doc.add_page_break()
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def docx_of_text(paragraphs):
    """纯文字的 Word（多附件用例里当「另一份文件」）。"""
    from docx import Document
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def scanned_card():
    """身份证式扫描件：正反两面各一张图。"""
    return docx_of_pictures([
        _scan_png(["中华人民共和国居民身份证", "签发机关 汉海市公安局", "有效期限 2026.01.01-2036.01.01"]),
        _scan_png(["姓名 张三", "住址 汉海市明微区瀚海路 1 号", "公民身份号码 110101199001011234"])])


QUOTE = ["报价单编号 BJ-2026-1347", "产品 中科可控W40P服务器", "单价 386500 元  数量 2 台"]


def quote_png():
    """报价单式图片（白底黑字三行）。"""
    return _scan_png(QUOTE, size=(1100, 320))


def alpha_png():
    """透明底 PNG（黑字、透明背景）：不先压成白底，识别引擎把透明处当黑底，一个字都认不出。"""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGBA", (1000, 140), (0, 0, 0, 0))
    font = ImageFont.truetype(_FONT, 40)
    try:
        font.set_variation_by_axes([400])
    except Exception:
        pass
    ImageDraw.Draw(im).text((40, 40), QUOTE[0], fill=(10, 10, 10), font=font)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def icon_png():
    """图标级小图（40×40 白块）：不是可识别的位图。"""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buf, format="PNG")
    return buf.getvalue()


def chat_events(token, body, timeout=420):
    """/api/chat/stream 读到流结束，返回 (状态码, 事件列表)。带图的轮次先读图（视觉理解一图可达
    200 秒）再生成，超时按冷启动 + 读图留足。"""
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, code = r.read().decode("utf-8", "replace"), r.status
    except urllib.error.HTTPError as e:
        return e.code, []
    evs = []
    for part in raw.split("\n\n"):
        line = next((ln for ln in part.split("\n") if ln.startswith("data: ")), None)
        if line and line[6:] != "[DONE]":
            try:
                evs.append(json.loads(line[6:]))
            except ValueError:
                pass
    return code, evs


def answer_of(evs):
    return "".join(e.get("text", "") for e in evs if e.get("type") == "delta")


def gbk_zip():
    """手工拼 zip：文件名按 GBK 字节原样写入、不打 UTF-8 标志（国产压缩工具的常见形态）。
    Python 的 zipfile 写非 ASCII 名时会自动打 UTF-8 标志，造不出这种包。"""
    out, central = bytearray(), bytearray()
    for name, data in [("资料/差旅制度摘要.txt".encode("gbk"), "差旅住宿标准处级及以下450元。\n".encode() * 6),
                       ("经费预算.xls".encode("gbk"), rd("budget97.xls")),
                       ("病毒.exe".encode("gbk"), b"MZ..."), (b"readme.docx", rd("policy97.doc"))]:
        crc, n, off = zlib.crc32(data) & 0xFFFFFFFF, len(data), len(out)
        out += struct.pack("<4s5H3I2H", b"PK\x03\x04", 20, 0, 0, 0, 0, crc, n, n, len(name), 0) + name + data
        central += struct.pack("<4s6H3I5H2I", b"PK\x01\x02", 20, 20, 0, 0, 0, 0, crc, n, n,
                               len(name), 0, 0, 0, 0, 0, off) + name
    out += central + struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 4, 4, len(central), len(out), 0)
    return bytes(out)


# ---------------- U. 进程内解析器 ----------------
def unit_part():
    import tempfile
    from hanhai_server.textproc import extract_text_detail
    tmp = tempfile.mkdtemp(prefix="hh_upfmt_")
    for i, (name, data, must, must_not) in enumerate(SAMPLES):
        p = os.path.join(tmp, f"s{i}" + os.path.splitext(name)[1])     # 落盘用 ASCII 名，扩展名不变
        with open(p, "wb") as f:
            f.write(data())
        text, why = extract_text_detail(p, name)
        miss = [m for m in must if m not in text]
        leak = [m for m in must_not if m in text]
        check(f"U {name} 解析", text.strip() and not miss and not leak, f"原因={why} 缺={miss} 多={leak}")
    # 「怎么怎么办」的提示是白名单（路由层）给的，解析器本身只负责「读不出 + 给个原因」；提示措辞在 K2 的接口层断言
    for i, (name, data, _word) in enumerate(BAD + [("扫描件.pdf", scanned_pdf, "文字层"), ("密码保护.docx", fake_encrypted_docx, "密码")]):
        p = os.path.join(tmp, f"b{i}" + os.path.splitext(name)[1])
        with open(p, "wb") as f:
            f.write(data())
        text, why = extract_text_detail(p, name)
        check(f"U {name} 读不出并给原因", not text.strip() and bool(why), f"字数={len(text)} 原因={why}")


# ---------------- K + A. 入库与附件 ----------------
def api_part():
    st, r = call("POST", "/api/auth/login", {"username": USER, "password": PWD})
    if st != 200:
        raise SystemExit(f"login {USER} failed: {st} {r}")
    tok = r["token"]
    kb_id = None
    try:
        st, kb = call("POST", "/api/kb/spaces", {"name": "上传链路验证库-自动删除", "embed_model": ""}, tok)
        kb_id = kb.get("id")
        check("K0 临时库创建", bool(kb_id), kb)

        # K1 各格式入库：全部成功，切片里有真内容
        st, res = upload("/api/kb/documents/batch", {"kb_id": str(kb_id)},
                         [("files", n, d()) for n, d, _m, _x in SAMPLES], tok)
        by = {x["filename"]: x for x in (res.get("results") or [])}
        failed = [(n, by.get(n, {}).get("error")) for n, _d, _m, _x in SAMPLES if not by.get(n, {}).get("ok")]
        check(f"K1 {len(SAMPLES)} 种格式全部入库成功", st == 200 and res.get("count") == len(SAMPLES), failed or res)
        text = {}
        for name, _d, must, must_not in SAMPLES:
            info = by.get(name) or {}
            if not info.get("doc_id"):
                continue
            _s, chs = call("GET", f"/api/kb/documents/{info['doc_id']}/chunks", token=tok)
            text[name] = "\n".join((c.get("content", "") if isinstance(c, dict) else str(c)) for c in (chs or []))
        check("K1b 入库切片：关键字都在、垃圾都没进来",
              all(not [m for m in must if m not in text.get(n, "")] and not [x for x in must_not if x in text.get(n, "")]
                  for n, _d, must, must_not in SAMPLES),
              [(n, [m for m in must if m not in text.get(n, "")]) for n, _d, must, _must_not in SAMPLES
               if [m for m in must if m not in text.get(n, "")]][:3])
        check("K1c 老版 Word 页眉页脚只出现一次", text.get("制度.doc", "").count("内部资料 注意保存") == 1)
        check("K1d xls / 改名 xlsx / ods 三者切片逐字一致",
              text.get("budget97.xls") and text["budget97.xls"] == text.get("预算_改名.xls"))
        check("K1e 切片里没有 NUL/控制符", not any(re.search(r"[\x00-\x08\x0b\x0e-\x1f]", t) for t in text.values()))

        # K2 读不出内容的：逐文件给原因，无一入库
        cases = BAD + [("扫描件.pdf", scanned_pdf, "文字层"), ("密码保护.docx", fake_encrypted_docx, "密码"),
                       ("坏文档.docx", lambda: b"PK\x03\x04" + bytes(64), "解析失败")]
        st, res = upload("/api/kb/documents/batch", {"kb_id": str(kb_id)}, [("files", n, d()) for n, d, _w in cases], tok)
        got = {x["filename"]: x for x in (res.get("results") or [])}
        check("K2a 读不出内容的全部拒绝、无一入库", st == 200 and res.get("count") == 0 and len(got) == len(cases), res)
        for name, _d, word in cases:
            check(f"K2b {name} → 原因含「{word}」", not got.get(name, {}).get("ok") and word in got.get(name, {}).get("error", ""),
                  got.get(name))

        # K3 zip：GBK 文件名还原入库；非文档成员跳过并告知
        st, res = upload("/api/kb/documents/batch", {"kb_id": str(kb_id)}, [("files", "项目资料.zip", gbk_zip())], tok)
        ok = {x["filename"] for x in (res.get("results") or []) if x.get("ok")}
        skip = [x for x in (res.get("results") or []) if x.get("skipped")]
        check("K3a zip 内 GBK 中文文件名正确还原并入库", {"差旅制度摘要.txt", "经费预算.xls", "readme.docx"} <= ok, sorted(ok))
        check("K3b 非文档成员跳过且如实告知", len(skip) == 1 and skip[0]["skipped"] == ["病毒.exe"], res.get("results"))

        # A 对话附件
        st, r = upload("/api/files", {}, [("file", "制度.doc", rd("policy97.doc"))], tok)
        check("A1 老版 Word 作对话附件：上传即解析出文字", st == 200 and r.get("text_chars", 0) > 200 and "reason" not in r, r)
        st, r = upload("/api/files", {}, [("file", "扫描件.pdf", scanned_pdf())], tok)
        check("A2 扫描件附件：0 字并带回原因", st == 200 and r.get("text_chars") == 0 and "文字层" in r.get("reason", ""), r)
        for name, data, word in [("方案.wps", BAD[0][1](), "另存为"), ("资料.zip", gbk_zip(), "不支持")]:
            st, r = upload("/api/files", {}, [("file", name, data)], tok)
            check(f"A3 {name} 附件被拒且提示含「{word}」", st == 400 and word in str(r.get("detail", "")), r)

        # S 扫描件（2026-11-26）：Word 里只有图片——自动识别图里的文字；图里没字 / 没有图的照旧拒绝
        st, r = upload("/api/files", {}, [("file", "证件扫描件.docx", scanned_card())], tok)
        check("S1 只有图片的 Word 作对话附件：上传即识别出图里的文字",
              st == 200 and r.get("text_chars", 0) > 40 and "reason" not in r, r)
        st, res = upload("/api/kb/documents/batch", {"kb_id": str(kb_id)},
                         [("files", n, d) for n, d in (
                             ("证件扫描件.docx", scanned_card()),
                             ("空白扫描页.docx", docx_of_pictures([_scan_png([], size=(600, 800))])),
                             ("无字稿.docx", docx_of_pictures([])))], tok)
        got = {x["filename"]: x for x in (res.get("results") or [])}
        info = got.get("证件扫描件.docx") or {}
        _s, chs = call("GET", f"/api/kb/documents/{info['doc_id']}/chunks", token=tok) if info.get("doc_id") else (0, [])
        chunks = "\n".join(c.get("content", "") if isinstance(c, dict) else str(c) for c in (chs or []))
        check("S2 扫描件入库成功，图里的字进了切片（按图片分块）",
              bool(info.get("ok")) and "签发机关" in chunks and "公民身份号码" in chunks and "【图片" in chunks,
              (got, chunks[:80]))
        blank, empty = got.get("空白扫描页.docx") or {}, got.get("无字稿.docx") or {}
        check("S3 图里没字 / 没有图的照旧拒绝，原因说清试过识别",
              not blank.get("ok") and "图片的文字识别也没有结果" in blank.get("error", "")
              and not empty.get("ok") and "找不到可识别的图片" in empty.get("error", ""), (blank, empty))

        # I 对话图片附件（2026-11-27）：图片先整理再识别；读不出时平台直接说明；带图提问拿得到图里的内容；
        #   配了视觉端点时读图期间发 progress（界面提示 + 流心跳），同一张图第二轮走缓存不再重算
        st, r = upload("/api/files", {}, [("file", "透明底.png", alpha_png())], tok)
        check("I1 透明底 PNG 作对话附件：压成白底后识别出文字（不整理时 0 字）",
              st == 200 and r.get("text_chars", 0) > 10 and "reason" not in r, r)
        st, r = upload("/api/files?warm=1", {}, [("file", "报价单.png", quote_png())], tok)
        check("I2 对话页上传图片（warm=1）照常返回", st == 200 and r.get("text_chars", 0) > 20, r)
        fid_quote = r.get("id")
        st, r = upload("/api/files", {}, [("file", "图标.png", icon_png())], tok)
        fid_icon = r.get("id")
        check("I3 图标级小图：0 字并带回原因",
              st == 200 and r.get("text_chars") == 0 and "没有识别出文字" in r.get("reason", ""), r)
        st, evs = chat_events(tok, {"query": "附件图片里写了什么？", "kb_ids": [], "file_id": r.get("id"),
                                    "caps": {"agent": False, "i2t": False}, "think": False})
        ans = answer_of(evs)
        check("I4 读不出的图片：平台直接说明（不说「文字版 PDF」）",
              st == 200 and "无法读取图片《图标.png》" in ans and "更清晰的图片" in ans and "文字版 PDF" not in ans,
              ans[:120])
        st, evs = chat_events(tok, {"query": "附件图片里的报价单编号是什么？只答编号。", "kb_ids": [],
                                    "file_id": fid_quote, "caps": {"agent": False, "i2t": False}, "think": False})
        ans = answer_of(evs)
        check("I5 带图提问（只用文字识别）：答出图里的编号", st == 200 and "BJ-2026-1347" in ans, ans[:120])
        t0 = time.time()
        st, evs = chat_events(tok, {"query": "附件图片里的单价是多少？只答数字。", "kb_ids": [],
                                    "file_id": fid_quote, "caps": {"agent": False, "i2t": True}, "think": False})
        secs1, ans = time.time() - t0, answer_of(evs)
        check("I6 带图提问（视觉理解 + 文字识别）：答出图里的单价", st == 200 and "386500" in ans, ans[:120])
        prog = [e for e in evs if e.get("type") == "progress"]
        conv_id = next((e.get("conv_id") for e in evs if e.get("type") == "meta"), None)
        if prog or secs1 > 3:
            # 读图超过 1.5 秒就该发进度：没发说明流在干等（前端 120 秒空闲看门狗会断开）
            check("I6b 读图期间发 progress（界面提示 + 流心跳），且早于正文",
                  bool(prog) and all("正在识别" in e.get("text", "") and "图片" in e.get("text", "") for e in prog)
                  and evs.index(prog[0]) < next((i for i, e in enumerate(evs) if e.get("type") == "delta"), 10 ** 6),
                  [e.get("text") for e in prog[:2]] or f"{secs1:.1f}s")
            t0 = time.time()
            st, evs2 = chat_events(tok, {"query": "附件图片里的数量是多少？只答数字。", "kb_ids": [],
                                         "file_id": fid_quote, "conv_id": conv_id,
                                         "caps": {"agent": False, "i2t": True}, "think": False})
            check("I6c 同一张图第二轮：不再重算（无进度事件）且答出数量",
                  st == 200 and not [e for e in evs2 if e.get("type") == "progress"] and "2" in answer_of(evs2),
                  f"{time.time() - t0:.1f}s {answer_of(evs2)[:60]}")
        else:
            print("  [SKIP] 本实例该账号没有可用的视觉端点——视觉理解这一路未验证，不算通过")
        # I7 文字多的整页图片：首轮不等视觉理解（2 分钟级），按文字识别的结果直接回答
        st, r = upload("/api/files?warm=1", {}, [("file", "制度扫描件.png",
                                                  _scan_png([f"第{i + 1}条 出差住宿费实行城市分档管理，处级及以下每晚报销上限为500元。"
                                                             for i in range(10)], size=(1250, 880)))], tok)
        check("I7a 文字多的整页图片：上传即识别出文字", st == 200 and r.get("text_chars", 0) > 250, r)
        t0 = time.time()
        st, evs = chat_events(tok, {"query": "附件图片里每条的住宿费报销上限是多少？只答金额。", "kb_ids": [],
                                    "file_id": r.get("id"), "caps": {"agent": False, "i2t": True}, "think": False})
        secs, ans = time.time() - t0, answer_of(evs)
        check("I7b 文字多的图片首轮不等视觉理解（没有读图进度）且答出内容",
              st == 200 and "500" in ans and not [e for e in evs if e.get("type") == "progress"],
              f"{secs:.1f}s {ans[:60]}")

        # I8 一轮带多份附件（2026-11-27）：此前一轮只能带一份，传第二份会替换第一份
        st, r = upload("/api/files", {}, [("file", "值班制度.docx",
                                           docx_of_text(["本单位值班电话是 0100-123456。", "机房钥匙由王五保管。"]))], tok)
        fid_duty = r.get("id")
        check("I8a Word 附件上传", st == 200 and bool(fid_duty) and r.get("text_chars", 0) > 10, r)
        plain = {"agent": False, "i2t": False}

        def notes_of(evs):
            return [e.get("text", "") for e in evs if e.get("type") == "ctxnote"]

        st, evs = chat_events(tok, {"query": "两份附件里：值班电话是多少？报价单编号是多少？分两行回答，只写结果。",
                                    "kb_ids": [], "file_ids": [fid_duty, fid_quote], "caps": plain, "think": False})
        ans = answer_of(evs)
        check("I8b 一轮带两份附件（Word + 图片）：两份的内容都答出来",
              st == 200 and "0100-123456" in ans and "BJ-2026-1347" in ans, ans[:160])
        conv_m = next((e.get("conv_id") for e in evs if e.get("type") == "meta"), None)
        _s, hist = call("GET", f"/api/chat/history/{conv_m}", token=tok)
        um = next((m for m in (hist.get("messages") or []) if m.get("role") == "user"), {})
        check("I8c 历史记录按份保存附件名", (um.get("meta") or {}).get("files") == ["值班制度.docx", "报价单.png"],
              um.get("meta"))
        st, r = upload("/api/files", {}, [("file", "空白图.png", icon_png())], tok)
        fid_blank = r.get("id")
        st, evs = chat_events(tok, {"query": "值班电话是多少？只答电话。", "kb_ids": [],
                                    "file_ids": [fid_blank, fid_duty], "caps": plain, "think": False})
        ans, notes = answer_of(evs), notes_of(evs)
        check("I8d 多份里有一份读不出：其余照常回答，并提示是哪一份读不出",
              st == 200 and "0100-123456" in ans and any("空白图.png" in n and "读不出" in n for n in notes), (ans[:80], notes[:2]))
        st, evs = chat_events(tok, {"query": "附件里写了什么？", "kb_ids": [],
                                    "file_ids": [fid_blank, fid_icon], "caps": plain, "think": False})
        ans = answer_of(evs)
        check("I8e 多份全都读不出：平台逐份说明（不调模型）",
              st == 200 and "这 2 份附件都读不出内容" in ans and "空白图.png" in ans and "图标.png" in ans, ans[:120])
        st, evs = chat_events(tok, {"query": "值班电话是多少？只答电话。", "kb_ids": [],
                                    "file_id": fid_duty, "file_ids": [fid_duty], "caps": plain, "think": False})
        conv_m = next((e.get("conv_id") for e in evs if e.get("type") == "meta"), None)
        _s, hist = call("GET", f"/api/chat/history/{conv_m}", token=tok)
        um = next((m for m in (hist.get("messages") or []) if m.get("role") == "user"), {})
        check("I8f 新字段 file_ids 与旧字段 file_id 给了同一份：合并去重",
              st == 200 and "0100-123456" in answer_of(evs) and (um.get("meta") or {}).get("files") == ["值班制度.docx"],
              (um.get("meta") or {}).get("files"))
        st, r = call("POST", "/api/chat/stream", {"query": "测试", "kb_ids": [], "file_ids": list(range(1, 12))}, token=tok)
        check("I8g 超过上限（11 份）：400 并说明上限", st == 400 and "10 份" in str(r.get("detail", "")), (st, r))
        st, r = call("POST", "/api/chat/stream", {"query": "测试", "kb_ids": [], "file_ids": [fid_duty, 99999999]}, token=tok)
        check("I8h 多份里有一份不存在：整轮 404，不带其余附件继续", st == 404 and r.get("detail") == "附件不存在", (st, r))
    finally:
        if kb_id:
            st, _ = call("DELETE", f"/api/kb/spaces/{kb_id}", token=tok)
            check("Z 清理临时库", st == 200, st)
        call("POST", "/api/auth/logout", {}, tok)


if __name__ == "__main__":
    whitelist_part()
    unit_part()
    api_part()
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner=USER, since=_CU_T0)
        _cu.register("files", owner=USER, since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n== upload_formats_e2e：{PASS[0]} 通过 / {PASS[1]} 失败 ==")
    sys.stdout.flush()
    sys.exit(1 if PASS[1] else 0)
