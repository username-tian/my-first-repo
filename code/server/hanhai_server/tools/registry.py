"""工具插件内核（D67：开源栈吸收 A——DeepSeek Harness「一切皆插件」注册表模式 +
OpenAI Agents SDK Runner 的执行包裹模式）。

此前 D66 的工具表与执行器内联在 chat.py，加一个工具要改对话核心文件、
agents/sched 场景也无法复用。现在：
- 声明式注册：`@tool(name, desc=…, params=…, label=…, timeout=…)` 装饰一个
  `async def handler(args: dict, ctx) -> dict` 即成为插件，chat/agents/sched 共用；
- 统一执行 run_tool()：参数 JSON 解析、注册表白名单、超时熔断、错误规范化
  （工具失败回错误文本给模型自调整，不炸流）；
- openai_schemas() 由注册表自动生成 OpenAI tools 表，与执行器永不失配。

handler 返回 {"result": 回给模型的文本, "cites"?: 引用记录, "artifact"?: 产物}；
label 缺省取注册名（chat SSE 状态行展示用）。
"""
import asyncio
import json
from dataclasses import dataclass


@dataclass
class ToolDef:
    name: str
    desc: str
    params: dict           # JSON Schema（properties / required）
    handler: object        # async (args, ctx) -> dict
    label: str = ""        # SSE 状态行的人类可读名
    timeout: float = 30.0  # 执行熔断：防模型发起的重工具拖死对话流
    available: object = None   # 可选的同步判定 () -> bool：False 时不进工具表、调用即回「未开放」（D151 模型脚本）


REGISTRY: dict[str, ToolDef] = {}


def tool(name: str, *, desc: str, params: dict, label: str = "", timeout: float = 30.0, available=None):
    """注册一个托管工具插件（在插件模块 import 时生效）。available 是同步的「此刻是否开放」判定（可选）。"""
    def deco(fn):
        REGISTRY[name] = ToolDef(name=name, desc=desc, params=params,
                                 handler=fn, label=label or name, timeout=timeout, available=available)
        return fn
    return deco


def is_available(t: ToolDef) -> bool:
    """工具此刻是否开放：没给判定函数的恒开放；判定函数自己出错按不开放处理。"""
    if t.available is None:
        return True
    try:
        return bool(t.available())
    except Exception:      # noqa: BLE001
        return False


def openai_schemas() -> list[dict]:
    """注册表 → OpenAI tools 表（发模型用；与执行器同源，永不失配）。此刻不开放的工具不出现在表里。"""
    return [{"type": "function", "function": {
        "name": t.name, "description": t.desc, "parameters": t.params}}
        for t in REGISTRY.values() if is_available(t)]


async def run_tool(name: str, raw_args: str, ctx) -> dict:
    """统一执行入口：解析 → 白名单 → 超时熔断 → 错误规范化。
    返回 {label, result, cites?, artifact?}（与 chat SSE 事件流对位）。"""
    t = REGISTRY.get(name)
    if t is None:
        return {"label": name, "result": '{"error": "未知工具"}'}
    if not is_available(t):
        return {"label": t.label, "result": json.dumps({"error": "这个工具在本机未开放"}, ensure_ascii=False)}
    try:
        args = json.loads(raw_args or "{}")
        if not isinstance(args, dict):
            args = {}
    except json.JSONDecodeError:
        return {"label": t.label, "result": '{"error": "arguments 不是合法 JSON"}'}
    try:
        out = await asyncio.wait_for(t.handler(args, ctx), timeout=t.timeout)
        out.setdefault("label", t.label)
        return out
    except asyncio.TimeoutError:
        return {"label": t.label,
                "result": json.dumps(
                    {"error": f"工具执行超过 {t.timeout:.0f}s 已熔断，请换更小的范围重试"},
                    ensure_ascii=False)}
    except Exception as e:      # 插件失败不炸流：错误回模型自行调整策略
        return {"label": t.label,
                "result": json.dumps({"error": str(e)[:120]}, ensure_ascii=False)}
