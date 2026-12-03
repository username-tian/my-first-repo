"""022 所属提问号 messages.parent_id（D140；可空，预留 regen 分支链）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Integer


async def upgrade(ctx):
    await ctx.add_column("messages", "parent_id", Integer)
