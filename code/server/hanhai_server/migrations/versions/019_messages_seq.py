"""019 消息序号 messages.seq（D140：会话内单调递增）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Integer


async def upgrade(ctx):
    await ctx.add_column("messages", "seq", Integer, server_default=0)
