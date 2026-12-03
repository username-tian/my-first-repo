"""D155 专项 E2E：去掉「深度模式」开关；工具改为模型先判断（caps.agent="auto"）。

背景（2026-12-03 实测，4B 引擎 8081）：19 个工具的定义约 5300 token，本地 CPU 引擎冷预填 122 秒；
不挂工具 0.84 秒。开关去掉后网页端不再上送 think、随流发 caps.agent="auto"：第一轮不挂工具问一句，
模型只回「需要工具」才挂上工具正式跑；模型直接作答 → 那就是正式回答。

验证（全部走 http，只打本机回环地址的隔离实例）：
A glm-5.3-flash：直答不挂工具、正文里不出现「需要工具」/ 探测说明；要查库 → 工具事件出现、产物正常；
  明确要文件 → 出产物；接口传 think=true 不换模型；caps.agent=false 仍是纯问答（D82 语义不变）；
B qwen3-4b（本地，允许测试的引擎）：不挂工具的直答是秒级；要查库时模型也会要工具；
C 源码锚点：前端已无深度模式入口、上送 agent='auto'，后端已无自动升档。

用法：python -X utf8 d155_tools_e2e.py  [BASE=http://127.0.0.1:8765] [ONLY=A|B|C]
账号：D155_USER（默认 d146tmp）/ PWD_D155_USER。模型显式指定（测试一律 glm-5.3-flash；B 段是本地引擎行为，
本身就是测它的例外）。"""
import http.client
import json
import os
import sys
import time
from urllib.parse import urlparse

_pars = urlparse(os.environ.get("BASE", "http://127.0.0.1:8765"))
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
HOST, PORT = _pars.hostname, _pars.port or 80
assert _pars.scheme == "http" and HOST in ("127.0.0.1", "localhost"), "BASE 只允许本机回环地址（http://127.0.0.1:端口）"
ONLY = os.environ.get("ONLY", "")
PASS = [0, 0]
OWNER = os.environ.get("D155_USER", "d146tmp")
PWD = creds.iso_tmp_pwd("PWD_D155_USER")
GLM = os.environ.get("D155_GLM", "glm-5.3-flash")
LOCAL = os.environ.get("D155_LOCAL", "qwen3-4b")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "/api/"
WEB = {"agent": "auto", "i2t": True}      # 网页端随流上送的能力开关（Chat.vue）


def want(tag):
    tags = [t for t in ONLY.replace(",", " ").split() if t]
    return not tags or tag in tags or tag.lower() in [t.lower() for t in tags]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:400]))
    sys.stdout.flush()


def call(m, p, b=None, t=None, timeout=90):
    if not p.startswith(API):
        raise ValueError("只允许调用 /api/ 下的接口")
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request(m, p, body=json.dumps(b).encode() if b is not None else None,
                     headers={"Content-Type": "application/json",
                              **({"Authorization": "Bearer " + t} if t else {})})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw or b"{}")
    finally:
        conn.close()


def login():
    st, r = call("POST", API + "auth/login", {"username": OWNER, "password": PWD})
    assert st == 200, (st, r)
    return r["token"]


def stream(tok, query, model=None, conv_id=None, extra=None, timeout=480):
    """发一轮，收齐事件；返回 {conv_id, artifact, text, error, tools, secs, t_first, model, deep_from, status}。"""
    body = {"query": query, "kb_ids": []}          # 网页端形态：不带 think
    if model:
        body["model"] = model
    if conv_id:
        body["conv_id"] = conv_id
    body.update(extra or {})
    out = {"conv_id": conv_id, "artifact": None, "text": "", "error": None, "tools": [], "secs": 0.0,
           "t_first": None, "model": "", "deep_from": None, "status": "", "think": 0}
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
                out["t_first"] = out["t_first"] or round(time.time() - t0, 1)
                out["text"] += d.get("text", "") or ""
            elif tp == "think":
                out["think"] += len(d.get("text", "") or "")
            elif tp == "tool":
                out["tools"].append(d.get("label", ""))
            elif tp == "error":
                out["error"] = d
            elif tp == "answered":
                out["status"] = d.get("status", "")
            elif tp == "stats":
                out["model"] = d.get("model") or ""
                out["deep_from"] = d.get("deep_from")
    finally:
        conn.close()
    out["secs"] = round(time.time() - t0, 1)
    print(f"   [{model or '默认'}]「{query[:18]}」首字 {out['t_first']}s · 总 {out['secs']}s · "
          f"工具 {len(out['tools'])} · {out['status'] or '(无 answered)'} · 正文 {len(out['text'])} 字"
          + (f" · 思考 {out['think']} 字" if out["think"] else ""))
    return out


def clean(r):
    """一轮的通用底线：没报错、有正文、探测协议的字没漏进回答、没换模型。"""
    return (not r["error"] and bool(r["text"].strip()) and not any(k in r["text"][:16] for k in ("需要工具", "【工具探测】"))
            and r["deep_from"] is None)


def main():
    tok = login()
    try:
        run(tok)
    finally:
        call("POST", API + "auth/logout", {}, t=tok)      # 释放会话（D57 单会话互斥）
    print(f"\n===== d155_tools_e2e：{PASS[0]} 通过 / {PASS[1]} 失败 =====")
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner=OWNER, since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    return 1 if PASS[1] else 0


def run(tok):
    # ---------- A：glm-5.3-flash ----------
    if want("A"):
        print("== A glm-5.3-flash（网页端形态：不传 think，caps.agent=auto）")
        r = stream(tok, "用一句话介绍一下你自己，不要超过 40 个字。", GLM, extra={"caps": WEB})
        check("A1 简单问题直接作答：不挂工具、正文干净", clean(r) and not r["tools"] and len(r["tools"]) == 0, r)
        check("A1 模型没被换", r["model"] == GLM, r["model"])

        r = stream(tok, "帮我查一下知识库里现在有哪些库，把库名列出来。", GLM, extra={"caps": WEB})
        check("A2 要查库 → 挂上工具（有工具事件）", clean(r) and len(r["tools"]) >= 1, r)
        check("A2 回答不是「需要工具」四个字", "需要工具" not in r["text"][:12], r["text"][:60])
        st, hist = call("GET", f"{API}chat/history/{r['conv_id']}", t=tok)
        last = (hist.get("messages") or [])[-1] if st == 200 else {}
        check("A2 落库的正文不含探测协议、meta 记了用过的工具",
              st == 200 and "需要工具" not in (last.get("content") or "")[:12]
              and bool((last.get("meta") or {}).get("tools")), last.get("meta"))

        r = stream(tok, "帮我写一份关于做好年终安全检查工作的通知，600 字左右，生成 Word 文档给我。", GLM,
                   extra={"caps": WEB})
        art = r["artifact"] or {}
        check("A3 明确要文件 → 出产物（docx）", clean(r) and art.get("ext") in ("docx", "pdf")
              and bool(art.get("job_id") or art.get("file_id")), {"artifact": art, "error": r["error"]})

        r = stream(tok, "用一句话说明什么是知识库。", GLM, extra={"caps": WEB, "think": True})   # 接口调用方传 think
        check("A4 接口 think=true：不换模型、无升档记录", clean(r) and r["model"] == GLM, r)

        r = stream(tok, "帮我查一下知识库里现在有哪些库，把库名列出来。", GLM, extra={"caps": {"agent": False, "i2t": True}})
        check("A5 caps.agent=false 仍是纯问答（D82 语义不变）：零工具", clean(r) and not r["tools"], r)

    # ---------- B：本地 qwen3-4b ----------
    if want("B"):
        print("== B qwen3-4b（本地 8081；本段测的就是本地引擎行为）")
        r = stream(tok, "1+1 等于多少？只回答数字。", LOCAL, extra={"caps": WEB})
        check("B1 不挂工具的直答是秒级（≤ 25 秒，含网络与落库）", clean(r) and not r["tools"] and r["secs"] <= 25,
              {"secs": r["secs"], "tools": r["tools"]})
        check("B1 答案正确", "2" in r["text"], r["text"][:40])
        r = stream(tok, "帮我查一下知识库里现在有哪些库，把库名列出来。", LOCAL, extra={"caps": WEB})
        check("B2 本地小模型判断需要工具 → 工具事件出现", clean(r) and len(r["tools"]) >= 1, r)
        r = stream(tok, "三七二十一，那 3 乘 7 等于多少？只回答数字。", LOCAL, extra={"caps": WEB})
        check("B3 另一个简单问题：仍不挂工具、直接答", clean(r) and not r["tools"] and "21" in r["text"], r)

    if want("C"):
        print("== C 源码锚点")
        def src(rel):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                return f.read()
        pb, cv, hv, cp, caps = (src(r"portal\src\components\PromptBox.vue"), src(r"portal\src\views\Chat.vue"),
                                src(r"portal\src\views\Help.vue"), src(r"server\hanhai_server\routers\chat.py"),
                                src(r"portal\src\caps.js"))
        check("C1 输入区已无「深度模式」入口", "'pick-mode', 'deep'" not in pb and "thinkOn" not in pb
              and "深度模式<small" not in pb)
        check("C2 对话页不再上送 think、随流发 agent='auto'", "think: thinkOn" not in cv and "agent: 'auto'" in cv)
        check("C2b 对话页已无深度模式联动代码", "deepModel" not in cv and "modelsAgent" not in cv
              and "thinkOn.value" not in cv)
        check("C3 帮助页不再提深度模式", "深度模式" not in hv)
        check("C4 后端已无自动升档、有探测轮", "strong_chain(" not in cp and "_probe_content(" in cp
              and "_tool_request(" in cp)
        check("C5 caps.js 第 7 项仍是 agent: true（d82 T6b 锚点）", "agent: true" in caps)


if __name__ == "__main__":
    sys.exit(main())
