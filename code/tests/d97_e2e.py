# -*- coding: utf-8 -*-
"""D97 F-A 样式包（①②）：styles.py 注册表 · 沙箱参数化渲染 · /api/styles · 导出链 style 透传。

默认包 gov-red 参数为空=worker 现行常量（纯重构断言：默认导出与 D70 版式一致）；
科技蓝/极简黑白/商务深蓝在 docx/pptx/xlsx 产物 XML 中可验证（字体/强调色/表头底色）。"""
import io
import json
import os
import time
import urllib.request
import urllib.error
import zipfile

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
PASS = [0, 0]


def call(m, p, b=None, t=None, timeout=60):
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


def login(u, p=None):
    p = p or creds.seed_pwd(u)
    return call("POST", "/api/auth/login", {"username": u, "password": p})[1]["token"]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def src_contains(path, needle):
    try:
        with open(path, encoding="utf-8") as f:
            return needle in f.read()
    except OSError:
        return False


SRV = r"E:\hanhai\code\server\hanhai_server"
WEB = r"E:\hanhai\code\portal\src"

# ===== 1. 源码锚点 =====
check("styles.py 注册表四包", all(src_contains(SRV + r"\styles.py", k)
      for k in ('"gov-red"', '"tech-blue"', '"minimal-bw"', '"business-navy"')))
check("sandbox worker 消费 extra.style", src_contains(SRV + r"\sandbox.py", 'extra.get("style")'))
check("sandbox _gw_para 默认值改运行期取值", src_contains(SRV + r"\sandbox.py",
      "Pt(LINE_PT if line is None else line)"))
check("chat.py /styles 目录端点", src_contains(SRV + r"\routers\chat.py", '"/styles"'))
check("Chat.vue 样式下拉", src_contains(WEB + r"\views\Chat.vue", "stylePacks"))

# ===== 2. 目录端点 =====
tz = login("zhang")
st, r = call("GET", "/api/styles", None, tz)
_ids = [s.get("id") for s in (r.get("styles") or [])]
check("GET /api/styles 四包", st == 200 and _ids ==
      ["gov-red", "tech-blue", "minimal-bw", "business-navy"], (st, _ids))

# ===== 3. 造一条含表格的回答（30B 默认档，流式取 saved msg_id） =====
_q = ("# 差旅报销测试说明\n\n请写两段关于差旅报销流程的说明，"
      "并给出一个 Markdown 表格（三列：项目/标准/说明，三行数据）。")
req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
req.add_header("Content-Type", "application/json")
req.add_header("Authorization", "Bearer " + tz)
body = json.dumps({"query": _q, "kb_ids": []}).encode()
msg_id = None
with urllib.request.urlopen(req, body, timeout=300) as resp:
    for ln in resp:
        ln = ln.decode("utf-8", "replace").strip()
        if ln.startswith("data: "):
            d = json.loads(ln[6:])
            if d.get("type") == "saved" and d.get("msg_id"):
                msg_id = d["msg_id"]
check("流式回答已保存", bool(msg_id), msg_id)


def gen_art(fmt, style):
    """走导出端点生成产物并下载字节；返回 (status, bytes)。"""
    ep = "/api/chat/toppt" if fmt == "pptx" else "/api/chat/todoc"
    b = {"msg_id": msg_id, "style": style}
    if fmt != "pptx":
        b["fmt"] = fmt
    st, r = call("POST", ep, b, tz)
    if st != 200:
        return st, b""
    for _ in range(20):                       # 产物异步：409=生成中间隔重试（镜像前端口径）
        rq = urllib.request.Request(BASE + f"/api/jobs/{r['id']}/artifact")
        rq.add_header("Authorization", "Bearer " + tz)
        try:
            with urllib.request.urlopen(rq, timeout=30) as a:
                return 200, a.read()
        except urllib.error.HTTPError as e:
            if e.code != 409:
                return e.code, b""
            time.sleep(1.5)
    return 409, b""


def zip_text(data, *parts):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return "".join(z.read(n).decode("utf-8", "replace")
                       for n in z.namelist() if any(p in n for p in parts))


if msg_id:
    # ===== 4. 科技蓝 docx：字体/强调色/表头底色进产物 XML =====
    st, data = gen_art("docx", "tech-blue")
    xml = zip_text(data, "document.xml") if st == 200 and data[:2] == b"PK" else ""
    check("tech-blue docx 生成", st == 200 and bool(xml), st)
    check("tech-blue 字体=微软雅黑", "微软雅黑" in xml, xml[:120])
    check("tech-blue 强调色 1F5AA8", "1F5AA8" in xml)
    check("tech-blue 表头底色 DEEAF6", "DEEAF6" in xml)

    # ===== 5. 默认（空样式）docx：与 D70 公文版式一致（纯重构护栏） =====
    st, data = gen_art("docx", "")
    # 注：正文 run 级字体是表格宋体；仿宋=Normal/标题样式，落在 styles.xml——两处都查
    xml = zip_text(data, "document.xml", "styles.xml") if st == 200 and data[:2] == b"PK" else ""
    check("默认 docx 生成", st == 200 and bool(xml), st)
    check("默认字体=仿宋（公文正文，styles.xml）", "仿宋" in xml)
    check("默认表头底色 D9D9D9", "D9D9D9" in xml)
    check("默认无强调色残留", "1F5AA8" not in xml and "DEEAF6" not in xml)

    # ===== 6. 非法样式 400 =====
    st, r = call("POST", "/api/chat/todoc", {"msg_id": msg_id, "fmt": "docx",
                                             "style": "nope"}, tz)
    check("非法样式包 400", st == 400 and "样式包不存在" in str(r.get("detail", "")), (st, r))

    # ===== 7. 商务深蓝 pptx：标题强调色 =====
    st, data = gen_art("pptx", "business-navy")
    xml = zip_text(data, "slide") if st == 200 and data[:2] == b"PK" else ""
    check("business-navy pptx 生成", st == 200 and bool(xml), st)
    check("business-navy 标题色 17375E", "17375E" in xml)

    # ===== 8. 极简黑白 xlsx：表头底色 =====
    st, data = gen_art("xlsx", "minimal-bw")
    xml = zip_text(data, "styles.xml", "sheet") if st == 200 and data[:2] == b"PK" else ""
    check("minimal-bw xlsx 生成", st == 200 and bool(xml), st)
    check("minimal-bw 表头底色 EFEFEF", "EFEFEF" in xml)

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="zhang", since=_CU_T0)
        _cu.register("doc_jobs", owner="zhang", since=_CU_T0H)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

print(f"\n{PASS[0]} PASS / {PASS[1]} FAIL")
exit(1 if PASS[1] else 0)
