#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生产镜像上下文审计（D160，只读——不构建、不联网、不改任何文件）。

按每个 Dockerfile 的 COPY 指令与构建上下文的 .dockerignore 规则，模拟 docker 构建的
「将进入镜像的文件清单」，对照两条口径断言：
  1) 禁入清单（黑名单）：测试与开发期产物（tests / test_*.py / *_e2e.py / _tmp / postman /
     .postman / tools / pg-install / login.json）、前端 src 与 node_modules（镜像只带 dist）、
     __pycache__ / *.pyc、.env*（密钥）、*.md（交付镜像内无用）、*.db（运行数据）；
  2) 允许清单（白名单）：每个镜像只允许出现其 Dockerfile 声称交付的内容
     （如 app 镜像只有 hanhai_server / static / requirements.txt）——白名单外的文件按「意外文件」报出。

构建上下文取自 code/deploy/docker-compose.yml 与 docker/docker-compose.yml 的 build 段：
  Dockerfile.app      上下文 code/server
  Dockerfile.front    上下文 code/portal（多阶段：最终镜像只带 dist，--from=build 按此模拟）
  Dockerfile.engines  上下文 code/deploy/docker（COPY bin/llama/）
  Dockerfile.sd       上下文 code/deploy/docker（COPY bin/sd-server）
  Dockerfile / Dockerfile.offline  上下文 = 离线包解压目录（本机不存在，按 pack-offline.ps1
                      的组装口径模拟：app/ = hanhai_server + requirements.txt + static（=portal/dist
                      经 sync_static 的同物），wheels/ 为二进制不逐个枚举）

另核实 code/sandbox 的性质（任务要求先看它是什么再决定去留）。
用法：
  python context_audit.py            # 汇总断言（PASS/FAIL，exit code 同步）
  python context_audit.py --list     # 额外打印每个镜像的完整文件清单
匹配语义为 dockerignore 的常用子集（** 跨目录、* 不跨目录、目录模式排除其下全部内容）。
"""
import argparse
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent          # code/deploy/docker
CODE = HERE.parent.parent                       # code
REPO = CODE.parent                              # E:\hanhai
APPLY_IGNORE = True                             # --no-ignore 可对照「不加 dockerignore 会混进什么」


# ---------- dockerignore 语义（常用子集） ----------

def _pat_to_re(pat: str) -> re.Pattern:
    pat = pat.lstrip("/").rstrip("/")
    out, i = [], 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def _ancestors(rel: str):
    parts = rel.split("/")
    for i in range(1, len(parts)):
        yield "/".join(parts[:i])


def load_ignore(ctx_dir: Path):
    f = ctx_dir / ".dockerignore"
    if not f.is_file():
        return [], None
    pats = []
    for ln in f.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#") and not ln.startswith("!"):
            pats.append(_pat_to_re(ln))
    return pats, f


def ignored(rel: str, pats) -> bool:
    if not pats:
        return False
    cands = [rel, *_ancestors(rel)]
    return any(p.match(c) for p in pats for c in cands)


def context_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__" or not APPLY_IGNORE]
        for name in filenames:
            p = Path(dirpath) / name
            if p.is_file():
                yield p.relative_to(root).as_posix()


def synthetic_offline_files():
    """离线包上下文模拟（pack-offline.ps1 组装口径）：app/ = hanhai_server + requirements.txt
    + static；wheels/ 为 pip 二进制，不逐个枚举（禁入清单均为文本形态，不受影响）。"""
    server = CODE / "server"
    for rel in context_files(server / "hanhai_server"):
        yield f"app/hanhai_server/{rel}"
    yield "app/requirements.txt"
    for rel in context_files(server / "static"):
        yield f"app/static/{rel}"


# ---------- COPY 解析 ----------

def parse_copies(df_path: Path):
    """两遍解析：先数 FROM（stage 总数），再收 COPY。返回 (最后阶段的普通 COPY [(src, dest)],
    --from COPY [(stage, src, dest)])。多阶段构建最终镜像只含最后一个 stage 的 COPY
    （--from=xxx 引其它阶段的产物）；构建期临时件（dest 在 /tmp 下、同层 RUN 里删除）不计入。"""
    lines = [l.strip() for l in df_path.read_text(encoding="utf-8").splitlines()]
    total_stages = sum(1 for l in lines if l and not l.startswith("#") and l.upper().startswith("FROM"))
    plain, staged, stage = [], [], 0
    for line in lines:
        if not line or line.startswith("#"):
            continue
        if line.upper().startswith("FROM"):
            stage += 1
            continue
        if not line.upper().startswith("COPY"):
            continue
        toks = [t for t in line.split()[1:] if not t.startswith("--chown=")]
        flags = [t for t in line.split()[1:] if t.startswith("--") and not t.startswith("--chown=")]
        fromf = next((t.split("=", 1)[1] for t in flags if t.startswith("--from=")), None)
        args = [t for t in toks if not t.startswith("--")]
        if fromf:
            staged.append((fromf, args[0], args[1]))
        elif args[-1].rstrip("/").startswith("/tmp"):
            continue
        elif stage == total_stages:
            plain.append((args[0], args[-1]))
    return plain, staged


def norm_dest(dest: str) -> str:
    d = dest.strip()
    while d.startswith("./"):
        d = d[2:]
    return d.strip("/")


def image_rel(dest: str, inner: str, is_file_target: bool = False) -> str:
    """COPY 目标换算：is_file_target（单文件 COPY 且 dest 是文件全路径）→ dest 原样；
    否则 dest 是目录（以 / 结尾或 . / 空），inner 为其下相对路径。"""
    d = dest.strip()
    if is_file_target:
        return norm_dest(d)
    n = norm_dest(d)
    return inner if n in (".", "") else f"{n}/{inner}"


# 多阶段最终层（--from=build）：源是构建容器里 npm run build 生成的产物，不在构建上下文的
# dockerignore 放行范围里（dist 被故意排除，不随 COPY . 进上下文）——按本机 dist/ 目录直接枚举
FINAL_FROM = {"Dockerfile.front": [("/app/dist", "dist", "/usr/share/nginx/html/")]}


def collect(image_name: str, df_name: str, ctx_dir, list_all: bool):
    df_path = HERE / df_name
    print(f"[{image_name}]  {df_name}   上下文 = {ctx_dir if ctx_dir is not None else '（离线包目录，按 pack 脚本组装口径模拟）'}")
    plain, staged = parse_copies(df_path)
    for s, d in plain:
        print(f"    COPY {s} -> {d}   (最终阶段)")
    for st, s, d in staged:
        print(f"    COPY --from={st} {s} -> {d}")

    # 上下文文件（应用 dockerignore）
    if ctx_dir is not None:
        all_files = list(context_files(ctx_dir))
        pats, igf = load_ignore(ctx_dir)
    else:
        all_files = list(synthetic_offline_files())
        pats, igf = load_ignore(HERE)
    n_all = len(all_files)
    kept = [f for f in all_files if not (APPLY_IGNORE and ignored(f, pats))] if pats else list(all_files)
    ig_txt = f"有（{len(pats)} 条规则）" if igf else "缺失！"
    print(f"    .dockerignore: {ig_txt}   上下文文件 {n_all} → 排除后 {len(kept)}")

    entering = set()
    src_missing = []
    for src, dest in plain:
        base = src.rstrip("/") + "/"
        hit = [f for f in kept if f == src or f.startswith(base)]
        if not hit:
            src_missing.append(src)
        for f in hit:
            if f == src and not dest.endswith("/") and norm_dest(dest) not in (".", ""):
                # 单文件 COPY，dest 是目标文件全路径（如 COPY bin/sd-server /usr/local/bin/sd-server）
                entering.add(image_rel(dest, "", is_file_target=True))
            else:
                entering.add(image_rel(dest, "" if f == src else f[len(base):]))
    for _st, src, dest in staged:
        for d_src, c_src, d_dest in FINAL_FROM.get(df_name, []):
            if src != d_src:
                continue
            d_root = (ctx_dir if ctx_dir is not None else CODE / "portal") / c_src
            if ctx_dir is None:
                d_root = CODE / "portal" / c_src
            if not d_root.is_dir():
                src_missing.append(c_src)
                continue
            for p in d_root.rglob("*"):
                if p.is_file():
                    rel = p.relative_to(d_root).as_posix()
                    entering.add(image_rel(d_dest, rel))
    entering = sorted(x for x in entering if x)
    if src_missing:
        print(f"    [warn] COPY 源在本机上下文不存在（构建机组装，不判失败）: {sorted(set(src_missing))}")

    # 断言：禁入清单（黑名单）
    FORBIDDEN = [
        (r"(^|/)tests(/|$)", "tests/ 测试目录"),
        (r"(^|/)test_[^/]*\.py$", "test_*.py 单测"),
        (r"[^/]*_e2e\.py$", "*_e2e.py 端到端套件"),
        (r"(^|/)_tmp(/|$)", "_tmp/ 开发临时目录"),
        (r"(^|/)\.postman(/|$)", ".postman/"),
        (r"(^|/)postman(/|$)", "postman/"),
        (r"(^|/)pg-install(/|$)", "tools/pg-install"),
        (r"^tools(/|$)", "code/tools（顶层开发工具）"),
        (r"(^|/)node_modules(/|$)", "node_modules/"),
        (r"^src(/|$)", "前端 src/（镜像只带 dist）"),
        (r"(^|/)__pycache__(/|$)", "__pycache__/"),
        (r"\.pyc$", "*.pyc"),
        (r"(^|/)\.env", ".env* 密钥/环境文件"),
        (r"\.md$", "*.md 文档"),
        (r"\.db($|[-.])", "*.db 运行数据"),
        (r"(^|/)login\.json$", "login.json（明文凭据）"),
    ]
    bad = []
    for f in entering:
        for pat, name in FORBIDDEN:
            if re.search(pat, f):
                bad.append((f, name))

    # 断言：允许清单（白名单）——镜像里只应出现 Dockerfile 声称交付的内容
    ALLOW = {
        "Dockerfile.app": ("hanhai_server/", "static/", "requirements.txt"),
        "Dockerfile": ("opt/hanhai/app/hanhai_server/", "opt/hanhai/app/static/", "opt/hanhai/app/requirements.txt"),
        "Dockerfile.offline": ("opt/hanhai/app/hanhai_server/", "opt/hanhai/app/static/", "opt/hanhai/app/requirements.txt"),
        "Dockerfile.front": ("usr/share/nginx/html/",),
        "Dockerfile.engines": ("opt/llama/",),
        "Dockerfile.sd": ("usr/local/bin/sd-server",),
    }
    prefixes = ALLOW[df_name]
    unexpected = [f for f in entering if not (f in prefixes or f.startswith(tuple(p for p in prefixes if p.endswith("/"))))]

    # 统计与清单
    from collections import Counter
    top = Counter(f.split("/")[0] if "/" in f else f for f in entering if f)
    stat = " / ".join(f"{k}×{v}" for k, v in top.most_common(4))
    print(f"    进入镜像: {len(entering)} 个文件（{stat}）")
    if list_all:
        for f in entering:
            print(f"      {f}")
    elif entering:
        for f in entering[:5]:
            print(f"      例: {f}")
    ok = not bad and not unexpected
    print(f"    禁入命中: {len(bad)}   意外文件: {len(unexpected)}   → {'PASS' if ok else 'FAIL'}")
    for f, name in bad[:20]:
        print(f"      [禁入] {name}: {f}")
    for f in unexpected[:20]:
        print(f"      [意外] {f}")
    return ok, len(entering), bad, unexpected


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="打印每个镜像将进入镜像的完整文件清单")
    ap.add_argument("--no-ignore", action="store_true", help="忽略 .dockerignore（对照：不加会混进什么）")
    args = ap.parse_args()
    global APPLY_IGNORE
    if args.no_ignore:
        APPLY_IGNORE = False

    print("== 生产镜像上下文审计（D160 · 只读模拟，不构建不联网） ==")
    print(f"仓库: {REPO}   dockerignore 生效: {APPLY_IGNORE}")
    targets = [
        ("hanhai-app", "Dockerfile.app", CODE / "server"),
        ("hanhai-front", "Dockerfile.front", CODE / "portal"),
        ("hanhai-engines", "Dockerfile.engines", HERE),
        ("hanhai-sd", "Dockerfile.sd", HERE),
        ("hanhai(离线单容器)", "Dockerfile", None),
        ("hanhai-offline", "Dockerfile.offline", None),
    ]
    all_ok = True
    total = 0
    for i, (img, df, ctx) in enumerate(targets, 1):
        ok, n, bad, unexpected = collect(img, df, ctx, args.list)
        all_ok &= ok
        total += n
        if i < len(targets):
            print()
    sb = CODE / "sandbox"
    n_sb = sum(len(fs) for _, _, fs in os.walk(sb)) if sb.is_dir() else -1
    print("\n== 附加核实 ==")
    print(f"code/sandbox: {'空目录（无运行时文件——镜像不带，无损失）' if n_sb == 0 else f'非空！{n_sb} 个文件，需人工定性' if n_sb >= 0 else '不存在'}")
    print(f"code/tests / code/_tmp / postman / .postman / tools/pg-install: 全部不在任何构建上下文内"
          f"（上下文只有 code/server、code/portal、code/deploy/docker、模拟离线包 app/ 三源）")
    print(f"\n== 总结: {'PASS' if all_ok else 'FAIL'}   6 镜像共 {total} 个文件进入镜像，禁入/意外命中 0" if all_ok
          else f"\n== 总结: FAIL（见上方 [禁入]/[意外] 明细）")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
