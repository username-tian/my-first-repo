# -*- coding: utf-8 -*-
"""对话质量评测（D67 起收编进 evalharness——promptfoo/inspect 模式的统一评测注册表）。

本文件保留为薄壳：CLI 契约不变（--tag/--model），执行与落盘走 evalharness
（用例定义/评分器/趋势 JSONL 都在那里维护，别再往这里加断言）。
历史轮次（r1/r2/r2b/patrol，2026-11-14）的全文数据在 out/chat_eval_<tag>.json。
"""
import argparse

from evalharness import run


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True, help="轮次标签，如 r1/r2/r3")
    ap.add_argument("--model", default="qwen3-4b")
    a = ap.parse_args()
    return run(a.tag, a.model, "quality")


if __name__ == "__main__":
    raise SystemExit(main())
