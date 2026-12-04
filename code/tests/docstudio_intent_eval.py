# -*- coding: utf-8 -*-
"""意图判定（D164 docstudio.intent）真实模型评测：把「要靠模型判」的说法发给真实模型，输出准确率与错判明细。

    cd E:\\hanhai\\code
    python -X utf8 tests/docstudio_intent_eval.py                          # 干跑（默认）：列出会发的条目与两种模型能不能调，不调模型
    set ALLOW_REAL=1 && python -X utf8 tests/docstudio_intent_eval.py      # 真调：glm-5.3-flash 与本地 qwen3-4b 各跑一遍（串行）
    python -X utf8 tests/docstudio_intent_eval.py --model local --show    # 只跑一种；--show 逐条带出模型原文

两张表：
- 回归表：tests/unit/test_docstudio_intent.py 里期望「靠模型判」(by=model) 与「该反问」(by=ask) 的条目；规则能判的条目
  本来就不调模型，不发。这张表是照着它调提示词与规则的，数字偏乐观。
- 盲测集：本文件里的 HELD_OUT（提示词与规则定稿之后才写的说法，不在回归表、也不在提示词例子里），用来估计泛化。

判定走产品同一个入口 intent.classify(text, prev=…, chain=…)：模型输出不合法 / 说了 ask / 与上下文矛盾 → 反问，不猜着做。
评分口径：反问与「与出稿无关」都是 action=none，都算「没猜着做」；判成文件操作的，动作、格式、模板（改内容时还有意见原文）
都要对才算对；被规则层直接判对的也算对。

模型经平台注册表取链（口径同 docgen/dryrun.py）：--registry-db 指向带注册表的 SQLite 库时，从它的 settings 表只读
llm_models_v2 / llm_base_url；没给、或里面没有要的模型，用内置的最小条目（只有端点地址与密钥变量名，端点地址不是密钥）。
密钥一律由 config 从环境变量 / .llm_keys 注入，本脚本不读、不打印任何密钥。
外联端点（GLM）受离线基线约束：HANHAI_ALLOW_EXTERNAL=1 才放行（本脚本不替你设）。

脚本启动时自己把 HANHAI_FORCE_SQLITE=1、HANHAI_ALLOW_DEV=1、HANHAI_DB_PATH=<临时库> 设好：评测本身不连库，但进程内导入
业务包必须带这三个变量，否则会绑到真实库。
调用量：串行；每种模型两张表合计不超过 --cap 次（默认 100，一次尝试算一次），到了就停并按已跑的条目出结果。
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent            # E:\hanhai\code
BUILTIN = {                                             # 内置的最小注册表条目：端点地址与密钥变量名都是公开约定，密钥本身只在环境变量里
    "glm": {"name": "glm-5.3-flash", "type": "chat", "enabled": True, "api_key_env": "ZHIPU_CODING_API_KEY",
            "base_url": os.environ.get("HANHAI_EVAL_GLM_BASE", "https://open.bigmodel.cn/api/coding/paas/v4")},
    "local": {"name": "qwen3-4b", "type": "chat", "enabled": True, "api_key_env": "",
              "base_url": os.environ.get("HANHAI_EVAL_LOCAL_BASE", "http://127.0.0.1:8081/v1")},
}
LABEL = {"glm": "glm-5.3-flash（经平台注册表取链）", "local": "qwen3-4b（本地 8081，OpenAI 兼容）"}
TYPES = ("model", "ask")                                 # 回归表里要发给模型的条目类型
# 盲测集 (这一句, 上一份产物, 期望动作, 期望格式, 期望模板)
HELD_OUT = [
    ("帮我把第三段的措辞改得委婉一些", "doc", "revise", "docx", ""),
    ("再写一份关于设备维护的", "none", "new", "", ""),
    ("标题换成《季度工作要点》", "ppt", "revise", "pptx", ""),
    ("有什么好看点的模板推荐", "ppt", "none", "", ""),
    ("把结论那部分展开说说", "doc", "revise", "docx", ""),
    ("这版先不要了", "ppt", "none", "", ""),
    ("第二页的字太多了，精简一下", "ppt", "revise", "pptx", ""),
    ("整体配色偏暗，亮一点", "ppt", "restyle", "pptx", ""),
    ("刚才那份 Word 我要打印，给我一份 PDF", "doc", "export", "pdf", ""),
    ("这个数据从哪来的", "doc", "none", "", ""),
    ("文件里再补充一段风险提示", "doc", "revise", "docx", ""),
    ("这页讲得太啰嗦", "ppt", "revise", "pptx", ""),
    ("模板有没有更简洁的", "ppt", "none", "", ""),
    ("帮我把这一段翻译成英文", "none", "none", "", ""),
    ("把第二章的标题改得更吸引人一点", "doc", "revise", "docx", ""),
    ("这个文件太长了，压缩到三页", "ppt", "revise", "pptx", ""),
    ("看看这份文件有什么问题", "doc", "none", "", ""),
]


class EvalCap(RuntimeError):
    """评测调用次数到了上限。"""


class Counter:
    """一种模型的调用计数、限次与模型原文留痕。"""

    def __init__(self, cap: int) -> None:
        self.cap, self.n, self.raw = cap, 0, []


def _isolate() -> None:
    """进程内导入业务包前的保险丝：只可能绑到临时 SQLite（评测本身不连库）。"""
    os.environ["HANHAI_FORCE_SQLITE"] = "1"
    os.environ["HANHAI_ALLOW_DEV"] = "1"
    os.environ["HANHAI_DB_PATH"] = os.path.join(tempfile.gettempdir(), "hanhai_intent_eval", "eval.sqlite3")


def _cases():
    """回归表所在的测试模块（tests 不是包，按文件路径加载；该模块自带 run_async，不依赖 conftest）。"""
    path = ROOT / "tests" / "unit" / "test_docstudio_intent.py"
    spec = importlib.util.spec_from_file_location("docstudio_intent_cases", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tables(mod) -> dict[str, list[dict]]:
    blind = [{"text": t, "prev": p, "action": a, "fmt": f, "tpl": tp, "by": "model", "fb": None, "explicit": None}
             for t, p, a, f, tp in HELD_OUT]
    return {"回归表（发给模型的部分）": [c for c in mod.REGRESSION if c["by"] in TYPES], "盲测集": blind}


def _registry_from_db(path: Path) -> tuple[list[dict], str]:
    """从带注册表的 SQLite 库只读取 llm_models_v2 / llm_base_url（口径同 docgen/dryrun.py；只读打开、参数绑定）。"""
    try:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            rows = dict(con.execute("SELECT key, value FROM settings WHERE key IN (?, ?)",
                                    ("llm_models_v2", "llm_base_url")).fetchall())
        finally:
            con.close()
    except sqlite3.Error as e:
        sys.exit(f"读注册表失败（{type(e).__name__}）：{path}")
    try:
        entries = [e for e in json.loads(rows.get("llm_models_v2") or "[]") if isinstance(e, dict) and e.get("name")]
    except ValueError:
        entries = []
    return entries, str(rows.get("llm_base_url") or "")


def _setup(kind: str, registry_db: Path | None) -> tuple[list[tuple], dict]:
    """取链：有注册表库就按库里的条目（含 fallback），否则用内置条目。返回 (链, 用的条目)。"""
    from hanhai_server import config as cfg
    import hanhai_server.llm_client as llm
    entries, base = _registry_from_db(registry_db) if registry_db else ([], "")
    if base:
        cfg.LLM_BASE_URL = base
    want = BUILTIN[kind]["name"]
    if not any(e.get("name") == want and e.get("type") == "chat" for e in entries):
        entries = entries + [dict(BUILTIN[kind])]
    cfg.LLM_MODEL_ENTRIES = entries
    cfg.sync_llm_models_from_entries()
    chain = llm.build_chain(want, "")                      # 条目 → fallback → 默认；离线被阻断或没配端点的进不了链
    return chain, dict(cfg.model_entry(want) or BUILTIN[kind])


def _describe(kind: str, chain: list[tuple], entry: dict) -> list[str]:
    """这种模型现在能不能调。只出现布尔与主机名，不出现密钥。"""
    from hanhai_server import config as cfg
    base = entry.get("base_url") or ""
    host = base.split("/", 3)[2] if base.startswith(("http://", "https://")) else (base or "（未配）")
    kenv = entry.get("api_key_env") or ""
    key_ok = bool((os.environ.get(kenv) if kenv and cfg.api_key_env_ok(kenv) else "") or cfg.LLM_API_KEY)
    lines = [f"  {LABEL[kind]}：端点 {host} · 密钥{'已配置' if key_ok else '未配置'}"]
    if cfg.model_blocked_offline(entry):
        lines.append("  离线基线阻断了这个外联端点：要真调请在命令前加 HANHAI_ALLOW_EXTERNAL=1")
    elif not chain:
        lines.append("  没有可调的链（端点未配置或密钥未配置）")
    else:
        lines.append("  链：" + " → ".join(str(c[0]) for c in chain))
    return lines


def _score(case: dict, got: dict) -> bool:
    """一条判得对不对。反问、「与出稿无关」、「只要文字」都是不出文件、不动上一份，都算「没猜着做」；判成文件操作的，
    动作、格式、模板（改内容时还有意见原文）都要对才算对。"""
    if got["action"] in ("none", "text_only"):
        return case["action"] == "none"
    if case["action"] == "none":
        return False
    return (got["action"] == case["action"] and got["format"] == case["fmt"] and got["template"] == case["tpl"]
            and (case["action"] != "revise" or got["feedback"] == (case["fb"] if case["fb"] is not None else case["text"])))


async def _run_table(chain: list[tuple], mod, cases: list[dict], box: Counter, limit: int) -> dict:
    """在一种模型上把一张表的条目串行跑一遍。返回逐条结果。"""
    from hanhai_server import llm_client as llm
    from hanhai_server.docstudio import intent
    real = llm.complete

    async def counted(messages, chain_, **kw):             # 评测专用外壳：计数、限次、留下模型原文（给 --show 与错判明细用）
        if box.n >= box.cap:
            raise EvalCap("评测调用次数到了上限")
        box.n += 1
        out = await real(messages, chain_, **kw)
        box.raw.append(" ".join((out or "").split())[:160])
        return out

    llm.complete = counted
    rows: list[dict] = []
    stopped = ""
    t0 = time.monotonic()
    try:
        for case in (cases[:limit] if limit else cases):
            box.raw = []
            meta: dict = {}
            before = box.n
            try:
                res = await intent.classify(case["text"], prev=mod.PREV.get(case["prev"]), chain=chain, explicit=case["explicit"])
                got, meta = res.to_dict(), dict(res.meta)
            except EvalCap:
                stopped = "调用次数到了上限，后面的条目没有跑"
                break
            rows.append({"ok": _score(case, got), "text": case["text"], "prev": case["prev"], "want": case, "got": got,
                         "by": got["by"], "calls": box.n - before, "error": str(meta.get("error") or ""), "raw": list(box.raw)})
    finally:
        llm.complete = real
    return {"rows": rows, "seconds": round(time.monotonic() - t0, 1), "stopped": stopped}


def _brief(got: dict) -> str:
    return f"{got['by']}/{got['action']}/{got['format']}/{got['template']}"


def _report(name: str, s: dict, show: bool) -> dict:
    def pct(a: int, b: int) -> str:
        return f"{a}/{b}" + (f"（{100 * a / b:.0f}%）" if b else "")
    rows = s["rows"]
    ok = sum(r["ok"] for r in rows)
    by = {k: [r for r in rows if r["by"] == k] for k in ("rule", "model", "ask")}
    print(f"\n----- {name}：条目 {len(rows)} · 判对 {pct(ok, len(rows))} · 用时 {s['seconds']} 秒" + (f" · {s['stopped']}" if s["stopped"] else ""))
    print(f"  规则直接判 {len(by['rule'])} 条（对 {sum(r['ok'] for r in by['rule'])}）· 模型判 {len(by['model'])} 条"
          f"（对 {sum(r['ok'] for r in by['model'])}，判错 {sum(1 for r in by['model'] if not r['ok'])}）· 反问 {len(by['ask'])} 条"
          f"（该反问的 {sum(1 for r in by['ask'] if r['want']['by'] == 'ask')} 条里出现 {sum(1 for r in by['ask'] if r['want']['by'] == 'ask')}"
          f" 条；不该猜而没猜 {sum(1 for r in by['ask'] if r['want']['by'] != 'ask' and r['want']['action'] == 'none')} 条）")
    wrong = [r for r in rows if not r["ok"]]
    print(f"  猜着做了（判成文件操作而期望不是）：{sum(1 for r in wrong if r['got']['action'] != 'none')} 条；"
          f"文件操作判错（动作 / 格式 / 模板不对）：{sum(1 for r in wrong if r['got']['action'] != 'none' and r['want']['action'] != 'none')} 条；"
          f"该出文件却没出（反问或判成无关）：{sum(1 for r in wrong if r['got']['action'] == 'none' and r['want']['action'] != 'none')} 条"
          + (f"；模型不可用 {sum(1 for r in rows if r['error'])} 条" if any(r["error"] for r in rows) else ""))
    if show:
        for r in rows:
            print(f"  [{'对' if r['ok'] else '错'}] {r['text']}（上一份：{r['prev']}）→ {_brief(r['got'])}"
                  f" · 调用 {r['calls']} · 模型原文：{' ‖ '.join(r['raw']) or '—'}")
    if wrong:
        print("  错判明细：")
        for r in wrong:
            w = r["want"]
            print(f"    {r['text']}（上一份：{r['prev']}）期望 {w['action']}/{w['fmt']}/{w['tpl']} → 实际 {_brief(r['got'])}"
                  + (f"（{r['error']}）" if r["error"] else "") + f" · 模型原文：{' ‖ '.join(r['raw'])[:200] or '—'}")
    return {"entries": len(rows), "ok": ok, "rule": len(by["rule"]), "model": len(by["model"]),
            "model_ok": sum(r["ok"] for r in by["model"]), "ask": len(by["ask"]),
            "guessed": sum(1 for r in wrong if r["got"]["action"] != "none"),
            "missed": sum(1 for r in wrong if r["got"]["action"] == "none" and r["want"]["action"] != "none"),
            "unavailable": sum(1 for r in rows if r["error"]), "stopped": s["stopped"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser("docstudio_intent_eval", description="意图判定真实模型评测（默认干跑；ALLOW_REAL=1 才真调模型）")
    ap.add_argument("--model", default="both", choices=("both", "glm", "local"), help="跑哪种模型（默认两种都跑）")
    ap.add_argument("--cap", type=int, default=100, help="每种模型两张表合计最多调几次（默认 100）")
    ap.add_argument("--limit", type=int, default=0, help="每张表只跑前 N 条（冒烟用）")
    ap.add_argument("--table", default="both", choices=("both", "regression", "blind"), help="跑哪张表")
    ap.add_argument("--show", action="store_true", help="逐条打印判定结果与模型原文")
    ap.add_argument("--registry-db", default="", help="带模型注册表的 SQLite 库（只读 settings 表）；不给用内置条目")
    args = ap.parse_args(argv)
    _isolate()
    sys.path.insert(0, str(ROOT / "server"))
    mod = _cases()
    tables = _tables(mod)
    if args.table != "both":
        tables = {k: v for k, v in tables.items() if (k == "盲测集") == (args.table == "blind")}
    kinds = ["glm", "local"] if args.model == "both" else [args.model]
    n_all, n_todo = len(mod.REGRESSION), len(tables.get("回归表（发给模型的部分）", []))
    print(f"回归表 {n_all} 条：规则可判 {n_all - n_todo} 条（不发给模型），发给模型 {n_todo} 条；盲测集 {len(tables.get('盲测集', []))} 条")
    registry = Path(args.registry_db) if args.registry_db else None
    chains = {kind: _setup(kind, registry) for kind in kinds}
    for kind in kinds:
        for ln in _describe(kind, *chains[kind]):
            print(ln)
    if os.environ.get("ALLOW_REAL") != "1":
        for name, cases in tables.items():
            print(f"  [{name}]")
            for c in (cases[:args.limit] if args.limit else cases):
                print(f"    {c['text']}（上一份：{c['prev']}）→ 期望 {c['action']}/{c['fmt']}/{c['tpl']}")
        print("\n干跑：没有调用模型。要真调请在命令前加 ALLOW_REAL=1（外联的 GLM 还要 HANHAI_ALLOW_EXTERNAL=1）。")
        return 0
    summary = []
    for kind in kinds:
        chain, _ = chains[kind]
        if not chain:
            print(f"\n===== {LABEL[kind]}：没有可调的链，跳过 =====")
            continue
        box = Counter(max(1, args.cap))
        print(f"\n===== {LABEL[kind]} =====")
        one = {"model": kind, "calls": 0, "ok": 0, "entries": 0, "guessed": 0, "missed": 0, "tables": {}}
        for name, cases in tables.items():
            s = asyncio.run(_run_table(chain, mod, cases, box, max(0, args.limit)))
            r = _report(name, s, args.show)
            one["tables"][name] = r
            one["calls"] += sum(x["calls"] for x in s["rows"])
            one["ok"] += r["ok"]
            one["entries"] += r["entries"]
            one["guessed"] += r["guessed"]
            one["missed"] += r["missed"]
            if "回归表" in name and not s["stopped"]:
                one["regression_table_accuracy"] = round((n_all - n_todo + r["ok"]) / n_all, 3)     # 规则可判的按单测全对计
            if s["stopped"]:
                break
        summary.append(one)
    if summary:
        print("\n汇总（写进报告用）：" + json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
