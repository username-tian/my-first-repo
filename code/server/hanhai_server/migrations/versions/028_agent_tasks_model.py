"""028 智能任务指定的模型 agent_tasks.model（D158；空 = 该账号默认）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("agent_tasks", "model", String(64), server_default="")
