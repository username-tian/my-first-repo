"""MCP-lite（D67：开源栈吸收 D）：零依赖实现 MCP stdio 传输的协议子集。

MCP（Model Context Protocol，Anthropic 开源标准）已是工具生态的事实协议；官方
python-sdk 依赖链长、涉密内网不便引入——本模块按规范实现编排需要的最小面：
initialize 握手 → notifications/initialized → tools/list → tools/call。
报文 = 换行分隔的 JSON-RPC 2.0（stdio transport 规范原文：each JSON-RPC
message on its own line）。子进程常驻复用，异常即弃（下次调用重建）。

D148（HH-02）：子进程环境净化 + 命令校验。此前 create_subprocess_exec 不传 env / cwd，
MCP server 继承服务进程的整份环境（JWT 签名密钥、PG 连接串、模型密钥），且可把 sh / cmd
直接配成命令（argv 列表对 shell 就是任意命令执行）。现在：环境由 codesandbox.sandbox_env
从零构造、工作目录换成专用目录；shell 类程序一律拒绝；目录白名单 HANHAI_MCP_CMD_ROOTS
（开发机可选；非开发模式必须配置，2026-12-03 起——未配置时 MCP 一律不启动）。
2026-12-04：脚本型参数（*.py / *.js / *.mjs / *.cjs）同样校验目录——「python /任意路径/脚本.py」
只看 python 在不在白名单里是拦不住的，脚本本身也必须落在白名单目录内；参数逐个查，
两个脚本参数（如 python a.py --config b.py）都得在白名单内。
"""
import asyncio
import itertools
import json
import os
import shutil

from . import config
from .codesandbox import sandbox_env

# MCP 子进程专用工作目录（后端根目录下，按需创建）：HOME / TEMP 都落在这里，不写服务账号的真实用户目录
_WORKDIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp_work")
# 禁止直接作为命令的程序（小写、去扩展名）。create_subprocess_exec 传列表只保证「不经 shell 解析」，
# 程序本身是 shell 时列表照样等于任意命令（sh -c "…"、cmd /c …）
_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "fish", "cmd", "powershell", "pwsh",
                     "wscript", "cscript", "mshta"})
# 脚本型参数的扩展名（小写）：参数里以这些结尾的路径视为「要被解释器执行的脚本」，与可执行文件
# 同样受白名单约束（2026-12-04）
_SCRIPT_EXTS = (".py", ".js", ".mjs", ".cjs")


class MCPStdioError(RuntimeError):
    pass


def _exe(command: list[str]) -> str:
    """命令里的可执行文件解析成绝对路径（PATH 上找不到就原样返回，留给启动报错）。"""
    return shutil.which(command[0]) or command[0]


def child_env(command: list[str]) -> tuple[dict[str, str], str]:
    """D148：MCP 子进程的 (环境, 工作目录)。环境复用 codesandbox.sandbox_env——从零构造，
    只放运行必需项；服务进程的任何变量（JWT 密钥 / PG 连接串 / 模型密钥）一概不下发。"""
    os.makedirs(_WORKDIR, exist_ok=True)
    return sandbox_env(_WORKDIR, _exe(command)), _WORKDIR


def _under(path: str, root: str) -> bool:
    """path 是否在 root 目录之内（按路径段比较：/opt/mcp-evil 不算 /opt/mcp 之下）。"""
    r = os.path.normcase(os.path.abspath(root))
    return path == r or path.startswith(r.rstrip(os.sep) + os.sep)


def _script_outside_roots(command: list, roots: list) -> str:
    """命令参数里第一个不在白名单目录内的脚本型路径；以 _SCRIPT_EXTS 结尾的参数**逐个**查
    （「python a.py --config b.py」两个都得在白名单内）。abspath 不要求文件真实存在：
    启动前再校验一次时口径不变，不存在的路径 fail-closed。"""
    for a in command[1:]:
        if isinstance(a, str) and os.path.splitext(a)[1].lower() in _SCRIPT_EXTS:
            sp = os.path.normcase(os.path.abspath(a))
            if not any(_under(sp, r) for r in roots):
                return a
    return ""


def command_problem(command) -> str:
    """D148：命令可直接执行时返回空串，否则返回给 400 用的中文原因（保存配置与启动前共用一把尺子）。
    HANHAI_MCP_CMD_ROOTS：逗号分隔的目录前缀（建议绝对路径），设了则可执行文件**与脚本型参数**
    （*.py / *.js / *.mjs / *.cjs，2026-12-04 起，逐个查——「python /任意路径/脚本.py」只看 python
    是拦不住的）必须落在其一之下。没设 / 为空时：开发机（config.DEV_MODE）不限制；其余一律拒绝——
    生产模式必须配置目录白名单（2026-12-03 起；此前任何模式下未设都 = 不限制）。"""
    if not isinstance(command, list) or not command:
        return "MCP 启动命令必须是非空的参数列表"
    if not isinstance(command[0], str) or not command[0].strip():
        return "MCP 启动命令不能为空"
    name = os.path.splitext(os.path.basename(command[0].replace("\\", "/")))[0].lower()
    if name in _SHELLS:
        return (f"「{name}」是 shell，不能直接作为 MCP 启动命令（参数列表对 shell 即任意命令执行）；"
                "请改为具体的可执行程序或脚本")
    roots = [r.strip() for r in os.environ.get("HANHAI_MCP_CMD_ROOTS", "").split(",") if r.strip()]
    if not roots and not config.DEV_MODE:
        return "生产模式必须配置 HANHAI_MCP_CMD_ROOTS（MCP 程序所在目录，逗号分隔），否则 MCP 不启动"
    if roots:
        exe = os.path.normcase(os.path.abspath(_exe(command)))
        if not any(_under(exe, r) for r in roots):
            return f"MCP 命令「{command[0]}」不在允许的目录内（仅限：{', '.join(roots)}）"
        script = _script_outside_roots(command, roots)
        if script:
            return (f"MCP 命令参数「{script}」是脚本路径，不在允许的目录内（仅限：{', '.join(roots)}）；"
                    "解释器在白名单里不等于脚本也在，请把脚本放进允许的目录")
    return ""


class MCPStdioClient:
    """一个本地 MCP server 子进程的客户端。command 为 argv 列表。"""

    def __init__(self, command: list[str], timeout: float = 30.0):
        self._command = list(command)
        self._timeout = timeout
        self._proc: asyncio.subprocess.Process | None = None
        self._id = itertools.count(1)

    async def _start(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        # D148：存量配置可能绕过保存时的校验（命令改过、白名单后来才配），启动前再验一次；
        # 子进程只拿净化后的环境与专用工作目录。可执行文件与文件型参数换算成绝对路径——
        # 工作目录变了，相对路径不再相对后端根目录解析
        why = command_problem(self._command)
        if why:
            raise MCPStdioError(why)
        env, cwd = child_env(self._command)
        argv = [_exe(self._command)] + [os.path.abspath(a) if os.path.isfile(a) else a
                                       for a in self._command[1:]]
        self._proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=env, cwd=cwd)

    async def _rpc(self, method: str, params: dict) -> dict:
        mid = next(self._id)
        line = json.dumps({"jsonrpc": "2.0", "id": mid,
                           "method": method, "params": params}) + "\n"
        self._proc.stdin.write(line.encode("utf-8"))
        await self._proc.stdin.drain()
        while True:                      # 跳过通知/日志行，只取同 id 响应
            raw = await asyncio.wait_for(self._proc.stdout.readline(), self._timeout)
            if not raw:
                raise MCPStdioError("MCP server 进程已退出")
            try:
                js = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if js.get("id") == mid:
                if js.get("error"):
                    raise MCPStdioError(str(js["error"])[:160])
                return js.get("result") or {}

    async def _notify(self, method: str) -> None:
        self._proc.stdin.write(
            (json.dumps({"jsonrpc": "2.0", "method": method}) + "\n").encode("utf-8"))
        await self._proc.stdin.drain()

    async def _ensure(self) -> None:
        await self._start()
        if self._proc is None:
            raise MCPStdioError("MCP 子进程未启动")
        try:
            await self._rpc("initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "hanhai-mcp-lite", "version": "0.1"}})
            await self._notify("notifications/initialized")
        except (MCPStdioError, asyncio.TimeoutError, AttributeError):
            await self.close()
            raise

    async def tools_list(self) -> list[dict]:
        """返回 [{"name", "description", "inputSchema"}]（规范字段，缺省容错）。"""
        await self._ensure()
        out = await self._rpc("tools/list", {})
        return [{"name": t.get("name", ""),
                 "description": t.get("description", ""),
                 "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}}}
                for t in out.get("tools", []) if t.get("name")]

    async def tools_call(self, name: str, args: dict) -> str:
        """调用工具，返回拼接后的 text 内容（规范 content 数组取 text 项）。"""
        await self._ensure()
        out = await self._rpc("tools/call", {"name": name, "arguments": args or {}})
        if out.get("isError"):
            raise MCPStdioError("".join(c.get("text", "") for c in out.get("content", [])
                                        if c.get("type") == "text")[:160] or "工具返回错误")
        return "".join(c.get("text", "") for c in out.get("content", [])
                       if c.get("type") == "text")[:4000]

    async def close(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.kill()
                # D148：杀完收尸（至多等 5 秒）——进程句柄与管道在事件循环还在时关掉；
                # 此前只杀不等，传输对象留到循环关闭后才回收
                await asyncio.wait_for(self._proc.wait(), 5)
            except (ProcessLookupError, asyncio.TimeoutError):
                pass
        self._proc = None
