"""014 最近活跃时间 users.last_active（毫秒；会话与账号策略里不活跃禁用的依据）。

原启动时的轻量 ALTER 写的是 INTEGER；模型是 BigInteger（PG 上毫秒时间戳会溢出 int32），这里按模型补列。"""
from sqlalchemy import BigInteger


async def upgrade(ctx):
    await ctx.add_column("users", "last_active", BigInteger, server_default=0)
