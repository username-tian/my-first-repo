"""002 条目类型 documents.kind（doc/table/link/file）。原 main.py 启动时的轻量 ALTER，D160 收编为版本化迁移。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("documents", "kind", String(16), server_default="doc")
