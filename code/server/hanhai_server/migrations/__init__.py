"""数据库版本化迁移（D160）：建表、补列、补索引按版本号逐条执行并留记录——升级时新旧版本共用同一个库。

- upgrade()：把库升到最新（main.lifespan 启动最前面调用；命令行 python -m hanhai_server.migrate upgrade）。
  已有的老库第一次执行时只做登记（结构已是最新，已有的列 / 表不动），之后每次启动读一遍记录即返回；
- status()：当前版本、待执行列表、校验告警（命令行 migrate status）；
- pgvector_ready()：向量列 / HNSW 索引的期望状态，每次启动补齐、失败只告警（不是迁移，原因见 pgvector.py）；
- 加迁移：在 versions/ 下新建 NNN_<slug>.py，暴露 async upgrade(ctx)，ctx 的助手见 context.py。
  已应用的迁移文件不要回头改（校验和会变，启动告警）。只前进，回退靠备份——见 docs/升级与迁移.md。
"""
from .context import MemorySchema, MigrationContext, TableInfo
from .pgvector import pgvector_ready
from .runner import (VERSIONS_DIR, Migration, MigrationError, Status, UpgradeResult, applied_rows, close,
                     db_label, hide_secrets, load_migrations, schema_migrations, status, upgrade, verify)

__all__ = ["VERSIONS_DIR", "MemorySchema", "Migration", "MigrationContext", "MigrationError", "Status",
           "TableInfo", "UpgradeResult", "applied_rows", "close", "db_label", "hide_secrets", "load_migrations",
           "pgvector_ready", "schema_migrations", "status", "upgrade", "verify"]
