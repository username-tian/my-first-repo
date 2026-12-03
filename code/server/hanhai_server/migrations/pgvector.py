"""pgvector 能力就绪度（D80；D160 起从 main.py 挪到这里）：不是版本化迁移，是「每次启动补齐」的期望状态。

为什么不做成迁移：向量列 / HNSW 索引是可选能力——没就绪时检索自动回落内存余弦（retrieval 的向量 SQL 腿
外面有 try），而装扩展要权限、要镜像里有 pgvector，条件不满足是常态之一。做进迁移就成「失败即停」，
会把启动挡死，而且失败之后不会再试。这里保持原口径：PostgreSQL 上每次启动三条幂等 DDL，各自一个事务，
失败只告警。SQLite 回落没有这一列，直接返回。
"""
import logging

import sqlalchemy as sa

log = logging.getLogger(__name__)

_PGVECTOR_DDL = (
    "CREATE EXTENSION IF NOT EXISTS vector",
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS vec vector(1024)",
    "CREATE INDEX IF NOT EXISTS idx_chunks_vec_hnsw ON chunks USING hnsw (vec vector_cosine_ops)",
)


async def pgvector_ready(engine=None) -> int:
    """补齐向量列与索引，返回成功的条数（非 PostgreSQL 恒为 0）。失败只告警，不阻断启动。"""
    from .. import db
    engine = engine if engine is not None else db.engine
    if engine.dialect.name != "postgresql":
        return 0
    done = 0
    for ddl in _PGVECTOR_DDL:
        try:
            async with engine.begin() as conn:
                await conn.execute(sa.text(ddl))
            done += 1
        except Exception as e:  # noqa: BLE001
            log.warning("[hanhai] 生产库 DDL 未就绪（请排查）：%s… → %s", ddl[:72], str(e)[:160])
    return done
