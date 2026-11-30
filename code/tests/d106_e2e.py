# -*- coding: utf-8 -*-
"""D106 · 文件全能插件 E2E：file_edit / file_convert（进程内直调 handler，d99 范式）。

覆盖：注册表登记、可见性过滤找文档、md 提取、docx 转换产物、file_edit 内嵌
LLM 改写链、错误路径（未知标题/缺参）。对话级自主调用（模型串工具链）已在
D106 轮浏览器/API 实测（convert 44s / 再创作 72s / 最小修改 79s 三形态），
本套件固化插件单元行为。
"""
import asyncio
import json
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
sys.path.insert(0, r"E:\hanhai\code\server")

PASS = [0, 0]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


async def main():
    from hanhai_server.db import async_session, User
    from hanhai_server.tools import REGISTRY, run_tool, openai_schemas
    import hanhai_server.tools.file_tools            # noqa: F401 注册副作用
    # 护栏（D100）：进程内直调 llm_client（file_edit 内嵌改写）必须先回读注册表
    from hanhai_server.routers.admin import load_llm_settings
    await load_llm_settings()

    # A 注册表：两插件在册且进 OpenAI 表（与执行器同源）
    check("A1 file_edit/file_convert 注册在册",
          "file_edit" in REGISTRY and "file_convert" in REGISTRY,
          sorted(REGISTRY))
    names = [t["function"]["name"] for t in openai_schemas()]
    check("A2 OpenAI tools 表同步含两插件",
          "file_edit" in names and "file_convert" in names, names)

    # 取 chateval 作为执行主体（可见性与审计口径一致）
    async with async_session() as s:
        from sqlalchemy import select
        u = (await s.execute(select(User).where(User.username == "chateval"))).scalar_one()
    ctx = SimpleNamespace(user=u)

    # B file_convert → md：提取全文（真数 450 在场）
    out = await run_tool("file_convert",
                         json.dumps({"doc_title": "差旅管理办法", "fmt": "md"}), ctx)
    ok = "450" in out["result"] and "error" not in out["result"]
    check("B1 转 md：全文提取含真数 450", ok, out["result"][:120])

    # C file_convert → docx：沙箱产物（带水印/审计链）
    out = await run_tool("file_convert",
                         json.dumps({"doc_title": "差旅管理办法", "fmt": "docx"}), ctx)
    art = out.get("artifact") or {}
    check("C1 转 docx：产物落地", bool(art.get("id")) and art.get("ext") == "docx", out)
    check("C2 转 docx：结果无错误", '"ok": true' in out["result"], out["result"][:120])

    # D file_edit：内嵌 LLM 最小修改链（500→600）
    out = await run_tool("file_edit", json.dumps({
        "doc_title": "差旅管理办法",
        "instruction": "把北京上海处级住宿标准 500 改成 600，其余一字不动",
        "fmt": "docx"}), ctx)
    art = out.get("artifact") or {}
    check("D1 编辑：修改稿产物落地", bool(art.get("id")) and "修改稿" in str(art.get("name", "")), out)
    check("D2 编辑：结果 ok 且带字数", '"ok": true' in out["result"] and "chars" in out["result"],
          out["result"][:120])

    # E 错误路径（回模型自纠的规范 error，不炸流）
    out = await run_tool("file_convert",
                         json.dumps({"doc_title": "不存在的量子物理论文", "fmt": "pdf"}), ctx)
    check("E1 未知标题：规范 error", "error" in out["result"], out["result"][:120])
    out = await run_tool("file_edit", json.dumps({"doc_title": "差旅管理办法"}), ctx)
    check("E2 缺 instruction：规范 error", "error" in out["result"], out["result"][:120])

    print(f"\n===== d106_e2e：{PASS[0]} 通过 / {PASS[1]} 失败 =====")
    sys.exit(1 if PASS[1] else 0)


asyncio.run(main())
