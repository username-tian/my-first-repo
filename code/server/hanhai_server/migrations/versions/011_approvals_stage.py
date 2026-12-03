"""011 审批双审阶段 approvals.stage（1 = 内容审，2 = 保密审）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Integer


async def upgrade(ctx):
    await ctx.add_column("approvals", "stage", Integer, server_default=1)
