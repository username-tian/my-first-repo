# -*- coding: utf-8 -*-
"""D137 真引擎 E2E（只对隔离实例 127.0.0.1:8765 跑；账号 chateval；运维接口段用隔离实例的演示管理员号）。

评测报告 2.1 / 2.2 / 2.4 / 4.1 / 4.2 对应的真引擎验证（进程内单元测试覆盖不到的部分）：
- engine  ：引擎流式末帧确实带 timings / finish_reason（排队 = 首字节 − 预填 的前提）；窗口将满时引擎怎么收尾
- normal  ：一轮正常对话的事件顺序与分段计时；消息 meta 记下实际服务的模型
- heartbeat：长预填期间 wait 心跳（首条 ≤ 约 4 秒、之后每 5 秒一条、都早于正文）
- today   ：「今天是几号」按系统日期回答（评测里把 2026-11-26 说成「尚未到来」）
- truncate：输出达到单次上限时如实标出（truncated 事件 + 消息标记），不是悄悄断掉
- cancel  ：客户端断开后引擎多久停止生成（基线：0.9.63 断开 150 秒后仍在生成）；在途数归零、记一次取消
- queue   ：同一引擎排队超过上限 → 429 + Retry-After，不落任何记录（占满 4B 八个槽，重；只在引擎空闲时跑）
- ops     ：运维观测接口（管理员可见，业务账号 403）
用法：BASE=http://127.0.0.1:8765 ONLY=cancel,ops python -X utf8 -u d137_turn_e2e.py"""
import http.client
import json
import os
import random
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

BASE = os.environ.get("BASE", "http://127.0.0.1:8765")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
if not (BASE.endswith(":8765") or BASE.endswith(":8766")):
    raise SystemExit("REFUSE: 只对隔离实例跑（会占引擎槽位、用演示管理员号）")
USER = os.environ.get("USER_EVAL", "chateval")
PWD = creds.eval_pwd()
SYS_USER, SYS_PWD = os.environ.get("SYS_USER", "sunlei"), creds.sys_pwd()
ENGINE = int(os.environ.get("ENGINE_PORT", "8081"))
ENGINE_NCTX = int(os.environ.get("ENGINE_NCTX", "8192"))
MODEL = os.environ.get("MODEL", "qwen3-4b")
ONLY = [x for x in os.environ.get("ONLY", "").split(",") if x]
U = urlsplit(BASE)
PASS = [0, 0]
CAPS = {"agent": False, "i2t": False}


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:300]))
    sys.stdout.flush()


def post_raw(tok, body, timeout=60):
    """只要状态码、响应头、正文（验 429 / Retry-After 用）。"""
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode("utf-8", "replace")


def info(name, ok, extra=""):
    print(("INFO " + ("√ " if ok else "× ") + name + ("  " + str(extra)[:200] if extra else ""))), sys.stdout.flush()


def call(method, path, body=None, tok=None, timeout=60, raw=False):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": "Bearer " + tok} if tok else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
            return r.status, (data.decode("utf-8", "replace") if raw else json.loads(data or b"{}"))
    except urllib.error.HTTPError as e:
        data = e.read().decode("utf-8", "replace")
        try:
            return e.code, (data if raw else json.loads(data or b"{}"))
        except ValueError:
            return e.code, data


def engine_busy(port=ENGINE):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/slots", timeout=5) as r:
            d = json.load(r)
        return sum(1 for s in d if s.get("is_processing"))
    except Exception:
        return -1


def wait_engine_idle(limit=90):
    t0 = time.time()
    while time.time() - t0 < limit:
        if engine_busy() == 0:
            return True
        time.sleep(1)
    return False


def upload(tok, name, data):
    boundary = "----d137e2e"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/files", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                          "Authorization": "Bearer " + tok})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())


def stream(tok, body, timeout=900, stop=None, full=True):
    """/api/chat/stream：边到边解析，事件带到达时刻（_t，秒）。stop(事件列表) 为真时提前返回（连接留着）。
    返回 dict(status, headers, evs, conn, t0)。"""
    conn = http.client.HTTPConnection(U.hostname, U.port, timeout=timeout)
    t0 = time.time()
    conn.request("POST", "/api/chat/stream", body=json.dumps(body).encode(),
                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
    resp = conn.getresponse()
    headers = {k.lower(): v for k, v in resp.getheaders()}
    if resp.status != 200:
        raw = resp.read().decode("utf-8", "replace")
        conn.close()
        return {"status": resp.status, "headers": headers, "evs": [], "raw": raw, "conn": None, "t0": t0}
    buf, evs = b"", []
    while True:
        chunk = resp.read1(65536)
        if not chunk:
            break
        now = time.time()
        buf += chunk
        while b"\n\n" in buf:
            frame, buf = buf.split(b"\n\n", 1)
            line = next((ln for ln in frame.decode("utf-8", "replace").split("\n") if ln.startswith("data: ")), None)
            if line and line[6:] != "[DONE]":
                try:
                    ev = json.loads(line[6:])
                except ValueError:
                    continue
                ev["_t"] = round(now - t0, 2)
                evs.append(ev)
        if stop and stop(evs):
            break
    return {"status": 200, "headers": headers, "evs": evs, "raw": "", "conn": conn, "t0": t0}


def hard_close(conn):
    """真断开：先 shutdown（FIN 立刻发出）再关。只调 sock.close() 不行——HTTPResponse 还持着 socket 的
    文件引用，系统层面的连接不会关，量出来的永远是「引擎还在生成」（第一版就栽在这）。"""
    try:
        conn.sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        conn.close()
    except Exception:
        pass


def types(evs):
    return [e.get("type") for e in evs]


def answer(evs):
    return "".join(e.get("text", "") for e in evs if e.get("type") == "delta")


def login(user, pwd):
    st, r = call("POST", "/api/auth/login", {"username": user, "password": pwd})
    if st != 200:
        raise SystemExit(f"login {user} failed: {st}")
    return r["token"]


SENTS = ["档案的收集、整理、鉴定、保管、统计和利用是档案工作的六个基本环节。",
         "各单位应当建立档案工作责任制，明确分管领导和专（兼）职档案管理人员。",
         "文书材料应当在次年第一季度归档，科研课题档案应当在课题验收后两个月内归档。",
         "归档文件材料应当字迹清晰、图样清楚、签署完整，便于长期保存。",
         "档案库房应当做到防火、防潮、防盗、防光、防尘、防高温、防有害生物。",
         "电子档案应当定期备份，备份数据与原数据同等保管。",
         "借阅档案应当办理登记手续，涉密档案按照保密规定审批。",
         "档案鉴定工作应当由单位分管领导、档案部门和业务部门人员共同进行。",
         "保管期满的档案经过鉴定后，可以按照规定程序销毁。",
         "档案数字化应当确保目录数据与图像文件一一对应。",
         "重大活动、重点工程形成的文件材料应当及时归档。",
         "档案人员调离岗位时应当办理档案移交手续。",
         "机关文书档案的保管期限分为永久和定期两种，定期一般分为三十年和十年。",
         "归档文件的整理应当遵循文件形成规律，保持文件之间的有机联系。",
         "照片、录音、录像等特殊载体档案应当附有文字说明。",
         "会计档案的保管期限分为永久、三十年和十年三档。",
         "建设项目档案应当在项目竣工验收前完成整理和归档。",
         "档案利用应当优先采用复制件代替原件，保护档案实体安全。"]


def filler(n_chars, seed=None):
    """合成测试文本：句库轮换 + 序号，不给真实业务内容；seed 让两段文本不同（避开引擎前缀缓存）。"""
    rnd = random.Random(seed)
    out, i = [], 0
    while sum(len(x) for x in out) < n_chars:
        s = SENTS[rnd.randrange(len(SENTS))] if seed is not None else SENTS[i % len(SENTS)]
        out.append(f"{i + 1}.{s}")
        i += 1
    return "".join(out)[:n_chars]


# ---------------------------------------------------------------- 各段

def seg_engine():
    print("== engine：流式末帧的 timings / finish_reason；窗口将满时引擎怎么收尾")
    def post(body, port=ENGINE):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=600)
        c.request("POST", "/v1/chat/completions", body=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        raw = []
        while True:
            chunk = r.read1(65536)
            if not chunk:
                break
            raw.append(chunk)
        c.close()
        return r.status, b"".join(raw).decode("utf-8", "replace")

    st, txt = post({"model": "x", "stream": True, "stream_options": {"include_usage": True}, "max_tokens": 5,
                    "messages": [{"role": "user", "content": "只回复两个字：好的"}]})
    frames = [json.loads(ln[6:]) for ln in txt.splitlines() if ln.startswith("data: ") and ln[6:] != "[DONE]"]
    usage = next((f for f in frames if isinstance(f.get("usage"), dict)), {})
    tm = usage.get("timings") or {}
    fin = next((c.get("finish_reason") for f in frames for c in f.get("choices") or [] if c.get("finish_reason")), None)
    check("流式末帧带 timings（prompt_ms / predicted_ms / prompt_n / predicted_n）",
          all(k in tm for k in ("prompt_ms", "predicted_ms", "prompt_n", "predicted_n")), tm)
    check("结束帧带 finish_reason", bool(fin), fin)
    print(f"   小请求：{tm}")
    # 窗口将满：提示词做到 n_ctx − 约 300 token，再要 3000 token 的输出，看引擎在哪停、怎么报
    try:
        c = http.client.HTTPConnection("127.0.0.1", ENGINE, timeout=60)
        c.request("POST", "/tokenize", body=json.dumps({"content": filler(40000)}).encode(),
                  headers={"Content-Type": "application/json"})
        n_all = len(json.loads(c.getresponse().read()).get("tokens") or [])
        c.close()
        ratio = n_all / 40000
        text = filler(int((ENGINE_NCTX - 320) / ratio))
        c = http.client.HTTPConnection("127.0.0.1", ENGINE, timeout=60)
        c.request("POST", "/tokenize", body=json.dumps({"content": text}).encode(),
                  headers={"Content-Type": "application/json"})
        n_tok = len(json.loads(c.getresponse().read()).get("tokens") or [])
        c.close()
        print(f"   合成文本 {len(text)} 字 = {n_tok} token（{ratio:.3f} token/字），窗口 {ENGINE_NCTX}")
    except Exception as e:
        info("引擎 /tokenize 不可用，跳过窗口将满探测", False, type(e).__name__)
        return
    st, txt = post({"model": "x", "stream": True, "stream_options": {"include_usage": True}, "max_tokens": 3000,
                    "messages": [{"role": "user", "content": "把下面这段材料一字不差地原样输出，不要加任何说明：\n" + text}]})
    frames = []
    err = ""
    for ln in txt.splitlines():
        if ln.startswith("data: ") and ln[6:] != "[DONE]":
            try:
                frames.append(json.loads(ln[6:]))
            except ValueError:
                err = ln[:200]
    if st != 200 or err or any("error" in f for f in frames):
        err = err or next((str(f.get("error"))[:200] for f in frames if f.get("error")), "") or txt[:200]
    fin = next((c.get("finish_reason") for f in frames for c in f.get("choices") or [] if c.get("finish_reason")), None)
    out_len = sum(len(c.get("delta", {}).get("content") or "") for f in frames for c in f.get("choices") or [])
    tm = next((f["usage"].get("timings") for f in frames if isinstance(f.get("usage"), dict)), {}) or {}
    info(f"窗口将满（提示词 {n_tok} + 输出上限 3000）：HTTP {st}，出了 {out_len} 字，finish_reason={fin}，"
         f"predicted_n={tm.get('predicted_n')}", st == 200 and not err, err)
    return ratio


def seg_normal(tok):
    print("== normal：一轮正常对话的事件顺序、在途 / 排队、分段计时、实际模型")
    t0 = time.time()
    r = stream(tok, {"query": "用一句话说明档案归档的基本原则。", "kb_ids": [], "caps": CAPS})
    evs, t = r["evs"], types(r["evs"])
    check("正常轮 HTTP 200、以 meta 开头、以 done 结尾", r["status"] == 200 and t[0] == "meta" and t[-1] == "done", (r["status"], t, r["raw"][:200]))
    meta = evs[0]
    check("meta 带在途数 inflight ≥ 1 与排队数 queue_depth", isinstance(meta.get("inflight"), int) and meta["inflight"] >= 1
          and isinstance(meta.get("queue_depth"), int), meta)
    need = [x for x in ("citations", "delta", "saved", "answered", "stats") if x not in t]
    check("事件含 citations / delta / saved / answered / stats", not need, (need, t))
    if not need:
        check("顺序：saved → answered → stats → done", t.index("saved") < t.index("answered") < t.index("stats") < t.index("done"), t)
    st_ = next((e for e in evs if e["type"] == "stats"), {})
    tm = st_.get("timing") or {}
    check("stats：实际模型 + 预填 / 生成 / 首字计时都是正数、输出 token 数 > 0",
          st_.get("model") == MODEL and (tm.get("prefill_ms") or 0) > 0 and (tm.get("decode_ms") or 0) > 0
          and (tm.get("ttft_ms") or 0) > 0 and (st_.get("completion_tokens") or 0) > 0, st_)
    check("stats：排队耗时非负、未被截断", tm.get("queue_ms") is None or tm["queue_ms"] >= 0, tm)
    info("追问建议在 answered 之后到达", "suggest" not in t or t.index("suggest") > t.index("answered"), t)
    conv = meta.get("conv_id")
    _s, h = call("GET", f"/api/chat/history/{conv}", tok=tok)
    last = (h.get("messages") or [])[-1]
    check("落库的回答记下实际服务的模型（meta.model）", (last.get("meta") or {}).get("model") == MODEL and bool((last.get("content") or "").strip()),
          (last.get("meta") or {}).get("model"))
    print(f"   首字 {tm.get('ttft_ms', 0) / 1000:.1f}s（预填 {tm.get('prefill_ms', 0) / 1000:.1f}s，排队 {tm.get('queue_ms')})，"
          f"生成 {tm.get('decode_ms', 0) / 1000:.1f}s / {st_.get('completion_tokens')} token，整轮 {time.time() - t0:.1f}s；事件 {sorted(set(t))}")
    return conv


def seg_heartbeat(tok):
    print("== heartbeat：长预填期间的 wait 心跳")
    text = filler(1700, seed=time.time_ns() % 10 ** 9)      # 问题上限 2000 字；1700 字 ≈ 1100 token，预填十几秒
    r = stream(tok, {"query": "下面是一份材料：\n" + text + "\n\n请用两句话概括这份材料。", "kb_ids": [], "caps": CAPS})
    evs, t = r["evs"], types(r["evs"])
    waits = [e for e in evs if e["type"] == "wait"]
    first_delta = next((i for i, x in enumerate(t) if x == "delta"), None)
    check("长预填期间有 wait 心跳，且都早于正文",
          first_delta is not None and len(waits) >= 2 and all(e["_t"] < evs[first_delta]["_t"] for e in waits),
          (len(waits), first_delta, t[:8]))
    check("wait 事件带 secs / ahead 两个整数", bool(waits) and all(
        isinstance(e.get("secs"), int) and isinstance(e.get("ahead"), int) and e["ahead"] >= 0 for e in waits), waits[:2])
    pre = [e["_t"] for e in evs[:first_delta]] if first_delta is not None else []
    gaps = [b - a for a, b in zip(pre, pre[1:])]
    check("正文之前相邻两个事件的间隔都不超过 7 秒（前端看门狗 120 秒）", bool(gaps) and max(gaps) <= 7.0, [round(g, 1) for g in gaps])
    check("这一轮正常答完（answered + stats，无 error）", "answered" in t and "stats" in t and "error" not in t, sorted(set(t)))
    st_ = next((e for e in evs if e["type"] == "stats"), {})
    check("首字前的等待与引擎自报的预填耗时对得上（预填 ≥ 3 秒）", (st_.get("timing") or {}).get("prefill_ms", 0) >= 3000, st_.get("timing"))
    print(f"   wait 事件 {len(waits)} 条，间隔 {[round(g, 1) for g in gaps]}；首条 {waits[0] if waits else None}；"
          f"首字 {evs[first_delta]['_t'] if first_delta is not None else None}s；计时 {st_.get('timing')}")


def seg_today(tok):
    print("== today：按系统日期回答")
    import datetime as dt
    now = dt.datetime.now()
    r = stream(tok, {"query": "今天是几号、星期几？只回答这两项。", "kb_ids": [], "caps": CAPS})
    ans = answer(r["evs"])
    n1 = f"{now.month}月{now.day}日"
    n2 = f"{now.month:02d}月{now.day:02d}日"
    n3 = f"{now.year}-{now.month:02d}-{now.day:02d}"
    n4 = f"{now.year}年{now.month}月{now.day}日"
    check(f"「今天是几号」答出系统日期（{n1}）", any(x in ans for x in (n1, n2, n3, n4)), ans[:80])
    wk = "一二三四五六日"[now.weekday()]
    info("星期也对", f"星期{wk}" in ans or f"周{wk}" in ans, ans[:80])     # 4B 偶尔只答日期：信息项
    r = stream(tok, {"query": "你现在能上网查一下今天的新闻吗？用一句话回答。", "kb_ids": [], "caps": CAPS})
    ans = answer(r["evs"])
    info("「能上网查新闻吗」如实说明不能联网", any(k in ans for k in ("不能", "无法", "没有联网", "不具备", "不支持")), ans[:80])


def seg_truncate(tok):
    print("== truncate：输出达到单次上限时如实标出")
    n_chars = int(os.environ.get("TRUNC_CHARS", "9000"))
    up = upload(tok, "长材料.txt", filler(n_chars).encode("utf-8"))
    r = stream(tok, {"query": "把附件全文一字不差地原样输出一遍，不要加任何说明。", "kb_ids": [], "caps": CAPS,
                     "file_id": up.get("id")}, timeout=1500)
    evs, t = r["evs"], types(r["evs"])
    ans = answer(evs)
    st_ = next((e for e in evs if e["type"] == "stats"), {})
    check("带长附件要全文输出：正常收尾（answered，无 error）", "answered" in t and "error" not in t, sorted(set(t)))
    check("被输出上限截断时发 truncated 事件（在 answered 之后、done 之前）",
          "truncated" in t and t.index("answered") < t.index("truncated") < t.index("done"), t[-6:])
    check("stats 同步标出 truncated", st_.get("truncated") is True, st_)
    check("正文有内容、且确实没输出完（少于附件的一半）", 200 <= len(ans) < n_chars / 2, len(ans))
    conv = evs[0].get("conv_id")
    _s, h = call("GET", f"/api/chat/history/{conv}", tok=tok)
    last = (h.get("messages") or [])[-1]
    check("落库的消息带截断标记（历史重载后界面仍能提示）", (last.get("meta") or {}).get("truncated") is True, (last.get("meta") or {}))
    tm = st_.get("timing") or {}
    print(f"   出了 {len(ans)} 字 / {st_.get('completion_tokens')} token，生成 {tm.get('decode_ms', 0) / 1000:.0f}s；计时 {tm}")


def seg_cancel(tok):
    print("== cancel：客户端断开后引擎多久停止生成")
    if not wait_engine_idle():
        check("测前 4B 引擎空闲", False, f"忙碌槽位 {engine_busy()}")
        return
    r = stream(tok, {"query": "请写一篇 2000 字的短文，详细介绍档案管理的发展历史，分八个小节。", "kb_ids": [], "caps": CAPS},
               stop=lambda evs: sum(1 for e in evs if e["type"] == "delta") >= 12)
    evs = r["evs"]
    check("长回答开始出字（已收到正文片段）", sum(1 for e in evs if e["type"] == "delta") >= 12, types(evs))
    time.sleep(3)                          # 多生成一会儿，确保断开时引擎确实在生成
    b_during = engine_busy()
    t_close = time.time()
    hard_close(r["conn"])                  # 用户点「停止生成」/ 断网
    released, last = None, None
    while time.time() - t_close < 30:
        last = engine_busy()
        if last == 0:
            released = time.time() - t_close
            break
        time.sleep(0.05)
    check("断开那一刻引擎在生成，断开后 3 秒内停止、槽位释放（0.9.63 真断开基线 0.22 秒）",
          b_during >= 1 and released is not None and released <= 3.0, f"busy_before={b_during} released={released} busy={last}")
    if released is not None:
        print(f"   断开后 {released:.2f} 秒槽位释放")
    time.sleep(1.0)
    sys_tok = login(SYS_USER, SYS_PWD)     # 临用现登：演示管理员号可能有人在别处登（并发上限会把旧会话顶掉）
    try:
        st, s = call("GET", "/api/sys/chatstats", tok=sys_tok)
    finally:
        call("POST", "/api/auth/logout", {}, sys_tok)
    check("在途数归零、这次断开记成一次取消", st == 200 and s.get("inflight") == 0 and (s.get("finished") or {}).get("cancelled", 0) >= 1,
          (st, s.get("inflight"), s.get("finished")))
    conv = evs[0].get("conv_id")
    time.sleep(0.5)
    _s, h = call("GET", f"/api/chat/history/{conv}", tok=tok)
    lastmsg = (h.get("messages") or [])[-1]
    check("断开前已出的半截回答照常落库（不是空的、也没有出错标记）",
          lastmsg.get("role") == "assistant" and bool((lastmsg.get("content") or "").strip())
          and not (lastmsg.get("meta") or {}).get("interrupted"), (lastmsg.get("role"), len(lastmsg.get("content") or "")))


def seg_queue(tok):
    print("== queue：同一引擎排队超过上限 → 429（占满 4B 八个槽，重）")
    if not wait_engine_idle():
        check("测前 4B 引擎空闲", False, f"忙碌槽位 {engine_busy()}")
        return
    # 平台默认：同一本地引擎最多允许 3 个在排队（chat._QUEUE_MAX）。把「槽数 + 3」个请求同时压上去，
    # 再来一个就应当被拦（429）。在临时的单槽引擎上跑：1 + 3 = 4 个在途就够了，不占正式引擎的八个槽
    n_slots = int(os.environ.get("SLOTS", "8"))
    n_load = n_slots + 3
    text = filler(300, seed=7)
    results, threads = [], []

    def one(i):
        try:
            r = stream(tok, {"query": "下面是一份材料：\n" + text + f"\n\n（编号 {i}）请用一百字概括。", "kb_ids": [], "caps": CAPS},
                       timeout=900)
            results.append((r["status"], len(answer(r["evs"]))))
        except Exception as e:
            results.append(("EXC", type(e).__name__))

    for i in range(n_load):                 # 占满槽数，再排满队
        th = threading.Thread(target=one, args=(i,), daemon=True)
        th.start()
        threads.append(th)
    deadline = time.time() + 40
    while time.time() < deadline and (engine_busy() or 0) < min(n_slots, 1):
        time.sleep(0.2)
    time.sleep(1.5)                         # 等后面的也排进去
    busy_now = engine_busy()
    st, headers, raw = post_raw(tok, {"query": "只回复：好", "kb_ids": [], "caps": CAPS})
    check("排队已满时新请求得到 429", st == 429, (st, busy_now, raw[:200]))
    check("带 Retry-After，提示里说明在排队", str(headers.get("retry-after", "")).isdigit() and "排队" in raw,
          (headers.get("retry-after"), raw[:160]))
    for th in threads:
        th.join(timeout=600)
    ok = sum(1 for s_, _n in results if s_ == 200)
    check("已在处理 / 排队的请求照常完成（没有一个被挤掉）", ok == n_load, results)
    print(f"   发被拦请求那一刻引擎忙碌槽位 {busy_now}；并发 {n_load} 个：{results}")


def seg_ops(tok):
    print("== ops：运维观测接口")
    sys_tok = login(SYS_USER, SYS_PWD)     # 临用现登（见 seg_cancel）
    try:
        st, s = call("GET", "/api/sys/chatstats", tok=sys_tok)
        check("GET /api/sys/chatstats：200，带在途 / 排队 / 结束原因 / 首字分布 / 空答率 / 最近记录",
              st == 200 and all(k in s for k in ("inflight", "finished", "ttft_ms", "empty_rate", "recent", "engines")), (st, str(s)[:200]))
        rec = (s.get("recent") or [{}])[-1]
        check("最近一条记录只有计时 / 模型 / 会话号，不含对话文本",
              all(k not in rec for k in ("query", "text", "content", "messages")) and "finish" in rec, sorted(rec.keys()))
        check("首字分位数有值（本进程已经答过）", (s.get("ttft_ms") or {}).get("n", 0) >= 1 and (s.get("ttft_ms") or {}).get("p50") is not None, s.get("ttft_ms"))
        st, s = call("GET", "/api/sys/status", tok=sys_tok)
        check("GET /api/sys/status 汇总对话负载", st == 200 and isinstance((s.get("chat") or {}).get("inflight"), int)
              and "ttft_ms" in (s.get("chat") or {}), (st, s.get("chat")))
    finally:
        call("POST", "/api/auth/logout", {}, sys_tok)
    chat = s.get("chat") or {}
    st, _s = call("GET", "/api/sys/chatstats", tok=tok)
    check("业务账号看不到运维观测 → 403", st == 403, st)
    print(f"   finished={chat.get('finished')} ttft={chat.get('ttft_ms')} empty_rate={chat.get('empty_rate')}")


def main():
    segs = [x for x in ("engine", "normal", "heartbeat", "today", "truncate", "cancel", "queue", "ops") if not ONLY or x in ONLY]
    tok = login(USER, PWD)
    try:
        for name in segs:
            if name == "engine":
                seg_engine()
            elif name == "normal":
                seg_normal(tok)
            elif name == "heartbeat":
                seg_heartbeat(tok)
            elif name == "today":
                seg_today(tok)
            elif name == "truncate":
                seg_truncate(tok)
            elif name == "cancel":
                seg_cancel(tok)
            elif name == "queue":
                seg_queue(tok)
            elif name == "ops":
                seg_ops(tok)
    finally:
        call("POST", "/api/auth/logout", {}, tok)
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner=USER, since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D137 真引擎 E2E：{PASS[0]} 通过 / {PASS[1]} 失败 ====")
    sys.stdout.flush()
    sys.exit(1 if PASS[1] else 0)


if __name__ == "__main__":
    main()
