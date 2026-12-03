"""007 改密吊销旧会话的时间点 users.pwd_changed_at（毫秒；早于此时间签发的 token 失效）。

原启动时的轻量 ALTER 写的是 INTEGER；模型是 BigInteger（PG 上毫秒时间戳会溢出 int32），这里按模型补列。"""
from sqlalchemy import BigInteger


async def upgrade(ctx):
    await ctx.add_column("users", "pwd_changed_at", BigInteger, server_default=0)
