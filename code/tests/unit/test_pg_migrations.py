# -*- coding: utf-8 -*-
"""数据库版本化迁移（D160）的 PostgreSQL 实跑用例——test_migrations.py（SQLite）在真 PG 16 上的另一半。

只在 HANHAI_TEST_PG_* 五个变量设齐时运行（CI 的 services.postgres；本地临时实例），否则自动 skip，
夹具见 code/tests/conftest.py。D160 的四类核心口径各验一遍，并带上只有真 PG 才验得出的部分：
a. 空库 → 最新版：001 在 PG 上真建表（SERIAL 自增）、002–031 逐条执行、031 真建 13 个热路径索引
   （SQLite 上这条迁移什么都不做）；迁移建出的库与裸 create_all 建出的库逐表比结构（方言漂移当场
   暴露）；重复执行幂等；
b. 老库 → 升级：旧版结构 + 业务行 + 审计链行升级后原样（缺的列补上、缺的表建出、默认值按方言落在
   老行上——PG 的布尔默认是 true，SQLite 是 1；pwd_changed_at 在 PG 上是 bigint）；重复执行幂等；
c. 升级中途失败：失败那条的 DDL 真回滚（PG 事务性 DDL），库停在它之前；修好后从断点接着跑，
   已提交的不重跑（applied_at 不变）；
d. 两个执行者同时升级：每条恰好应用一次；并断言没有「迁移互斥锁拿不到…退回不加锁执行」告警——
   schema_migrations 上的 EXCLUSIVE 锁分支只有 PG 走，此前从未在真 PG 上执行过。

运行（带 PG）：cd code/tests && HANHAI_TEST_PG_HOST=… python -m pytest unit/test_pg_migrations.py -q
"""
import asyncio
import logging

import pytest
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import db, main, migrations
from hanhai_server.migrations import runner
from test_migrations import (HISTORICAL_INDEXES, LEGACY_DEFAULTS, LEGACY_MISSING, LEGACY_MISSING_TABLES,
                             LEGACY_SEEDED, _notes, _old_metadata, _seed_old_rows, _tags,
                             columns_of, mig, rows_of, shape_of, tables_of)

# 老行上落的是补列时的默认值：布尔列按方言出（PG true / SQLite 1，见 D160 收编说明），其余两边一致
_PG_LEGACY_DEFAULTS = {**LEGACY_DEFAULTS, ("documents", "enabled"): True}


# ---------- 助手 ----------

async def _indexes_of(engine):
    async with engine.connect() as conn:
        def _idx(sync_conn):
            insp = sa.inspect(sync_conn)
            return {t: {i["name"] for i in insp.get_indexes(t)} for t in insp.get_table_names()}
        return await conn.run_sync(_idx)


async def _pg_type(engine, table, column):
    async with engine.connect() as conn:
        return (await conn.execute(sa.text(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = :t AND column_name = :c"), {"t": table, "c": column})).scalar()


async def _all_values(engine, table, column):
    """一列的全部取值（不去重）。test_migrations.values_of 用 SELECT DISTINCT——PG 的 json 列没有
    相等运算符，DISTINCT 直接报错，这是与 SQLite 的又一处差异；这里查的表都只有一两行，全取即可。"""
    async with engine.connect() as conn:
        res = await conn.execute(sa.select(sa.column(column)).select_from(sa.table(table)))
        return [r[0] for r in res.all()]


async def _seed_audit_chain(conn, md):
    """升级前的审计链三行（prev_hash 逐条衔接）——迁移必须原样保留。"""
    t = md.tables["audit_logs"]
    chain = [("", "a" * 64, "user_login", {"ip": "10.0.0.1"}),
             ("a" * 64, "b" * 64, "chat_qa", {"turns": 1}),
             ("b" * 64, "c" * 64, "kb_search", {"kb_id": 1})]
    for prev, cur, action, detail in chain:
        await conn.execute(sa.insert(t).values(ts="2026-12-01 08:00:00", user="legacy_u", action=action,
                                               object="", detail=detail, prev_hash=prev, hash=cur))


async def _audit_rows(engine):
    a = db.AuditLog
    async with engine.connect() as conn:
        res = await conn.execute(sa.select(a.ts, a.user, a.action, a.object, a.detail,
                                           a.prev_hash, a.hash).order_by(a.id))
        return [tuple(r) for r in res.all()]


# ---------- a. 空库 → 最新版 ----------

def test_pg_fresh_db_reaches_latest_matches_create_all_and_is_idempotent(pg_engine, pg_new_db):
    migs = migrations.load_migrations()

    async def go():
        res = await migrations.upgrade(pg_engine)
        st = await migrations.status(pg_engine)
        rows = await runner.applied_rows(pg_engine)
        idx = await _indexes_of(pg_engine)
        async with pg_engine.connect() as conn:
            serial = (await conn.execute(sa.text(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name = 'users' AND column_name = 'id'"))).scalar()
        return res, st, rows, idx, serial, await shape_of(pg_engine), await tables_of(pg_engine)

    res, st, rows, idx, serial, shape, tables = run_async(go())
    assert res.legacy is False and (res.before, res.current) == (0, migs[-1].version)
    assert [m.version for m in res.applied] == [m.version for m in migs]
    assert res.summary() == f"数据库迁移：新库建到 {migs[-1].version:03d}（{len(migs)} 条）"
    assert (st.current, st.pending, st.warnings) == (migs[-1].version, (), ())
    assert st.database == "PostgreSQL"                              # 库名不带连接串
    assert sorted(rows) == [m.version for m in migs]
    for m in migs:
        assert (rows[m.version].name, rows[m.version].checksum) == (m.name, m.checksum)
        assert rows[m.version].app_version == main.APP_VERSION and rows[m.version].applied_at
    assert tables == set(db.Base.metadata.tables) | {"schema_migrations"}
    assert "nextval" in str(serial)                                 # 001 的自增主键在 PG 上是 SERIAL
    for tname, ixname in HISTORICAL_INDEXES:                        # 031 真建了 13 个热路径索引
        assert ixname in idx[tname], (tname, ixname)

    async def go_again():
        again = await migrations.upgrade(pg_engine)
        return again, sorted(await runner.applied_rows(pg_engine))

    again, rows2 = run_async(go_again())
    assert (again.applied, again.skipped, again.summary()) == ((), (), "")
    assert rows2 == sorted(rows)

    async def go_create_all():
        eng = await pg_new_db()
        try:
            async with eng.begin() as conn:
                await conn.run_sync(db.Base.metadata.create_all)
            return await shape_of(eng)
        finally:
            await eng.dispose()

    ddl_shape = run_async(go_create_all())
    assert len(shape) == len(ddl_shape) == len(db.Base.metadata.tables)
    # 列逐表一致；索引上迁移建的库只多不少——多的恰好是 031 的 12 个热路径索引（D160 口径：ORM
    # create_all 不补索引；ix_chunk_terms_chunk_id 在模型里、create_all 自己会建，不算多的。
    # SQLite 上两边本来就没有这组索引，所以只有真 PG 验得出这条）
    extra = []
    for tname, (cols, idxs) in shape.items():
        ddl_cols, ddl_idxs = ddl_shape[tname]
        assert frozenset(cols) == frozenset(ddl_cols), tname
        assert set(ddl_idxs) <= set(idxs), (tname, set(ddl_idxs) - set(idxs))
        extra += sorted(set(idxs) - set(ddl_idxs))
    model_index = "ix_chunk_terms_chunk_id"
    assert sorted(extra) == sorted(name for _, name in HISTORICAL_INDEXES if name != model_index)


# ---------- b. 老库 → 升级 ----------

def test_pg_legacy_db_upgrade_keeps_tables_rows_and_audit_chain(pg_engine):
    migs = migrations.load_migrations()
    md = _old_metadata(LEGACY_MISSING, LEGACY_MISSING_TABLES)
    old_cols = {name: [c.name for c in md.tables[name].columns] for name in LEGACY_SEEDED}

    async def build():
        async with pg_engine.begin() as conn:                       # 老版本的应用：旧模型建表、写数据
            await conn.run_sync(md.create_all)
            await _seed_old_rows(conn, md)
            await _seed_audit_chain(conn, md)

    run_async(build())
    tables_before = run_async(tables_of(pg_engine))
    before = {name: run_async(rows_of(pg_engine, name, cols)) for name, cols in old_cols.items()}
    chain_before = run_async(_audit_rows(pg_engine))
    assert all(before.values()) and len(chain_before) == 3
    assert chain_before[0][5] == "" and chain_before[1][5] == chain_before[0][6] \
        and chain_before[2][5] == chain_before[1][6]                # 链是衔接的

    res = run_async(migrations.upgrade(pg_engine))
    assert res.legacy is True and res.current == migs[-1].version
    assert [m.version for m in res.applied] == [m.version for m in migs]
    assert res.summary() == (f"数据库迁移：老库纳入版本管理 → {migs[-1].version:03d}"
                             f"（登记 {len(migs)} 条；缺的补上、已有的不动）")
    tables_after = run_async(tables_of(pg_engine))
    assert tables_after == (set(tables_before) | set(LEGACY_MISSING_TABLES) | {"schema_migrations"})
    for tname, cname in LEGACY_MISSING:                             # 列在
        assert cname in run_async(columns_of(pg_engine, tname)), (tname, cname)
    for name, cols in old_cols.items():                             # 数据原样
        assert run_async(rows_of(pg_engine, name, cols)) == before[name], name
    for (tname, cname), want in _PG_LEGACY_DEFAULTS.items():        # 老行上落的是方言默认值（布尔是 true）
        assert set(run_async(_all_values(pg_engine, tname, cname))) == {want}, (tname, cname)
    assert run_async(_audit_rows(pg_engine)) == chain_before        # 审计链三行原样（含哈希衔接）
    assert run_async(_pg_type(pg_engine, "users", "pwd_changed_at")) == "bigint"   # 毫秒列在 PG 上是 bigint

    again = run_async(migrations.upgrade(pg_engine))
    assert (again.applied, again.skipped, again.summary()) == ((), (), "")
    assert run_async(tables_of(pg_engine)) == tables_after


# ---------- c. 升级中途失败 → 断点续跑 ----------

def test_pg_failed_migration_rolls_back_and_resumes(pg_engine):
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

    async def go_fail():
        with pytest.raises(migrations.MigrationError) as ei:
            await migrations.upgrade(pg_engine, migrations=[mig(1, m1, "create_notes"),
                                                           mig(2, m_bad, "fails"), mig(3, m3, "next")])
        err = ei.value
        assert "002_fails" in str(err) and "模拟：迁移中途出错" in str(err) and "已整体回滚" in str(err)
        assert "INSERT INTO mig_notes" in err.last_sql
        rows = await runner.applied_rows(pg_engine)                 # 只记到前一条
        assert sorted(rows) == [1] and rows[1].name == "001_create_notes"
        assert await tables_of(pg_engine) == {"schema_migrations", "mig_notes"}   # 失败那条建的表被 PG 回滚
        assert [r[0] for r in await rows_of(pg_engine, "mig_notes", ["body"])] == ["第一条迁移写入的行"]
        return rows[1].applied_at

    applied_before = run_async(go_fail())

    async def go_resume():
        migs = [mig(1, m1, "create_notes"), mig(2, m_ok, "fixed"), mig(3, m3, "next")]
        res = await migrations.upgrade(pg_engine, migrations=migs)   # 修好后同一条命令再执行
        return res, await runner.applied_rows(pg_engine), await tables_of(pg_engine), \
            await columns_of(pg_engine, "mig_notes")

    res, rows, tables, cols = run_async(go_resume())
    assert [m.name for m in res.applied] == ["002_fixed", "003_next"]    # 从断点接着跑，001 不重跑
    assert (res.before, res.current, res.summary()) == (1, 3, "数据库迁移：001 → 003（应用 2 条）")
    assert sorted(rows) == [1, 2, 3] and rows[1].applied_at == applied_before
    assert tables == {"schema_migrations", "mig_notes", "mig_tags"}
    assert "extra" in cols


# ---------- d. 两个执行者同时升级（EXCLUSIVE 锁分支只在 PG 走） ----------

def test_pg_two_upgraders_apply_each_once_with_the_real_lock(pg_engine, caplog):
    def slow(table):
        async def _up(ctx):
            await asyncio.sleep(0.02)                               # 让两个执行者交错
            await ctx.execute(sa.schema.CreateTable(
                sa.Table(table, sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))))
        return _up

    migs = [mig(i, slow(f"mig_c{i}"), f"c{i}") for i in range(1, 7)]

    async def go():
        return await asyncio.gather(migrations.upgrade(pg_engine, migrations=migs),
                                    migrations.upgrade(pg_engine, migrations=migs))

    with caplog.at_level(logging.WARNING, logger="hanhai_server.migrations.runner"):
        r1, r2 = run_async(go())
    done = [m.version for m in r1.applied] + [m.version for m in r2.applied]
    skipped = [m.version for m in r1.skipped] + [m.version for m in r2.skipped]
    assert sorted(done) == list(range(1, 7))                        # 每条恰好被应用一次
    assert len(done) + len(skipped) == 12                           # 另一方看到的都是「已被别人应用」
    assert run_async(tables_of(pg_engine)) == {f"mig_c{i}" for i in range(1, 7)} | {"schema_migrations"}
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "退回不加锁执行" not in msgs                              # 锁真的拿到了（这条分支只有 PG 走）
    assert "迁移校验告警" not in msgs
