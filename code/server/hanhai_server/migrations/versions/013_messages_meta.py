"""013 对话消息扩展信息 messages.meta（对话转文档的产物标记等，JSON）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import JSON


async def upgrade(ctx):
    await ctx.add_column("messages", "meta", JSON, server_default="{}")
