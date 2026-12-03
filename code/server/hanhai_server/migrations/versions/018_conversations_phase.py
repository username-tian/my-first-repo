"""018 对话协议的轮次状态 conversations.phase（D140：idle / streaming / awaiting_tools / compacting / cancelling）。
原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("conversations", "phase", String(16), server_default="idle")
