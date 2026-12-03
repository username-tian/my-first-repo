"""数据库版本化迁移的执行器（D160）。

- versions/NNN_<slug>.py 每个文件一条迁移，暴露 async upgrade(ctx)（ctx 见 context.py）；版本号 = 文件名
  前三位，按序执行；
- schema_migrations 表记每一条的版本、名字、迁移文件校验和、应用时间、应用时的应用版本号；
- 一条迁移一个事务：SQLite 先 BEGIN IMMEDIATE（拿到写锁再读结构——先查后改才是原子的；deferred 事务
  在首条写语句之前不持锁，两个进程同时启动会都判「列不存在」），PostgreSQL 普通事务（DDL 可回滚），
  开头先锁 schema_migrations——多实例同时首启时排队，而不是抢跑同一条；
- 失败即停：抛 MigrationError（哪一条、什么错、最后一条语句）。这一条已整体回滚、前面的已提交，
  修好后再执行会从这一条接着跑，不会半截往下走；
- 已应用的迁移文件被改 → 启动时告警（log.warning + 返回值里带上），不自动改库。

入口：服务启动时 main.lifespan 调 upgrade()；命令行 python -m hanhai_server.migrate status|upgrade。
回退原则：只前进，回退靠备份（见 docs/升级与迁移.md）。
"""
import datetime as dt
import hashlib
import importlib.util
import logging
import pathlib
import re
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncConnection

from .context import MigrationContext

log = logging.getLogger(__name__)

VERSIONS_DIR = pathlib.Path(__file__).resolve().parent / "versions"
_NAME_RE = re.compile(r"(\d{3})_([a-z][a-z0-9_]*)\.py")

schema_migrations = sa.Table(
    "schema_migrations", sa.MetaData(),
    sa.Column("version", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("name", sa.String(128), nullable=False),
    sa.Column("checksum", sa.String(64), nullable=False),
    sa.Column("applied_at", sa.String(32), nullable=False),
    sa.Column("app_version", sa.String(32), nullable=False),
)
# 多实例同时启动时让同一条迁移排队：事务级锁，提交 / 回滚即释放；EXCLUSIVE 挡得住别的迁移的锁请求，
# 不挡普通读。拿不到锁不是致命问题（见 _apply：退回不加锁执行），所以单独一个异常类型
_LOCK_SQL = sa.text('LOCK TABLE "schema_migrations" IN EXCLUSIVE MODE')


class MigrationError(RuntimeError):
    """迁移做不下去。库停在这一条之前：这一条已整体回滚，前面的已提交；修好后再执行从这一条接着跑。"""

    def __init__(self, what: str, cause: BaseException | None = None, last_sql: str = ""):
        self.what, self.cause, self.last_sql = what, cause, last_sql
        text = what
        if cause is not None:
            detail = hide_secrets(str(cause)).strip() or "（没有错误文案）"
            text = f"{what} → {type(cause).__name__}: {detail}"
        if last_sql:
            text = f"{text}（这条迁移最后执行的语句：{last_sql[:200]}）"
        super().__init__(text)


_URL_USERINFO = re.compile(r"://[^\s/]*@")


def hide_secrets(text) -> str:
    """报错文案里不许带出连接串里的用户名 / 口令（URL 解析失败一类错误会原样回显）：://…@ 整段抹掉。"""
    return _URL_USERINFO.sub("://***@", str(text))


class _LockUnavailable(Exception):
    """PostgreSQL 上锁 schema_migrations 失败——事务已中止，回滚后不带锁重试这一条。"""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str            # 文件名去掉 .py，如 002_documents_kind
    checksum: str        # 文件内容 sha256（换行统一成 LF 后算）——记进 schema_migrations
    path: pathlib.Path
    doc: str             # 模块说明第一行（status / 升级日志用）
    upgrade: object      # async def upgrade(ctx)


def checksum_of(path) -> str:
    """迁移文件的内容哈希。BOM 与 CRLF 不算内容（同一份文件在 Windows / Linux 检出后必须算出同一个值），
    除此之外改任何字符——包括注释——都会变：已应用的迁移文件是历史存档，不要回头改。"""
    source = pathlib.Path(path).read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _load(version: int, path: pathlib.Path) -> Migration:
    name = path.stem
    spec = importlib.util.spec_from_file_location(f"hanhai_server.migrations.versions.{name}", path)
    if spec is None or spec.loader is None:
        raise MigrationError(f"迁移文件读不了：{path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module          # 让文件里的 dataclasses / 类型注解能按模块名找回自己
    try:
        spec.loader.exec_module(module)
    except Exception as e:  # noqa: BLE001
        raise MigrationError(f"迁移文件导入失败：{path.name}", e) from e
    upgrade = getattr(module, "upgrade", None)
    if not callable(upgrade):
        raise MigrationError(f"迁移文件没有 upgrade(ctx)：{path.name}")
    doc = (module.__doc__ or "").strip().splitlines()[0] if (module.__doc__ or "").strip() else name
    return Migration(version, name, checksum_of(path), path, doc.strip(), upgrade)


def load_migrations(directory=None) -> list[Migration]:
    """读出全部迁移，按版本号升序。版本号重复、文件名不合规则直接报错（一条都跑不了比悄悄漏跑强）。"""
    directory = pathlib.Path(directory) if directory is not None else VERSIONS_DIR
    found: dict = {}
    for path in sorted(directory.glob("*.py")):
        if path.name == "__init__.py":
            continue
        match = _NAME_RE.fullmatch(path.name)
        if not match:
            raise MigrationError(f"迁移文件名须是 NNN_<slug>.py（三位版本号 + 小写下划线名）：{path.name}")
        version = int(match.group(1))
        if version in found:
            raise MigrationError(f"迁移版本号重复：{version:03d}（{found[version].path.name} 与 {path.name}）")
        found[version] = _load(version, path)
    return [found[v] for v in sorted(found)]


def verify(rows: dict, migrations) -> list[str]:
    """库里的记录 ↔ 代码里的文件 对不对得上：文件被删 / 改名 / 改内容都列出来。只告警，不改库。"""
    known = {m.version: m for m in migrations}
    out = []
    for version in sorted(rows):
        row = rows[version]
        mig = known.get(version)
        if mig is None:
            out.append(f"库里记着 {version:03d}（{row.name}）已应用，但代码里没有这个迁移文件——被删或被改号了？")
            continue
        if mig.name != row.name:
            out.append(f"{version:03d} 的文件名与库里记的不一致（库里 {row.name}，代码 {mig.name}）")
        if mig.checksum != row.checksum:
            out.append(f"已应用的迁移 {mig.name} 文件内容变了（应用时 {row.checksum[:12]}…，现在 {mig.checksum[:12]}…）"
                       "——已应用的迁移是历史存档，不要回头改；不会自动改库，请人工核对")
    return out


# ---------- 执行 ----------

@asynccontextmanager
async def _txn(engine: AsyncEngine):
    """一条迁移一个事务。SQLite 手工 BEGIN IMMEDIATE（SQLAlchemy 不替 SQLite 发 BEGIN，pysqlite 的
    deferred 事务要到首条写语句才拿锁，且 DDL 不在它的隐式事务里）；PostgreSQL 就是普通事务。"""
    async with engine.connect() as conn:
        if conn.dialect.name == "sqlite":
            raw = await conn.get_raw_connection()
            cursor = await raw.driver_connection.execute("BEGIN IMMEDIATE")
            await cursor.close()
        async with conn.begin():
            yield conn


def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _app_version() -> str:
    """应用版本号（记进 schema_migrations.app_version）。单一来源是 main.APP_VERSION；懒 import——
    服务进程里它早已装配好，命令行进程里为此装配一次应用与 bootstrap 同口径。"""
    from .. import main
    return str(getattr(main, "APP_VERSION", ""))


def _default_engine() -> AsyncEngine:
    from .. import db
    return db.engine


def db_label(engine) -> str:
    """给人看的库名。连接串里有口令，一律不打印；SQLite 只带文件路径。"""
    if engine.dialect.name == "sqlite":
        return f"SQLite（{engine.url.database}）"
    return "PostgreSQL"


async def close() -> None:
    """命令行收尾：关掉连接池再退出。"""
    await _default_engine().dispose()


async def _has_table(engine: AsyncEngine, name: str) -> bool:
    async with engine.connect() as conn:
        return await conn.run_sync(lambda c: sa.inspect(c).has_table(name))


async def _ensure_table(engine: AsyncEngine) -> bool:
    """建 schema_migrations（幂等）。返回这次是否新建。"""
    if await _has_table(engine, schema_migrations.name):
        return False
    try:
        async with _txn(engine) as conn:
            await conn.execute(sa.schema.CreateTable(schema_migrations, if_not_exists=True))
    except Exception:  # noqa: BLE001
        # 两个进程同时首启，对方抢先建了表（PG 下 IF NOT EXISTS 仍可能撞 pg_type 唯一键）——表在就行
        if not await _has_table(engine, schema_migrations.name):
            raise
    return True


async def applied_rows(engine: AsyncEngine) -> dict:
    """已应用的记录：版本号 → 行。没有 schema_migrations 表时是空字典。"""
    if not await _has_table(engine, schema_migrations.name):
        return {}
    async with engine.connect() as conn:
        return {int(r.version): r for r in (await conn.execute(
            sa.select(schema_migrations).order_by(schema_migrations.c.version))).all()}


async def _lock(conn: AsyncConnection) -> None:
    try:
        await conn.execute(_LOCK_SQL)
    except Exception as e:  # noqa: BLE001
        raise _LockUnavailable(f"{type(e).__name__}: {str(e).strip()[:200]}") from e


async def _apply(engine: AsyncEngine, mig: Migration, app_version: str) -> bool:
    """跑一条迁移；返回是否是这次应用上去的（等锁期间别的进程已经应用了则 False）。"""
    attempts = (True, False) if engine.dialect.name == "postgresql" else (False,)
    for use_lock in attempts:
        try:
            return await _apply_once(engine, mig, app_version, use_lock)
        except _LockUnavailable as e:
            log.warning("[hanhai] 迁移互斥锁拿不到（%s）：退回不加锁执行——多实例同时首启时可能互相抢跑", e)
    return False        # 不会到这：第二轮不带锁，不再抛 _LockUnavailable


async def _apply_once(engine: AsyncEngine, mig: Migration, app_version: str, use_lock: bool) -> bool:
    ctx = None
    try:
        async with _txn(engine) as conn:
            if use_lock:
                await _lock(conn)
            pending = sa.select(schema_migrations.c.version).where(schema_migrations.c.version == mig.version)
            if (await conn.execute(pending)).first() is not None:
                return False      # 拿到锁 / 写锁之后再看一眼：别的进程已经把这一条记上了
            ctx = MigrationContext(conn)
            await mig.upgrade(ctx)
            await conn.execute(sa.insert(schema_migrations).values(
                version=mig.version, name=mig.name, checksum=mig.checksum,
                applied_at=_now(), app_version=app_version))
    except _LockUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        last = ctx.last_sql if ctx is not None else ""
        err = MigrationError(
            f"迁移 {mig.name}（{mig.path.name}）失败：这一条已整体回滚，库停在它之前；修好后再执行会从这一条接着跑",
            e, last)
        log.error("[hanhai] %s", err)        # 启动日志默认只收 WARNING 及以上——关键信息不能只埋在 traceback 末尾
        raise err from e
    return True


@dataclass(frozen=True)
class UpgradeResult:
    before: int                              # 执行前的当前版本（0 = 一条都没记）
    current: int                             # 执行后的当前版本
    applied: tuple                           # 这次应用上去的 Migration
    skipped: tuple                           # 等锁期间别的进程已应用，本进程跳过的
    warnings: tuple                          # 校验告警（文件被改 / 被删 / 改名），不改库
    legacy: bool = False                     # 执行前没有 schema_migrations、但业务表已经在（老库纳入版本管理）

    def summary(self) -> str:
        """给启动日志的一句话；没事做（已是最新、也没有告警）返回空串。"""
        n = len(self.applied) + len(self.skipped)
        if not n:
            return ""
        if self.legacy:
            return (f"数据库迁移：老库纳入版本管理 → {self.current:03d}（登记 {n} 条；缺的补上、已有的不动）")
        if self.before == 0:
            return f"数据库迁移：新库建到 {self.current:03d}（{n} 条）"
        return f"数据库迁移：{self.before:03d} → {self.current:03d}（应用 {n} 条）"


@dataclass(frozen=True)
class Status:
    database: str                            # 库名（不含连接串）
    current: int                             # 当前版本（0 = 没有任何记录）
    rows: tuple                              # 已应用的记录行（按版本）
    pending: tuple                           # 待执行的 Migration
    warnings: tuple                          # 校验告警
    has_tables: bool = False                 # 业务表在不在——「没有记录」是空库还是老库没纳管，靠它区分


async def upgrade(engine: AsyncEngine | None = None, migrations=None) -> UpgradeResult:
    """把库升到最新版本。engine / migrations 默认取应用自己的引擎与 versions/ 目录（单测可以换）。"""
    engine = engine if engine is not None else _default_engine()
    migs = list(migrations) if migrations is not None else load_migrations()
    # 「老库」= 没有 schema_migrations、但业务表已经在（拿最早就有的 users 表当标志）
    legacy = await _ensure_table(engine) and await _has_table(engine, "users")
    rows = await applied_rows(engine)
    warnings = tuple(verify(rows, migs))
    for w in warnings:
        log.warning("[hanhai] 迁移校验告警：%s", w)
    app_version = _app_version()
    applied, skipped = [], []
    for mig in migs:
        if mig.version in rows:
            continue
        if await _apply(engine, mig, app_version):
            applied.append(mig)
            log.info("[hanhai] 已应用迁移 %s（%s）", mig.name, mig.doc)
        else:
            skipped.append(mig)
    current = max([*rows, *(m.version for m in applied), *(m.version for m in skipped)], default=0)
    return UpgradeResult(before=max(rows, default=0), current=current, applied=tuple(applied),
                         skipped=tuple(skipped), warnings=warnings, legacy=legacy)


async def status(engine: AsyncEngine | None = None, migrations=None) -> Status:
    """只读：当前版本、待执行列表、校验告警。"""
    engine = engine if engine is not None else _default_engine()
    migs = list(migrations) if migrations is not None else load_migrations()
    rows = await applied_rows(engine)
    return Status(database=db_label(engine), current=max(rows, default=0),
                  rows=tuple(rows[v] for v in sorted(rows)),
                  pending=tuple(m for m in migs if m.version not in rows),
                  warnings=tuple(verify(rows, migs)),
                  has_tables=await _has_table(engine, "users"))
