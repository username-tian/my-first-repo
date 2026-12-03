# -*- coding: utf-8 -*-
"""codesandbox（代码工坊隔离执行器）单元测试：真起子进程验证执行边界。
Windows 验证受限模式（Job Object：环境净化 / 限额 / 杀进程树）；Linux 上同一套断言，
完整隔离（bubblewrap）另有 E2E 断言断网与文件系统。文件末尾另有「完整隔离下平台 worker 的只读挂载」四条，
走真实调用点、把本机桩成 Linux + bwrap，任何操作系统上都能跑。"""
import asyncio
import json
import os
import pathlib
import re
import sys
import time

import pytest

from hanhai_server import codesandbox as cs

PY = sys.executable


def run(code, ws, **kw):
    return asyncio.run(cs.run([PY, "-c", code], str(ws), **kw))


def test_hello_world(tmp_path):
    r = run("print('你好，沙箱')", tmp_path)
    assert r["exit"] == 0 and r["killed"] is False
    assert r["stdout"].strip() == "你好，沙箱"
    assert r["dropped"] == 0 and r["level"] in (cs.LEVEL_FULL, cs.LEVEL_RESTRICTED)


def test_exit_code_is_reported(tmp_path):
    assert run("raise SystemExit(3)", tmp_path)["exit"] == 3


def test_env_is_whitelisted_no_secrets(tmp_path, monkeypatch):
    for k in ("HANHAI_JWT_SECRET", "HANHAI_PG_URL", "HANHAI_KEY_X", "PYTHONPATH", "PYTHONSTARTUP"):
        monkeypatch.setenv(k, "leak-me")
    r = run("import json, os\nprint(json.dumps(sorted(os.environ)))", tmp_path)
    keys = json.loads(r["stdout"])
    assert not [k for k in keys if k.startswith("HANHAI") or k in ("PYTHONPATH", "PYTHONSTARTUP")]
    assert len(keys) < 40


def test_home_and_tmp_live_in_workspace(tmp_path):
    code = ("import json, os, tempfile\n"
            "print(json.dumps([os.getcwd(), os.path.expanduser('~'), tempfile.gettempdir()]))")
    cwd, home, tmp = json.loads(run(code, tmp_path)["stdout"])
    root = os.path.normcase(os.path.realpath(str(tmp_path)))
    for p in (cwd, home, tmp):                                # cwd 是工作区本身，HOME / 临时目录在其下
        rp = os.path.normcase(os.path.realpath(p))
        assert rp == root or rp.startswith(root + os.sep), (p, root)


def test_stdin_is_closed(tmp_path):
    r = run("input('等待输入: ')", tmp_path)
    assert r["exit"] != 0 and "EOFError" in r["stderr"] and r["killed"] is False


def test_output_is_capped_and_counted(tmp_path):
    r = run("import sys\nsys.stdout.write('x' * 300000)\nsys.stdout.flush()", tmp_path)
    assert len(r["stdout"]) == cs.OUT_CAP and r["dropped"] == 300000 - cs.OUT_CAP


def test_memory_limit(tmp_path):
    r = run("a = []\nwhile True:\n    a.append(bytearray(64 << 20))", tmp_path)
    assert r["exit"] != 0 and isinstance(r["limits"], dict)


def test_process_count_limit(tmp_path):
    code = ("import subprocess, sys\n"
            "n = 0\n"
            "try:\n"
            "    while n < 400:\n"
            "        subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "        n += 1\n"
            "except OSError:\n"
            "    raise SystemExit(7)\n")
    r = run(code, tmp_path)
    assert r["exit"] == 7


def test_timeout_kills_the_run(tmp_path):
    t0 = time.time()
    r = run("import time\nwhile True:\n    time.sleep(0.1)", tmp_path, ttl=2)
    assert r["killed"] is True and r["exit"] == -9
    assert 1.8 <= time.time() - t0 < 12


def test_background_child_does_not_delay_or_survive(tmp_path):
    """脚本留一个后台进程就退出：不被拖到超时，后台进程随运行结束被清。"""
    code = ("import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
            "print('parent done')\n")
    t0 = time.time()
    r = run(code, tmp_path, ttl=30)
    assert r["exit"] == 0 and r["killed"] is False and time.time() - t0 < 10


def test_require_isolation_refuses_when_restricted(tmp_path, monkeypatch):
    monkeypatch.setenv("HANHAI_CODELAB_REQUIRE_ISOLATION", "1")
    monkeypatch.setattr(cs, "_status", {"level": cs.LEVEL_RESTRICTED, "detail": "测试桩：受限模式"})
    monkeypatch.setattr(cs, "_status_at", time.time())
    with pytest.raises(cs.SandboxUnavailable):
        run("print(1)", tmp_path)


def test_sandbox_env_has_no_inherited_variables(tmp_path):
    env = cs.sandbox_env(str(tmp_path), PY)
    banned = {"HANHAI_JWT_SECRET", "HANHAI_PG_URL", "PYTHONPATH", "PYTHONHOME", "LD_PRELOAD", "NODE_OPTIONS"}
    assert not banned & set(env)
    assert "PATH" in env and env["HOME"].startswith(str(tmp_path))


def test_exe_dirs_only_for_runtimes_outside_system_dirs(tmp_path):
    """完整隔离时只读带进沙箱的「用户程序自身目录」：便携 Node 取 bin 的上一级（全局模块在其
    lib 下）；上一级层级不足两级（/opt、/ 这类）时只带 bin——否则等于把整台主机只读交给用户代码；
    相对路径一律不带；工作区内的本来就可写，不必再挂。"""
    def leaf(exe, ws=None):
        dirs = cs._exe_dirs(exe, str(ws or tmp_path))
        assert len(dirs) <= 1, dirs
        return os.path.basename(dirs[0]) if dirs else None

    assert leaf("/opt/node-v22/bin/node") == "node-v22"
    assert leaf("/opt/tools/node") == "tools"
    assert leaf("/node/bin/node") == "bin"
    assert leaf("node") is None and leaf("./tools/node") is None
    assert cs._exe_dirs(os.path.join(str(tmp_path), "bin", "node"), tmp_path) == []


def test_status_is_honest_about_level():
    st = asyncio.run(cs.status(force=True))
    assert st["level"] in (cs.LEVEL_FULL, cs.LEVEL_RESTRICTED)
    assert st["label"] and st["detail"] and st["limits"]["ttl_s"] == cs.TTL
    # 受限模式不得声称断网 / 文件系统隔离
    if st["level"] == cs.LEVEL_RESTRICTED:
        assert "断网" not in st["guards"] and "文件系统隔离" not in st["guards"]


# ---------- 完整隔离（Linux + bubblewrap）下平台 worker 的只读挂载 ----------
# 背景（2026-12-03）：worker 按文件路径启动（D153），而 bwrap 的挂载集只有工作区 / 系统目录 / Python 运行时——
# 仓库目录不在其中，完整隔离下 sandbox_worker.py / fileops_worker.py / ppt_layouts.py / 自托管字体在沙箱里都不存在，
# 出稿 / 改文件全部 can't open file。修法是给统一执行器传 extra_ro（codesandbox.worker_ro），不取消隔离。
# 下面三条都走真实调用点（sandbox._run_job / fileops._run_worker），在任何操作系统上都能跑：
# 把本机桩成「Linux + bubblewrap 可用」，真正起子进程的一步换成「记下命令行就抛出」。
class _AsyncioWithCapturedSpawn:
    """替身 asyncio：其余属性照常转发给真 asyncio，只把 create_subprocess_exec 换成记命令行后抛出。"""

    def __init__(self, fake_exec):
        self.create_subprocess_exec = fake_exec

    def __getattr__(self, name):
        return getattr(asyncio, name)


def _fake_full_isolation(monkeypatch, seen):
    """返回替身抛出的异常类（调用方用 pytest.raises 接住）。seen 收到每次启动的完整命令行。"""
    import types

    class Captured(Exception):
        pass

    async def fake_exec(*argv, **_kw):
        seen.append(list(argv))
        raise Captured()

    async def fake_status(force: bool = False) -> dict:
        return {"level": cs.LEVEL_FULL, "detail": "测试桩：完整隔离", "guards": [], "limits": {}}

    monkeypatch.setattr(cs, "sys", types.SimpleNamespace(
        platform="linux", executable=sys.executable, prefix=sys.prefix,
        base_prefix=sys.base_prefix, version_info=sys.version_info))
    monkeypatch.setattr(cs, "asyncio", _AsyncioWithCapturedSpawn(fake_exec))
    monkeypatch.setattr(cs, "status", fake_status)
    return Captured


def _mounts(argv):
    """bwrap 命令行里的挂载源：(只读, 可写)。"""
    ro, rw = [], []
    for i, a in enumerate(argv):
        if a in ("--ro-bind", "--ro-bind-try"):
            ro.append(argv[i + 1])
        elif a == "--bind":
            rw.append(argv[i + 1])
    return ro, rw


def _norm(p):
    return os.path.normcase(os.path.realpath(p))


def _covers(bound, need):
    """need（文件或目录）在沙箱里看得见：某个挂载源就是它，或是它的上级目录。"""
    n = _norm(need)
    return any(n == _norm(b) or n.startswith(_norm(b).rstrip("\\/") + os.sep) for b in bound)


def _strict_ancestors(bound, path):
    """bound 里是 path 的上级（不含 path 自身）的那些——挂了它们，path 下的一切都进了沙箱。"""
    n = _norm(path)
    return [b for b in bound if n.startswith(_norm(b).rstrip("\\/") + os.sep)]


_BY_PATH = re.compile(r'os\.path\.join\(\s*os\.path\.dirname\(\s*os\.path\.abspath\(__file__\)\s*\)\s*,\s*"(\w+\.py)"\s*\)')


def _by_path_modules(worker_file):
    """worker 源码里按路径加载的同目录模块（spec_from_file_location 那一类）。"""
    return _BY_PATH.findall(pathlib.Path(worker_file).read_text(encoding="utf-8"))


async def _purge_probe_jobs(*owners):
    """清掉探针账号名下的沙箱登记（conftest.clean_db 不清这张表；留着会占每人限领的额度）。"""
    from sqlalchemy import select

    from hanhai_server import db
    async with db.async_session() as s:
        for row in (await s.execute(select(db.SandboxJob).where(db.SandboxJob.owner.in_(owners)))).scalars().all():
            await s.delete(row)
        await s.commit()


def test_full_isolation_keeps_the_render_worker_readable(clean_db, monkeypatch):
    """出稿 worker（sandbox_worker.py，不执行模型 / 用户写的代码）：照样套 bwrap；只读挂载里有它所在的包目录
    （含按路径加载的版式模块）与自托管字体目录；可写挂载只有工作区；包目录的上一级——服务目录，
    连接串 / 密钥 / 数据库 / 上传文件所在——不得进挂载集。"""
    from hanhai_server import sandbox
    seen = []
    _fake_full_isolation(monkeypatch, seen)
    try:
        asyncio.run(sandbox._run_job(987654, "chatdoc", "输入.md", "cs_probe_render"))
    finally:
        asyncio.run(_purge_probe_jobs("cs_probe_render"))
    assert len(seen) == 1, f"应当恰好起一次子进程，实际 {len(seen)} 次"
    argv = seen[0]
    assert argv[0] == "bwrap", f"平台 worker 也必须套 bwrap（完整隔离不取消），实际启动命令 {argv[:3]}"
    assert sandbox.worker_command()[2] in argv and argv[-len(sandbox.worker_command()):] == sandbox.worker_command()
    ro, rw = _mounts(argv)
    pkg = os.path.dirname(os.path.abspath(sandbox.__file__))
    needs = [sandbox.worker_command()[2]] + [os.path.join(pkg, m) for m in _by_path_modules(sandbox.worker_command()[2])]
    if sandbox._pdf_font():
        needs.append(sandbox._pdf_font())
    for need in needs:
        assert _covers(ro, need), f"完整隔离的挂载集里没有 {need}：出稿 worker 在沙箱内不可见。只读挂载：{ro}"
    assert len(rw) == 1, f"可写挂载应当只有工作区，实际 {rw}"
    assert not _strict_ancestors(ro + rw, pkg), (f"挂载集里有包目录的上级目录——服务目录（.env.pg / .llm_keys / 数据库 / "
                                                 f"uploads 所在）整个进了沙箱：{_strict_ancestors(ro + rw, pkg)}")


def test_full_isolation_keeps_the_file_worker_readable_but_not_the_package(tmp_path, clean_db, monkeypatch):
    """文件 worker（fileops_worker.py）：只挂它自己这一个文件——它会用 runpy 执行模型写的脚本，
    整包目录挂进去，模型写的脚本就读得到平台源码。同目录的其它平台文件必须不可见。"""
    from hanhai_server import fileops
    seen = []
    captured = _fake_full_isolation(monkeypatch, seen)
    src = tmp_path / "in.docx"
    src.write_bytes(b"PK\x05\x06" + b"\0" * 20)
    try:
        with pytest.raises(captured):
            asyncio.run(fileops._run_worker("structure", {"ext": "docx"}, {"in.docx": str(src)},
                                            "cs_probe_fileops", "结构清单"))
    finally:
        asyncio.run(_purge_probe_jobs("cs_probe_fileops"))
    assert len(seen) == 1, f"应当恰好起一次子进程，实际 {len(seen)} 次"
    argv = seen[0]
    assert argv[0] == "bwrap" and fileops._worker_command()[2] in argv
    ro, rw = _mounts(argv)
    worker = fileops._worker_command()[2]
    pkg = os.path.dirname(os.path.abspath(worker))
    assert _covers(ro, worker), f"挂载集里没有 {worker}：文件 worker 在沙箱内不可见。只读挂载：{ro}"
    for m in _by_path_modules(worker):        # 以后 worker 若按路径再加载同目录的模块，这里会红：把它加进 _run_worker 的 worker_ro(...) 清单
        assert _covers(ro, os.path.join(pkg, m)), f"worker 按路径加载 {m}，但挂载集里没有它。只读挂载：{ro}"
    assert not _strict_ancestors(ro, worker), f"文件 worker 的沙箱里挂进了包目录或其上级，模型写的脚本读得到平台源码：{ro}"
    assert not _covers(ro, os.path.join(pkg, "sandbox_worker.py")), "同目录的其它平台文件不得进文件 worker 的沙箱"
    assert len(rw) == 1, f"可写挂载应当只有工作区，实际 {rw}"


def test_full_isolation_gives_user_code_no_platform_mounts(tmp_path, monkeypatch):
    """代码工坊的用户代码：挂载集里不得出现平台包目录或其任何上级——extra_ro 只由平台 worker 的调用点传。"""
    from hanhai_server import sandbox
    seen = []
    captured = _fake_full_isolation(monkeypatch, seen)
    with pytest.raises(captured):
        asyncio.run(cs.run([PY, "-c", "print(1)"], str(tmp_path)))
    ro, rw = _mounts(seen[0])
    pkg = os.path.dirname(os.path.abspath(sandbox.__file__))
    assert not _strict_ancestors(ro + rw, pkg) and not _covers(ro, pkg), (f"用户代码的沙箱里出现了平台目录 {pkg}：", ro, rw)


def test_worker_ro_skips_empty_and_missing_paths_and_never_resolves_to_cwd(tmp_path):
    """worker_ro：空串跳过（abspath('') 是服务进程的当前目录——密钥 / 数据库所在，绝不能挂）；
    不存在的路径跳过；文件与目录都按真实路径给出去；重复的只给一次。"""
    f = tmp_path / "worker.py"
    f.write_text("x", encoding="utf-8")
    cwd = os.path.realpath(os.getcwd())
    got = cs.worker_ro("", "  ", str(tmp_path / "nope"), str(f), str(f), str(tmp_path))
    assert [_norm(p) for p in got] == [_norm(f), _norm(tmp_path)], got
    assert cwd not in [_norm(p) for p in got]
    assert cs.worker_ro() == []
