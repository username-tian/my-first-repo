"""017 手动上下文压缩：截止消息号 conversations.ctx_upto（D127；id 不大于它的消息不再送模型，0 = 未压缩）。
原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Integer


async def upgrade(ctx):
    await ctx.add_column("conversations", "ctx_upto", Integer, server_default=0)
