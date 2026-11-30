# -*- coding: utf-8 -*-
"""一次性迁移：SQLite hanhai.db → PostgreSQL（D80 模拟生产）。

用法：python -X utf8 migrate_sqlite_to_pg.py [--dry]
- PG URL 取 code/server/.env.pg（HANHAI_PG_URL），与运行时同一装载逻辑；
- 建表（Base.metadata.create_all）→ varchar 超宽校验（有超宽先中止，改 db.py 再来）
  → 按拓扑序整表搬移（SQLAlchemy 双引擎，JSON/布尔自动转换）→ 修 id 序列 setval
  → 双侧计数对账。
"""
import asyncio
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
os.environ.setdefault("HANHAI_ALLOW_DEV", "1")


def _pg_url() -> str:
    env = os.environ.get("HANHAI_PG_URL")
    if env:
        return env
    for cand in (pathlib.Path(__file__).resolve().parent / ".env.pg",
                 pathlib.Path.cwd() / ".env.pg"):
        if cand.is_file():
            for ln in cand.read_text(encoding="utf-8").splitlines():
                if ln.startswith("HANHAI_PG_URL="):
                    return ln.partition("=")[2].strip()
    raise SystemExit("未找到 PG URL（.env.pg / HANHAI_PG_URL）")


PG_URL = _pg_url()

from sqlalchemy import text                                                            # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine                                 # noqa: E402
from hanhai_server.config import DB_PATH                                               # noqa: E402
from hanhai_server.db import Base                                                      # noqa: E402


async def main(dry: bool):
    lite = create_async_engine(f"sqlite+aiosqlite:///{DB_PATH}")
    pg = create_async_engine(PG_URL)

    async with pg.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("[1] PG 建表完成（create_all）")

    # varchar 超宽校验：SQLite 不校验长度，PG 严格——先找出超宽行，改 db.py 后再迁
    offenders = []
    async with lite.connect() as lc, pg.connect() as pc:
        for tbl in Base.metadata.sorted_tables:
            for col in tbl.columns:
                if isinstance(col.type, type(None)) or not hasattr(col.type, "length") \
                        or not col.type.length:
                    continue
                n = (await lc.execute(text(
                    f"SELECT MAX(LENGTH({col.name})) FROM {tbl.name}"))).scalar() or 0
                if n > col.type.length:
                    offenders.append(f"{tbl.name}.{col.name}: 数据最长 {n} > 定义 {col.type.length}")
    if offenders:
        print("[2] varchar 超宽（中止，先在 db.py 加宽）：")
        for o in offenders:
            print("   ", o)
        sys.exit(2)
    print("[2] varchar 宽度校验通过")

    if dry:
        print("[dry] 到此为止，未搬数据")
        return

    total = 0

    def _clean(v):
        # PG text 不容 NUL（SQLite 容忍）——历史消息里的 0x00 一律剥掉再入库
        return v.replace("\x00", "") if isinstance(v, str) else v

    async with lite.connect() as lc, pg.begin() as pc:
        for tbl in Base.metadata.sorted_tables:
            rows = (await lc.execute(tbl.select())).mappings().all()
            if rows:
                await pc.execute(tbl.insert(),
                                 [{k: _clean(v) for k, v in dict(r).items()} for r in rows])
            total += len(rows)
            print(f"[3] {tbl.name}: {len(rows)} 行")
        # 自增序列对齐（显式插 id 后 PG 序列停在 1，不修则下一条插入撞主键；
        # 只修整型单列主键——login_fails.username 这类字符串主键无序列）
        from sqlalchemy import BigInteger, Integer
        for tbl in Base.metadata.sorted_tables:
            pk = list(tbl.primary_key.columns)
            if (len(pk) == 1 and pk[0].autoincrement
                    and isinstance(pk[0].type, (Integer, BigInteger))):
                await pc.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{tbl.name}','{pk[0].name}'), "
                    f"COALESCE((SELECT MAX({pk[0].name}) FROM {tbl.name}), 1))"))
    print(f"[3] 搬移完成，共 {total} 行")

    # 对账
    async with lite.connect() as lc, pg.connect() as pc:
        bad = 0
        for tbl in Base.metadata.sorted_tables:
            a = (await lc.execute(text(f"SELECT COUNT(*) FROM {tbl.name}"))).scalar()
            b = (await pc.execute(text(f"SELECT COUNT(*) FROM {tbl.name}"))).scalar()
            if a != b:
                bad += 1
                print(f"[4] 计数不一致 {tbl.name}: sqlite={a} pg={b}")
        print("[4] 对账：" + ("全部一致" if not bad else f"{bad} 张表不一致"))


if __name__ == "__main__":
    asyncio.run(main(dry="--dry" in sys.argv))
