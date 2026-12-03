# -*- coding: utf-8 -*-
"""数据库版本化迁移（D160）的单元测试——只连临时 SQLite（conftest 保险丝），不连任何 PG 实例。

a. 全新库 → 升到最新，schema_migrations 记录齐全；升出来的结构与 ORM create_all 一致；另走一遍命令行入口；
b. 模拟老库（旧版模型建表：缺后来补的列、缺后来新增的表，带数据）→ 升级后列在、数据原样、再跑一次幂等；
c. 已应用的迁移文件被改 / 被删 → 告警，库里的记录不动，后续迁移照常；
d. PG 方言：每条迁移的语句用 postgresql 方言编译（dry，不连库），没有 SQLite 专有语法，两种方言做同一件事，
   补的列与 db.py 模型逐一对得上，29 条历史 ALTER 与 13 个历史索引一条不少；
e. 中间一条失败 → 停在那一处（这条整体回滚、前面已提交），再次执行从断点接着跑；
另：SQLite 迁移事务一开始就持有写锁；两个执行者同时升级不重不漏；main.py 启动段只剩 upgrade()；
    lifespan 在 SQLite 上能走完。

运行：cd code && python -X utf8 -m pytest tests/unit/test_migrations.py -p no:cacheprovider -W ignore -q
"""
import ast
import asyncio
import logging
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from conftest import run_async
from sqlalchemy.dialects.postgresql import asyncpg as pg_asyncpg
from sqlalchemy.dialects.sqlite import aiosqlite as lite_aiosqlite
from sqlalchemy.ext.asyncio import create_async_engine

from hanhai_server import config, db, main, migrations
from hanhai_server.migrations import runner

SERVER = pathlib.Path(db.__file__).resolve().parents[1]
PG = pg_asyncpg.dialect()
LITE = lite_aiosqlite.dialect()

# D160 之前 main.py 启动段的 29 条轻量 ALTER 与 13 条 CREATE INDEX IF NOT EXISTS，按原顺序——收编后一条不能少
HISTORICAL_COLUMNS = [
    ("documents", "kind"), ("documents", "meta"), ("documents", "enabled"), ("kb_spaces", "embed_model"),
    ("agents", "model"), ("users", "pwd_changed_at"), ("kb_spaces", "owner"), ("kb_spaces", "org_id"),
    ("kb_spaces", "pub_status"), ("approvals", "stage"), ("approvals", "assignee"), ("messages", "meta"),
    ("users", "last_active"), ("notifications", "is_read"), ("conversations", "ctx_summary"),
    ("conversations", "ctx_upto"), ("conversations", "phase"), ("messages", "seq"), ("messages", "blocks"),
    ("messages", "status"), ("messages", "parent_id"), ("kb_ingest_jobs", "kind"), ("agents", "kb_ids"),
    ("agents", "kb_mode"), ("chunks", "ctx"), ("agent_tasks", "kb_ids"), ("agent_tasks", "model"),
    ("sched_tasks", "kb_ids"), ("sched_tasks", "model"),
]
HISTORICAL_INDEXES = [
    ("chunks", "ix_chunks_doc_id"), ("chunk_terms", "ix_chunk_terms_chunk_id"), ("documents", "ix_documents_kb_id"),
    ("messages", "ix_messages_conv_id"), ("conversations", "ix_conversations_username"),
    ("notifications", "ix_notifications_username"), ("usage_logs", "ix_usage_logs_day"),
    ("sched_runs", "ix_sched_runs_task_id"), ("login_sessions", "ix_login_sessions_username"),
    ("audit_logs", "ix_audit_logs_ts"), ("audit_logs", "ix_audit_logs_ts_pattern"),
    ("team_members", "ix_team_members_username"), ("kb_grants", "ix_kb_grants_team_id"),
]
# 模拟老库时从模型里拿掉的列与表（都是没建索引、没被外键引用的普通列），以及升级后老行上应有的默认值
LEGACY_MISSING = [
    ("documents", "kind"), ("documents", "enabled"), ("users", "last_active"), ("notifications", "is_read"),
    ("conversations", "phase"), ("messages", "blocks"), ("messages", "status"), ("chunks", "ctx"),
    ("agents", "kb_ids"), ("agents", "kb_mode"), ("sched_tasks", "model"), ("approvals", "assignee"),
]
LEGACY_DEFAULTS = {
    ("documents", "kind"): "doc", ("documents", "enabled"): 1, ("users", "last_active"): 0,
    ("notifications", "is_read"): 0, ("conversations", "phase"): "idle", ("messages", "blocks"): None,
    ("messages", "status"): "done", ("chunks", "ctx"): None, ("agents", "kb_ids"): None,
    ("agents", "kb_mode"): "ref", ("sched_tasks", "model"): "", ("approvals", "assignee"): "",
}
LEGACY_MISSING_TABLES = ("sandbox_jobs", "research_tasks")
LEGACY_SEEDED = ("kb_spaces", "documents", "users", "conversations", "messages", "chunks", "notifications",
                 "agents", "sched_tasks", "approvals")

_SQLITE_ONLY = ("PRAGMA", "AUTOINCREMENT", "SQLITE_MASTER", "WITHOUT ROWID", "`", "LAST_INSERT_ROWID")
_CONFIG_GLOBALS = ("LLM_MODEL_ENTRIES", "LLM_BASE_URL", "LLM_MODELS", "LLM_MODEL", "ROLE_MENU_OVERRIDES",
                   "CUSTOM_ROLES", "SESSION_POLICY")

_notes = sa.Table("mig_notes", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True),
                  sa.Column("body", sa.Text))
_tags = sa.Table("mig_tags", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))
_mig_t = sa.Table("mig_t", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))

_FILE_A = (
    '"""001 给 mig_t 补列 a。"""\n'
    "from sqlalchemy import Integer\n"
    "\n"
    "\n"
    "async def upgrade(ctx):\n"
    '    await ctx.add_column("mig_t", "a", Integer)\n'
)
_FILE_B = _FILE_A.replace("001", "002").replace("补列 a", "补列 b").replace('"a"', '"b"')


# ---------- 助手 ----------

def make_engine(path, timeout=5.0):
    """临时 SQLite 引擎，连接初始化与 db.py 同款（WAL / busy_timeout / 外键）。"""
    eng = create_async_engine(f"sqlite+aiosqlite:///{path}", connect_args={"timeout": timeout})

    @sa.event.listens_for(eng.sync_engine, "connect")
    def _pragmas(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    return eng


def mig(version, fn, name="probe"):
    """进程内造一条迁移（不落文件）：锁 / 并发 / 断点续跑这些场景直接给函数。"""
    return runner.Migration(version, f"{version:03d}_{name}", "0" * 64,
                            SERVER / f"{version:03d}_{name}.py", name, fn)


def _table_names(sync_conn):
    return set(sa.inspect(sync_conn).get_table_names())


def _shape(sync_conn, tname):
    info = sa.inspect(sync_conn)
    return (tuple(col["name"] for col in info.get_columns(tname)),
            tuple(sorted(ix["name"] for ix in info.get_indexes(tname))))


def _columns(sync_conn, tname):
    return [col["name"] for col in sa.inspect(sync_conn).get_columns(tname)]


async def tables_of(engine):
    async with engine.connect() as conn:
        return await conn.run_sync(_table_names)


async def shape_of(engine):
    """每张模型表的结构：(列名元组, 索引名元组)——用来比对「迁移建出来的」与「create_all 建出来的」。"""
    out = {}
    async with engine.connect() as conn:
        for tname in db.Base.metadata.tables:
            out[tname] = await conn.run_sync(_shape, tname)
    return out


async def columns_of(engine, table):
    async with engine.connect() as conn:
        return await conn.run_sync(_columns, table)


async def values_of(engine, table, column):
    """一张表某一列的全部取值（去重、排序）——看老行上的默认值落得对不对。"""
    async with engine.connect() as conn:
        return [r[0] for r in (await conn.execute(
            sa.select(sa.column(column).distinct()).select_from(sa.table(table)))).all()]


async def rows_of(engine, table, cols):
    """按列名取整表（按 id 排序），每行转元组——升级前后比这一次。"""
    async with engine.connect() as conn:
        stmt = sa.select(*[sa.column(c) for c in cols]).select_from(sa.table(table)).order_by(sa.column("id"))
        return [tuple(r) for r in (await conn.execute(stmt)).all()]


def _old_metadata(missing, missing_tables):
    """旧版本的结构：按现在的模型建表，但把后来补的列与后来新增的表拿掉。"""
    md = sa.MetaData()
    for name, table in db.Base.metadata.tables.items():
        if name not in missing_tables:
            table.to_metadata(md)
    for tname, cname in missing:
        md.tables[tname]._columns.remove(md.tables[tname].c[cname])
    return md


async def _seed_old_rows(conn, md):
    """老版本的应用用它当年的模型写进去的数据。"""
    t = md.tables
    await conn.execute(sa.insert(t["kb_spaces"]).values(name="制度库", scope="global"))
    await conn.execute(sa.insert(t["documents"]).values(kb_id=1, title="老条目甲"))
    await conn.execute(sa.insert(t["documents"]).values(kb_id=1, title="老条目乙"))
    await conn.execute(sa.insert(t["users"]).values(username="legacy_u", display_name="老用户", role="user"))
    await conn.execute(sa.insert(t["conversations"]).values(username="legacy_u", title="老会话"))
    await conn.execute(sa.insert(t["messages"]).values(conv_id=1, role="user", content="第一问"))
    await conn.execute(sa.insert(t["messages"]).values(conv_id=1, role="assistant", content="第一答"))
    await conn.execute(sa.insert(t["chunks"]).values(doc_id=1, chunk_no=1, content="老切片正文"))
    await conn.execute(sa.insert(t["notifications"]).values(username="legacy_u", title="老通知"))
    await conn.execute(sa.insert(t["agents"]).values(kind="skill", name="老技能"))
    await conn.execute(sa.insert(t["sched_tasks"]).values(username="legacy_u", kb_id=1, query="老定时任务"))
    await conn.execute(sa.insert(t["approvals"]).values(kind="skill", obj="老审批", applicant="legacy_u"))


async def _dry_all(dialect, schema, migs):
    """每条迁移在假库 schema 上按 dialect 跑一遍（不连库），返回 [(迁移, 上下文)]。"""
    out = []
    for m in migs:
        ctx = migrations.MigrationContext.dry(dialect, schema)
        await m.upgrade(ctx)
        out.append((m, ctx))
    return out


def _ops(run, kind):
    return [op for _, ctx in run for op in ctx.operations if op[0] == kind]


def _same_shape(a, b):
    """结构相同 = 每张表的列集合相同、索引相同。列的先后不比：补的列追加在表尾，而 create_all 按模型顺序排。"""
    return set(a) == set(b) and all((frozenset(a[t][0]), a[t][1]) == (frozenset(b[t][0]), b[t][1]) for t in a)


def _stmts(run):
    return [s for _, ctx in run for s in ctx.statements]


def _create_table(stmt):
    return stmt.lstrip().startswith("CREATE TABLE")


# ---------- a. 全新库 ----------

def test_fresh_sqlite_reaches_latest_and_records_everything(tmp_path):
    migs = migrations.load_migrations()
    n = len(migs)                                                  # 以后每加一条迁移，这里自动跟上
    assert migs[0].name == "001_baseline" and [m.version for m in migs] == list(range(1, n + 1))   # 连续不跳号
    assert n >= 31 and migs[30].name == "031_pg_hot_path_indexes"  # D160 收编的最后一条固定在 031

    async def go():
        eng = make_engine(tmp_path / "fresh.db")
        try:
            assert await tables_of(eng) == set()                      # 确实是空库
            res = await migrations.upgrade(eng)
            assert [m.version for m in res.applied] == [m.version for m in migs]
            assert res.legacy is False and (res.before, res.current) == (0, migs[-1].version)
            assert res.summary() == f"数据库迁移：新库建到 {migs[-1].version:03d}（{len(migs)} 条）"
            st = await migrations.status(eng)
            assert (st.current, st.pending, st.warnings) == (migs[-1].version, (), ())
            assert st.database.startswith("SQLite（") and st.database.endswith("fresh.db）")
            rows = await runner.applied_rows(eng)
            assert sorted(rows) == [m.version for m in migs]
            for m in migs:
                row = rows[m.version]
                assert (row.name, row.checksum) == (m.name, m.checksum)
                assert row.app_version == main.APP_VERSION and row.applied_at
            assert await tables_of(eng) == set(db.Base.metadata.tables) | {"schema_migrations"}
            # 再跑一次：一条都不动
            again = await migrations.upgrade(eng)
            assert (again.applied, again.summary()) == ((), "")
            assert sorted(await runner.applied_rows(eng)) == sorted(rows)
        finally:
            await eng.dispose()

    run_async(go())


def test_schema_built_by_migrations_equals_orm_create_all(tmp_path):
    """迁移建出来的库与 conftest / bootstrap 用的裸 create_all 建出来的库结构完全一样（列与索引）。"""

    async def go():
        via_mig = make_engine(tmp_path / "via_mig.db")
        via_ddl = make_engine(tmp_path / "via_ddl.db")
        try:
            await migrations.upgrade(via_mig)
            async with via_ddl.begin() as conn:
                await conn.run_sync(db.Base.metadata.create_all)
            return await shape_of(via_mig), await shape_of(via_ddl)
        finally:
            await via_mig.dispose()
            await via_ddl.dispose()

    a, b = run_async(go())
    assert a == b and len(a) == len(db.Base.metadata.tables)


def test_cli_status_then_upgrade_on_a_fresh_database(tmp_path):
    """python -m hanhai_server.migrate：读同一套库配置（这里强制临时 SQLite），status → upgrade → status。"""
    db_path = tmp_path / "cli.db"
    migs = migrations.load_migrations()
    n = len(migs)
    env = {k: v for k, v in os.environ.items() if k not in ("HANHAI_PG_URL", "HANHAI_SEED")}
    env.update(HANHAI_ALLOW_DEV="1", HANHAI_FORCE_SQLITE="1", HANHAI_DB_PATH=str(db_path))

    def cli(*args):
        return subprocess.run([sys.executable, "-X", "utf8", "-m", "hanhai_server.migrate", *args],
                              cwd=str(SERVER), env=env, capture_output=True, text=True, encoding="utf-8",
                              timeout=180)

    before = cli("status")
    assert before.returncode == 0, before.stderr
    assert "数据库：SQLite（" in before.stdout                 # 保险丝：子进程也落在临时 SQLite 上
    assert f"待执行：{n} 条" in before.stdout and "001_baseline" in before.stdout
    assert migs[30].name in before.stdout and "当前版本：无记录" in before.stdout

    up = cli("upgrade")
    assert up.returncode == 0, up.stderr
    assert "已应用 001_baseline" in up.stdout and f"已应用 {migs[-1].name}" in up.stdout
    assert f"新库建到 {n:03d}（{n} 条）" in up.stdout

    after = cli("status", "-v")
    assert after.returncode == 0, after.stderr
    assert f"当前版本：{n:03d}（已应用 {n} 条）" in after.stdout and "待执行：无" in after.stdout
    assert f"应用时版本 {main.APP_VERSION}" in after.stdout
    assert "postgresql" not in after.stdout.lower() and "@" not in after.stdout     # 不打印连接串

    con = sqlite3.connect(str(db_path))
    versions = [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")]
    con.close()
    assert versions == list(range(1, n + 1))


def test_cli_reports_failures_in_one_line_without_traceback(tmp_path):
    """配置闸没过 / 库打不开：一行结论 + 退出码 1，没有 traceback、没有口令。
    在「没有 .env.pg 的包副本」上跑：仓库目录里去掉强制 SQLite 的开关会绑上真实库（护栏）。"""
    pkg = tmp_path / "pkg"
    shutil.copytree(SERVER / "hanhai_server", pkg / "hanhai_server",
                    ignore=shutil.ignore_patterns("__pycache__"))
    assert not (pkg / ".env.pg").exists() and not (pkg / ".llm_keys").exists()
    base = {k: v for k, v in os.environ.items() if not k.startswith("HANHAI_")}

    def cli(env, *args):
        return subprocess.run([sys.executable, "-X", "utf8", "-m", "hanhai_server.migrate", *args], cwd=str(pkg),
                              env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)

    gated = cli({**base, "HANHAI_JWT_SECRET": "x" * 40}, "status")        # 生产形态、没有 PG 连接：config 的启动闸
    assert gated.returncode == 1
    assert "[hanhai-migrate] 失败：RuntimeError: 拒绝启动：未配置 PostgreSQL 连接" in gated.stdout
    assert "Traceback" not in gated.stderr and gated.stderr.strip() == ""

    broken = cli({**base, "HANHAI_ALLOW_DEV": "1", "HANHAI_FORCE_SQLITE": "1",
                  "HANHAI_DB_PATH": str(tmp_path / "no_such_dir" / "x.db")}, "upgrade")   # 开发模式、库文件开不了
    assert broken.returncode == 1 and "[hanhai-migrate] 失败：OperationalError" in broken.stdout
    assert "Traceback" not in broken.stderr and broken.stderr.strip() == ""


def test_hide_secrets_masks_userinfo_in_urls():
    msg = "Could not parse SQLAlchemy URL from string 'postgresql+asyncpg://hanhai:s3cret@10.0.0.1:5432/x'"
    out = runner.hide_secrets(msg)
    assert "s3cret" not in out and "hanhai" not in out and "10.0.0.1:5432/x" in out     # 抹用户名和口令，主机留着便于排查
    assert runner.hide_secrets("sqlite:///E:/data/x.db") == "sqlite:///E:/data/x.db"
    assert runner.hide_secrets("OperationalError: connection refused") == "OperationalError: connection refused"


# ---------- b. 老库 ----------

def test_legacy_db_gets_columns_keeps_data_and_is_idempotent(tmp_path):
    migs = migrations.load_migrations()
    md = _old_metadata(LEGACY_MISSING, LEGACY_MISSING_TABLES)
    old_cols = {name: [c.name for c in md.tables[name].columns] for name in LEGACY_SEEDED}

    async def go():
        old = make_engine(tmp_path / "old.db")
        fresh = make_engine(tmp_path / "fresh.db")
        try:
            async with old.begin() as conn:                       # 老版本的应用：用它当年的模型建表、写数据
                await conn.run_sync(md.create_all)
                await _seed_old_rows(conn, md)
            before = {name: await rows_of(old, name, cols) for name, cols in old_cols.items()}
            assert all(before.values())                           # 每张表都有数据

            res = await migrations.upgrade(old)
            assert res.legacy is True and res.current == migs[-1].version
            assert [m.version for m in res.applied] == [m.version for m in migs]
            assert res.summary() == (f"数据库迁移：老库纳入版本管理 → {migs[-1].version:03d}"
                                     f"（登记 {len(migs)} 条；缺的补上、已有的不动）")
            for tname, cname in LEGACY_MISSING:                   # 列在
                assert cname in await columns_of(old, tname), (tname, cname)
            for tname in LEGACY_MISSING_TABLES:                   # 缺的表补上
                assert tname in await tables_of(old), tname
            for name, cols in old_cols.items():                   # 数据原样
                assert await rows_of(old, name, cols) == before[name], name
            for (tname, cname), want in LEGACY_DEFAULTS.items():  # 老行上落的是补列时的默认值
                assert await values_of(old, tname, cname) == [want], (tname, cname)
            rows = await runner.applied_rows(old)
            assert sorted(rows) == [m.version for m in migs]
            assert all(rows[m.version].checksum == m.checksum for m in migs)
            # 升上来的老库与直接建到最新的库结构一致——新旧版本共用同一套表
            await migrations.upgrade(fresh)
            assert _same_shape(await shape_of(old), await shape_of(fresh))
            # 再跑一次幂等：什么都不做
            again = await migrations.upgrade(old)
            assert (again.applied, again.skipped, again.summary()) == ((), (), "")
            assert _same_shape(await shape_of(old), await shape_of(fresh))
        finally:
            await old.dispose()
            await fresh.dispose()

    run_async(go())


# ---------- c. 校验和 ----------

def test_modified_or_deleted_applied_file_warns_and_db_record_stays(tmp_path, caplog):
    vdir = tmp_path / "versions"
    vdir.mkdir()
    file_a = vdir / "001_add_a.py"
    file_a.write_text(_FILE_A, encoding="utf-8", newline="\n")
    original = runner.checksum_of(file_a)

    async def go():
        eng = make_engine(tmp_path / "c.db")
        try:
            async with eng.begin() as conn:
                await conn.execute(sa.schema.CreateTable(_mig_t))
            res = await migrations.upgrade(eng, migrations=migrations.load_migrations(vdir))
            assert res.warnings == () and [m.name for m in res.applied] == ["001_add_a"]

            file_a.write_text(_FILE_A + "\n# 事后加的一行注释\n", encoding="utf-8", newline="\n")   # 已应用的文件被改
            (vdir / "002_add_b.py").write_text(_FILE_B, encoding="utf-8", newline="\n")             # 同时有新迁移
            migs = migrations.load_migrations(vdir)
            st = await migrations.status(eng, migrations=migs)
            assert len(st.warnings) == 1 and "001_add_a" in st.warnings[0] and "内容变了" in st.warnings[0]
            rows = await runner.applied_rows(eng)
            assert rows[1].checksum == original != migs[0].checksum    # 库里的记录没被自动改写
            with caplog.at_level(logging.WARNING, logger="hanhai_server.migrations.runner"):
                res = await migrations.upgrade(eng, migrations=migs)
            assert [m.name for m in res.applied] == ["002_add_b"]      # 告警不挡后面的迁移
            assert res.warnings == st.warnings
            assert any("迁移校验告警" in r.getMessage() and "001_add_a" in r.getMessage()
                       for r in caplog.records)                       # 启动路径上打的是 warning
            cols = await columns_of(eng, "mig_t")
            assert "a" in cols and "b" in cols

            (vdir / "002_add_b.py").unlink()                          # 已应用的文件被删：同样告警
            st2 = await migrations.status(eng, migrations=migrations.load_migrations(vdir))
            assert any("002_add_b" in w and "没有这个迁移文件" in w for w in st2.warnings)
            assert "b" in await columns_of(eng, "mig_t")              # 库里的东西不动
        finally:
            await eng.dispose()

    run_async(go())


def test_checksum_ignores_bom_and_crlf_but_not_content(tmp_path):
    lf = tmp_path / "lf.py"
    crlf = tmp_path / "crlf.py"
    lf.write_bytes(b'"""x"""\nY = 1\n')
    crlf.write_bytes(b'\xef\xbb\xbf"""x"""\r\nY = 1\r\n')      # Windows 检出 / 带 BOM：同一份文件
    assert runner.checksum_of(lf) == runner.checksum_of(crlf)
    crlf.write_bytes(b'"""x"""\nY = 2\n')
    assert runner.checksum_of(lf) != runner.checksum_of(crlf)


def test_loader_rejects_bad_names_duplicates_and_missing_upgrade(tmp_path):
    vdir = tmp_path / "v"
    vdir.mkdir()
    (vdir / "32_bad.py").write_text(_FILE_A, encoding="utf-8")
    with pytest.raises(migrations.MigrationError, match="NNN_<slug>"):
        migrations.load_migrations(vdir)
    (vdir / "32_bad.py").unlink()
    (vdir / "001_a.py").write_text(_FILE_A, encoding="utf-8")
    (vdir / "001_b.py").write_text(_FILE_A.replace('"a"', '"b"'), encoding="utf-8")
    with pytest.raises(migrations.MigrationError, match="重复"):
        migrations.load_migrations(vdir)
    (vdir / "001_b.py").unlink()
    (vdir / "002_no_fn.py").write_text('"""没有 upgrade。"""\nX = 1\n', encoding="utf-8")
    with pytest.raises(migrations.MigrationError, match="upgrade"):
        migrations.load_migrations(vdir)
    (vdir / "002_no_fn.py").unlink()
    assert [m.name for m in migrations.load_migrations(vdir)] == ["001_a"]
    real = migrations.load_migrations()                           # 真目录：从 001 起连续不跳号
    assert len(real) >= 31 and [m.version for m in real] == list(range(1, len(real) + 1))


# ---------- d. PG 方言编译 ----------

def test_pg_dialect_compiles_every_migration_without_sqlite_syntax():
    real = migrations.load_migrations()
    for m in real:                                               # 每条都有模块说明，文件名即版本号 + 名字
        assert m.doc and m.doc[:3] == f"{m.version:03d}" and m.path.name == m.name + ".py"
    d160 = [m for m in real if m.version <= 31]                  # 本轮收编的 001–031；之后新加的迁移只做通用检查
    later = [m for m in real if m.version > 31]
    assert len(d160) == 31 and d160[0].name == "001_baseline" and d160[-1].name == "031_pg_hot_path_indexes"
    missing = set(HISTORICAL_COLUMNS)
    model_tables = set(db.Base.metadata.tables)
    serial_tables = [t.name for t in db.Base.metadata.tables.values()
                     if len(t.primary_key.columns) == 1
                     and isinstance(list(t.primary_key.columns)[0].type, (sa.Integer, sa.BigInteger))]

    def only(run, version):
        return [x for x in run if x[0].version == version]

    async def go():
        # ① 问一遍：002–030 会给已有的表补哪些列（表都在、列全空的假库）
        probe = migrations.MemorySchema.tables_only(db.Base.metadata)
        added = [(op[1], op[2]) for op in _ops(await _dry_all(LITE, probe, d160[1:30]), "add_column")]
        # ② 老库形态（有表、缺这 29 列）：PG 方言下跑 001–031，再跑以后新加的，最后把全部再跑一遍
        old_shape = migrations.MemorySchema.from_metadata(db.Base.metadata, without=missing)
        old_pg = await _dry_all(PG, old_shape, d160)
        later_old_pg = await _dry_all(PG, old_shape, later)
        again_pg = await _dry_all(PG, old_shape, real)
        # ③ SQLite 方言做同样的事
        old_lite = await _dry_all(LITE, migrations.MemorySchema.from_metadata(db.Base.metadata, without=missing), d160)
        # ④ 空库形态：001 在两种方言下建全部表
        schema = migrations.MemorySchema()
        fresh_pg = await _dry_all(PG, schema, real)
        tables_pg = set(schema.tables)
        schema = migrations.MemorySchema()
        fresh_lite = await _dry_all(LITE, schema, real)
        # ⑤ 更老的库：chunk_terms 在，但 ORM 建表时带的那个索引还没有（其余 12 个热路径索引本来就不在模型里）
        older = migrations.MemorySchema.from_metadata(db.Base.metadata, without=missing)
        info = older.tables["chunk_terms"]
        older.tables["chunk_terms"] = migrations.TableInfo(info.columns, {})
        older_pg = await _dry_all(PG, older, d160)
        return (added, old_pg, later_old_pg, again_pg, old_lite, fresh_pg, fresh_lite, tables_pg,
                set(schema.tables), older_pg)

    (added, old_pg, later_old_pg, again_pg, old_lite, fresh_pg, fresh_lite, tables_pg,
     tables_lite, older_pg) = run_async(go())

    model_index = ("chunk_terms", "ix_chunk_terms_chunk_id")       # D152 起在模型里：ORM 建表就带上，不用再补
    assert added == HISTORICAL_COLUMNS                              # 29 条历史 ALTER 一条不少、顺序不变
    assert [(op[1], op[2]) for op in _ops(old_pg, "add_column")] == HISTORICAL_COLUMNS
    assert sorted((op[1], op[2]) for op in _ops(old_pg, "create_index")) == sorted(set(HISTORICAL_INDEXES) - {model_index})
    assert sorted((op[1], op[2]) for op in _ops(older_pg, "create_index")) == sorted(HISTORICAL_INDEXES)   # 13 个全补
    stmts = _stmts(old_pg)
    assert len(stmts) == len(HISTORICAL_COLUMNS) + len(HISTORICAL_INDEXES) - 1
    assert sum(s.startswith("ALTER TABLE ") and " ADD COLUMN " in s for s in stmts) == len(HISTORICAL_COLUMNS)
    assert sum(s.startswith("CREATE INDEX ") for s in stmts) == len(HISTORICAL_INDEXES) - 1
    assert "CREATE INDEX ix_audit_logs_ts_pattern ON audit_logs (ts text_pattern_ops)" in stmts
    assert "ALTER TABLE users ADD COLUMN pwd_changed_at BIGINT DEFAULT 0" in stmts     # 毫秒列是 BIGINT（PG int32 会溢出）

    # 全部迁移（含以后新加的）在 PG 方言下：编译得出、没有 SQLite 专有语法、再跑一遍什么都不发
    everything = stmts + _stmts(older_pg) + _stmts(later_old_pg) + _stmts(fresh_pg)
    for s in everything:
        assert not any(k in s.upper() for k in _SQLITE_ONLY), s
    assert _stmts(again_pg) == []                                   # 幂等
    create_tables = [s for s in _stmts(only(fresh_pg, 1)) if _create_table(s)]
    assert len(create_tables) == len(model_tables)                  # 基线：每张表一条 CREATE TABLE
    assert sum("SERIAL" in s for s in create_tables) == len(serial_tables)   # PG 的自增主键是 SERIAL
    assert not any("INTEGER PRIMARY KEY" in s for s in create_tables)       # 不是 SQLite 的写法
    hot = len(_ops(only(fresh_pg, 31), "create_index"))
    assert hot == len(HISTORICAL_INDEXES) - 1                       # chunk_terms 的索引随建表带出，031 补其余 12 个

    assert [(op[1], op[2]) for op in _ops(old_lite, "add_column")] == HISTORICAL_COLUMNS   # 两种方言补同一批列
    assert _ops(only(old_lite, 31), "create_index") == [] and _ops(only(fresh_lite, 31), "create_index") == []   # 031 是 PG 专属
    assert tables_pg == tables_lite == model_tables                 # 空库形态两种方言建出同一批表

    # 补的列（以后新加的迁移也算）与 db.py 模型对得上：模型里有这一列，类型在两种方言下编译出来的都相同
    for op in _ops(old_pg + later_old_pg, "add_column"):
        _, tname, cname, type_ = op
        model_col = db.Base.metadata.tables[tname].c[cname]
        for d in (PG, LITE):
            assert str(type_.compile(dialect=d)) == str(model_col.type.compile(dialect=d)), (tname, cname, d.name)


def test_context_rejects_names_that_are_not_plain_identifiers():
    async def go():
        full = migrations.MemorySchema.from_metadata(db.Base.metadata)
        ctx = migrations.MigrationContext.dry(PG, full)
        with pytest.raises(ValueError):                             # 列名、表名、索引名、列清单里都不许带别的
            await ctx.add_column("users", "x; DROP TABLE users", sa.Integer)
        with pytest.raises(ValueError):
            await ctx.add_column("users; DROP TABLE users", "x", sa.Integer)
        with pytest.raises(ValueError):
            await ctx.create_index("users", "ix", "id); DROP TABLE users")
        with pytest.raises(ValueError):
            await ctx.create_index("users", "ix")
        with pytest.raises(ValueError):                             # 只认小写下划线名（PG 会把未加引号的名字折成小写）
            await ctx.has_table("Users")
        with pytest.raises(ValueError):
            await migrations.MigrationContext.dry(LITE, full).create_index("users", "ix_users_id", "id",
                                                                           postgresql_ops={"id": "text_pattern_ops"})
        return ctx.statements

    assert run_async(go()) == []                                    # 什么语句都没发出去


def test_create_table_follows_the_model_and_is_idempotent(tmp_path):
    """新增一张表的迁移：ctx.create_table("表名") 按 db.py 的模型建表；已有就跳过；模型里没有的名字直接拒。"""
    from hanhai_server.db import User

    async def up(ctx):
        await ctx.create_table("users")

    async def go():
        eng = make_engine(tmp_path / "ct.db")
        try:
            res = await migrations.upgrade(eng, migrations=[mig(1, up, "users")])
            tables = await tables_of(eng)
            cols = await columns_of(eng, "users")
            again = await migrations.upgrade(eng, migrations=[mig(1, up, "users")])
        finally:
            await eng.dispose()
        have = migrations.MigrationContext.dry(PG, migrations.MemorySchema.from_metadata(db.Base.metadata))
        skipped = await have.create_table("users")
        with pytest.raises(ValueError):
            await have.create_table("no_such_table")
        empty = migrations.MemorySchema()
        fresh = migrations.MigrationContext.dry(PG, empty)
        created = await fresh.create_table("users")
        return res.applied, tables, cols, again.applied, skipped, have.statements, created, fresh.statements, empty.tables

    applied, tables, cols, redo, skipped, no_stmts, created, stmts, fake = run_async(go())
    assert len(applied) == 1 and redo == ()
    assert tables == {"schema_migrations", "users"}
    assert set(cols) == {c.name for c in User.__table__.columns}       # 与模型一字不差
    assert skipped is False and no_stmts == []                         # 表已在：什么都不发
    assert created is True and len(stmts) == 1 and _create_table(stmts[0]) and "SERIAL" in stmts[0]
    assert set(fake) == {"users"}                                     # dry 模式下假库跟着变（幂等检查靠它）


# ---------- e. 失败即停、断点续跑 ----------

def test_failure_stops_at_that_migration_and_resumes_from_there(tmp_path):
    async def m1(ctx):
        await ctx.execute(sa.schema.CreateTable(_notes))
        await ctx.execute(sa.insert(_notes).values(body="第一条迁移写入的行"))

    async def m_bad(ctx):
        await ctx.execute(sa.schema.CreateTable(_tags))             # 先做了半截……
        await ctx.execute(sa.insert(_notes).values(body="半截"))
        raise RuntimeError("模拟：迁移中途出错")                     # ……然后失败

    async def m_ok(ctx):
        await ctx.execute(sa.schema.CreateTable(_tags))

    async def m3(ctx):
        await ctx.add_column("mig_notes", "extra", sa.Text)

    async def go():
        eng = make_engine(tmp_path / "e.db")
        try:
            with pytest.raises(migrations.MigrationError) as ei:
                await migrations.upgrade(eng, migrations=[mig(1, m1, "create_notes"), mig(2, m_bad, "fails"),
                                                          mig(3, m3, "next")])
            err = ei.value
            assert "002_fails" in str(err) and "模拟：迁移中途出错" in str(err) and "已整体回滚" in str(err)
            assert "INSERT INTO mig_notes" in err.last_sql          # 报出这条迁移最后执行的语句
            rows = await runner.applied_rows(eng)                   # 只记到前一条
            assert sorted(rows) == [1] and rows[1].name == "001_create_notes"
            applied_before = rows[1].applied_at
            assert await tables_of(eng) == {"schema_migrations", "mig_notes"}   # 失败那条建的表一起回滚
            assert [r[0] for r in await rows_of(eng, "mig_notes", ["body"])] == ["第一条迁移写入的行"]   # 半截的数据也回滚
            pending = [mig(1, m1, "create_notes"), mig(2, m_bad, "fails"), mig(3, m3, "next")]
            st = await migrations.status(eng, migrations=pending)
            assert [m.name for m in st.pending] == ["002_fails", "003_next"] and st.current == 1

            migs = [mig(1, m1, "create_notes"), mig(2, m_ok, "fixed"), mig(3, m3, "next")]   # 修好后：同一条命令再执行
            res = await migrations.upgrade(eng, migrations=migs)
            assert [m.name for m in res.applied] == ["002_fixed", "003_next"]    # 从断点接着跑，001 不重跑
            assert (res.before, res.current, res.summary()) == (1, 3, "数据库迁移：001 → 003（应用 2 条）")
            rows = await runner.applied_rows(eng)
            assert sorted(rows) == [1, 2, 3] and rows[1].applied_at == applied_before   # 001 没有重跑
            assert "mig_tags" in await tables_of(eng) and "extra" in await columns_of(eng, "mig_notes")
        finally:
            await eng.dispose()

    run_async(go())


# ---------- 事务与并发 ----------

def test_sqlite_migration_holds_the_write_lock_from_the_first_statement(tmp_path):
    db_path = tmp_path / "lock.db"
    verdicts = []

    def _second_writer_try():
        """另一个连接此刻想拿写锁：拿得到，说明迁移事务此刻没持锁。"""
        other = sqlite3.connect(str(db_path), timeout=0.05, isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute("ROLLBACK")
            return "没被挡住"
        except sqlite3.OperationalError as e:
            return f"被挡住：{e}"
        finally:
            other.close()

    async def probe(ctx):
        await ctx.execute(sa.select(sa.literal(1)))                 # 这条迁移还没写任何东西
        verdicts.append(_second_writer_try())

    async def go():
        eng = make_engine(db_path)
        try:
            async with eng.begin() as conn:                         # 对照组：普通（deferred）事务首条写语句之前不持写锁
                await conn.execute(sa.select(sa.literal(1)))
                control = _second_writer_try()
            await migrations.upgrade(eng, migrations=[mig(1, probe, "probe")])
            return control
        finally:
            await eng.dispose()

    assert run_async(go()) == "没被挡住"
    assert len(verdicts) == 1 and verdicts[0].startswith("被挡住")   # 迁移事务：第一条语句之前就持有写锁


def test_two_upgraders_at_once_apply_each_migration_exactly_once(tmp_path):
    def slow(table):
        async def _up(ctx):
            await asyncio.sleep(0.01)                               # 让两个执行者交错
            await ctx.execute(sa.schema.CreateTable(
                sa.Table(table, sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))))
        return _up

    migs = [mig(i, slow(f"mig_c{i}"), f"c{i}") for i in range(1, 9)]

    async def go():
        eng = make_engine(tmp_path / "race.db")
        try:
            r1, r2 = await asyncio.gather(migrations.upgrade(eng, migrations=migs),
                                          migrations.upgrade(eng, migrations=migs))
            return r1, r2, sorted(await runner.applied_rows(eng)), await tables_of(eng)
        finally:
            await eng.dispose()

    r1, r2, versions, tables = run_async(go())
    done = [m.version for m in r1.applied] + [m.version for m in r2.applied]
    skipped = [m.version for m in r1.skipped] + [m.version for m in r2.skipped]
    assert sorted(done) == list(range(1, 9))                        # 每条恰好被应用一次
    assert len(done) + len(skipped) == 16                           # 另一方看到的都是「已被别人应用」
    assert versions == list(range(1, 9))
    assert tables == {f"mig_c{i}" for i in range(1, 9)} | {"schema_migrations"}


# ---------- 启动路径与 pgvector ----------

def test_startup_path_only_calls_migrations():
    """main.lifespan：先 upgrade()，再种子，再调度；函数体里不再有任何 DDL 字面量。"""
    tree = ast.parse(pathlib.Path(main.__file__).read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]

    def first(pred):
        return min(n.lineno for n in calls if pred(n))

    upgrade = first(lambda n: isinstance(n.func, ast.Attribute) and n.func.attr == "upgrade")
    seed = first(lambda n: isinstance(n.func, ast.Name) and n.func.id == "seed")
    schedule = first(lambda n: isinstance(n.func, ast.Attribute) and n.func.attr == "create_task")
    assert upgrade < seed < schedule
    strings = [c.value for c in ast.walk(fn) if isinstance(c, ast.Constant) and isinstance(c.value, str)]
    for ddl in ("ADD COLUMN", "ALTER TABLE", "CREATE INDEX", "CREATE TABLE", "CREATE EXTENSION", "PRAGMA"):
        assert not any(ddl in s for s in strings), ddl
    imported = {a.name for n in tree.body if isinstance(n, ast.ImportFrom) for a in n.names}
    assert "Base" not in imported                                   # 不再自己 create_all


def test_lifespan_runs_migrations_on_sqlite():
    """把真正的 lifespan 走一遍（SQLite）：启动段不报错、schema_migrations 记全。"""
    saved = {k: getattr(config, k) for k in _CONFIG_GLOBALS}        # 启动会从库里回读这些全局配置，测完还原

    async def go():
        async with main.lifespan(main.app):
            pass            # 这里不 await：一让出事件循环，调度循环的首个 tick 就会跑
        return await runner.applied_rows(db.engine)

    try:
        rows = run_async(go())
    finally:
        for k, v in saved.items():
            setattr(config, k, v)
    migs = migrations.load_migrations()
    assert sorted(rows) == [m.version for m in migs]
    assert all(rows[m.version].checksum == m.checksum for m in migs)


def test_pgvector_ready_is_a_noop_on_sqlite(tmp_path):
    async def go():
        eng = make_engine(tmp_path / "v.db")
        try:
            assert await migrations.pgvector_ready(eng) == 0
            return await tables_of(eng)
        finally:
            await eng.dispose()

    assert run_async(go()) == set()
    assert migrations.pgvector._PGVECTOR_DDL == (                     # 与 D160 之前 main.py 里的三条逐字相同
        "CREATE EXTENSION IF NOT EXISTS vector",
        "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS vec vector(1024)",
        "CREATE INDEX IF NOT EXISTS idx_chunks_vec_hnsw ON chunks USING hnsw (vec vector_cosine_ops)")


def test_db_label_never_shows_credentials():
    assert runner.db_label(SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))) == "PostgreSQL"
    lite = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"), url=SimpleNamespace(database="E:/data/x.db"))
    assert runner.db_label(lite) == "SQLite（E:/data/x.db）"
