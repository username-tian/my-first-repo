"""025 绑定知识库的用途 agents.kb_mode（D156：basis 依据 / ref 参考）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("agents", "kb_mode", String(16), server_default="ref")
