"""024 自建专家 / 技能绑定的知识库 agents.kb_ids（D156：库 id 列表，JSON）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import JSON


async def upgrade(ctx):
    await ctx.add_column("agents", "kb_ids", JSON)
