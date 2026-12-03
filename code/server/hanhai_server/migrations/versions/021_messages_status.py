"""021 消息结束状态 messages.status（D140：done / error / truncated / cancelled）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("messages", "status", String(16), server_default="done")
