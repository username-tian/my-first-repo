# -*- coding: utf-8 -*-
"""生成依赖锁定文件：requirements-lock-py312.txt / requirements-lock-py311.txt（精确版本 + sha256）。

requirements.txt 是人维护的「下限清单」（>=）：装出来是哪个版本取决于安装当天的索引——开发机、
交付镜像、离线包各装各的，出了问题复现不了。锁定文件把「实际验证过的那一套版本」钉死，
并带上每个 wheel 的 sha256：pip --require-hashes 下，包不在清单里、版本不符、
wheel 的 sha256 对不上，一律拒绝安装。

用法（任意平台，需能访问 PyPI；在 code/server 下执行）：
  python lock_requirements.py                         # 3.12 与 3.11 各生成一份，取解析当日最新
  python lock_requirements.py -c 冻结文件.txt          # 钉到指定版本（pip freeze > 冻结文件.txt）
  python lock_requirements.py -c 冻结文件.txt --allow-newer numpy
                                                      # 个别包不钉（冻结的版本没有该 Python 的 wheel 时）
  python lock_requirements.py --python-version 3.12   # 只生成一份

口径：
- 目标平台 Linux x86_64（manylinux2014 / manylinux_2_28），与交付镜像、离线包一致；
- pip 的 --platform 只换 wheel 平台、不换环境标记的求值方：在 Windows 宿主上，
  uvicorn[standard] 里 sys_platform != "win32" 的 uvloop 会被静默跳过（pack-offline.ps1
  为此单列下载）。这里对 Linux 专属依赖单独解析一轮补进锁定文件（LINUX_ONLY）；
- 哈希取该版本全部 Linux x86_64 wheel（两个 manylinux 档都在）与不分平台的纯 Python wheel，
  pip 选中哪个都对得上；
- 重新生成的时机：升级依赖、或改过 requirements.txt 之后；生成后跑单测与回归再提交。
"""
import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys
import tempfile
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
SPEC = HERE / "requirements.txt"
PLATFORMS = ("manylinux2014_x86_64", "manylinux_2_28_x86_64")
LINUX_ONLY = ("uvloop",)


def _resolve(python_version: str, constraints: list[str], spec: list[str], *, no_deps: bool) -> dict[str, str]:
    """对目标 Python / 平台做一次解析，返回 {包名: 版本}。"""
    abi = "cp" + python_version.replace(".", "")
    with tempfile.TemporaryDirectory(prefix="hh_lock_") as tmp:
        report = pathlib.Path(tmp) / "report.json"
        cmd = [sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed",
               "--only-binary=:all:", "--implementation", "cp", "--abi", abi,
               "--python-version", python_version, "-q", "--report", str(report)]
        for p in PLATFORMS:
            cmd += ["--platform", p]
        for c in constraints:
            cmd += ["-c", c]
        if no_deps:
            cmd.append("--no-deps")
        cmd += spec
        subprocess.run(cmd, check=True)
        items = json.loads(report.read_text(encoding="utf-8"))["install"]
    return {i["metadata"]["name"]: i["metadata"]["version"] for i in items}


def _linux_hashes(name: str, version: str, abi: str, index: str) -> list[str]:
    """该版本在索引上公布的全部 Linux x86_64 wheel（含不分平台的纯 Python wheel）的 sha256。"""
    with urllib.request.urlopen(f"{index}/pypi/{name}/{version}/json", timeout=60) as r:
        files = json.load(r)["urls"]
    stem = f"{name.replace('-', '_').lower()}-{version}-"
    out = []
    for f in files:
        parts = f["filename"][:-4].split("-") if f["filename"].endswith(".whl") else []
        if len(parts) != 5 or not f["filename"][:-4].lower().startswith(stem):
            continue
        tags = parts[2].split(".")
        if parts[3] == "abi3":      # 稳定 ABI wheel（如 opencv 的 cp37-abi3）：对该小版本及以上的 CPython 都有效
            py_ok = all(t.startswith("cp") and t[2:].isdigit() and int(t[2:]) <= int(abi[3:]) for t in tags)
        else:
            py_ok = all(t == abi or t in ("py2", "py3") for t in tags)
        platform_ok = ("linux" in parts[4] and parts[4].endswith("x86_64")) \
            or (parts[3], parts[4]) == ("none", "any")
        if py_ok and platform_ok:
            out.append(f["digests"]["sha256"])
    if not out:
        raise SystemExit(f"{name}=={version} 在索引上没有 {abi} 的 Linux x86_64 wheel——锁定文件无从取哈希")
    return sorted(set(out))


def write_lock(python_version: str, pins: dict[str, str], note: str, index: str) -> pathlib.Path:
    abi = "cp" + python_version.replace(".", "")
    tag = python_version.replace(".", "")
    lines = [f"# 瀚海后端依赖锁定文件（Python {python_version} / Linux x86_64）——由 lock_requirements.py 生成，勿手改。",
             f"# 生成：{dt.date.today():%Y-%m-%d} · 规格：requirements.txt · {note}",
             f"# 用法：pip install --require-hashes -r requirements-lock-py{tag}.txt",
             "#       --require-hashes 下，包不在清单里、版本不符、wheel 的 sha256 对不上，一律拒绝安装。",
             "# 重新生成（升级依赖 / 改过 requirements.txt 之后）：python lock_requirements.py"]
    for name in sorted(pins, key=str.lower):
        hashes = _linux_hashes(name, pins[name], abi, index)
        lines.append(f"{name}=={pins[name]} \\")
        lines += [f"    --hash=sha256:{h}" + (" \\" if i < len(hashes) - 1 else "") for i, h in enumerate(hashes)]
    path = HERE / f"requirements-lock-py{tag}.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


def _one(v: str, a, tmp_constraints: list[str]) -> None:
    tag = v.replace(".", "")
    constraints = []
    if a.constraints:
        skip = {s.strip().lower() for s in a.allow_newer.split(",") if s.strip()}
        keep = [ln for ln in pathlib.Path(a.constraints).read_text(encoding="utf-8").splitlines()
                if "==" in ln and not ln.startswith("#") and ln.split("==")[0].strip().lower() not in skip]
        if keep:
            cf = HERE / f".lock-constraints-py{tag}.txt"
            cf.write_text("\n".join(keep) + "\n", encoding="utf-8")
            constraints = [str(cf)]
            tmp_constraints.append(str(cf))
    try:
        pins = _resolve(v, constraints, ["-r", str(SPEC)], no_deps=False)
    except subprocess.CalledProcessError:
        raise SystemExit(f"Python {v}：按给定约束解析不出来（多半是某版本没有该 Python 的 Linux wheel）。"
                         "把该包写进 --allow-newer 后重试。") from None
    pins.update(_resolve(v, constraints, list(LINUX_ONLY), no_deps=True))
    note = ("版本钉自 " + pathlib.Path(a.constraints).name) if constraints else "版本取解析当日最新"
    if constraints and a.allow_newer:
        note += f"；{'、'.join(a.allow_newer.split(','))} 未钉（无该 Python 的 Linux wheel），取当日最新"
    path = write_lock(v, pins, note, a.index)
    print(f"{path.name}: {len(pins)} 个包")


def main() -> None:
    ap = argparse.ArgumentParser(description="生成带 sha256 的依赖锁定文件")
    ap.add_argument("--python-version", action="append", help="可重复；默认 3.12 与 3.11")
    ap.add_argument("-c", "--constraints", help="把版本钉到这份文件（如 pip freeze 的输出）")
    ap.add_argument("--allow-newer", default="", help="逗号分隔：不钉版本、取解析当日最新的包")
    ap.add_argument("--index", default="https://pypi.org", help="PyPI 兼容索引的 JSON API 根地址")
    a = ap.parse_args()
    tmp_constraints: list[str] = []
    try:
        for v in a.python_version or ["3.12", "3.11"]:
            _one(v, a, tmp_constraints)
    finally:
        for cf in tmp_constraints:                   # 中途失败也不把临时约束文件留在源码目录
            pathlib.Path(cf).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
