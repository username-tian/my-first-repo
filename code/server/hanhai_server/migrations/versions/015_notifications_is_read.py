"""015 通知已读位 notifications.is_read（D118：账号级未读数 / 逐条已读）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Integer


async def upgrade(ctx):
    await ctx.add_column("notifications", "is_read", Integer, server_default=0)
