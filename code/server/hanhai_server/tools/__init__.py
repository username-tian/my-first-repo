"""D67 工具插件域（开源栈吸收：dsh「一切皆插件」+ Agents SDK Runner + MCP 桥）。

import 本包即完成内置插件注册（kb_tools / doc_tools …）；MCP 白名单桥按需刷新。
调用方只需要：run_tool() 执行、openai_schemas() 取表、ensure_ready() 挂 MCP。
"""
from .registry import REGISTRY, ToolDef, tool, run_tool, openai_schemas
from . import kb_tools, doc_tools                 # 插件注册（import 副作用）
from . import data_tools, chart_tools             # F-A③⑤（D97）：query_data / gen_chart
from . import kb_agent_tools                      # F-C（D97）：kb_create/ingest/classify/health
from . import file_tools                          # D106：file_edit / file_convert（文件编辑与格式转换）
from . import calc_tools                          # D107：calc / date_calc（精确计算，防模型算数幻觉）
from .mcp_bridge import ensure_ready

__all__ = ["REGISTRY", "ToolDef", "tool", "run_tool", "openai_schemas", "ensure_ready",
           "kb_tools", "doc_tools", "data_tools", "chart_tools", "kb_agent_tools",
           "file_tools", "calc_tools"]
