# -*- coding: utf-8 -*-
"""D139 对话出稿意图继承 + 文档水印策略（真引擎 E2E，账号 chateval）。

A 源码锚点（不占引擎）
B 策略接口（仅当给了 PWD_SYS + SYS_USER 才在线上跑；否则 SKIP——别拿演示号登）
C 真引擎继承链（快照 Setting doc_wm → optional → 断言 → 还原）：
   ①「写一份…通知，出pdf」wm=true   → PDF 带操作人水印
   ②「美化一下」wm=false            → 同名 PDF、无水印
   ③「这个样式不好看，换个样式」     → PDF、样式变化、note 告知
   ④「转成10页ppt」                 → pptx（点名别的格式以点名为准）
   ⑤「谢谢，不用出文件」             → 无产物
   ⑥「用科技蓝重新出一版」           → pptx + tech-blue（继承格式 + 点名样式）
   ⑦「写一份关于节约用水的通知，出pdf」→ PDF 且不沿用旧文件名（另起新稿）
用法：python -X utf8 d139_docwm_e2e.py   [BASE=http://127.0.0.1:8000] [ONLY=A|C]
Setting 直写数据库（PG 用 .env.pg；隔离实例给 HANHAI_DB_PATH 则改 sqlite），结束无论成败都还原。"""
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
ONLY = os.environ.get("ONLY", "")
PASS = [0, 0]
OWNER = os.environ.get("D139_USER", "chateval")


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:300]))
    sys.stdout.flush()


def skip(name, why=""):
    print(f"SKIP {name}  {why}")
    sys.stdout.flush()


def call(m, p, b=None, t=None, timeout=60, raw=False):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            return r.status, (data if raw else json.loads(data or b"{}"))
    except urllib.error.HTTPError as e:
        data = e.read()
        try:
            return e.code, (data if raw else json.loads(data or b"{}"))
        except Exception:
            return e.code, data[:200]


def login(u, p=None):
    p = p or os.environ.get("PWD_" + u.upper()) or creds.eval_pwd()
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (st, r)
    return r["token"]


# ===== Setting 读写（快照 / 改 / 还原） =====
class SettingDb:
    def __init__(self):
        self.kind = None
        if os.environ.get("HANHAI_DB_PATH"):
            self.kind = "sqlite"
            self.conn = sqlite3.connect(os.environ["HANHAI_DB_PATH"])
            self.q = "?"
        else:
            import psycopg
            t = open(r"E:\hanhai\code\server\.env.pg", encoding="utf-8").read()
            url = re.search(r"HANHAI_PG_URL=(.+)", t).group(1).strip().strip('"').strip("'")
            self.conn = psycopg.connect(url.replace("postgresql+asyncpg://", "postgresql://"))
            self.kind = "pg"
            self.q = "%s"

    def get(self, key):
        cur = self.conn.cursor()
        cur.execute(f"SELECT value FROM settings WHERE key={self.q}", (key,))
        row = cur.fetchone()
        cur.close()
        return row[0] if row else None

    def set(self, key, value):
        cur = self.conn.cursor()
        cur.execute(f"INSERT INTO settings(key, value, updated_by) VALUES({self.q}, {self.q}, 'd139_e2e') "
                    f"ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value", (key, value))
        self.conn.commit()
        cur.close()

    def delete(self, key):
        cur = self.conn.cursor()
        cur.execute(f"DELETE FROM settings WHERE key={self.q}", (key,))
        self.conn.commit()
        cur.close()

    def close(self):
        self.conn.close()


def restore(db, snap):
    if snap is None:
        db.delete("doc_wm")
    else:
        db.set("doc_wm", snap)
    db.close()


def stream(tok, query, conv_id=None, wm=None, kb_ids=(), timeout=420):
    """发一轮，收齐事件；返回 {conv_id, msg_id, artifact, text, error}。"""
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + tok)
    body = {"query": query, "kb_ids": list(kb_ids), "think": False}
    if conv_id:
        body["conv_id"] = conv_id
    if wm is not None:
        body["wm"] = wm
    out = {"conv_id": conv_id, "msg_id": None, "artifact": None, "text": "", "error": None}
    with urllib.request.urlopen(req, json.dumps(body).encode(), timeout=timeout) as resp:
        for ln in resp:
            ln = ln.decode("utf-8", "replace").strip()
            if not ln.startswith("data: "):
                continue
            try:
                d = json.loads(ln[6:])
            except Exception:
                continue
            tp = d.get("type")
            if tp == "meta":
                out["conv_id"] = d.get("conv_id")
            elif tp == "saved":
                out["msg_id"] = d.get("msg_id")
            elif tp == "artifact":
                out["artifact"] = d
            elif tp == "delta":
                out["text"] += d.get("text", "") or d.get("v", "") or ""
            elif tp == "error":
                out["error"] = d
    return out


def artifact_bytes(tok, jid, tries=20):
    for _ in range(tries):
        st, blob = call("GET", f"/api/jobs/{jid}/artifact", t=tok, raw=True, timeout=60)
        if st == 200:
            return blob
        if st != 409:
            raise AssertionError(f"artifact {jid} → {st} {blob[:120]}")
        time.sleep(1.5)
    raise AssertionError(f"artifact {jid} 一直 409")


def pdf_text(blob):
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(blob)).pages)


def pptx_text(blob):
    import zipfile
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        return "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                       if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))


# ===== A. 源码锚点 =====
def seg_a():
    print("== A 源码锚点 ==")
    SRV = r"E:\hanhai\code\server\hanhai_server"
    WEB = r"E:\hanhai\code\portal\src"

    def has(p, s):
        try:
            return s in open(p, encoding="utf-8").read()
        except OSError:
            return False
    check("chat.py 意图闸门函数", all(has(SRV + r"\routers\chat.py", k)
                                    for k in ("def _wants_revise", "def _explicit_fmt", "def _next_style",
                                              "def _wants_new_doc", "def _wants_no_doc")))
    check("chat.py wm/style 透传", all(has(SRV + r"\routers\chat.py", k)
                                    for k in ("resolve_wm(await doc_wm_mode(), body.wm)", "artifact_wm", "style=_style")))
    check("sandbox.py 水印策略", all(has(SRV + r"\sandbox.py", k)
                                for k in ("WM_MODES", "async def doc_wm_mode", "def resolve_wm", '"wm": wm')))
    check("worker 四处按 WM 开关", open(SRV + r"\sandbox_worker.py", encoding="utf-8").read().count("if WM") >= 3)
    check("admin.py POST /admin/docwm", has(SRV + r"\routers\admin.py", '"/admin/docwm"'))
    check("doc_tools 按策略", has(SRV + r"\tools\doc_tools.py", "resolve_wm(await doc_wm_mode(), None)"))
    check("前端：水印胶囊 / 三态 / setDocWm", all(has(WEB + k, s) for k, s in (
        (r"\components\PromptBox.vue", "wmOptional"), (r"\views\SysSet.vue", "docWm"),
        (r"\api.js", "setDocWm"), (r"\views\Chat.vue", "wmOptional.value ? wmOn.value : null"))))


# ===== B. 策略接口（可选） =====
def seg_b():
    print("== B 策略接口（sys） ==")
    su, sp = os.environ.get("SYS_USER"), os.environ.get("PWD_SYS")
    if not (su and sp):
        skip("B 段", "未给 SYS_USER / PWD_SYS（别拿演示号登；接口逻辑已由进程内 TestClient 单测覆盖）")
        return
    st = call("GET", "/healthz")[0]
    tok = login(su, sp)
    me = call("GET", "/api/me", t=tok)[1]
    check("/api/me 带 doc_wm", me.get("doc_wm") in ("always", "optional", "off"), me.get("doc_wm"))
    db = SettingDb()
    snap = db.get("doc_wm")
    try:
        for mode in ("optional", "off", "always"):
            st, r = call("POST", "/api/admin/docwm", {"mode": mode}, tok)
            check(f"POST docwm {mode}", st == 200 and r.get("doc_wm") == mode, (st, r))
        st, _ = call("POST", "/api/admin/docwm", {"mode": "bogus"}, tok)
        check("非法值 400", st == 400, st)
    finally:
        restore(db, snap)


# ===== C. 真引擎继承链 =====
def seg_c():
    print("== C 真引擎继承链（Setting 快照 → optional → 还原） ==")
    if call("GET", "/healthz")[0] != 200:
        skip("C 段", f"{BASE} 不在线")
        return
    tok = login(OWNER)
    db = SettingDb()
    snap = db.get("doc_wm")
    db.set("doc_wm", "optional")
    try:
        r1 = stream(tok, "写一份关于节约用电的会议通知，出pdf", wm=True)
        check("① 出 pdf：有产物", r1["artifact"] and r1["artifact"].get("ext") == "pdf", r1["error"] or r1["artifact"])
        if not r1["artifact"]:
            return
        conv = r1["conv_id"]
        a1 = r1["artifact"]
        check("① 响应 wm=true（optional 下按请求）", a1.get("wm") is True, a1)
        t1 = pdf_text(artifact_bytes(tok, a1["job_id"]))
        check("① PDF 文本含操作人水印", OWNER in t1, t1[:120].replace("\n", "|"))
        name1, style1 = a1["name"], a1.get("style", "")

        r2 = stream(tok, "美化一下", conv, wm=False)
        a2 = r2["artifact"] or {}
        check("② 「美化一下」→ 同格式 PDF", a2.get("ext") == "pdf", r2["error"] or a2 or r2["text"][:80])
        check("② 沿用上一份文件名", a2.get("name") == name1, (a2.get("name"), name1))
        check("② 同一会话", r2["conv_id"] == conv, (r2["conv_id"], conv))
        check("② 响应 wm=false", a2.get("wm") is False, a2)
        if a2.get("job_id"):
            t2 = pdf_text(artifact_bytes(tok, a2["job_id"]))
            check("② PDF 文本无操作人水印", OWNER not in t2, t2[:120].replace("\n", "|"))
            check("② 正文仍是通知（非修改说明）", ("通知" in t2) and len(t2) > 200, len(t2))

        r3 = stream(tok, "这个样式不好看，换个样式", conv, wm=True)
        a3 = r3["artifact"] or {}
        check("③ 「换个样式」→ PDF", a3.get("ext") == "pdf", r3["error"] or a3 or r3["text"][:80])
        check("③ 样式轮换到另一套", a3.get("style") and a3.get("style") != style1, (a3.get("style"), style1))
        check("③ note 告知已换成", "已换成" in (a3.get("note") or ""), a3.get("note"))

        r4 = stream(tok, "转成10页ppt", conv, wm=False)
        a4 = r4["artifact"] or {}
        check("④ 点名 ppt → pptx", a4.get("ext") == "pptx", r4["error"] or a4 or r4["text"][:80])
        if a4.get("job_id"):
            p4 = pptx_text(artifact_bytes(tok, a4["job_id"]))
            check("④ pptx 无水印（wm=false）", OWNER not in p4)
            # D153 起演示标题取模型的「# 演示标题」（不再是文件名「…的通知」）、正文按页重组——断言看的是
            # 「正文有实质章节内容、不是占位页」：页数够、有正文用词、没有「无正文内容」
            check("④ pptx 正文有章节内容（首章节保留修复）",
                  "用电" in p4 and len(p4) > 300 and "无正文内容" not in p4, f"len={len(p4)} {p4[:80]}")

        r5 = stream(tok, "谢谢，不用出文件，用两句话说一下你改了什么", conv)
        check("⑤ 「不用出文件」→ 无产物", r5["artifact"] is None, r5["artifact"])

        r6 = stream(tok, "用科技蓝重新出一版", conv, wm=True)
        a6 = r6["artifact"] or {}
        check("⑥ 「用科技蓝重新出一版」→ 继承 pptx + tech-blue",
              a6.get("ext") == "pptx" and a6.get("style") == "tech-blue", (a6.get("ext"), a6.get("style"), r6["error"]))

        r7 = stream(tok, "写一份关于节约用水的通知，出pdf", conv, wm=True)
        a7 = r7["artifact"] or {}
        check("⑦ 另起新稿：PDF 且不沿用旧文件名",
              a7.get("ext") == "pdf" and a7.get("name") != name1, (a7.get("ext"), a7.get("name"), name1))
        if a7.get("job_id"):
            check("⑦ always 之外 optional + wm=true 带水印", OWNER in pdf_text(artifact_bytes(tok, a7["job_id"])))

        # 历史回显：meta 里的 artifact_style / artifact_wm
        st, hs = call("GET", f"/api/chat/history/{conv}", t=tok)
        metas = [m.get("meta") or {} for m in hs["messages"] if m.get("role") == "assistant"]
        check("历史 meta 记录 artifact_style / artifact_wm",
              any("artifact_wm" in m for m in metas) and any(m.get("artifact_style") for m in metas), len(metas))
    finally:
        restore(db, snap)
        print("Setting doc_wm 已还原：", snap)


if __name__ == "__main__":
    if not ONLY or "A" in ONLY.upper():
        seg_a()
    if not ONLY or "B" in ONLY.upper():
        seg_b()
    if not ONLY or "C" in ONLY.upper():
        seg_c()
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner=OWNER, since=_CU_T0)
        _cu.register("doc_jobs", owner=OWNER, since=_CU_T0H)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n== D139 e2e: PASS={PASS[0]} FAIL={PASS[1]} ==")
    sys.exit(1 if PASS[1] else 0)
