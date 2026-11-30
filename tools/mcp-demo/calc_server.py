# -*- coding: utf-8 -*-
"""演示用 MCP server（stdio）：安全算术计算器（D67 MCP 桥的端到端验证载体）。

协议面与 hanhai_server/mcp_lite.py 对位：initialize / notifications/initialized /
tools/list / tools/call，报文 = 换行分隔 JSON-RPC 2.0。表达式用 AST 白名单求值
（只允许数字与 + - * / ** % 括号），杜绝 eval 注入。
用法：python calc_server.py （由平台 MCP 桥按管理员白名单拉起，也可手动联调）
"""
import ast
import json
import operator
import sys

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_calc(expr: str) -> float:
    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        raise ValueError("不支持的表达式")
    return ev(ast.parse(expr, mode="eval"))


TOOLS = [{"name": "calc", "description": "算术计算器：四则/乘方/取模，输入表达式字符串",
          "inputSchema": {"type": "object",
                          "properties": {"expr": {"type": "string", "description": "如 (123+456)*2"}},
                          "required": ["expr"]}}]


def reply(mid, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result},
                                ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            js = json.loads(line)
        except json.JSONDecodeError:
            continue
        mid, method = js.get("id"), js.get("method", "")
        if method == "initialize":
            reply(mid, {"protocolVersion": js.get("params", {}).get("protocolVersion", "2024-11-05"),
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "hh-calc-demo", "version": "0.1"}})
        elif method == "notifications/initialized":
            pass                       # 通知无响应
        elif method == "tools/list":
            reply(mid, {"tools": TOOLS})
        elif method == "tools/call":
            args = (js.get("params") or {}).get("arguments") or {}
            try:
                val = safe_calc(str(args.get("expr", "")))
                text = f"{val:g}"
                ok = True
            except Exception as e:
                text, ok = f"计算失败：{e}", False
            reply(mid, {"content": [{"type": "text", "text": text}], "isError": not ok})


if __name__ == "__main__":
    main()
