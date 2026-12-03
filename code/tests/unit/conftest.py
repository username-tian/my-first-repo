# -*- coding: utf-8 -*-
"""pytest 单元测试的隔离保险丝（D129）。

单元测试只连临时 SQLite、不读任何真实配置：
- `HANHAI_ALLOW_DEV=1` + `HANHAI_FORCE_SQLITE=1` + `HANHAI_DB_PATH=<临时目录>/unit.db`：
  config 落 SQLite 且不读包路径下的真实 PG 连接（.env.pg）；
- 另让 .env.pg / .llm_keys（外联模型密钥）在这份进程里「不存在」作为双保险；
- 导入 db 后断言引擎确实是 SQLite，否则直接终止整个测试会话（不是跳过）。

运行：cd code/tests && python -m pytest unit -q        （需 pytest，见 code/server/requirements-dev.txt）
"""
import os
import pathlib
import sys
import tempfile

import pytest

SERVER = pathlib.Path(__file__).resolve().parents[2] / "server"
os.environ["HANHAI_ALLOW_DEV"] = "1"
os.environ["HANHAI_FORCE_SQLITE"] = "1"        # 不读包路径下的 .env.pg（D129）
os.environ["HANHAI_DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="hh_unit_"), "unit.db")
for _k in list(os.environ):            # 不继承任何真实连接 / 密钥 / 演示数据开关
    if _k == "HANHAI_PG_URL" or _k == "HANHAI_SEED" or _k.startswith(("HANHAI_LLM_", "HANHAI_KEY_")):
        del os.environ[_k]
sys.path.insert(0, str(SERVER))

_HIDDEN = {str(p.resolve()) for p in (SERVER / ".env.pg", SERVER / ".llm_keys",
                                      pathlib.Path.cwd() / ".env.pg", pathlib.Path.cwd() / ".llm_keys")}
_real_is_file = pathlib.Path.is_file


def _is_file(self, *a, **k):
    return False if str(self.resolve()) in _HIDDEN else _real_is_file(self, *a, **k)


pathlib.Path.is_file = _is_file       # type: ignore[assignment]

import hanhai_server.db as _db  # noqa: E402

if _db.IS_PG or not str(_db.engine.url).startswith("sqlite"):
    raise pytest.exit("单元测试保险丝：导入后仍指向非 SQLite 引擎，拒绝继续（会连真实库）")


def run_async(coro):
    """同步跑一个协程——不依赖 pytest-asyncio 插件。"""
    import asyncio
    return asyncio.run(coro)


@pytest.fixture
def clean_db():
    """空表临时库：建全部表，测完清空本次用到的表。"""
    from hanhai_server import db

    run_async(_create_all())
    yield db
    run_async(_wipe())


async def _create_all():
    from hanhai_server import db
    async with db.engine.begin() as conn:
        await conn.run_sync(db.Base.metadata.create_all)


async def _wipe():
    import sqlalchemy as sa
    from hanhai_server import db
    async with db.engine.begin() as conn:
        for t in ("sched_runs", "sched_tasks", "agent_tasks", "notifications", "chunks", "documents",
                  "audit_logs", "kb_spaces", "users"):
            await conn.execute(sa.text(f"DELETE FROM {t}"))
