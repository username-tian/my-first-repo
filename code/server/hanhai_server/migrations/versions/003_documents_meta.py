"""003 条目元数据 documents.meta（url / csv / filename 等类型化信息，JSON）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import JSON


async def upgrade(ctx):
    await ctx.add_column("documents", "meta", JSON, server_default="{}")
