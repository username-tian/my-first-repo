"""迁移上下文（D160）：每条迁移的 upgrade(ctx) 只经它看库、改库。

- 改库一律走 SQLAlchemy 构造，由连接的方言编译成 DDL：标识符由方言加引号、默认值按方言出字面量
  （PostgreSQL 的 BOOLEAN DEFAULT true / SQLite 的 DEFAULT 1），不拼外部输入；
- 查库走方言反射（SQLite 读 PRAGMA table_info，PostgreSQL 读系统目录）——has_table / has_column /
  has_index 是迁移幂等的基础：已经有了就跳过，老库、新库、重复执行都安全；
- dry(...) 造一个不连库的上下文：按指定方言编译、把语句收进列表。单测用它把每条迁移在 postgresql
  方言下过一遍（不连任何 PG 实例）。
"""
import re
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

_IDENT = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def _ident(kind: str, name: str) -> str:
    """表名 / 列名 / 索引名只认小写下划线标识符。迁移里的名字全是代码里的字面量，这道校验是兜底：
    哪怕将来有人把外部输入当列名传进来，也在这里被拒，进不了 DDL。"""
    if not isinstance(name, str) or not _IDENT.fullmatch(name):
        raise ValueError(f"迁移里的{kind}不是合法标识符：{name!r}")
    return name


def _default_clause(value):
    """server_default → 方言能编译的子句：布尔走 true()/false()，其余按字面量绑定（DDL 编译时内联）。"""
    if value is None:
        return None
    if value is True:
        return sa.true()
    if value is False:
        return sa.false()
    return sa.literal(value)


def _column_ddl(column, dialect) -> str:
    """列定义（名字、类型、默认值、可空）按方言编译。"""
    return str(sa.schema.CreateColumn(column).compile(dialect=dialect))


@dataclass(frozen=True)
class TableInfo:
    """一张表现在的样子（反射结果）：列名集合、索引名 → 列名元组。"""
    columns: frozenset
    indexes: dict


class MemorySchema:
    """不连库的「库结构」——dry 模式的反射来源。add_column / create_index 会把改动记进来，
    所以同一组迁移连跑两遍，第二遍应当什么都不发（幂等）。"""

    def __init__(self, tables=None):
        self.tables: dict = dict(tables or {})

    @classmethod
    def from_metadata(cls, metadata, *, without=()):
        """按 ORM 模型造结构；without 里的 (表, 列) 当作还不存在——模拟「补这几列之前」的老库。"""
        tables = {}
        for tname, table in metadata.tables.items():
            cols = frozenset(c.name for c in table.columns if (tname, c.name) not in without)
            idx = {ix.name: tuple(c.name for c in ix.columns) for ix in table.indexes}
            tables[tname] = TableInfo(cols, idx)
        return cls(tables)

    @classmethod
    def tables_only(cls, metadata):
        """全部表都在、但一张表的列都是空的——用来问「这些迁移到底会补哪些列」。"""
        return cls({tname: TableInfo(frozenset(), {}) for tname in metadata.tables})

    async def table(self, name):
        return self.tables.get(name)

    def add_table(self, table):
        self.tables[table.name] = TableInfo(frozenset(c.name for c in table.columns),
                                            {ix.name: tuple(c.name for c in ix.columns) for ix in table.indexes})

    def add_column(self, table, column):
        info = self.tables[table]
        self.tables[table] = TableInfo(info.columns | {column}, info.indexes)

    def add_index(self, table, name, columns):
        info = self.tables[table]
        self.tables[table] = TableInfo(info.columns, {**info.indexes, name: tuple(columns)})


def _reflect(sync_conn, name):
    insp = sa.inspect(sync_conn)
    if not insp.has_table(name):
        return None
    return TableInfo(frozenset(c["name"] for c in insp.get_columns(name)),
                     {i["name"]: tuple(i["column_names"] or ()) for i in insp.get_indexes(name)})


class _DbReflect:
    """真库的反射：同一条连接、同一个事务里问，看到的就是这条迁移自己刚做的改动。"""

    def __init__(self, conn):
        self._conn = conn

    async def table(self, name):
        return await self._conn.run_sync(_reflect, name)


class MigrationContext:
    def __init__(self, conn: AsyncConnection | None, *, dialect=None, reflect=None):
        self.conn = conn                                   # 异步连接；dry 模式下是 None
        self.dialect = dialect or conn.dialect
        self.name = self.dialect.name                      # "sqlite" / "postgresql"
        self.is_pg = self.name == "postgresql"
        self._reflect = reflect if reflect is not None else _DbReflect(conn)
        self.statements: list = []                         # 本条迁移发出的每条语句（方言编译后的文本）
        self.operations: list = []                         # 做了什么：("create_all",) / ("add_column", 表, 列, 类型) / ("create_index", 表, 名, 列)
        self.last_sql = ""                                 # 最后一条语句——失败时写进报错

    @classmethod
    def dry(cls, dialect, schema):
        """不连库的上下文：按 dialect 编译、语句收进 statements，反射问 schema（MemorySchema）。"""
        return cls(None, dialect=dialect, reflect=schema)

    def sql_of(self, statement) -> str:
        return str(statement.compile(dialect=self.dialect, compile_kwargs={"literal_binds": True}))

    async def execute(self, statement, params=None) -> None:
        """执行一条语句（SQLAlchemy 构造或 text()，数据用绑定参数）。dry 模式只编译、不执行。"""
        if params:
            self.last_sql = str(statement.compile(dialect=self.dialect))     # 带参数的语句不内联值
        else:
            self.last_sql = self.sql_of(statement)
        self.statements.append(self.last_sql)
        if self.conn is not None:
            await self.conn.execute(statement, params)

    async def create_all(self) -> None:
        """按当前 ORM 模型（db.Base.metadata）建缺的表；已存在的表不动（不补列、不补索引——那是后面
        各条迁移的事）。只有基线（001）用它。"""
        from .. import db
        metadata = db.Base.metadata
        self.last_sql = "create_all"
        self.operations.append(("create_all",))
        if self.conn is not None:
            await self.conn.run_sync(metadata.create_all)
            return
        for table in metadata.sorted_tables:               # dry：缺的表逐张编译出来，并记进 schema
            if await self.has_table(table.name):
                continue
            self.statements.append(self.sql_of(sa.schema.CreateTable(table)))
            self._reflect.add_table(table)

    async def create_table(self, table) -> bool:
        """按 ORM 模型建一张表（db.py 里先定义好）；表已存在就跳过。返回是否真的建了。
        新增一张表的迁移用它；只有基线（001）才用 create_all 一次建全部。"""
        from .. import db
        table = _ident("表名", table)
        if await self.has_table(table):
            return False
        if table not in db.Base.metadata.tables:
            raise ValueError(f"ORM 模型里没有表 {table}：新表先写进 db.py，再在迁移里建")
        stmt = sa.schema.CreateTable(db.Base.metadata.tables[table])
        await self.execute(stmt)
        self.operations.append(("create_table", table))
        if isinstance(self._reflect, MemorySchema):
            self._reflect.add_table(db.Base.metadata.tables[table])
        return True

    async def has_table(self, table) -> bool:
        return await self._reflect.table(_ident("表名", table)) is not None

    async def columns(self, table) -> frozenset:
        info = await self._reflect.table(table)
        return info.columns if info else frozenset()

    async def has_column(self, table, column) -> bool:
        return _ident("列名", column) in await self.columns(_ident("表名", table))

    async def has_index(self, table, name) -> bool:
        info = await self._reflect.table(_ident("表名", table))
        return bool(info) and _ident("索引名", name) in info.indexes

    async def add_column(self, table, column, type_, *, server_default=None) -> bool:
        """给已有的表补一列（可空；server_default 给存量行和没带这一列的旧代码兜底）。列已存在就跳过。
        返回是否真的加了。"""
        table, column = _ident("表名", table), _ident("列名", column)
        if await self.has_column(table, column):
            return False
        col = sa.Column(column, type_, server_default=_default_clause(server_default))
        stmt = sa.DDL("ALTER TABLE %(table)s ADD COLUMN %(col)s",
                      context={"table": self.dialect.identifier_preparer.format_table(sa.Table(table, sa.MetaData())),
                               "col": _column_ddl(col, self.dialect)})
        await self.execute(stmt)
        self.operations.append(("add_column", table, column, col.type))
        if isinstance(self._reflect, MemorySchema):
            self._reflect.add_column(table, column)
        return True

    async def create_index(self, table, name, *columns, unique=False, postgresql_ops=None) -> bool:
        """建普通索引（PG 可用 postgresql_ops 指定操作符类）；同名索引已存在就跳过。返回是否真的建了。"""
        table, name = _ident("表名", table), _ident("索引名", name)
        columns = tuple(_ident("列名", c) for c in columns)
        if not columns:
            raise ValueError("create_index 至少要给一列")
        if postgresql_ops and not self.is_pg:
            raise ValueError("postgresql_ops 只在 PostgreSQL 上有意义")
        if await self.has_index(table, name):
            return False
        tbl = sa.Table(table, sa.MetaData(), *[sa.Column(c, sa.Integer) for c in columns])
        idx = sa.Index(name, *(tbl.c[c] for c in columns), unique=bool(unique),
                       **({"postgresql_ops": postgresql_ops} if postgresql_ops else {}))
        await self.execute(sa.schema.CreateIndex(idx))
        self.operations.append(("create_index", table, name, columns))
        if isinstance(self._reflect, MemorySchema):
            self._reflect.add_index(table, name, columns)
        return True
