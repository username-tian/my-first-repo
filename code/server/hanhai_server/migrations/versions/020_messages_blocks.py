"""020 消息内容块 messages.blocks（D140：[{type:text|tool|citations|chart|artifact,…}]，JSON，可空）。原启动时的轻量 ALTER，D160 收编。"""
from sqlalchemy import JSON


async def upgrade(ctx):
    await ctx.add_column("messages", "blocks", JSON)
