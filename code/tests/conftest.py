# -*- coding: utf-8 -*-
"""pytest 顶层公共件：PostgreSQL 上的迁移用例夹具（补分清单乙档 E）。

单测真正的公共件（隔离保险丝、run_async、clean_db）在 unit/conftest.py。pytest 按「相对 rootdir
的模块名」导入 conftest：本文件是 "conftest"、unit/conftest.py 是 "unit.conftest"，测试文件里的
`from conftest import run_async` 会先命中本文件——开头把 unit/conftest.py 的公开名原样再导出，
保证保险丝照旧生效、各测试拿到的还是同一个函数对象。

PostgreSQL 夹具（迁移用例在真 PG 上再跑一遍，用例在 unit/test_pg_migrations.py）：
- 启用条件：环境变量 HANHAI_TEST_PG_HOST / PORT / USER / PASSWORD / DB 全部非空。CI 的 backend
  job 由 services.postgres（大版本 16，与交付一致）提供；本地验证时指向临时实例，例如
  HANHAI_TEST_PG_HOST=127.0.0.1 HANHAI_TEST_PG_PORT=54331 HANHAI_TEST_PG_USER=postgres
  HANHAI_TEST_PG_PASSWORD=<口令> HANHAI_TEST_PG_DB=hanhai_ci python -m pytest unit/test_pg_migrations.py
  （变量拆成 HOST/PORT/USER/PASSWORD/DB 五项而不是一条 DSN：与 services.postgres 的
  POSTGRES_USER/PASSWORD/DB 一一对应，口令的 URL 转义收在 _dsn 里，不在 yml 里拼连接串）。
- 未设或没设齐时：用到夹具的用例自动 skip——本地默认口径不变（保险丝只连临时 SQLite；
  HANHAI_PG_URL 照旧被剥掉，db.engine 仍是 SQLite；PG 用例按上面的变量自建引擎，不经 db.engine）。
- 每个用例独立一个数据库（hh_pgtest_<随机>），测完 DROP DATABASE … WITH (FORCE)（PG 13+，连残留
  连接一起清），互不干扰；会话开始时顺带清掉上次中断留下的 hh_pgtest_% 库。
- 选 fixture 而不是 marker：skip 判定与「建库 → 用例 → 删库」的生命周期都收在夹具里，用例零装饰、
  不会漏清理；marker 还要配 addoption / pytest_configure 一套钩子，多一层协议、少一层保障。

连接信息只从环境变量读；口令经 quote_plus 进连接串，不打印、不进日志，也不写进任何 .py。
"""
import asyncio
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import quote_plus

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from unit.conftest import *  # noqa: E402,F401,F403  —— 单测公共件原样再导出（见文件头说明）
from unit.conftest import clean_db, run_async  # noqa: E402,F401

_PG_ENV_KEYS = ("HANHAI_TEST_PG_HOST", "HANHAI_TEST_PG_PORT", "HANHAI_TEST_PG_USER",
                "HANHAI_TEST_PG_PASSWORD", "HANHAI_TEST_PG_DB")
_PG_DB_PREFIX = "hh_pgtest_"
_PG_DB_OK = re.compile(r"hh_pgtest_[0-9a-f]+")


def _pg_conf():
    """五个变量都在才启用；缺任何一个都维持「只跑 SQLite」的默认口径（skip 由 pg_conf 给出）。"""
    conf = {k: os.environ.get(k, "").strip() for k in _PG_ENV_KEYS}
    return conf if all(conf.values()) else None


def _dsn(conf, dbname):
    """asyncpg 连接串。口令只进连接串（SQLAlchemy 不打印），不经日志。"""
    return (f"postgresql+asyncpg://{quote_plus(conf['HANHAI_TEST_PG_USER'])}:"
            f"{quote_plus(conf['HANHAI_TEST_PG_PASSWORD'])}@"
            f"{conf['HANHAI_TEST_PG_HOST']}:{conf['HANHAI_TEST_PG_PORT']}/{dbname}")


async def _drop_dbs(admin, names):
    """删库（WITH (FORCE)：有残留连接也一并断掉，PG 13+）。names 只会是我们自己造的名字。"""
    async with admin.connect() as conn:
        for name in names:
            await conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))


@pytest.fixture(scope="session")
def pg_conf():
    conf = _pg_conf()
    if conf is None:
        pytest.skip("HANHAI_TEST_PG_* 未设齐：迁移用例只跑 SQLite（本地默认口径；CI 由 services.postgres 提供）")
    return conf


@pytest.fixture(scope="session")
def pg_admin(pg_conf):
    """连到「起点库」的引擎，只负责建库 / 删库（CREATE/DROP DATABASE 不能在事务里 → autocommit）。
    CI 上起点库是容器自建的 hanhai_ci；本地临时实例可指到 postgres 库。
    两处引擎都用 NullPool：asyncpg 连接绑事件循环，而夹具与用例是多次 asyncio.run（各自一个循环），
    连接池会把上一个循环的连接递到下一个循环手上直接炸（ProactorEventLoop closed）——不池化，每次
    connect 现建现关，与 conftest 全套的 run_async 口径一致。"""
    eng = create_async_engine(_dsn(pg_conf, pg_conf["HANHAI_TEST_PG_DB"]),
                              isolation_level="AUTOCOMMIT", connect_args={"timeout": 15},
                              poolclass=NullPool)

    async def _leftovers():
        async with eng.connect() as conn:
            rows = (await conn.execute(sa.text(
                "SELECT datname FROM pg_database WHERE datname LIKE :pat"),
                {"pat": _PG_DB_PREFIX + "%"})).scalars().all()
        names = sorted(str(n) for n in rows if _PG_DB_OK.fullmatch(str(n)))
        await _drop_dbs(eng, names)
        return names

    stale = asyncio.run(_leftovers())
    if stale:
        print(f"[conftest] 清掉上次中断残留的 PG 测试库：{', '.join(stale)}")
    yield eng
    asyncio.run(eng.dispose())


@pytest.fixture
def pg_new_db(pg_admin, pg_conf):
    """异步工厂：eng = await pg_new_db() 得到一个全新 PG 库上的引擎；用例结束统一删库。"""
    made = []

    async def new_db():
        dbname = _PG_DB_PREFIX + secrets.token_hex(6)
        assert _PG_DB_OK.fullmatch(dbname)
        async with pg_admin.connect() as conn:
            await conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
        eng = create_async_engine(_dsn(pg_conf, dbname), poolclass=NullPool)
        made.append((dbname, eng))
        return eng

    yield new_db

    async def _teardown():
        for _dbname, eng in made:
            await eng.dispose()
        await _drop_dbs(pg_admin, [dbname for dbname, _ in made])

    asyncio.run(_teardown())


@pytest.fixture
def pg_engine(pg_new_db):
    """单库用例的便捷入口：一个全新 PG 库的引擎；用例结束连同数据库一起删掉。"""
    eng = asyncio.run(pg_new_db())
    yield eng
    asyncio.run(eng.dispose())
