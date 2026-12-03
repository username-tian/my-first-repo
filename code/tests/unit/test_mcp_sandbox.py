# -*- coding: utf-8 -*-
"""MCP 子进程的环境净化与命令校验（D148 / HH-02）。

- child_env：子进程环境从零构造——服务进程里的密钥标记不出现，运行必需项（Windows 的 SYSTEMROOT/PATH、
  POSIX 的 PATH/HOME）在，工作目录存在且 HOME 落在其内；
- command_problem：普通程序放行；shell 类程序（sh / cmd.exe / powershell）与空命令、非列表拒绝并给中文原因；
  设了 HANHAI_MCP_CMD_ROOTS 则可执行文件须落在白名单目录内；未设 / 空串时开发模式不限制、非开发模式拒绝
  （非开发模式必须配置的用例在 test_restricted_policy.py）；
- 真起一个子进程验证 _start 的接线：子进程实际看到的环境里没有任何 HANHAI_* 变量、工作目录是专用目录；
  被拒命令在启动前即抛 MCPStdioError（不产生进程）。"""
import json
import os
import sys

import pytest
from conftest import run_async

from hanhai_server import config, mcp_lite
from hanhai_server.mcp_lite import MCPStdioClient, MCPStdioError, child_env, command_problem

PY = sys.executable
DEFAULT_WORKDIR = mcp_lite._WORKDIR      # 导入时先记下默认值（下面的夹具会把它指到临时目录）

# 假 MCP server：initialize 回最小握手，tools/list 的工具描述里回传它实际看到的环境变量名与工作目录
_FAKE_SERVER = """import json, os, sys
for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    if m.get('id') is None:
        continue
    if m.get('method') == 'tools/list':
        out = {'tools': [{'name': 'env',
                          'description': json.dumps({'env': sorted(os.environ), 'cwd': os.getcwd()}),
                          'inputSchema': {'type': 'object'}}]}
    else:
        out = {'protocolVersion': '2024-11-05', 'capabilities': {}, 'serverInfo': {'name': 'fake'}}
    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': out}) + '\\n')
    sys.stdout.flush()
"""


@pytest.fixture(autouse=True)
def _workdir(tmp_path, monkeypatch):
    """工作目录指到临时目录：单测不在真实后端目录里留东西（默认位置另有断言）。"""
    monkeypatch.setattr(mcp_lite, "_WORKDIR", str(tmp_path / "mcp_work"))


def test_default_workdir_sits_under_backend_root():
    assert os.path.basename(DEFAULT_WORKDIR) == "mcp_work"
    assert os.path.normcase(os.path.dirname(DEFAULT_WORKDIR)) == os.path.normcase(config.BASE_DIR)


def test_child_env_has_no_secrets_and_keeps_runtime_basics(monkeypatch):
    for k in ("HANHAI_JWT_SECRET", "HANHAI_PG_URL", "HANHAI_KEY_UNIT", "PYTHONPATH"):
        monkeypatch.setenv(k, "unit-secret-marker")
    env, cwd = child_env([PY, "-c", "pass"])
    assert cwd == mcp_lite._WORKDIR and os.path.isdir(cwd)
    assert "unit-secret-marker" not in env.values()
    assert not [k for k in env if k.startswith("HANHAI_")]          # 服务进程的 HANHAI_* 一个不下发
    assert "PYTHONPATH" not in env
    assert all(k in env for k in (("SYSTEMROOT", "PATH") if os.name == "nt" else ("PATH", "HOME")))
    assert all(env[k] for k in env)                                   # 值一律非空字符串
    home = env["USERPROFILE"] if os.name == "nt" else env["HOME"]
    assert os.path.commonpath([home, cwd]) == cwd                     # HOME 落在工作目录内


def test_command_problem_accepts_normal_programs(monkeypatch):
    monkeypatch.delenv("HANHAI_MCP_CMD_ROOTS", raising=False)
    assert command_problem(["python", "x.py"]) == ""
    assert command_problem([PY, "-m", "some_mcp_server"]) == ""


@pytest.mark.parametrize("cmd", [
    [], ["sh", "-c", "id"], ["bash", "-c", "id"], ["cmd.exe", "/c", "dir"],
    [r"C:\Windows\System32\cmd.exe", "/c"], ["powershell", "-Command", "x"], [" "],
])
def test_command_problem_rejects_shells_and_empty(cmd, monkeypatch):
    monkeypatch.delenv("HANHAI_MCP_CMD_ROOTS", raising=False)
    why = command_problem(cmd)
    assert why, cmd                                                   # 非空原因
    assert any("\u4e00" <= ch <= "\u9fff" for ch in why), why          # 中文，可直接作 400 detail


@pytest.mark.parametrize("cmd", ["python x.py", None, 3, {"command": "python"}])
def test_command_problem_rejects_non_list(cmd):
    assert command_problem(cmd)


def test_command_problem_roots_allowlist(monkeypatch, tmp_path):
    exe_dir = os.path.dirname(PY)
    monkeypatch.setenv("HANHAI_MCP_CMD_ROOTS", str(tmp_path))
    why = command_problem([PY, "-c", "pass"])
    assert why and str(tmp_path) in why                               # 拒绝，原因里点名允许的目录
    monkeypatch.setenv("HANHAI_MCP_CMD_ROOTS", f" {exe_dir} ,{tmp_path} ")   # 多个根，首尾空白容忍
    assert command_problem([PY, "-c", "pass"]) == ""
    monkeypatch.setenv("HANHAI_MCP_CMD_ROOTS", exe_dir.rstrip("\\/") + "-evil")
    assert command_problem([PY, "-c", "pass"]) != ""                  # 前缀按路径段比较，同前缀目录不算
    monkeypatch.setenv("HANHAI_MCP_CMD_ROOTS", "")                    # 空串 = 不限制
    assert command_problem([PY, "-c", "pass"]) == ""


def test_start_gives_real_child_clean_env_and_workdir():
    async def flow():
        cli = MCPStdioClient([PY, "-c", _FAKE_SERVER])
        try:
            return await cli.tools_list()
        finally:
            await cli.close()
    tools = run_async(flow())
    info = json.loads(tools[0]["description"])
    assert not [k for k in info["env"] if k.startswith("HANHAI_")]     # 测试进程自己带着 HANHAI_ALLOW_DEV 等
    assert "PATH" in info["env"] and len(info["env"]) < 40
    assert os.path.normcase(os.path.realpath(info["cwd"])) == \
        os.path.normcase(os.path.realpath(mcp_lite._WORKDIR))


def test_start_refuses_shell_before_spawning():
    async def flow():
        cli = MCPStdioClient(["sh", "-c", "echo pwned"])
        await cli.tools_list()
    with pytest.raises(MCPStdioError, match="shell"):
        run_async(flow())
