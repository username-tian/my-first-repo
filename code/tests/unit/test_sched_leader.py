# -*- coding: utf-8 -*-
"""调度 leader 竞选（routers/sched._acquire_leadership，M7 多实例唯一调度）。

2026-12-04 修缺陷：竞选用会话级 advisory 锁，execute 会在连接上开一个事务，此前拿到锁后
不提交——这条连接常驻「idle in transaction」并带 backend_xmin，服务运行期间生产库的
VACUUM 对所有表 0 行可回收（压测线用 VACUUM VERBOSE 坐实）。修法：拿到锁后立刻提交
（会话级锁随连接存活，提交不放锁），未竞选上的实例把连接关掉。

单元环境只有 SQLite（conftest 保险丝）：SQLite / 单实例不参与竞选，直接 (True, None)、
不占任何池连接；PG 分支的「锁后必提交」用源码锚点钉住（回归时把 commit 删掉这条会红）。
"""
import inspect

from conftest import run_async

from hanhai_server.db import engine
from hanhai_server.routers import sched


def _checked_out() -> int:
    """引擎池当前被占用的连接数（引擎是全进程共享的，只能比增量，不能假设从 0 开始）。"""
    status = engine.sync_engine.pool.status()
    marker = "Current Checked out connections:"
    return int(status.split(marker, 1)[1].strip())


def test_acquire_leadership_on_sqlite_leaves_no_hanging_transaction(clean_db):
    """单实例（SQLite）：直接当选、不开任何连接——竞选前后被占用的连接数不增加。"""
    before = _checked_out()
    leader, conn = run_async(sched._acquire_leadership())
    assert leader is True and conn is None
    assert _checked_out() == before, engine.sync_engine.pool.status()      # 竞选自己没占连接


def test_pg_branch_commits_right_after_taking_the_lock():
    """PG 分支源码锚点：拿到 advisory 锁后、返回前必须提交（不提交 = 连接常驻
    idle in transaction 并占着 backend_xmin，压垮全库 VACUUM）。"""
    src = inspect.getsource(sched._acquire_leadership)
    assert "pg_try_advisory_lock" in src
    assert "await conn.commit()" in src
    assert src.index("await conn.commit()") < src.index("return leader, conn")
    # 没竞选上的实例不滞留连接（close 在 return 之前，且把 conn 置 None）
    assert src.index("await conn.close()") < src.index("return leader, conn")
