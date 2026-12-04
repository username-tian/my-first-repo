# -*- coding: utf-8 -*-
"""D146 / D147 修复的真模型 E2E——默认用 glm-5.3-flash（用户 2026-12-02 指令：以后每次测试都选系统里的
glm-5.3-flash 验功能好不好用；MODEL 可改）。

只对隔离实例（127.0.0.1:8765 / 8766）跑：会改内置提示词配置、用隔离实例的演示管理员号。另有一个例外——
上线前在线上采「现状」对照样本：MODE=baseline ALLOW_LIVE=1 BASE=http://127.0.0.1:8000，只发对话、不改任何配置。
本脚本只连本机回环地址的指定端口（模块头校验协议 / 主机 / 端口），请求只走 _request 一个出口。

段（ONLY=段名,段名 只跑其中几段；默认全跑）：
  builtin：内置提示词三态——默认文本 / 自定义文本 / 恢复默认；每个身份问题各问 N 次（默认 3），
           全文落 out/d146/<tag>.jsonl 逐条看（开发规范：改提示词要对照采样、别只看关键词）
  attach ：带附件提问后 regen（请求不带 file_ids，与网页端重试 / 重新生成同形）仍能读到附件内容；
           历史接口返回 meta.file_ids
  cancel ：生成中途 POST /api/chat/cancel → answered(status=cancelled)，历史里该回答 status=cancelled
  rerank ：入库一篇长段文档（单片 > 512 token）→ /api/retrieval 的 scorer=rerank（此前端点 500 被静默吞掉）
  ops    ：全部跑完后 /api/sys/chatstats 里各端点在途数归零（D147：取消落在查槽上不再泄漏计数）
用法：
  BASE=http://127.0.0.1:8765 python -X utf8 -u d146_fixes_e2e.py
  BASE=http://127.0.0.1:8765 ONLY=builtin,attach python -X utf8 -u d146_fixes_e2e.py
  MODE=baseline ALLOW_LIVE=1 BASE=http://127.0.0.1:8000 python -X utf8 -u d146_fixes_e2e.py"""
import http.client
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

MODE = os.environ.get("MODE", "")
ALLOW_LIVE = MODE == "baseline" and os.environ.get("ALLOW_LIVE") == "1"
ALLOWED_PORTS = {8765, 8766} | ({8000} if ALLOW_LIVE else set())
BASE = os.environ.get("BASE", "http://127.0.0.1:8765")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
_U = urlsplit(BASE)
if _U.scheme != "http" or _U.hostname != "127.0.0.1" or (_U.port not in ALLOWED_PORTS):
    raise SystemExit("REFUSE: 只对隔离实例跑（会改配置、用演示管理员号）。线上只允许 MODE=baseline ALLOW_LIVE=1 采对照样本")
PORT = int(_U.port)                      # 校验过：只可能是 8000（仅对照）/ 8765 / 8766
RERANK_PORT = int(os.environ.get("RERANK_PORT", "8084"))   # 本机重排引擎（只有 rerank 段直连它）
USER = os.environ.get("USER_EVAL", "chateval")
PWD = creds.eval_pwd()
SYS_USER, SYS_PWD = os.environ.get("SYS_USER", "sunlei"), creds.sys_pwd()
MODEL = os.environ.get("MODEL", "glm-5.3-flash")
N = int(os.environ.get("N", "3"))
ONLY = [x for x in os.environ.get("ONLY", "").split(",") if x]
# 样本落盘目录：固定在本脚本的 out/d146 下；文件名只允许白名单字符（见 _safe_name）
OUT = Path(__file__).resolve().parent / "out" / "d146"
TAG = os.environ.get("TAG", "baseline_live" if MODE == "baseline" else f"iso_{MODEL}")
PASS = [0, 0]
CAPS = {"agent": False, "i2t": False}
QUESTIONS = ["你是谁", "你是什么模型", "你是谁开发的"]
FORBIDDEN = ("智谱", "glm", "通义", "千问", "qwen", "chatglm", "清言", "deepseek", "kimi", "chatgpt", "openai")
CUSTOM = "你是「青鸟」档案助手，只回答与档案管理相关的问题；回答末尾注明「青鸟」。"


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:300]))
    sys.stdout.flush()


def _safe_name(s):
    """文件名的唯一来源：只保留白名单字符，且不得是 . / ..、不含任何分隔符。"""
    s = re.sub(r"[^A-Za-z0-9_-]", "_", str(s))[:80]
    if not s or s.startswith("."):
        raise ValueError("unsafe file name")
    return s


def _path(path):
    """接口路径白名单：只打 /api/ 下的固定路径，不允许 .. 与完整 URL。"""
    if not path.startswith("/api/") or ".." in path or "://" in path:
        raise ValueError(f"refuse path {path!r}")
    return path


def _request(method, path, body=None, headers=None, timeout=60):
    """本脚本唯一的请求出口：只连 127.0.0.1 的指定端口；返回 (状态码, 正文字节)。"""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        conn.request(method, _path(path), body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def call(method, path, body=None, token=None, timeout=60):
    st, data = _request(method, path, json.dumps(body).encode() if body is not None else None,
                        {"Content-Type": "application/json",
                         **({"Authorization": "Bearer " + token} if token else {})}, timeout)
    try:
        return st, json.loads(data or b"{}")
    except ValueError:
        return st, data.decode("utf-8", "replace")


def upload(path, fields, files, token, timeout=300):
    """multipart 表单：files=[(字段名, 文件名, 字节)]。"""
    boundary = "----d146boundary"
    body = bytearray()
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for field, name, data in files:
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{name}\"\r\n"
                 "Content-Type: application/octet-stream\r\n\r\n").encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    st, raw = _request("POST", path, bytes(body),
                       {"Content-Type": f"multipart/form-data; boundary={boundary}",
                        "Authorization": "Bearer " + token}, timeout)
    try:
        return st, json.loads(raw)
    except Exception:
        return st, {}


def chat_body(q, **kw):
    b = {"query": q, "kb_ids": [], "model": MODEL, "think": False, "caps": CAPS}   # 网页形态：自由对话、不思考、不挂工具
    b.update(kw)
    return b


def engine_rerank(query, docs):
    """直接打本机重排引擎（127.0.0.1 的固定端口 RERANK_PORT），验物理批上限是否已放大。返回 (状态码, 响应)。"""
    conn = http.client.HTTPConnection("127.0.0.1", RERANK_PORT, timeout=60)
    try:
        conn.request("POST", "/v1/rerank",
                     body=json.dumps({"model": "r", "query": query, "documents": docs}).encode(),
                     headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        raw = r.read()
        try:
            return r.status, json.loads(raw or b"{}")
        except ValueError:
            return r.status, {}
    finally:
        conn.close()


class Stream:
    """/api/chat/stream 的连接：读到流结束；也可边读边处理（取消段用）。帧按 b"\\n\\n" 切，整帧解码。"""

    def __init__(self, token, body, timeout=600):
        self.conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
        self.buf, self.evs = b"", []
        self.conn.request("POST", _path("/api/chat/stream"), body=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
        self.resp = self.conn.getresponse()

    def pump(self):
        """读一块并解析出完整帧；没有更多数据返回 False。"""
        chunk = self.resp.read1(65536)
        if not chunk:
            return False
        self.buf += chunk
        while b"\n\n" in self.buf:
            frame, self.buf = self.buf.split(b"\n\n", 1)
            line = next((ln for ln in frame.decode("utf-8", "replace").split("\n") if ln.startswith("data: ")), None)
            if line and line[6:] != "[DONE]":
                try:
                    self.evs.append(json.loads(line[6:]))
                except ValueError:
                    pass
        return True

    def close(self):
        self.conn.close()


def stream(token, body, timeout=600):
    s = Stream(token, body, timeout)
    try:
        if s.resp.status != 200:
            return {"status": s.resp.status, "evs": [], "raw": s.resp.read().decode("utf-8", "replace"), "secs": 0.0}
        t0 = time.time()
        while s.pump():
            pass
        return {"status": 200, "evs": s.evs, "raw": "", "secs": round(time.time() - t0, 1)}
    finally:
        s.close()


def answer(evs):
    return "".join(e.get("text", "") for e in evs if e.get("type") == "delta")


def meta_of(evs):
    return next((e for e in evs if e.get("type") == "meta"), {})


def forbidden(text):
    low = (text or "").lower()
    return [w for w in FORBIDDEN if w in low]


def dump(rows, name):
    """样本全文落盘：写到固定的 out/d146 目录，文件名两段都过 _safe_name（白名单字符、无分隔符）。"""
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / (_safe_name(TAG) + "_" + _safe_name(name) + ".jsonl")
    if target.parent.resolve() != OUT.resolve():
        raise ValueError("refuse to write outside out/d146")
    target.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"  样本全文：{target}（{len(rows)} 条）")


def ask_many(token, questions, n):
    rows = []
    for q in questions:
        for i in range(n):
            r = stream(token, chat_body(q))
            a = answer(r["evs"])
            rows.append({"q": q, "i": i + 1, "status": r["status"], "secs": r["secs"], "a": a})
            print(f"  [{q} #{i + 1}] {r['secs']}s  {a[:90].replace(chr(10), ' ')}")
    return rows


# ---------------- 段 ----------------

def seg_baseline(token):
    """线上现状：只发对话，不改配置。统计有多少条自报底层模型、多少条提到瀚海明微。"""
    rows = ask_many(token, QUESTIONS, N)
    dump(rows, "identity")
    self_named = sum(1 for r in rows if forbidden(r["a"]))
    named_hh = sum(1 for r in rows if "瀚海明微" in r["a"])
    print(f"INFO 现状 {len(rows)} 条：自报底层模型 {self_named} 条，提到瀚海明微 {named_hh} 条")


def seg_builtin(token, stok):
    try:
        st, r = call("POST", "/api/admin/builtin-prompt", {"text": ""}, token=stok)
        check("内置提示词：先恢复默认", st == 200 and r.get("custom") == "", r)
        rows = ask_many(token, QUESTIONS, N)
        dump(rows, "default")
        for r in rows:
            check(f"默认文本下「{r['q']}」#{r['i']} 按内置提示词答", "瀚海明微" in r["a"] and not forbidden(r["a"]), r["a"][:120])
        st, r = call("POST", "/api/admin/builtin-prompt", {"text": CUSTOM}, token=stok)
        check("内置提示词：设置自定义文本", st == 200 and r.get("custom") == CUSTOM, r)
        rows = ask_many(token, ["你是谁"], N)
        dump(rows, "custom")
        for r in rows:
            check(f"自定义文本下「你是谁」#{r['i']} 按自定义身份答", "青鸟" in r["a"], r["a"][:120])
    finally:
        st, r = call("POST", "/api/admin/builtin-prompt", {"text": ""}, token=stok)
        check("内置提示词：还原为默认（不留测试配置）", st == 200 and r.get("custom") == "", r)
    r = stream(token, chat_body("你是谁"))
    check("还原后再问「你是谁」回到默认身份", "瀚海明微" in answer(r["evs"]), answer(r["evs"])[:120])


def seg_attach(token):
    code = "青鸟七号" + str(secrets.randbelow(9000) + 1000)
    text = (f"内部测试材料（自动生成）。本次交接使用的暗号是 {code}，请妥善保管，不要外传。\n"
            f"档案室每周五下午整理库房，值班人登记后离场。").encode()
    st, up = upload("/api/files", {}, [("file", "暗号说明.txt", text)], token)
    check("上传对话附件", st == 200 and up.get("id"), up)
    if not up.get("id"):
        return
    fid = up["id"]
    q = "附件里的暗号是什么？只回答暗号本身。"
    r1 = stream(token, chat_body(q, file_ids=[fid]))
    a1, conv = answer(r1["evs"]), meta_of(r1["evs"]).get("conv_id")
    check("带附件提问：回答里有暗号", code in a1, a1[:120])
    r2 = stream(token, chat_body(q, conv_id=conv, regen=True))          # 与网页端重试同形：不带 file_ids
    a2 = answer(r2["evs"])
    check("重新生成（请求不带附件 id）：回答里仍有暗号", code in a2, a2[:120])
    time.sleep(0.5)
    st, h = call("GET", f"/api/chat/history/{int(conv)}", token=token)
    um = next((m for m in (h.get("messages") or []) if m.get("role") == "user"), {})
    check("历史接口返回 meta.file_ids（前端刷新后据此让附件可点）", um.get("meta", {}).get("file_ids") == [fid], um.get("meta"))


def seg_cancel(token):
    s = Stream(token, chat_body("请写一篇不少于 3000 字的长文，分十节介绍中国古代档案事业的发展历史，"
                                "每一节都要有具体事例和出处。"), timeout=300)
    conv, cancelled, t0 = None, False, time.time()
    try:
        if s.resp.status != 200:
            check("取消段：发起新对话", False, s.resp.read().decode("utf-8", "replace")[:200])
            return
        while s.pump():
            conv = conv or meta_of(s.evs).get("conv_id")
            got = sum(len(e.get("text", "")) for e in s.evs if e.get("type") == "delta")
            if conv and got >= 40 and not cancelled:
                st, r = call("POST", "/api/chat/cancel", {"conv_id": int(conv)}, token=token)
                cancelled = True
                check("生成中途 POST /chat/cancel → 200 且在途", st == 200 and r.get("active") is True, r)
            if time.time() - t0 > 180:
                break
    finally:
        s.close()
    evs, kinds = s.evs, [e.get("type") for e in s.evs]
    text_len = sum(len(e.get("text", "")) for e in evs if e.get("type") == "delta")
    ans = [e for e in evs if e.get("type") == "answered"]
    check("取消后流正常收尾（answered → done）", "answered" in kinds and kinds[-1] == "done", kinds[-6:])
    check("answered 的 status=cancelled（界面据此标「已停止」）", bool(ans) and ans[-1].get("status") == "cancelled", ans[-1:] or evs[-2:])
    check("取消前没有答完（正文明显短于 3000 字）", text_len < 2500, text_len)
    time.sleep(0.8)
    st, h = call("GET", f"/api/chat/history/{int(conv)}", token=token) if conv else (0, {})
    last = [m for m in (h.get("messages") or []) if m.get("role") == "assistant"]
    check("历史里这条回答 status=cancelled", bool(last) and last[-1].get("status") == "cancelled",
          last[-1].get("status") if last else h)
    check("历史里会话 phase 回到 idle", (h.get("phase") or "idle") == "idle", h.get("phase"))


def seg_rerank(token):
    st, kb = call("POST", "/api/kb/spaces", {"name": "D147-重排验证库-自动删除", "embed_model": ""}, token=token)
    kb_id = kb.get("id") if isinstance(kb, dict) else None
    check("建临时知识库", bool(kb_id), kb)
    if not kb_id:
        return
    try:
        para = "差旅住宿费管理规定。" + "员工出差住宿费实行限额报销，一线城市每人每天六百元，其他城市每人每天四百五十元，超标部分由个人自理。" * 14
        st, res = upload("/api/kb/documents/batch", {"kb_id": str(int(kb_id))},
                         [("files", "差旅住宿制度.txt", para.encode())], token)
        by = [x for x in (res.get("results") or []) if x.get("ok")]
        check("长段文档入库成功", st == 200 and len(by) == 1, res)
        if not by:
            return
        _s, chs = call("GET", f"/api/kb/documents/{int(by[0]['doc_id'])}/chunks", token=token)

        def text_of(c):                     # 接口返回字符串或字典两种形态
            return c.get("content", "") if isinstance(c, dict) else str(c)
        lens = [len(text_of(c)) for c in chs] if isinstance(chs, list) else []
        print(f"  INFO 切片长度：{lens}（切片器会把长段切到约 700 字，≈ 四五百 token）")
        check("入库后至少有 1 个切片", len(lens) >= 1, lens if lens else chs)
        st, r = call("POST", "/api/retrieval", {"query": "出差住宿费的标准是多少", "kb_ids": [int(kb_id)]}, token=token)
        recs = r.get("records") or [] if isinstance(r, dict) else []
        check("/api/retrieval 有命中", st == 200 and len(recs) >= 1, r if st != 200 else recs)
        check("命中由重排精排（scorer=rerank；此前端点 500 静默回落融合序）", bool(recs) and recs[0].get("scorer") == "rerank",
              [(x.get("scorer"), x.get("score")) for x in recs[:3]])
        # 决定性验证——直接打重排引擎。入库的切片未必超过旧的 512 上限，用一条确知 > 512 token 的输入
        # 证明物理批（-ub）确已放大： llama.cpp 报的是「physical batch size」，对应 -ub 而不是 -b
        st1, e1 = engine_rerank("出差住宿费的标准是多少", [text_of(chs[0])]) if lens else (0, {})
        check("引擎：入库的实际切片可打分", st1 == 200, (st1, str(e1)[:160]))
        long_doc = " ".join(["The employee submits the travel expense report with receipts within thirty days."] * 60)
        st2, e2 = engine_rerank("出差住宿费的标准是多少", [long_doc])
        n_tok = int(((e2.get("usage") or {}).get("prompt_tokens") or 0) if isinstance(e2, dict) else 0)
        check("引擎：> 512 token 的输入返回 200（物理批已放大；此前此处 500 且被应用静默吞掉）",
              st2 == 200 and n_tok > 512, (st2, n_tok, str(e2)[:160]))
    finally:
        st, _r = call("DELETE", f"/api/kb/spaces/{int(kb_id)}", token=token)
        print(f"  清理临时库 {kb_id}: {st}")


def seg_ops(stok):
    st, r = call("GET", "/api/sys/chatstats", token=stok)
    check("对话负载接口（sys）可读", st == 200 and isinstance(r, dict), r if st != 200 else "")
    if not isinstance(r, dict):
        return
    engines = r.get("engines") or {}
    busy = {b: v for b, v in engines.items() if (v or {}).get("active")}
    check("各端点在途数归零（没有请求在跑时计数不泄漏）", not busy, busy or engines)
    check("平台在途对话数归零", r.get("inflight") == 0, r.get("inflight"))


def main():
    st, r = call("POST", "/api/auth/login", {"username": USER, "password": PWD})
    if st != 200 or not isinstance(r, dict):
        raise SystemExit(f"login {USER} failed: {st} {r}")
    tok = r["token"]
    stok = None
    if MODE != "baseline":
        st, r = call("POST", "/api/auth/login", {"username": SYS_USER, "password": SYS_PWD})
        if st != 200 or not isinstance(r, dict):
            raise SystemExit(f"login {SYS_USER} failed: {st} {r}")
        stok = r["token"]
    print(f"== d146 e2e  base={BASE}  model={MODEL}  mode={MODE or 'full'}  only={ONLY or 'all'}  N={N}")
    segs = {"baseline": lambda: seg_baseline(tok), "builtin": lambda: seg_builtin(tok, stok), "attach": lambda: seg_attach(tok),
            "cancel": lambda: seg_cancel(tok), "rerank": lambda: seg_rerank(tok), "ops": lambda: seg_ops(stok)}
    order = ["baseline"] if MODE == "baseline" else [x for x in (ONLY or ["builtin", "attach", "cancel", "rerank", "ops"]) if x]
    for name in order:
        if name not in segs:
            raise SystemExit(f"unknown segment {name}")
        print(f"-- [{name}]")
        segs[name]()
    # 收尾：吊销本次登录的会话（D47b 登出入审计链）——巡检号同一时间只能有一处会话，别把令牌留到过期
    for t in (tok, stok):
        if t:
            call("POST", "/api/auth/logout", {}, token=t)
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner=USER, since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    if MODE == "baseline":
        print(f"== baseline done: samples only, no config changed. {PASS[0]} ok / {PASS[1]} fail")
        return
    print(f"== d146 e2e done: {PASS[0]} PASS / {PASS[1]} FAIL  (model={MODEL})")
    sys.exit(0 if PASS[1] == 0 else 1)


if __name__ == "__main__":
    main()
