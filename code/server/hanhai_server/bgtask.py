"""后台任务统一入口（D75）：fire-and-forget 必须持引用。

asyncio 事件循环对运行中任务只持弱引用——无引用的任务可能在执行中途被 GC
（官方文档明示）。sandbox.py 早有 _bg_tasks 范式；本模块把它转正为全项目共享：
chat 落库/追问补写、sched 执行、bid 双管线等一律经 spawn() 派发。
"""
import asyncio

_bg: set[asyncio.Task] = set()


def spawn(coro) -> asyncio.Task:
    """派发后台任务并持引用；完成后自动移出集合。"""
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)
    return t
