"""005 库选向量化模型 kb_spaces.embed_model（空 = 系统默认）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("kb_spaces", "embed_model", String(64), server_default="")
