"""004 条目停用位 documents.enabled（停用后不进检索，保留可审计）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import Boolean


async def upgrade(ctx):
    await ctx.add_column("documents", "enabled", Boolean, server_default=True)
