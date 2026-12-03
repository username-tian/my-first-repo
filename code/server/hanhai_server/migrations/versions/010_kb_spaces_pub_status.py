"""010 个人库发布状态 kb_spaces.pub_status（private → pending_leader → pending_sec → published / rejected）。
原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("kb_spaces", "pub_status", String(16), server_default="published")
