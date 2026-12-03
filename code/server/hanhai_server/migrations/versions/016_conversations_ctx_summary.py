"""016 手动上下文压缩：早期轮次摘要 conversations.ctx_summary（D127；原文不删，可随时撤销）。
原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Text


async def upgrade(ctx):
    await ctx.add_column("conversations", "ctx_summary", Text, server_default="")
