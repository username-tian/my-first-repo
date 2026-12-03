"""023 批量入库任务类型 kb_ingest_jobs.kind（D152：ingest 批量入库 / reindex 按库重建切片索引）。
原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import String


async def upgrade(ctx):
    await ctx.add_column("kb_ingest_jobs", "kind", String(16), server_default="ingest")
