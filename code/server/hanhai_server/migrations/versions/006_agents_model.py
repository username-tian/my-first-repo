"""006 助手绑定对话模型 agents.model（空 = 用户自选）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("agents", "model", String(64), server_default="")
