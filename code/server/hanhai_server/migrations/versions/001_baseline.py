"""001 基线：按当前 ORM 模型（db.py）建全部表。新库一步建到最新结构；已有库只补后来新增的表，已有的表不动
（缺的列由后面各条补）。D160 数据库版本化迁移的第一条。"""


async def upgrade(ctx):
    await ctx.create_all()
