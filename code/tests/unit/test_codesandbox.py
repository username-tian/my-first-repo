# -*- coding: utf-8 -*-
"""codesandbox（代码工坊隔离执行器）单元测试：真起子进程验证执行边界。
Windows 验证受限模式（Job Object：环境净化 / 限额 / 杀进程树）；Linux 上同一套断言，
完整隔离（bubblewrap）另有 E2E 断言断网与文件系统。"""
import asyncio
import json
import os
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
    monkeypatch.setattr(cs, "REQUIRE_ISOLATION", True)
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
