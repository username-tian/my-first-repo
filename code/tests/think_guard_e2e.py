# -*- coding: utf-8 -*-
"""D124 过度思考防线 E2E（进程内，不依赖后端进程；HANHAI_ALLOW_DEV=1 与 d75 范式同）。

防线分层：
① 预防——think=False 且本地端点 → chat_template_kwargs.enable_thinking=false
   （Qwen3 模板开关；"thinking" 字段是 GLM 方言 llama.cpp 不认）；
② 净化——strip_think 剥 <think> 块；未闭合（思考吞光预算）判空答交调用方兜底；
③ 预算——max_tokens 上限 + 调用方重试/正则兜底（research/bid 已具备，本套件不重测）；
④ 观测——思考字数入 stats。
运行：python -X utf8 think_guard_e2e.py
"""
import os
import sys

os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

OK, FAIL = [], []


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("  <<< " + str(extra)[:240] if not cond else ""))


def main():
    import asyncio
    from hanhai_server import llm_client as L
    from hanhai_server import config as cfg

    # ===== ② strip_think 纯函数 =====
    c, n = L.strip_think("<think>先想 100 字</think>答案是 42")
    check("P1 剥完整思考块", c == "答案是 42" and n > 0, (c, n))
    c, n = L.strip_think("<think>A</think>前文<think>B</think>后文")
    check("P2 多个思考块全剥", c == "前文后文", c)
    c, n = L.strip_think("<think>想了很多但预算耗尽没写出答案")
    check("P3 未闭合思考＝空答（调用方重试/兜底接管）", c == "" and n > 0, (c, n))
    c, n = L.strip_think('{"ok": 1, "note": "无思考标签"}')
    check("P4 干净文本原样透传", c == '{"ok": 1, "note": "无思考标签"}' and n == 0, (c, n))
    c, n = L.strip_think("<think>模型自言自语 {\"a\":1}</think>\n[{\"no\":1,\"status\":\"完成\"}]")
    check("P5 思考块内的花括号不污染 JSON（剥块后可解析）",
          c.startswith("[{") and c.endswith("}]"), c)

    # ===== ① _payload 模板开关矩阵（签名：(name, entry, messages, *, base, ...)） =====
    LOCAL = dict(base="http://127.0.0.1:8081/v1", stream=False, temperature=0.2)
    p1 = L._payload("m", {"tier": "strong"}, [], **LOCAL, think=False, max_tokens=None)
    check("K1 本地+think=False → 带 enable_thinking=false",
          p1.get("chat_template_kwargs", {}).get("enable_thinking") is False, p1.get("chat_template_kwargs"))
    p2 = L._payload("m", {"tier": "strong"}, [], **LOCAL, think=True, max_tokens=None)
    check("K2 本地+think=True → 不带模板开关（chat 思考是特性，不误伤）",
          "chat_template_kwargs" not in p2, p2.get("chat_template_kwargs"))
    p3 = L._payload("glm-x", {}, [], base="https://api.example.com/v1", stream=False,
                    temperature=0.2, think=False, max_tokens=None)
    check("K3 外联+think=False → 不带模板开关（GLM 走 thinking 方言）",
          "chat_template_kwargs" not in p3 and p3["thinking"]["type"] == "disabled", p3)

    # ===== ③ 真引擎实证：8081 接受模板开关且正常作答 =====
    async def live():
        from hanhai_server.routers.admin import load_llm_settings
        await load_llm_settings()
        chain = L.build_chain("qwen3-4b")
        assert chain, "8081 未注册/不可达"
        stats = {}
        out = await L.complete([{"role": "user", "content": "只输出 JSON：{\"ok\":1}"}], chain,
                               temperature=0.0, think=False, max_tokens=200, stats=stats)
        return out, stats

    try:
        out, stats = asyncio.run(live())
        check("L1 本地真调用（带模板开关）正常返回且无思考标签",
              bool(out.strip()) and "<think>" not in out, (out[:80], stats))
    except Exception as e:
        check("L1 本地真调用（带模板开关）正常返回且无思考标签", False, repr(e)[:200])

    print(f"\n==== D124 think-guard: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        sys.exit(1)


if __name__ == "__main__":
    main()
