"""008 个人库归属人 kb_spaces.owner。原启动时的轻量 ALTER（社交与库生命周期），D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("kb_spaces", "owner", String(64), server_default="")
