"""029 定时任务的多选知识库 sched_tasks.kb_ids（D158：完整清单，JSON；kb_id 恒等于其首个）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import JSON


async def upgrade(ctx):
    await ctx.add_column("sched_tasks", "kb_ids", JSON)
