# -*- coding: utf-8 -*-
"""D75 专项 E2E：代码体检三修复的回归。

① llm_client.stream_chat 状态码检查与降级——本地起一个恒回 401 的假端点，
   双候选链 [401假端点, 8081真引擎]：应出 switch 降级事件 + 真引擎正文；
   单候选 401：应抛 HTTPStatusError（修复前是"成功但零内容"静默返回）。
② bgtask.spawn 持引用——派发后集合非空、完成后自动清空（asyncio 仅持弱引用
   的 GC 陷阱，官方文档要求保存引用）。
③ auth 模块头（docstring 归位后模块文档非空——冒烟）。

进程内单测写法（同 d67 内核节），不依赖运行中的后端；8081 真引擎由
start-llm.ps1 常驻。账号：无（不触后端 API）。
"""
import asyncio
import os
import sys

os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, r"E:\hanhai\code\server")

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


async def _fake_401(reader, writer):
    """极简 HTTP 服务器：任何请求一律 401（密钥失效形态）。"""
    try:
        while True:
            line = await reader.readline()
            if not line or line in (b"\r\n", b"\n"):
                break
        writer.write(b"HTTP/1.1 401 Unauthorized\r\n"
                     b"Content-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
    finally:
        writer.close()


async def main():
    import httpx
    from hanhai_server import bgtask, auth
    from hanhai_server.llm_client import stream_chat

    # ---- ① stream_chat：401 状态码 → 降级 / 单候选报错 ----
    srv = await asyncio.start_server(_fake_401, "127.0.0.1", 18099)
    bad = ("fake401", "http://127.0.0.1:18099", "", {})
    good = ("qwen3-4b", "http://127.0.0.1:8081", "", {})
    try:
        events, txt, stats = [], "", {}
        async for kind, payload in stream_chat(
                [{"role": "user", "content": "用五个字回答：1+1=？"}],
                [bad, good], temperature=0.0, think=False, stats=stats):
            events.append(kind)
            if kind == "delta":
                txt += payload
        check("S1 401 端点自动降级到真引擎（出 switch + delta）",
              "switch" in events and txt.strip() != "" and stats.get("model") == "qwen3-4b",
              f"events={events[:4]}… model={stats.get('model')} len={len(txt)}")
        check("S2 降级提示不含在正文里", "[端点" not in txt)

        raised, msg = False, ""
        try:
            async for _ in stream_chat([{"role": "user", "content": "x"}], [bad],
                                       think=False):
                pass
        except httpx.HTTPStatusError as e:
            raised, msg = True, str(e)
        check("S3 单候选 401 → 显式抛 HTTPStatusError（修复前=零内容假成功）",
              raised and "401" in msg, msg[:60])

        # ---- ② bgtask 引用持有 ----
        probe = []

        async def _job():
            await asyncio.sleep(0.3)
            probe.append(True)

        t = bgtask.spawn(_job())
        held_at_start = t in bgtask._bg
        await t
        await asyncio.sleep(0.05)
        check("S4 spawn 持引用（集合非空→完成后自动清空）",
              held_at_start and t not in bgtask._bg and probe == [True])
    finally:
        srv.close()
        await srv.wait_closed()

    # ---- ③ auth 模块头冒烟 ----
    check("S5 auth 模块 docstring 归位", bool((auth.__doc__ or "").strip()))

    print(f"\n==== D75: {len(OK)} 通过, {len(FAIL)} 失败 ====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
