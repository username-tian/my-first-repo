# -*- coding: utf-8 -*-
"""D82 智能体开关 E2E：caps.agent 两态 × 强/本地两档 + 指令一致性 + 审计 + 前端源码锚点。

语义（D82）：强档托管工具改为用户可控——caps.agent=false → 不挂 tools/无工具事件/
审计无 tools；缺省与 true → D66 原行为（模型自主 kb_search，引用合并，审计带 tools）。
本地档不看此开关（llm_client 对本地端点剥 tools 双保险，4B 防幻觉体系原样）。

环境：BASE（默认 127.0.0.1:8000）；sec 号 zhaomin / PWD_SEC；强档 MODEL（默认 glm-5.3-flash）。
强档用例依赖外联可达——不可达时强档部分 SKIP（exit 0 带注明，SKIP≠通过）；
本地档（qwen3-4b）与源码锚点用例不依赖外联，照常执行。
账号：sec 现场建 d82tmp（D57 互踢护栏，勿占演示号/chateval），结束回收。
"""
import json
import os
import urllib.error
import urllib.request

from _db import db_conn  # D80 双库路由

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PWD_SEC = creds.sec_pwd()
MODEL = os.environ.get("GLM_MODEL", "glm-5.3-flash")
LOCAL_MODEL = os.environ.get("LOCAL_MODEL", "qwen3-4b")
TMP, TMP_PWD = "d82tmp", creds.tagged_pwd("82")
OK, FAIL = [], []
CONVS = []


def call(m, p, b=None, t=None, timeout=300, raw=False):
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
    print(("[PASS] " if cond else "[FAIL] ") + name + ("" if cond else f"  <<< {str(extra)[:240]}"))


def login(u, p):
    st, r, _ = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, ("登录失败 " + u, st, r)
    return r["token"]


def chat(t, body):
    """SSE 全量消费 → (status, 正文, 最大引用数, 工具标签列表)。"""
    st, raw, _ = call("POST", "/api/chat/stream", body, t, timeout=300, raw=True)
    txt = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else ""
    ds = [json.loads(ln[6:]) for ln in txt.splitlines() if ln.startswith("data: ")]
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    cites = max((len(d["records"]) for d in ds if d["type"] == "citations"), default=0)
    tools = [d.get("label", "") for d in ds if d["type"] == "tool"]
    conv = next((d.get("conv_id") for d in ds if d["type"] == "meta"), None)
    if conv:
        CONVS.append(conv)
    return st, ans, cites, tools


def audit_rows(user, limit=14):
    db = db_conn()
    rows = db.execute('SELECT "object", detail FROM audit_logs WHERE action=? '
                      'AND "user"=? ORDER BY id DESC LIMIT ?',
                      ("chat_qa", user, limit)).fetchall()
    db.close()

    def _s(v):  # D80：PG 的 JSON 列回读为 dict（SQLite 是字符串），统一字符串化
        return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else (v or "")
    return [(r[0] or "", _s(r[1])) for r in rows]


def main():
    t_sec = login("zhaomin", PWD_SEC)
    call("POST", "/api/admin/users",
         {"username": TMP, "display_name": "D82测试", "dept": "测试部",
          "role": "user", "password": TMP_PWD}, t=t_sec)   # 重跑时已存在 → 400 容忍
    tok = login(TMP, TMP_PWD)

    # P0 外联可达性：不可达 → 跳强档段（涉密离线环境属预期），本地段照跑
    ext_ok = True
    try:
        st, ans, _, _ = chat(tok, {"query": "1+1等于几？只答数字", "kb_ids": [],
                                   "model": MODEL, "think": False})
        if st != 200 or not ans.strip():
            ext_ok = False
    except Exception:
        ext_ok = False
    if not ext_ok:
        print("SKIP 外联端点不可达——强档段（T1/T2/T3/T5）本轮未验证，SKIP≠通过")

    if ext_ok:
        # T1 关闭态：强档 + caps.agent=false → 纯问答，零工具零引用，正文照常
        st, ans, cites, tools = chat(tok, {
            "query": "知识库里差旅住宿标准是多少？请先查库再回答（D82关闭态）",
            "kb_ids": [], "model": MODEL, "think": False, "caps": {"agent": False}})
        check("T1 强档关开关=零工具零引用纯问答",
              st == 200 and not tools and cites == 0 and len(ans) >= 20,
              (st, tools, cites, ans[:120]))

        # T2/T3 开启态（显式 true / 缺省）：D66 原行为——自主检索+引用+真数
        # （提示词复测 ≤2 次防偶发不调工具，d66 A2 同口径）
        for tag, mark, caps in (("T2 强档显式开", "D82显式开", {"agent": True}),
                                ("T3 强档缺省=开", "D82缺省开", None)):
            ok = False
            for _ in range(2):
                body = {"query": f"知识库里差旅住宿标准是多少？请先查库再回答（{mark}）",
                        "kb_ids": [], "model": MODEL, "think": False}
                if caps:
                    body["caps"] = caps
                st, ans, cites, tools = chat(tok, body)
                if st == 200 and tools and cites >= 1 and any(n in ans for n in ("450", "500", "550", "650")):
                    ok = True
                    break
            check(f"{tag}=自主检索+引用+真数（D66 行为保持）", ok, (st, tools, cites, ans[:150]))

    # T4 本地档：选库问答恒走检索注入（不进工具轮）；自由对话的工具行为跟随
    # 注册表档位——D105/D106 起本地端点可标 strong（松绑+工具轮），档位以
    # /api/llm/models agent 名单为准，不再硬编码「本地=无工具」（旧 T4b 假设
    # 已过时：断言改为「与档位一致」，验收含义不降级——门控正确性仍在验）。
    st, ans, cites, tools = chat(tok, {
        "query": "差旅住宿标准是多少？（D82本地档）", "kb_ids": [1],
        "model": LOCAL_MODEL, "think": False, "caps": {"agent": True}})
    check("T4a 本地档选库问答：无工具+引用照常（防幻觉体系原样）",
          st == 200 and not tools and cites >= 1 and len(ans) >= 10,
          (st, tools, cites, ans[:120]))
    try:
        import urllib.request as _u
        _rq = _u.Request(BASE + "/api/llm/models",
                         headers={"Authorization": "Bearer " + tok})
        with _u.urlopen(_rq, timeout=15) as _r:
            _local_is_agent = LOCAL_MODEL in json.loads(_r.read()).get("agent", [])
    except Exception:
        _local_is_agent = False
    st, ans, cites, tools = chat(tok, {
        "query": "本公司差旅住宿标准是多少？（D82本地档自由对话）", "kb_ids": [],
        "model": LOCAL_MODEL, "think": False, "caps": {"agent": True}})
    if _local_is_agent:
        check("T4b 本地档自由对话：带工具（档位=strong，门控跟随注册表）",
              st == 200 and tools, (st, tools, ans[:120]))
    else:
        check("T4b 本地档自由对话：无工具（agent 开关不越档）",
              st == 200 and not tools and cites == 0, (st, tools, cites, ans[:120]))

    if ext_ok:
        # T5 审计链：关闭态 detail 无 kb_search；开启/缺省态至少一条含 kb_search
        rows = audit_rows(TMP)
        off = [d for o, d in rows if "D82关闭态" in o]
        on = [d for o, d in rows if ("D82显式开" in o or "D82缺省开" in o)]
        check("T5a 关闭态审计无工具痕迹（无 kb_search）",
              bool(off) and not any("kb_search" in d for d in off), [d[:90] for d in off[:2]])
        check("T5b 开启/缺省态审计携带工具（kb_search 入链）",
              any("kb_search" in d for d in on), [d[:90] for d in on[:2]])

    # T6 前端源码锚点（tripwire）：E2E 直调 API 测不出前端丢字段（D81 caps 曾疑断线），
    # 三处锚点保证 GUI→API 的 caps 链路（api.js 上送 / caps.js 第7项 / 后端门控）不回退。
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "portal", "src", "api.js"), encoding="utf-8") as f:
        api_src = f.read()
    with open(os.path.join(root, "portal", "src", "caps.js"), encoding="utf-8") as f:
        caps_src = f.read()
    with open(os.path.join(root, "server", "hanhai_server", "routers", "chat.py"), encoding="utf-8") as f:
        chat_src = f.read()
    check("T6a api.js 随流上送 caps", "caps: opts.caps" in api_src, "")
    # 断言修订（2026-11-19 D111 后）：caps.js 重构为数组 {id:...} → 纯状态对象
    # {agent: true}；第 7 项智能体语义不变（随流上送、后端 _tools_on 消费），锚点随格式演进。
    check("T6b caps.js 含第7项智能体", "agent: true" in caps_src, "")
    check("T6c chat.py 含 _tools_on 门控", "_tools_on" in chat_src, "")

    print(f"\n===== d82_e2e：{len(OK)} 通过 / {len(FAIL)} 失败"
          + ("（强档段 SKIP：外联不可达）" if not ext_ok else "") + " =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        if CONVS:      # 清理巡检会话（只删 d82tmp 自己的）
            try:
                db = db_conn()
                db.execute("DELETE FROM messages WHERE conv_id IN (%s)" % ",".join("?" * len(CONVS)),
                           CONVS)
                db.execute("DELETE FROM conversations WHERE id IN (%s) AND username=?"
                           % ",".join("?" * len(CONVS)), [*CONVS, TMP])
                db.commit()
                db.close()
                print(f"清理巡检会话 {sorted(set(CONVS))}")
            except Exception as e:
                print("会话清理失败（不影响判定）：", str(e)[:120])
        # 回收临时号（sec 删号；号不在/已删均容忍）
        try:
            t_sec = login("zhaomin", PWD_SEC)
            st, _, _ = call("DELETE", f"/api/admin/users/{TMP}", t=t_sec)
            print(f"回收临时号 {TMP}: {st}")
        except Exception as e:
            print("临时号回收失败（不影响判定）：", str(e)[:120])
    raise SystemExit(code)
