"""012 审批人 approvals.assignee（用户名 或 role:sec；空 = 旧数据默认 sec）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("approvals", "assignee", String(64), server_default="")
