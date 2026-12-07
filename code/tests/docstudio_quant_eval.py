# -*- coding: utf-8 -*-
"""docstudio_quant.py 收下来的「源」离线过校验器：错误数 / 自动修 / 字数 / 章数 / 骨架命中。
输入目录：HANHAI_QUANT_OUT（与 docstudio_quant.py 同一个变量）。"""
import json
import os
import re
import sys
from pathlib import Path

BASE = Path(os.environ.get("HANHAI_QUANT_OUT", os.path.join(os.path.expanduser("~"), ".hanhai_quant"))).resolve()

from hanhai_server.docstudio import mdcheck  # noqa: E402
from hanhai_server.docstudio.prompts import skeletons  # noqa: E402


def _safe(name: str) -> Path:
    if not re.fullmatch(r"(?:sources/)?[A-Za-z0-9_.-]+", name):
        raise ValueError(f"文件名不合法：{name!r}")
    p = (BASE / name).resolve()
    if not str(p).startswith(str(BASE)):
        raise ValueError("路径越界")
    return p


def main() -> int:
    results = json.loads(_safe("results.json").read_text(encoding="utf-8"))
    for r in results:
        sp = r.get("source")
        if not sp:
            continue
        if not re.fullmatch(r"sources[/\\][A-Za-z0-9_.-]+", sp):
            raise ValueError(f"源路径不合法：{sp!r}")
        src = json.loads(_safe(sp.replace("\\", "/")).read_text(encoding="utf-8"))
        text = str(src.get("markdown") or "")
        if not text.strip():
            r.update({"err": -1, "auto": 0, "chars": 0, "chapters": 0, "skeleton": ""})
            continue
        ext = str(src.get("format") or "docx")
        res = mdcheck.check(text, ext)
        heads = mdcheck.outline(res.markdown, 2)
        chapters = [t for lv, t in heads if lv <= 2]
        kind = skeletons.match(text) or None
        secs = [s for s in (getattr(kind, "sections") or ()) if getattr(s, "required", True)]
        hit = None
        if secs:
            full = "".join(chapters) + " " + res.markdown[:4000]
            got = sum(1 for s in secs if any(k in full for k in getattr(s, "keys", ()) or (s.title,)))
            hit = got / len(secs) * 100
        r.update({"err": len(res.errors), "auto": len(res.warnings), "chars": len(res.markdown),
                  "chapters": len(chapters),
                  "skeleton": f"{getattr(kind, 'name', '')}:{round(hit) if hit is not None else '-'}",
                  "titles": chapters[:8]})
    _safe("results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in results:
        print(f"{r.get('model')} · {r.get('brief')} · {r.get('ext')}: {r.get('secs')}s · 校验错误 {r.get('err')} · "
              f"自动修 {r.get('auto')} · {r.get('chars')} 字 · {r.get('chapters')} 章 · 骨架 {r.get('skeleton')}"
              + (f" · 出错 {r.get('error')}" if r.get("error") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
