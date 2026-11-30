"""MCP-lite（D67：开源栈吸收 D）：零依赖实现 MCP stdio 传输的协议子集。

MCP（Model Context Protocol，Anthropic 开源标准）已是工具生态的事实协议；官方
python-sdk 依赖链长、涉密内网不便引入——本模块按规范实现编排需要的最小面：
initialize 握手 → notifications/initialized → tools/list → tools/call。
报文 = 换行分隔的 JSON-RPC 2.0（stdio transport 规范原文：each JSON-RPC
message on its own line）。子进程常驻复用，异常即弃（下次调用重建）。
"""
import asyncio
import itertools
import json


class MCPStdioError(RuntimeError):
    pass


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
        self._proc = await asyncio.create_subprocess_exec(
            *self._command,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)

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
            except ProcessLookupError:
                pass
        self._proc = None
