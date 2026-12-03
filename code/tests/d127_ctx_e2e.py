# -*- coding: utf-8 -*-
"""D127 E2E：手动上下文压缩（语义回查/滚动合并/守卫）+ 记忆默认开验证。

环境：BASE(默认 127.0.0.1:8000)；sec 号 zhaomin / PWD_SEC 临时建 d127tmp 业务号
（D57 护栏：不登录用户 GUI 账号）。对话/摘要模型取 /api/llm/models 首项（= 网页端
默认档，D125），与真实使用同形态；每轮耗时打印供回归对照。

语义回查的设计要点（防假阳性）：关键事实只出现在「会被压缩掉」的轮次里，之后用
两轮无关闲聊把它挤出保留窗口——答案里的编号/人名只可能来自落库摘要。
"""
import json
import os
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
PWD_SEC = creds.sec_pwd()
OK, FAIL = [], []
MODEL = ""


def call(m, p, b=None, t=None, timeout=600, raw=False):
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
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def login(u, p):
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(f"  [{'PASS' if cond else 'FAIL'}] {name} {extra}")


def ask(tok, q, conv_id, label=""):
    """发一轮对话 → (conv_id, 回答文本, 耗时秒, 事件类型集合)"""
    body = {"query": q, "conv_id": conv_id, "kb_ids": [], "think": False,
             "caps": {"agent": False}}    # 网页端默认形态（D126 快路径）
    if MODEL:
        body["model"] = MODEL
    t0 = time.time()
    st, data = call("POST", "/api/chat/stream", body, t=tok, raw=True)
    if isinstance(data, dict):        # 非 SSE（校验/鉴权错误体）：显式失败，别在 decode 上崩
        raise SystemExit(f"对话接口 HTTP {st}: {str(data)[:200]}")
    evs = []
    for ln in data.decode("utf-8", "replace").splitlines():
        if ln.startswith("data: ") and ln[6:] != "[DONE]":
            try:
                evs.append(json.loads(ln[6:]))
            except ValueError:
                pass
    ans = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
    cid = conv_id or next((e["conv_id"] for e in evs if e.get("type") == "meta"), None)
    dt = time.time() - t0
    print(f"      · 对话「{label or q[:14]}」 {dt:.1f}s")
    return cid, ans, dt, {e.get("type") for e in evs}


def compress(tok, conv, keep):
    t0 = time.time()
    st, r = call("POST", f"/api/chat/convs/{conv}/ctx/compress",
                 {"keep_last": keep, **({"model": MODEL} if MODEL else {})}, t=tok)
    print(f"      · 压缩 keep_last={keep} → {st}，{time.time() - t0:.1f}s")
    return st, r


def main():
    global MODEL
    t_sec = login("zhaomin", PWD_SEC)
    call("POST", "/api/admin/users",
         {"username": "d127tmp", "display_name": "D127测试", "dept": "测试部",
          "role": "user", "password": creds.tagged_pwd("127")}, t=t_sec)
    t_ev = login("d127tmp", creds.tagged_pwd("127"))
    st, r = call("GET", "/api/llm/models", t=t_ev)
    MODEL = (r.get("models") or [""])[0]
    print(f"  对话/摘要模型：{MODEL or '(账号默认)'}")

    # ---- M1 记忆默认开（新建账号无 Setting 记录 → auto=true）----
    print("M1 记忆默认开")
    st, r = call("GET", "/api/memory", t=t_ev)
    check("新建账号记忆 auto=true（默认开）", st == 200 and r.get("auto") is True, str(r.get("auto")))
    st, r = call("POST", "/api/memory", {"content": "偏好用表格汇报", "kind": "pref"}, t=t_ev)
    check("手动添加记忆 200", st == 200 and r.get("id"), str(st))
    mid = r.get("id")
    st, r = call("GET", "/api/memory", t=t_ev)
    check("记忆列表含新条目", any(m["id"] == mid for m in r.get("memories", [])))
    st, r = call("DELETE", f"/api/memory/{mid}", t=t_ev)
    check("删除记忆 200", st == 200)
    # 开关回环：关→开（结束态=开，不留痕）
    call("POST", "/api/memory/auto", {"on": False}, t=t_ev)
    st, r = call("GET", "/api/memory", t=t_ev)
    check("关闭后 auto=false", r.get("auto") is False)
    call("POST", "/api/memory/auto", {"on": True}, t=t_ev)
    st, r = call("GET", "/api/memory", t=t_ev)
    check("重开 auto=true（还原）", r.get("auto") is True)

    # ---- C1 首次压缩 + 语义回查 ----
    print("C1 首次压缩（事实轮 → 闲聊轮挤出保留窗口 → 只靠摘要回查）")
    facts_a = ("项目纪要：瀚海平台三期包含检索、对话、文档三大模块，预算编号 HH-3Q-007，"
               "验收节点 12 月 15 日，负责人老周。" * 8)
    facts_b = ("补充纪要：三期质量负责人是李工，采购方式为公开招标，合同编号 HT-2026-318。" * 8)
    conv = None
    conv, _, _, _ = ask(t_ev, facts_a + " 只回复：收到1。", conv, "事实A")
    conv, _, _, _ = ask(t_ev, facts_b + " 只回复：收到2。", conv, "事实B")
    t_pre = 0.0
    for i in (3, 4):       # 两轮短闲聊：把事实轮挤到「保留最近 4 条」之外
        conv, _, dt, _ = ask(t_ev, f"闲聊：今天食堂第{i}个窗口有面。只回复：好{i}。", conv, f"闲聊{i}")
        t_pre += dt
    st, r1 = compress(t_ev, conv, keep=4)
    check("首次压缩 200", st == 200 and r1.get("upto", 0) > 0, f"{st} {str(r1)[:90]}")
    if st != 200:
        raise SystemExit(1)
    upto1 = r1["upto"]
    check("压掉的正是两轮事实（4 条）", r1.get("compressed_msgs") == 4, str(r1.get("compressed_msgs")))
    summary = r1.get("summary", "")
    print("      · 落库摘要：" + summary.replace("\n", " / ")[:260])
    st, h = call("GET", f"/api/chat/history/{conv}", t=t_ev)
    check("history 返回 ctx 状态（分界卡数据源）",
          h.get("ctx", {}).get("upto") == upto1 and h["ctx"].get("summary") == summary)
    live = [m for m in h["messages"] if m["id"] > upto1]
    live_txt = "".join(m["content"] for m in live)
    check("保留窗口内已不含事实（回查只可能来自摘要）",
          live and "HH-3Q-007" not in live_txt and "李工" not in live_txt, f"{len(live)} 条在窗内")
    for k in ("HH-3Q-007", "HT-2026-318", "老周", "李工", "12月15"):
        check(f"摘要保留关键信息 {k}", k in summary.replace(" ", ""), "")
    conv, ans, t_post, evs = ask(t_ev, "三期项目的预算编号、合同编号、负责人、质量负责人分别是什么？各只答一项，不要解释。",
                                 conv, "回查")
    norm = ans.replace(" ", "")
    for k in ("HH-3Q-007", "HT-2026-318", "老周", "李工"):
        check(f"压缩后回查命中 {k}", k in norm, ans.strip()[:60].replace("\n", " "))
    check("自动压缩事件已下线（无 ctxcomp）", "ctxcomp" not in evs)
    print(f"      · 对照：未压缩一轮均 {(t_pre / 2):.1f}s → 压缩后一轮 {t_post:.1f}s")

    # ---- C2 滚动合并：再聊再压，早先事实仍在摘要里 ----
    print("C2 滚动合并")
    for i in (1, 2):
        conv, _, _, _ = ask(t_ev, f"第{i}次周报：" + ("检索模块联调通过，召回率达标；对话模块完成压缩功能回归；文档模块导出 Word/PDF 正常；安全审计留痕完整。" * 3) + f" 只回复：好{i}。", conv, f"周报{i}")
    st, r2 = compress(t_ev, conv, keep=2)
    check("二次压缩 200 且截止位前移", st == 200 and r2.get("upto", 0) > upto1, f"{st} {str(r2)[:80]}")
    if st != 200:
        raise SystemExit(1)
    check("二次压缩压掉 8 条（闲聊×2 轮 + 回查 + 周报×1 轮）", r2.get("compressed_msgs") == 8,
          str(r2.get("compressed_msgs")))
    s2 = r2.get("summary", "").replace(" ", "")
    print("      · 合并后摘要：" + r2.get("summary", "").replace("\n", " / ")[:260])
    check("滚动合并不丢关键编号", "HH-3Q-007" in s2 and "HT-2026-318" in s2, "")
    conv, ans, _, _ = ask(t_ev, "只回复：链路正常。", conv, "压缩后追问")
    check("压缩后对话正常", "链路正常" in ans, ans[:30])
    st, h = call("GET", f"/api/chat/history/{conv}", t=t_ev)
    n_live = sum(1 for m in h["messages"] if m["id"] > h["ctx"]["upto"])
    check("压缩后窗内仅近期原文", 0 < n_live <= 4, f"{n_live} 条")

    # ---- C3 守卫 ----
    print("C3 守卫")
    st, r = call("POST", f"/api/chat/convs/{conv}/ctx/compress",
                 {"keep_last": 99, "model": MODEL or ""}, t=t_ev)
    check("keep_last 越界钳制不 500", st in (200, 400), str(st))
    st, r = call("POST", f"/api/chat/convs/{conv}/ctx/compress", {"model": "ghost-model"}, t=t_ev)
    check("未开放模型 → 400", st == 400 and "不可用" in r.get("detail", ""), str(st))
    st, r = call("POST", f"/api/chat/convs/{conv}/ctx/compress", {}, None)
    check("无 token → 401", st == 401, str(st))
    st, r = call("POST", "/api/chat/convs/99999999/ctx/compress", {}, t=t_ev)
    check("不存在会话 → 404", st == 404, str(st))
    t_sys = login("zhaomin", PWD_SEC)
    st, r = call("POST", f"/api/chat/convs/{conv}/ctx/compress", {}, t=t_sys)
    # D129 起对话接口挂菜单闸门：保密员没有「对话」菜单 → 403（进不到归属判断；此前这里断言 404，是 D129 之前的口径）
    check("无对话菜单的账号压缩他人会话 → 403（菜单闸门）", st == 403, str(st))
    call("POST", "/api/auth/logout", {}, t_sys)
    # 有对话菜单的另一个业务号：进到归属判断 → 404（资源型越权，不泄露存在性）
    t_other = login(os.environ.get("USER_EVAL", "chateval"), creds.eval_pwd())
    st, r = call("POST", f"/api/chat/convs/{conv}/ctx/compress", {}, t=t_other)
    check("越权压缩他人会话 → 404", st == 404, str(st))
    call("POST", "/api/auth/logout", {}, t_other)
    st, r = call("DELETE", f"/api/chat/convs/{conv}/ctx", t=t_ev)
    check("撤销压缩 200", st == 200 and r.get("ok"), str(st))
    st, h = call("GET", f"/api/chat/history/{conv}", t=t_ev)
    check("撤销后 ctx 清零（16 条原文全程保留）", h["ctx"]["upto"] == 0 and len(h["messages"]) == 16,
          f"upto={h['ctx']['upto']} msgs={len(h['messages'])}")
    st, r = call("DELETE", f"/api/chat/convs/{conv}/ctx", t=t_ev)
    check("重复撤销 → 400", st == 400, str(st))

    # ---- C4 上下文预算安全网：超预算会话「最新优先」装填，不报错、不静默切慢档 ----
    # 预算随模型窗口走（D136）：历史预算 = 窗口 − 输出预留（本地最多 1/4 窗口）− 余量 − 系统提示词 − 本轮问题。
    # 隔离实例默认档是本地 4B（每槽 8192）：历史预算 8192 − 2048（输出预留，窗口的 1/4）− 1024（余量）
    # − 系统提示词 − 本轮问题（1920 字≈1450 token）；每条长消息≈1440 token → 带得下 1～2 条，第 3～4 轮起溢出；
    # 换成更大的窗口，触发轮相应后移。所以不钉死轮次，只钉行为（D136 之后溢出不再是「只带最近几条」）：
    # ① 第 1～2 轮无提示；② 第 5 轮前必出现提示；③ 溢出轮自动把早期对话整理成要点（ctx 事件）；
    # ④ 每一轮都由所选模型正常作答；⑤ 整理之后的下一轮松下来（不再溢出），再长一轮又溢出（低水位来回）；
    # ⑥ 短问正常作答；⑦ 原文一条不少。
    print("C4 上下文预算安全网")
    big = ("会议纪要：本期质量控制评审覆盖设计输入、过程记录、不合格品处置与纠正措施四项，"
           "各部门须在五个工作日内闭环反馈，逾期纳入月度考核。" * 30)   # 1920 字：提问上限 2000 字，须留出后缀
    conv2, ans1, _, ev1 = ask(t_ev, big + " 只回复：收到1。", None, "预算T1")
    rows = [(1, "ctxnote" in ev1, "ctx" in ev1, "收到" in ans1)]      # (轮次, 有提示, 自动整理, 正常作答)
    for k in (2, 3, 4, 5):
        conv2, ans, _, evk = ask(t_ev, big + f" 只回复：收到{k}。", conv2, f"预算T{k}")
        rows.append((k, "ctxnote" in evk, "ctx" in evk, "收到" in ans))
    notes = [n for _k, n, _c, _a in rows]
    check("预算内各轮无提示（T1-T2）", not any(notes[:2]), str(notes))
    check("超预算后给出 ctxnote 提示（第 5 轮前）", True in notes, str(notes))
    check("溢出轮自动整理早期对话（ctx 事件）", any(c for _k, _n, c, _a in rows), str(rows))
    check("每一轮都由所选模型正常作答（未切备用）", all(a for _k, _n, _c, a in rows), str(rows))
    st, h = call("GET", f"/api/chat/history/{conv2}", t=t_ev)
    _s, r = call("DELETE", f"/api/chat/convs/{conv2}/ctx", {}, t=t_ev)   # 撤销自动整理：让下一轮重新溢出
    check("自动整理的结果可以撤销（与手动压缩同一组字段）", st == 200 and (h.get("ctx") or {}).get("upto", 0) > 0
          and r.get("ok"), (h.get("ctx"), r))
    conv2, ans, _, ev6 = ask(t_ev, big + " 只回复：收到6。", conv2, "预算T6（撤销后再次溢出）")
    check("撤销后再问一轮：照常溢出并再次自动整理", "ctxnote" in ev6 and "ctx" in ev6 and "收到" in ans,
          str(sorted(ev6)))
    conv2, ans, _, ev7 = ask(t_ev, "只回复：收到7。", conv2, "预算T7（短问）")
    check("短问一轮正常作答", "收到" in ans and "端点" not in ans, ans[:40])
    st, h = call("GET", f"/api/chat/history/{conv2}", t=t_ev)
    check("未带入≠删除：14 条原文俱在", st == 200 and len(h["messages"]) == 14, str(len(h["messages"])))

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("user", username="d127tmp")   # 删号级联其会话/记忆
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D127 结果：{len(OK)} PASS / {len(FAIL)} FAIL ====")
    for f in FAIL:
        print("  FAIL:", f)
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
