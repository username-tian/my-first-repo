"""026 结构化切片的上下文行 chunks.ctx（D157：「文档 › 章节 › 页码」；可空，存量切片没有）。
原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Text


async def upgrade(ctx):
    await ctx.add_column("chunks", "ctx", Text)
