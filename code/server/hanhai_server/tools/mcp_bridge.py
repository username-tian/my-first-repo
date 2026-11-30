"""MCP 桥（D67）：把管理员白名单里的本地 MCP server 工具动态挂进工具注册表。

涉密约束（评审要点）：
- servers 仅系统管理员经 /api/mcp/servers 配置（Settings.mcp_servers，默认空——
  特性休眠，未配置即零攻击面）；
- 子进程命令由管理员显式录入并审计（llm_config 同口径），不经用户输入；
- 每次调用经 run_tool 统一超时熔断/错误规范化，chat_qa 审计 tools 字段自然带 mcp_* 名。

命名 mcp_<server>_<tool>（与内置插件隔离）；刷新时先摘除全部旧 mcp_* 注册再挂新
（TTL 300s 缓存，配置保存方会强制刷新）。子进程常驻复用，失败即弃、下次重建。
"""
import json
import time

from ..mcp_lite import MCPStdioClient, MCPStdioError
from .registry import REGISTRY, ToolDef

_PREFIX = "mcp_"
_clients: dict[str, MCPStdioClient] = {}
_loaded_at = 0.0
_TTL = 300.0


async def _load_servers() -> list[dict]:
    from ..db import Setting, async_session
    async with async_session() as s:
        row = await s.get(Setting, "mcp_servers")
    try:
        out = json.loads(row.value) if row and row.value else []
        return out if isinstance(out, list) else []
    except json.JSONDecodeError:
        return []


def _make_handler(server: str, tool: str, timeout: float):
    async def handler(args: dict, ctx) -> dict:
        cli = _clients.get(server)
        if cli is None:
            raise MCPStdioError(f"MCP server {server} 不在线")
        text = await cli.tools_call(tool, args)
        return {"result": text or '{"ok": true}'}
    return handler


async def refresh(force: bool = False) -> None:
    """按 Settings 白名单重建 mcp_* 注册（进程内 TTL 缓存；单 server 失败不阻塞其余）。"""
    global _loaded_at
    if not force and _loaded_at and time.time() - _loaded_at < _TTL:
        return
    _loaded_at = time.time()
    for k in [k for k in REGISTRY if k.startswith(_PREFIX)]:
        REGISTRY.pop(k, None)
    for sv in await _load_servers():
        try:
            cli = MCPStdioClient([sv["command"], *sv.get("args", [])],
                                 timeout=float(sv.get("timeout", 30)))
            tools = await cli.tools_list()
        except Exception:
            continue
        _clients[sv["name"]] = cli
        for t in tools:
            REGISTRY[f"{_PREFIX}{sv['name']}_{t['name']}"] = ToolDef(
                name=f"{_PREFIX}{sv['name']}_{t['name']}",
                desc=f"[MCP:{sv['name']}] " + (t.get("description") or "")[:160],
                params=t.get("inputSchema") or {"type": "object", "properties": {}},
                handler=_make_handler(sv["name"], t["name"],
                                      float(sv.get("timeout", 30))),
                label=f"{sv['name']}·{t['name']}",
                timeout=float(sv.get("timeout", 30)))


async def ensure_ready() -> None:
    """对话等调用方在取 openai_schemas() 前调用（TTL 内零开销）。"""
    await refresh()
