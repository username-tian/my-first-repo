"""009 库的发布归属组织 kb_spaces.org_id（0 = 无）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Integer


async def upgrade(ctx):
    await ctx.add_column("kb_spaces", "org_id", Integer, server_default=0)
