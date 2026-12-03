"""031 PostgreSQL 热路径索引。原 main.py「生产库就绪度」里的 CREATE INDEX IF NOT EXISTS，D160 收编为版本化迁移：
ORM 建表不补索引，切片 / 条目 / 消息 / 通知等表的外键与过滤列在 PG 下按归属过滤会全表扫描。只在 PostgreSQL 上执行
（SQLite 回落一直没有这组索引，保持原样）。"""


async def upgrade(ctx):
    if not ctx.is_pg:
        return
    await ctx.create_index("chunks", "ix_chunks_doc_id", "doc_id")
    # D152 词法倒排：复合主键已覆盖按词项查找；这一条供「按切片找词项 / 删级联 / 查缺」用
    await ctx.create_index("chunk_terms", "ix_chunk_terms_chunk_id", "chunk_id")
    await ctx.create_index("documents", "ix_documents_kb_id", "kb_id")
    await ctx.create_index("messages", "ix_messages_conv_id", "conv_id")
    await ctx.create_index("conversations", "ix_conversations_username", "username")
    await ctx.create_index("notifications", "ix_notifications_username", "username")
    await ctx.create_index("usage_logs", "ix_usage_logs_day", "day")
    await ctx.create_index("sched_runs", "ix_sched_runs_task_id", "task_id")
    await ctx.create_index("login_sessions", "ix_login_sessions_username", "username")
    await ctx.create_index("audit_logs", "ix_audit_logs_ts", "ts")
    # 审计时间按「YYYY-MM-DD%」做前缀匹配（大屏今日动作）：非 C 区域设置下普通索引不吃 LIKE 前缀，
    # 需要 text_pattern_ops 变体
    await ctx.create_index("audit_logs", "ix_audit_logs_ts_pattern", "ts",
                           postgresql_ops={"ts": "text_pattern_ops"})
    await ctx.create_index("team_members", "ix_team_members_username", "username")
    await ctx.create_index("kb_grants", "ix_kb_grants_team_id", "team_id")
