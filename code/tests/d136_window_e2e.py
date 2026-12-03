# -*- coding: utf-8 -*-
"""D136 对话记忆窗口 E2E：历史按模型窗口伸缩 + 撑满后自动滚动摘要。

背景：此前未压缩的会话只取最近 10 条消息（=5 轮），且历史一律按 7000 token 截断（给本地 4B 的 8K 窗口
写的），与模型无关——用户体感「只能聊 6 轮」。
- W1 短对话 8 轮：第 1 轮给的工号 / 暗号，第 8 轮还答得出来（原来第 6 轮起就丢了）。
- W2 长对话：每轮几百字，撑满窗口后自动出现摘要——那一轮流里有进度事件（兼心跳）、ctx 事件，
  history 的 ctx.upto > 0 且摘要有内容；原文一条不少；之后追问第 1 轮的暗号仍答对；撤销后摘要清零。
账号：USER_EVAL / PWD_EVAL（默认 chateval 专用号）。全程 caps.agent=false、think=false（界面默认形态）。
用法：BASE=http://127.0.0.1:8765 python -X utf8 d136_window_e2e.py"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
USER = os.environ.get("USER_EVAL", "chateval")
PWD = creds.eval_pwd()
MODEL = os.environ.get("MODEL", "")
PASS = [0, 0]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:300]))


def call(method, path, body=None, token=None, timeout=60):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def turn(token, query, conv_id=None, timeout=420):
    """/api/chat/stream 读到流结束，返回 (事件列表, 回答, 用时秒)。"""
    body = {"query": query, "conv_id": conv_id, "kb_ids": [], "think": False,
            "caps": {"agent": False, "i2t": False}, "model": MODEL}
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    evs = []
    for part in raw.split("\n\n"):
        line = next((ln for ln in part.split("\n") if ln.startswith("data: ")), None)
        if line and line[6:] != "[DONE]":
            try:
                evs.append(json.loads(line[6:]))
            except ValueError:
                pass
    ans = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
    return evs, ans, time.time() - t0


def types(evs):
    out = []
    for e in evs:
        t = e.get("type")
        if not out or out[-1] != t:
            out.append(t)
    return out


def main():
    st, r = call("POST", "/api/auth/login", {"username": USER, "password": PWD})
    if st != 200:
        raise SystemExit(f"login {USER} failed: {st} {r}")
    tok = r["token"]
    try:
        # ---- W1 短对话 8 轮 ----
        print("W1 短对话 8 轮：第 1 轮的信息到第 8 轮还在")
        evs, ans, secs = turn(tok, "请记住两件事：我的工号是 HH-2048，本项目的暗号是 蓝鲸-42。只回复「已记住」。")
        conv = next((e.get("conv_id") for e in evs if e.get("type") == "meta"), None)
        check("W1 第 1 轮建立会话", conv is not None and "已记住" in ans, (conv, ans[:40]))
        topics = ["复印机的日常维护", "会议室预订的礼貌做法", "差旅订票的注意事项", "文件归档的基本原则",
                  "接待来访客户的流程", "写周报的要点", "办公用电的安全常识", "电话沟通的开场白"]
        for i, topic in enumerate(topics, 2):
            evs, ans, secs = turn(tok, f"第{i}个问题：用一句话说明{topic}。", conv)
            if not ans.strip():
                check(f"W1 第 {i} 轮有回答", False, types(evs))
            if any(e.get("type") == "ctx" for e in evs):
                break                                    # 短消息不该撑满；真撑满了就进 W2 的口径
        n_rounds = i
        evs, ans, secs = turn(tok, "我最开始让你记住的工号和项目暗号分别是什么？只回答这两项。", conv)
        check(f"W1 第 {n_rounds + 1} 轮仍记得第 1 轮的工号与暗号（原来第 6 轮起就丢）",
              "HH-2048" in ans and "蓝鲸-42" in ans, ans[:120])
        _s, h = call("GET", f"/api/chat/history/{conv}", token=tok)
        check("W1 短对话没有触发摘要（原文全带）", h.get("ctx", {}).get("upto") == 0, h.get("ctx"))
        print(f"   共 {n_rounds + 1} 轮，最后一轮 {secs:.1f}s")

        # ---- W2 长对话：撑满后自动摘要 ----
        print("W2 长对话：每轮几百字，撑满窗口后自动整理成要点")
        fill = "本段是项目背景材料，供后续讨论使用，请记住其中的编号与结论。" + \
               "各处室应按季度核对台账，发现差异当日反馈；对外函件统一编号登记，复印件加盖「与原件一致」章后归档；" * 10
        evs, ans, secs = turn(tok, "【必须记住】本项目的暗号是 蓝鲸-42，立项编号是 LX-2026-0731。\n" + fill
                              + "\n请用一句话确认你读到了什么。")
        conv2 = next((e.get("conv_id") for e in evs if e.get("type") == "meta"), None)
        check("W2 第 1 轮建立会话（长消息）", conv2 is not None and bool(ans.strip()), (conv2, ans[:40]))
        upto, summary, hit_turn, hit_evs = 0, "", 0, []
        for i in range(2, 17):                            # 最多再聊 15 轮：4B 每槽 8192、历史预算 5120，每轮约 550 token，第 9 轮上下溢出
            evs, ans, secs = turn(tok, f"第{i}轮补充材料（事项{i}）：{fill}\n请用一句话概括这一轮的要点。", conv2)
            _s, h = call("GET", f"/api/chat/history/{conv2}", token=tok)
            upto, summary = (h.get("ctx", {}) or {}).get("upto", 0), (h.get("ctx", {}) or {}).get("summary", "")
            if upto:
                hit_turn, hit_evs = i, evs
                break
            if not ans.strip():
                check("W2 每一轮都有回答", False, f"第 {i} 轮 {types(evs)}")
                break
        check(f"W2 撑满后自动生成摘要并落库（第 {hit_turn} 轮触发）", upto > 0 and len(summary.strip()) >= 20,
              (upto, summary[:80]))
        check("W2 触发那一轮流里有进度事件（兼心跳）且早于正文、有 ctx 事件",
              bool(hit_evs) and any(e.get("type") == "progress" for e in hit_evs) and any(e.get("type") == "ctx" for e in hit_evs)
              and hit_evs.index(next(e for e in hit_evs if e.get("type") == "progress"))
              < next((k for k, e in enumerate(hit_evs) if e.get("type") == "delta"), 10 ** 6),
              types(hit_evs) if hit_evs else "未触发")
        _s, h = call("GET", f"/api/chat/history/{conv2}", token=tok)
        msgs = h.get("messages") or []
        check("W2 原文一条不少（自动摘要不动原文）", len(msgs) == 2 * hit_turn and all(m.get("content") for m in msgs),
              (len(msgs), hit_turn))
        check("W2 摘要里保留了第 1 轮的暗号（信息性，不作为通过条件）", "蓝鲸-42" in summary, summary[:120])
        evs, ans, secs = turn(tok, "本项目最初的暗号和立项编号是什么？只回答这两项。", conv2)
        check("W2 摘要之后追问第 1 轮的暗号仍答对", "蓝鲸-42" in ans, ans[:120])
        check("W2 追问那一轮不再重复生成摘要（只在溢出的那一轮调用）",
              not [e for e in evs if e.get("type") == "progress"], types(evs))
        _s, h = call("GET", f"/api/chat/history/{conv2}", token=tok)      # 追问之后、撤销之前的条数
        n_before = len(h.get("messages") or [])
        st, r = call("DELETE", f"/api/chat/convs/{conv2}/ctx", token=tok)
        _s, h = call("GET", f"/api/chat/history/{conv2}", token=tok)
        check("W2 撤销后摘要清零、原文仍在", st == 200 and h.get("ctx", {}).get("upto") == 0
              and not h.get("ctx", {}).get("summary") and len(h.get("messages") or []) == n_before == 2 * (hit_turn + 1),
              (st, h.get("ctx"), n_before, len(h.get("messages") or []), hit_turn))
    finally:
        call("POST", "/api/auth/logout", {}, tok)
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner=USER, since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D136 对话记忆窗口：{PASS[0]} 通过 / {PASS[1]} 失败 ====")
    sys.stdout.flush()
    sys.exit(1 if PASS[1] else 0)


if __name__ == "__main__":
    main()
