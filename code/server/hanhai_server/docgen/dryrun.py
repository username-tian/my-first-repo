# -*- coding: utf-8 -*-
"""命令行在进程内跑整条出稿流水线并落盘（验收 / 排障用，不进服务路径）。

    cd E:\\hanhai\\code\\server
    HANHAI_FORCE_SQLITE=1 HANHAI_ALLOW_DEV=1 HANHAI_DB_PATH=<隔离库> HANHAI_ALLOW_EXTERNAL=1 \\
        python -X utf8 -m hanhai_server.docgen.dryrun "<提示词>" --out <输出.json> \\
        [--kind pptx|docx|pdf|xlsx] [--complex glm-5.4] [--fast glm-5.3-flash] [--pages 16]

- 必须带 HANHAI_FORCE_SQLITE=1 + HANHAI_ALLOW_DEV=1：dryrun 在进程内导入业务包，不带的话会绑到真实库。
- 模型注册表从 HANHAI_DB_PATH 指的那个库的 Settings 表恢复（口径同 routers.admin.load_llm_settings）；
  密钥由 config 自己从环境变量 / .llm_keys 读，本脚本不读不打印。
- 外联模型（GLM）受离线基线约束：端点被阻断时需要 HANHAI_ALLOW_EXTERNAL=1（隔离实例的启动脚本都带着）。
- --out 写成稿规格 JSON（可直接喂版式引擎）；同名 .report.json 记 stats / issues / 审校、提示词与规划。
  不给 --out 时落到系统临时目录下的 hanhai_docgen_dryrun/（不往仓库里写东西）。
- --kind（D159 三）：pptx 演示（默认）/ docx Word / pdf / xlsx Excel——走 pipeline.build 对应的那条线；
  --previous + --feedback 按意见重出（文档沿用 keep 指到的整节、表格沿用整张表）；--pages 只对演示有意义。
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
import tempfile
import time

DEFAULT_USER = "d146tmp"


def _guard() -> None:
    if os.environ.get("HANHAI_FORCE_SQLITE") != "1" or os.environ.get("HANHAI_ALLOW_DEV") != "1":
        sys.exit("拒绝运行：dryrun 会在进程内导入业务包，必须带 HANHAI_FORCE_SQLITE=1 HANHAI_ALLOW_DEV=1，"
                 "并用 HANHAI_DB_PATH 指向隔离库（否则会绑到真实库）。")


async def _load_registry(username: str) -> list[str]:
    """从库里的 Settings 恢复模型注册表（与 routers.admin.load_llm_settings 同口径；不 import 路由包）。
    返回该账号可用的对话模型名。"""
    from sqlalchemy import select

    from hanhai_server import config as cfg
    from hanhai_server.db import Setting, async_session
    async with async_session() as s:
        rows = (await s.execute(select(Setting))).scalars().all()
    stored = {r.key: r.value for r in rows}
    if stored.get("llm_base_url"):
        cfg.LLM_BASE_URL = stored["llm_base_url"]
    entries = []
    if stored.get("llm_models_v2"):
        try:
            entries = [e for e in json.loads(stored["llm_models_v2"]) if isinstance(e, dict) and e.get("name")]
        except ValueError:
            entries = []
    cfg.LLM_MODEL_ENTRIES = entries
    cfg.sync_llm_models_from_entries()
    return cfg.user_model_names(username, "chat")


def _read_file(path: str, kind: str):
    """--kb / --previous 读 JSON；--attach / --brief-file 读文本。"""
    with open(path, encoding="utf-8") as f:
        return json.load(f) if kind == "json" else f.read()


def _count(issues: list, prefix: str) -> int:
    return sum(1 for s in issues if str(s).startswith(prefix))


def _headline(res) -> str:
    """成稿一行：按审校报告的类型（演示 / 文档 / 表格）各报各的数字。"""
    rep = res.review
    if hasattr(rep, "content_pages"):        # 演示 ReviewReport
        return (f"页数 {rep.pages}（内容页 {rep.content_pages} / {rep.chapters} 章）· 版式 {rep.layout_kinds} 种 · "
                f"内容页均字数 {rep.avg_chars:g}（最薄 {rep.min_chars}）· 空 notes {len(rep.empty_notes)} 页")
    if hasattr(rep, "part_chars"):           # 文档 DocReview
        lv = rep.levels
        return (f"一级标题 {rep.sections} 个（全文标题 {rep.headings} 个：二级 {lv.get(2, 0)} / 三级 {lv.get(3, 0)}）· "
                f"正文 {rep.words} 字 · 表格 {rep.tables} 张 · 提示框 {rep.callouts} 个 · 指标卡 {rep.kpis} 组 · "
                f"待填 {rep.todo_count} 条")
    return (f"工作表 {rep.sheets} 张 · 数据 {rep.rows} 行 × {rep.columns} 列 · 公式 {rep.formulas} 个 · "
            f"图表 {rep.charts} 张 · 合计行 {rep.totals_rows} 行 · 待填 {rep.todo_count} 条")


def _breakdown(res) -> list[str]:
    """逐章 / 逐部分 / 逐表的明细行（三条线在 stats 里各记各的）。"""
    st, rows = res.stats, []
    for ch in st.get("chapters") or []:
        flags = (" · 修复过" if ch.get("repair") else "") + (f" · 降级 {ch['downgraded']} 页" if ch.get("downgraded") else "")
        rows.append(f"   第{ch['chapter']}章 {ch['title']}：{ch['pages']} 页（写 {ch['written']} / 沿用 {ch['kept']}）{flags}"
                    f" · 各页字数 {ch['chars']}")
    for p in st.get("parts") or []:
        rows.append(f"   第{p['index']}部分 {p['heading']}：目标 {p['target']} 字 · 实写 {p['chars']} 字 · {p['sections']} 个标题"
                    + (" · 修复过" if p.get("repair") else "") + (" · 沿用上一版" if p.get("kept") else ""))
    for s in st.get("sheets") or []:
        rows.append(f"   第{s['index']}张表 {s['name']}：{s['rows']} 行 · 待填 {s['todo']} 条"
                    + (" · 修复过" if s.get("repair") else "") + (" · 沿用上一版" if s.get("kept") else ""))
    return rows


def _print_report(res, out_path: str, wall: float) -> None:
    st, rep = res.stats, res.review
    print("\n== 结果 ==")
    print(f"规格：{out_path}")
    print(f"报告：{out_path}.report.json")
    print(f"模型：规划 / 审校 {st['models'].get('complex') or '-'} · 撰写 {st['models'].get('fast') or '-'}")
    print(_headline(res))
    plan_s, write_s = st["stages"]["plan"]["seconds"], st["stages"]["write"]["seconds"]
    print(f"耗时：规划 {plan_s}s + 撰写 {write_s}s = {st['stages']['plan+write']['seconds']}s（验收线 ≤180s）· "
          f"全程 {st['total_seconds']}s（墙钟 {wall:.1f}s）")
    print(f"issue：共 {len(res.issues)} 条（已自动修 {_count(res.issues, '已自动修：')}，"
          f"需回炉 {_count(res.issues, '需回炉：')}）")
    print("验收提示：")
    for line in rep.score_hints:
        print("  ", line)
    print(f"passed={rep.passed}")
    print("各阶段：")
    for name, s in st["stages"].items():
        extra = f" · 并发峰值 {s['max_concurrency']}" if s.get("max_concurrency") else ""
        tok = f" · {s['prompt_tokens']}+{s['completion_tokens']} tok" if "prompt_tokens" in s else ""
        calls = f" · {s['calls']} 次调用" if s.get("calls") else ""
        print(f"   {name:<11} {s['seconds']:>7}s{extra}{tok}{calls}")
    print("逐次调用：")
    for c in st["calls"]:
        est = "（估）" if c.get("completion_tokens_est") else ""
        print(f"   {c['stage']:<12} {c['model']:<16} {c['seconds']:>7.2f}s · 提示 {c.get('prompt_chars', 0)} 字 · "
              f"{c['prompt_tokens']}+{c['completion_tokens']}{est} tok · {c['attempts']} 次端点 · {c['finish'] or '-'}"
              + (f" · 失败：{c['error']}" if c.get("error") else ""))
    if st.get("events"):
        print("事件：")
        for e in st["events"]:
            print("   ", e)
    for row in _breakdown(res):
        print(row)
    if res.issues:
        print(f"issue 明细（共 {len(res.issues)} 条，最多列 60 条）：")
        for s in res.issues[:60]:
            print("   ", s)


def _dump(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser("dryrun", description="在进程内跑整条出稿流水线并落盘（验收 / 排障）")
    ap.add_argument("brief", nargs="?", help="用户的需求原话")
    ap.add_argument("--brief-file", default="", help="需求写在文件里时给路径（UTF-8 文本）")
    ap.add_argument("--out", default="", help="成稿规格 JSON 的输出路径")
    ap.add_argument("--complex", default="", help="规划 / 审校用的模型（默认取系统设置，再退账号默认）")
    ap.add_argument("--fast", default="", help="按章撰写用的模型（默认取系统设置，再退注册表首项）")
    ap.add_argument("--pages", type=int, default=0, help="用户点名的页数（只对演示有意义）")
    ap.add_argument("--kind", default="pptx", choices=("pptx", "docx", "pdf", "xlsx"),
                    help="产物类型（D159 三）：pptx 演示 / docx Word / pdf / xlsx Excel，默认 pptx")
    ap.add_argument("--user", default=DEFAULT_USER, help="按哪个账号的名单选模型（默认 d146tmp）")
    ap.add_argument("--kb", default="", help="检索片段 JSON：[{doc_title, page_no, content}…] 或 retrieve() 的返回")
    ap.add_argument("--attach", default="", help="附件文字（UTF-8 文本文件）")
    ap.add_argument("--previous", default="", help="上一版规格 JSON（按意见重出时与 --feedback 一起给）")
    ap.add_argument("--feedback", default="", help="用户这一轮的意见")
    args = ap.parse_args(argv)
    _guard()
    brief = (_read_file(args.brief_file, "text") if args.brief_file else (args.brief or "")).strip()
    if not brief:
        ap.error("要给出需求原话（位置参数，或 --brief-file）")
    try:
        kb = _read_file(args.kb, "json") if args.kb else None
        attach = _read_file(args.attach, "text") if args.attach else None
        previous = _read_file(args.previous, "json") if args.previous else None
    except (OSError, ValueError) as e:
        sys.exit(f"读输入文件失败：{e}")

    from hanhai_server import config as cfg
    os.environ.setdefault("HANHAI_DOCGEN_KEEP_TEXT", "1")      # 排障：模型原文留在报告的 stats.calls[].text（要在导入流水线前置）
    from hanhai_server.docgen import pipeline as dg
    user = args.user or DEFAULT_USER
    names = asyncio.run(_load_registry(user))
    print(f"[dryrun] 库：{cfg.DB_PATH}")
    print(f"[dryrun] {user} 可用的对话模型：{'、'.join(names) or '（无）'}")
    want = {r: v for r, v in (("complex", args.complex), ("fast", args.fast)) if v}
    problems = [f"{role}={name} 不在该账号可用的对话模型里" for role, name in want.items() if name not in names]
    if problems:
        blocked = any(cfg.model_blocked_offline(e) for e in cfg.LLM_MODEL_ENTRIES if e.get("type") == "chat")
        hint = ("；注册表里的对话模型是外联端点，被离线基线阻断——本机验收请在命令前加 HANHAI_ALLOW_EXTERNAL=1"
                if blocked and not cfg.ALLOW_EXTERNAL else "")
        sys.exit("拒绝运行：" + "；".join(problems) + hint)

    out = args.out or os.path.join(tempfile.gettempdir(), "hanhai_docgen_dryrun",
                                   f"{args.kind}_{dt.datetime.now():%Y%m%d_%H%M%S}.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    t0 = time.monotonic()

    def _progress(text: str) -> None:
        print(f"[{time.monotonic() - t0:7.1f}s] {text}", flush=True)

    print(f"[dryrun] 类型 {args.kind} · 需求 {len(brief)} 字 · 规划模型 {want.get('complex') or '（设置 / 默认）'} · "
          f"撰写模型 {want.get('fast') or '（设置 / 默认）'} · 页数 {args.pages or '（不点名）'}")
    ctx = {"kb_extras": kb, "attach_text": attach, "previous": previous,
           "feedback": (args.feedback.strip() or None) if previous else None}
    if args.kind == "pptx" and args.pages > 0:
        ctx["pages_hint"] = args.pages
    try:
        res = asyncio.run(dg.build(brief, kind=args.kind, username=user, pinned="", progress=_progress,
                                   cancel=None, models_override=want, **ctx))
    except KeyboardInterrupt:
        print("\n已中断")
        return 130
    except dg.DocgenError as e:
        print(f"\n失败：{e}")
        _dump(out + ".report.json", {"brief": brief, "kind": args.kind, "error": str(e), "stats": e.stats, "spec_path": None})
        print(f"报告：{out}.report.json")
        return 1
    wall = time.monotonic() - t0
    _dump(out, res.spec)
    _dump(out + ".report.json", {
        "brief": brief, "kind": args.kind,
        "args": {"complex": args.complex, "fast": args.fast, "pages": args.pages,
                                 "kb": bool(kb), "attach": bool(attach), "previous": bool(previous)},
        "spec_path": out, "passed": res.review.passed, "wall_seconds": round(wall, 2),
        "stats": res.stats, "issues": res.issues, "review": res.review.as_dict(), "plan": res.plan})
    _print_report(res, out, wall)
    return 0


if __name__ == "__main__":
    sys.exit(main())
