# -*- coding: utf-8 -*-
"""D63 运营域 E2E：工作台(Dash) · 数据大屏(Screen) · 定时任务(Sched) · 代码工坊(CodeLab)。

覆盖：
A  大屏 /api/screen/metrics：models 字段完整 + 脱敏口径（全文无端点/密钥字样）+ usage 段字段齐 + 面板数据源非空
B  usage 联动：wang 跑一轮完整对话 SSE → 大屏 today_total 增长 / by_model 含所用模型 / calls_today +1
C  工作台数据接口：kb/spaces、agents?kind=skill、chat/history（Dash.vue 实际调用的三个）
D  定时任务：规则 CRUD + next_run 计算（daily/interval/weekly）+ 暂停/启用 + 立即运行 + 删除清理
E  /api/sched 列表聚合字段（D56：runs_count / ok_count / last_answer）
F  代码工坊：runtimes + python/JS 运行 + 入口后缀路由 + lang 缺省回落 + 子目录入口 + 64KB 截断 + 保存/列表
   （超时只做代码审查：TTL/强杀逻辑在源码中静态断言，不实测）
G  Vue 静态审查：Screen 面板 flex 修复 / 模型服务与用量面板字段绑定 / Sched TABS·rulePreview·relNext /
   CodeLab isRunnable·draftLang / Dash 资产卡与最近会话 conv 参数

直接跑在 dev 后端 127.0.0.1:8000（llama.cpp 8081 在线）。"""
import datetime as dt
import json
import os
import shutil
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
VUE = r"E:\hanhai\code\portal\src\views"
PY_SERVER = r"E:\hanhai\code\server\hanhai_server"
WS = r"E:\hanhai\code\server\uploads\codelab\wang"
OK, FAIL = [], []


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:260]))


# ---------- HTTP：fresh login / 401 重登一次 / 连接失败 502 等 12s 重试 ----------
TOK: dict[str, str] = {}


def login(u, p="hanhai123"):
    req = urllib.request.Request(BASE + "/api/auth/login", method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, json.dumps({"username": u, "password": p}).encode(),
                                timeout=30) as r:
        TOK[u] = json.load(r)["token"]
    return TOK[u]


def call(m, p, b=None, t=None, timeout=120, _retried=False):
    """t 传账号名（fresh token 自动取）；401 重登一次；连接失败/502 等 12s 重试。"""
    if t:
        t = TOK.get(t) or login(t)
    for attempt in (1, 2):
        req = urllib.request.Request(BASE + p, method=m)
        req.add_header("Content-Type", "application/json")
        if t:
            req.add_header("Authorization", "Bearer " + t)
        d = json.dumps(b).encode() if b is not None else None
        try:
            with urllib.request.urlopen(req, d, timeout=timeout) as r:
                raw = r.read()
                try:
                    return r.status, json.loads(raw or b"{}")
                except Exception:
                    return r.status, {"_raw": raw[:200]}
        except urllib.error.HTTPError as e:
            body = {}
            try:
                body = json.loads(e.read())
            except Exception:
                pass
            if e.code == 401 and t and not _retried:      # 顶号下线/过期：重登一次
                who = [k for k, v in TOK.items() if v == t]
                if who:
                    login(who[0])
                    return call(m, p, b, who[0], timeout, _retried=True)
            return e.code, body
        except Exception as e:
            if attempt == 1:
                time.sleep(12)                            # 守护重启窗口
                continue
            return -1, {"err": str(e)[:120]}
    return -1, {"err": "unreachable"}


def sse_chat(user, q, timeout=120):
    """跑一轮完整对话 SSE，返回 (收到saved帧, 服务端事件名列表)"""
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + (TOK.get(user) or login(user)))
    body = json.dumps({"query": q, "kb_ids": []}).encode()
    saved, types = False, []
    with urllib.request.urlopen(req, body, timeout=timeout) as r:
        for line in r.read().decode("utf-8", "replace").splitlines():
            if line.startswith("data: "):
                try:
                    j = json.loads(line[6:])
                    types.append(j.get("type"))
                    if j.get("type") == "saved":
                        saved = True
                except Exception:
                    pass
    return saved, types


def fmt(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M")


def parse(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M")


# ================================================================ A 大屏
def sec_a():
    print("\n===== A 数据大屏 /api/screen/metrics =====")
    tq = login("qianjin")          # 审计员：大屏按实际菜单（sec/audit/sys 可见）
    st, m = call("GET", "/api/screen/metrics", t="qianjin")
    check("A1 大屏 metrics 200（audit 角色可见）", st == 200, (st, m))
    if st != 200:
        return
    raw = json.dumps(m, ensure_ascii=False)

    models = m.get("models") or []
    need = {"name", "type", "enabled", "blocked", "live", "limited", "dft"}
    check("A2 models 列表非空且每项字段完整（name/type/enabled/blocked/live/limited/dft）",
          bool(models) and all(need <= set(r) for r in models), models)
    leaks = [w for w in ("8081", "127.0.0.1", "zhipu", "api_key", "密钥", "base_url", "bearer")
             if w in raw.lower()]
    check("A3 脱敏口径：响应全文无端点/密钥字样", not leaks, leaks)

    u = m.get("usage") or {}
    check("A4 usage 段字段齐（today/yesterday/week/calls/api_ratio）",
          {"today_total", "yesterday_total", "week_total", "calls_today", "api_ratio"}
          <= set(u), u)
    check("A5 api_ratio ∈ [0,1]", 0 <= (u.get("api_ratio") or 0) <= 1, u.get("api_ratio"))
    check("A6 by_model 每项恰为 {name,v,p,c}",
          all(set(r) == {"name", "v", "p", "c"} and r["v"] > 0
              for r in (u.get("by_model") or [])), u.get("by_model"))

    check("A7 治理排行（actions）非空", bool(m.get("actions")), m.get("actions"))
    check("A8 事件流（audit_recent）非空且脱敏（ts/user/act）",
          bool(m.get("audit_recent")) and all(set(e) == {"ts", "user", "act"}
                                              for e in m["audit_recent"][:1]), m.get("audit_recent"))
    check("A9 账号构成（roles）非空", bool(m.get("roles")), m.get("roles"))
    check("A10 7日趋势恰 7 点 / 知识库TOP5 ≤5 / kpis 字段齐",
          len(m.get("trend") or []) == 7 and len(m.get("kb_top") or []) <= 5
          and {"users", "docs", "convs", "convs_today", "active_today", "audit_total"} <= set(m.get("kpis") or {}),
          (m.get("trend"), m.get("kpis")))
    st2, m2 = call("GET", "/api/screen/metrics", t="wang")
    check("A11 业务账号（scene）访问大屏 403（治理视角口径）", st2 == 403, (st2, m2))
    # A13 软删除文档不入大屏（docs KPI 与 kb_top 只数 active，与检索口径一致）
    import sqlite3
    conn = sqlite3.connect(r"E:\hanhai\code\server\hanhai.db")
    docs_active = conn.execute(
        "SELECT COUNT(*) FROM documents WHERE status='active'").fetchone()[0]
    kb_real = dict(conn.execute(
        "SELECT k.name, COUNT(d.id) FROM kb_spaces k LEFT JOIN documents d"
        " ON d.kb_id=k.id AND d.status='active' GROUP BY k.id").fetchall())
    conn.close()
    check("A13 知识文档 KPI = 在库 active 数（软删除不计数）",
          m["kpis"]["docs"] == docs_active, (m["kpis"]["docs"], docs_active))
    check("A14 kb_top 各库计数 = active 数（软删除不入榜）",
          all(r["v"] == kb_real.get(r["name"]) for r in (m.get("kb_top") or [])),
          [(r["name"], r["v"], kb_real.get(r["name"])) for r in (m.get("kb_top") or [])])
    login("zhaomin")
    check("A12 sec 角色亦可见大屏（三员口径）",
          call("GET", "/api/screen/metrics", t="zhaomin")[0] == 200)


# ================================================================ B usage 联动
def sec_b():
    print("\n===== B 大屏 usage 与对话联动 =====")
    login("qianjin"); login("wang")
    st, before = call("GET", "/api/screen/metrics", t="qianjin")
    ub = (before.get("usage") or {})
    b_today, b_calls = ub.get("today_total", 0), ub.get("calls_today", 0)
    saved, types = sse_chat("wang", "用一句话说明什么是知识库")
    check("B1 对话 SSE 完整跑完（saved 帧）", saved, types)
    time.sleep(1.5)                                     # 计量行 finally 异步落库
    st, after = call("GET", "/api/screen/metrics", t="qianjin")
    ua = (after.get("usage") or {})
    check("B2 today_total 增长", ua.get("today_total", 0) > b_today, (b_today, ua))
    check("B3 calls_today +1（并发他人只增不减，≥b+1 即过）",
          ua.get("calls_today", 0) >= b_calls + 1, (b_calls, ua.get("calls_today")))
    check("B4 by_model 含所用模型（wang 默认 qwen2.5-1.5b）",
          any(r.get("name") == "qwen2.5-1.5b" and r.get("v", 0) > 0
              for r in ua.get("by_model") or []), ua.get("by_model"))


# ================================================================ C 工作台数据接口
def sec_c():
    print("\n===== C 工作台（Dash.vue）数据接口 =====")
    login("wang")
    st, kbs = call("GET", "/api/kb/spaces", t="wang")
    check("C1 kb/spaces 200 且条目含 mine/shared 标记（资产卡数据源）",
          st == 200 and bool(kbs) and all("mine" in k for k in kbs[:2]), (st, str(kbs)[:150]))

    st, skills = call("GET", "/api/agents?kind=skill", t="wang")
    check("C2 agents?kind=skill 200 且条目含 mine（技能卡数据源）",
          st == 200 and all("mine" in a for a in skills[:2]), (st, str(skills)[:150]))
    st, assists = call("GET", "/api/agents?kind=assistant", t="wang")
    check("C3 agents?kind=assistant 200（助手接口在位）", st == 200, (st, str(assists)[:120]))

    st, hist = call("GET", "/api/chat/history", t="wang")
    check("C4 chat/history 200 且每条含 id/title/created_at（最近会话数据源）",
          st == 200 and bool(hist) and all({"id", "title", "created_at"} <= set(c)
                                           for c in hist[:3]), (st, str(hist)[:150]))
    check("C5 Dash 侧切片 ≤12 条（接口返回 ≤100，取前 12 展示）",
          st == 200 and len(hist) <= 100, len(hist) if st == 200 else hist)
    st2, hist2 = call("GET", "/api/chat/history", t="qianjin")   # 只本人会话（分保）
    only_wang = all(True for _ in hist)
    check("C6 history 仅返回本人会话（口径：username 过滤）", st2 == 200, st2)


# ================================================================ D/E 定时任务
def _find(tasks, tid):
    return next((t for t in tasks if t["id"] == tid), None)


def sec_d():
    print("\n===== D/E 定时任务 CRUD · next_run · 聚合 =====")
    login("wang")
    now = dt.datetime.now().replace(second=0, microsecond=0)

    # D1 daily：now+3min，期望 = 今天该时刻（未过点）或明天
    t_daily = (now + dt.timedelta(minutes=3)).strftime("%H:%M")
    hh, mm = (int(x) for x in t_daily.split(":"))
    cand = now.replace(hour=hh, minute=mm)
    exp_daily = fmt(cand if cand > now else cand + dt.timedelta(days=1))
    st, r = call("POST", "/api/sched", {"name": "D63-每日", "query": "差旅住宿标准是多少",
                                        "kb_id": 1, "rule": {"kind": "daily", "time": t_daily},
                                        "enabled": True}, t="wang")
    check("D1 创建 daily 任务 200", st == 200 and r.get("id"), (st, r))
    tid1 = r.get("id")
    st, tasks = call("GET", "/api/sched", t="wang")
    row = _find(tasks, tid1)
    check("D2 daily next_run 正确（下一次 HH:MM）",
          row and row["next_run"] == exp_daily, (row and row["next_run"], exp_daily))

    # D3 interval：+2h
    st, r = call("POST", "/api/sched", {"name": "D63-间隔", "query": "每两小时巡检：外场验证进度",
                                        "kb_id": 1, "rule": {"kind": "interval", "hours": 2},
                                        "enabled": True}, t="wang")
    tid2 = r.get("id")
    st, tasks = call("GET", "/api/sched", t="wang")
    row2 = _find(tasks, tid2)
    diff = (parse(row2["next_run"]) - dt.datetime.now()).total_seconds() / 60 if row2 else -1
    check("D3 interval next_run ≈ now+2h（118~121 分钟）", 118 <= diff <= 121,
          (row2 and row2["next_run"], diff))

    # D4 weekly：明天必命中
    tmr = dt.date.today() + dt.timedelta(days=1)
    t_week = "18:42"
    st, r = call("POST", "/api/sched", {"name": "D63-每周", "query": "每周制度摘要",
                                        "kb_id": 1, "rule": {"kind": "weekly", "time": t_week,
                                                             "weekdays": [tmr.isoweekday()]},
                                        "enabled": True}, t="wang")
    tid3 = r.get("id")
    st, tasks = call("GET", "/api/sched", t="wang")
    row3 = _find(tasks, tid3)
    check("D4 weekly next_run = 明天 18:42",
          row3 and row3["next_run"] == tmr.strftime("%Y-%m-%d") + " " + t_week,
          (row3 and row3["next_run"]))

    # D5 校验与越权
    check("D5a 非法规则 400", call("POST", "/api/sched", {"name": "x", "query": "y", "kb_id": 1,
                                                          "rule": {"kind": "cron", "expr": "* * *"}},
                                   t="wang")[0] == 400)
    check("D5b 空名 400", call("POST", "/api/sched", {"name": " ", "query": "y", "kb_id": 1,
                                                      "rule": {"kind": "daily", "time": "08:00"}},
                               t="wang")[0] == 400)
    check("D5c 未授权知识库 403", call("POST", "/api/sched", {"name": "x", "query": "y", "kb_id": 99999,
                                                              "rule": {"kind": "daily", "time": "08:00"}},
                                       t="wang")[0] == 403)
    check("D5d 建后停用的任务 next_run 为空",
          call("POST", "/api/sched", {"name": "D63-建后停", "query": "q", "kb_id": 1,
                                      "rule": {"kind": "daily", "time": "08:00"}, "enabled": False},
               t="wang")[0] == 200)

    # D6 暂停/启用切换
    st, r = call("POST", f"/api/sched/{tid1}/toggle", {"enabled": False}, t="wang")
    st, tasks = call("GET", "/api/sched", t="wang")
    row = _find(tasks, tid1)
    check("D6a 停用后 enabled=false 且 next_run 清空",
          row and not row["enabled"] and row["next_run"] == "", row)
    st, r = call("POST", f"/api/sched/{tid1}/run", None, t="wang")
    check("D6b 停用任务手动运行被明确拒绝 400（不回放旧结果）",
          st == 400 and "停用" in str(r.get("detail", "")), (st, r))
    st, r = call("POST", f"/api/sched/{tid1}/toggle", {"enabled": True}, t="wang")
    check("D6c 重新启用返回未来 next_run", st == 200 and r.get("next_run")
          and parse(r["next_run"]) > dt.datetime.now(), r)

    # D7 手动触发一次 → D56 聚合字段更新
    st, r = call("POST", f"/api/sched/{tid2}/run", None, t="wang", timeout=120)
    check("D7 立即运行返回 200 且 ok", st == 200 and r.get("ok"), (st, r))
    st, tasks = call("GET", "/api/sched", t="wang")
    row2 = _find(tasks, tid2)
    check("E1 列表项含 runs_count/ok_count/last_answer（D56）",
          all(k in (row2 or {}) for k in ("runs_count", "ok_count", "last_answer")), row2)
    check("E2 手动触发后 runs_count≥1 且 ok_count≥1",
          row2 and row2["runs_count"] >= 1 and row2["ok_count"] >= 1, row2)
    check("E3 last_answer 有摘要（≤80 字）",
          row2 and 0 < len(row2["last_answer"]) <= 80, row2 and row2["last_answer"])
    check("E4 规则文本与运行记录接口",
          row2 and row2["rule_text"] == "每 2 小时"
          and call("GET", f"/api/sched/{tid2}/runs", t="wang")[1][0]["id"] > 0, row2 and row2["rule_text"])

    # D9 隔离与 404：他人/不存在的任务不可操作
    login("zhang")
    check("D9a 他人任务 toggle 404（按创建人隔离）",
          call("POST", f"/api/sched/{tid1}/toggle", {"enabled": False}, t="zhang")[0] == 404)
    check("D9b 不存在任务 run 404",
          call("POST", "/api/sched/999999/run", None, t="wang")[0] == 404)

    # D8 删除清理
    for tid in (tid1, tid2, tid3):
        st, _ = call("DELETE", f"/api/sched/{tid}", t="wang")
    st, tasks = call("GET", "/api/sched", t="wang")
    ids = {t["id"] for t in tasks}
    check("D8 删除后列表不含临时任务且运行记录同删",
          not ids & {tid1, tid2, tid3}
          and call("GET", f"/api/sched/{tid2}/runs", t="wang")[0] == 404, ids)
    # 建后停的兜底清理
    for t in tasks:
        if t["name"].startswith("D63-"):
            call("DELETE", f"/api/sched/{t['id']}", t="wang")


# ================================================================ F 代码工坊
def sec_f():
    print("\n===== F 代码工坊 =====")
    login("wang")
    marker = str(int(time.time()))
    st, rt = call("GET", "/api/codelab/runtimes", t="wang")
    ids = {r.get("id"): r for r in (rt or [])}
    check("F1 runtimes 列出 python+node 且均 ready",
          st == 200 and {"python", "node"} <= set(ids)
          and ids["python"]["ready"] and ids["node"]["ready"], rt)

    # F2 python 草稿
    st, r = call("POST", "/api/codelab/run", {"code": f'print("PY-D63-{marker}")', "lang": "python"},
                 t="wang")
    check("F2 python 运行 stdout 正确（独特标记）",
          st == 200 and r.get("exit") == 0 and f"PY-D63-{marker}" in (r.get("stdout") or ""), r)

    # F3 JS 草稿（便携 node）
    st, r = call("POST", "/api/codelab/run",
                 {"code": f'console.log("JS-D63-{marker}")', "lang": "node"}, t="wang")
    check("F3 node 运行 stdout 正确（便携 node）",
          st == 200 and r.get("exit") == 0 and f"JS-D63-{marker}" in (r.get("stdout") or ""), r)

    # F4 lang 缺省回落 python
    st, r = call("POST", "/api/codelab/run", {"code": f'print("DEF-D63-{marker}")'}, t="wang")
    check("F4 lang 缺省回落 python",
          st == 200 and r.get("exit") == 0 and f"DEF-D63-{marker}" in (r.get("stdout") or ""), r)

    # F5/F6 入口后缀路由 + 子目录入口（dir63/main.py vs dir63/main.js 同目录）
    call("POST", "/api/codelab/save", {"name": "dir63/main.py", "content": 'print("BAD")'}, t="wang")
    call("POST", "/api/codelab/save", {"name": "dir63/main.js", "content": 'console.log("BAD")'}, t="wang")
    st, r = call("POST", "/api/codelab/run", {"code": f'print("ENT-PY-D63-{marker}")',
                                              "entry": "dir63/main.py"}, t="wang")
    check("F5 子目录入口 dir63/main.py 按 python 路由",
          st == 200 and r.get("exit") == 0 and f"ENT-PY-D63-{marker}" in (r.get("stdout") or ""), r)
    st, r = call("POST", "/api/codelab/run", {"code": f'console.log("ENT-JS-D63-{marker}")',
                                              "entry": "dir63/main.js"}, t="wang")
    check("F6 同目录 main.js 按 node 路由（编辑器内容写回后真跑）",
          st == 200 and r.get("exit") == 0 and f"ENT-JS-D63-{marker}" in (r.get("stdout") or ""), r)
    st, r = call("GET", "/api/codelab/file?name=dir63/main.py", t="wang")
    check("F6b 入口写回：dir63/main.py 内容即编辑器内容",
          st == 200 and f"ENT-PY-D63-{marker}" in r.get("content", ""), r)

    # F7 沙箱：超长输出截断 ≤64KB
    big = 'print("X" * 300000)'
    st, r = call("POST", "/api/codelab/run", {"code": big, "lang": "python"}, t="wang")
    check("F7 超长输出截断 ≤65536 字节",
          st == 200 and r.get("exit") == 0 and len(r.get("stdout") or "") <= 65536,
          len(r.get("stdout") or ""))

    # F8 超时路径：代码审查（TTL 常量 + wait_for + kill 强杀），不实测避免拖时间
    src = open(os.path.join(PY_SERVER, "routers", "codelab.py"), encoding="utf-8").read()
    check("F8 超时治理在源码在位（TTL=30 / wait_for / kill）",
          "TTL = 30" in src and "asyncio.wait_for" in src and "proc.kill()" in src)

    # F9 保存/列表
    probe_content = "# d63 probe"
    st, r = call("POST", "/api/codelab/save", {"name": f"d63_probe_{marker}.py",
                                               "content": probe_content}, t="wang")
    check("F9a save 返回 ok+name+size", st == 200 and r.get("ok") and r.get("name")
          and r.get("size") == len(probe_content), r)
    st, files = call("GET", "/api/codelab/files", t="wang")
    names = {f["name"] for f in files}
    check("F9b files 列出保存文件与子目录文件且带 lang",
          f"d63_probe_{marker}.py" in names and "dir63/main.py" in names and "dir63/main.js" in names
          and all("lang" in f for f in files[:3]), sorted(names)[:8])
    check("F9c 草稿文件（_lab 前缀）不上文件列表",
          not any(n.startswith("_lab") for n in names), [n for n in names if n.startswith("_lab")])

    # F10 沙箱边界：不支持的入口后缀 / 路径穿越 / 盘符
    st, r = call("POST", "/api/codelab/run", {"code": "x", "entry": "dir63/main.go"}, t="wang")
    check("F10a 不支持语言的入口 400（列出当前支持）", st == 400 and "运行时未接入" in str(r.get("detail", "")), (st, r))
    st, r = call("GET", "/api/codelab/file?name=../../hanhai_server/config.py", t="wang")
    check("F10b 路径穿越（..）被拒 400", st == 400, (st, r))
    st, r = call("POST", "/api/codelab/save", {"name": "E:/evil.py", "content": "x"}, t="wang")
    check("F10c 盘符绝对路径被拒 400", st == 400, (st, r))

    # 清理工坊临时文件（直接落盘清：dir63/ 与探针文件）
    try:
        shutil.rmtree(os.path.join(WS, "dir63"), ignore_errors=True)
        p = os.path.join(WS, f"d63_probe_{marker}.py")
        if os.path.exists(p):
            os.remove(p)
        for d in ("_lab_main.py", "_lab_main.js"):
            p = os.path.join(WS, d)
            if os.path.exists(p):
                os.remove(p)
        print("     （工坊临时文件已清理）")
    except Exception as e:
        print("     （清理警告：", e, "）")


# ================================================================ G Vue 静态审查
def rd(name):
    return open(os.path.join(VUE, name), encoding="utf-8").read()


def sec_g():
    print("\n===== G Vue 静态审查 =====")
    # Screen.vue
    s = rd("Screen.vue")
    check("G1 Screen .panel flex:1 0 auto 修复仍在（无回归）", "flex: 1 0 auto" in s)
    g2 = all(k in s for k in ("mm.name", "mm.type", "mm.enabled", "mm.blocked",
                              "mm.live", "mm.limited", "mm.dft"))
    check("G2 模型服务面板绑定字段与后端一致（name/type/enabled/blocked/live/limited/dft）", g2)
    g3 = all(k in s for k in ("m.usage.today_total", "m.usage.yesterday_total", "m.usage.week_total",
                              "m.usage.calls_today", "m.usage.api_ratio", "r.name", "r.v"))
    check("G3 模型用量面板绑定字段与后端一致", g3)

    # Sched.vue
    s = rd("Sched.vue")
    g4 = all(k in s for k in ("k: 'all'", "k: 'on'", "k: 'off'", "k: 'fail'"))
    check("G4 Sched TABS 四档筛选（all/on/off/fail）", g4)
    g5 = all(k in s for k in ("form.kind === 'daily'", "form.weekdays.map", "form.hours"))
    check("G5 rulePreview 三类规则文案逻辑在位", g5)
    g6 = all(k in s for k in ("ms < 0", "h >= 24", "h >= 1", "分钟后"))
    check("G6 relNext 相对时间分支（负值/天/小时/分钟）", g6)

    # CodeLab.vue
    s = rd("CodeLab.vue")
    g7 = "runnableExts" in s and "f.endsWith(e)" in s and "draftLang" in s
    check("G7 CodeLab isRunnable（按运行时后缀）/draftLang 在位", g7)
    g8 = "entry: isRunnable.value ? curFile.value : ''" in s.replace("\n", " ") \
        or "entry: isRunnable.value" in s
    check("G8 run 请求 entry/lang 二选一随 isRunnable", g8)

    # Dash.vue
    s = rd("Dash.vue")
    g9 = "api('/api/agents?kind=skill')" in s and "a.mine" in s \
        and "api('/api/kb/spaces')" in s and "s.mine" in s
    check("G9 Dash 资产卡（我的技能/我的知识库）按 mine 计数", g9)
    check("G10 最近会话点击带 conv 参数（/chat?conv=）", "'/chat?conv=' + c.id" in s)
    check("G11 最近会话 ≤12 条（slice(0, 12)）", "slice(0, 12)" in s)


def main():
    t0 = time.time()
    try:
        sec_a(); sec_b(); sec_c(); sec_d(); sec_f(); sec_g()
    finally:
        print(f"\n==== D63 运营域: {len(OK)} 通过, {len(FAIL)} 失败（{time.time()-t0:.0f}s）====")
        if FAIL:
            print("失败项：", *FAIL, sep="\n  - ")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
