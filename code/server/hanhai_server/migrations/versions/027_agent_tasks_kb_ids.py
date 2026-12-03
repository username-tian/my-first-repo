"""027 智能任务限定的知识库 agent_tasks.kb_ids（D158：库 id 清单，JSON；空 = 不限定）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import JSON


async def upgrade(ctx):
    await ctx.add_column("agent_tasks", "kb_ids", JSON)
