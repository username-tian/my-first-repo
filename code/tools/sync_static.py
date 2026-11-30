# -*- coding: utf-8 -*-
"""前端构建产物同步（D117 覆盖不删除策略的可执行化；D120 补写）。

用法：python tools/sync_static.py  （在 code/ 下运行；portal/dist 必须已构建）

策略（D117）：把 portal/dist 拷入 server/hanhai_server 同级的 static/，
**不删除旧文件**——文件名带内容 hash，旧 index.html 引用的旧 chunk 必须留任，
重建/重启过渡期零 404。HTML 走 no-cache，新 index.html 覆盖即达。

D120 教训：手工 rmtree+copytree 会把旧 chunk 清光，重建间隙内已缓存页面 404
（本工具存在的原因——别再用 rm -rf 同步）。
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "portal" / "dist"
DST = ROOT / "server" / "static"


def main() -> int:
    if not SRC.is_dir() or not (SRC / "index.html").is_file():
        print("portal/dist 不存在或未构建——先 npm run build（或 node 侧 vite.build）")
        return 1
    DST.mkdir(parents=True, exist_ok=True)
    copied = 0
    for p in sorted(SRC.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(SRC)
        target = DST / rel
        # 同名同内容跳过；同名异内容（index.html、不带 hash 的文件）覆盖
        if target.is_file() and target.read_bytes() == p.read_bytes():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
        copied += 1
    print(f"同步完成：{copied} 个文件写入 {DST}（旧 hash 资源保留，D117 覆盖不删除）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
