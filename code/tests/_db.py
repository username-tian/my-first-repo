# -*- coding: utf-8 -*-
"""测试直读数据库助手（D80）：随运行库形态自动路由——.env.pg 在=PostgreSQL(psycopg)，
否则 SQLite。用法：from _db import db_conn; c = db_conn()（psycopg 走 autocommit，
c.commit() 兼容保留）。"""
import os
import pathlib
import re


def _pg_url() -> str:
    url = os.environ.get("HANHAI_PG_URL", "")
    if url:
        return url
    # D129：与 hanhai_server.config 同一个开关——指向隔离实例跑套件时（BASE=临时端口 +
    # HANHAI_FORCE_SQLITE=1 + HANHAI_DB_PATH=临时库），直连库必须跟着走同一份 SQLite。
    # 此前只认 .env.pg：接口打到临时实例、清理用的 DELETE 却打到真实 PostgreSQL。
    if os.environ.get("HANHAI_FORCE_SQLITE") == "1":
        return ""
    for cand in (pathlib.Path(__file__).resolve().parent.parent / "server" / ".env.pg",
                 pathlib.Path.cwd() / ".env.pg"):
        if cand.is_file():
            for ln in cand.read_text(encoding="utf-8").splitlines():
                if ln.startswith("HANHAI_PG_URL="):
                    return ln.partition("=")[2].strip()
    return ""


class _QMarkAdapter:
    """qmark→psycopg 适配层：既有测试 SQL 用 ? 占位符，PG(psycopg) 认 %s。
    仅在带参数且含 ? 时转换；无参语句（含 LIKE '%' 字面百分号）不动。"""

    def __init__(self, conn):
        self._c = conn

    def execute(self, sql, args=None):
        if not args:
            # psycopg 传空参数元组也会做 % 占位处理（LIKE '%' 会炸）——空参裸跑
            return self._c.execute(sql)
        if "?" in sql:
            # 字面 % 先转义成 %%，再把 ? 换成 %s（顺序不可反）
            sql = sql.replace("%", "%%").replace("?", "%s")
        return self._c.execute(sql, args)

    def commit(self):
        self._c.commit()

    def close(self):
        self._c.close()

    def cursor(self):
        return self._c.cursor()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def db_conn():
    url = _pg_url()
    if url:
        import psycopg
        m = re.match(r"postgresql\+\w+://([^:]+):([^@]+)@([^:/]+):(\d+)/(\w+)", url)
        user, pwd, host, port, dbname = m.groups()
        return _QMarkAdapter(psycopg.connect(
            host=host, port=int(port), dbname=dbname,
            user=user, password=pwd, autocommit=True))
    import sqlite3
    # D129：库文件位置尊重 HANHAI_DB_PATH（隔离实例的临时库），缺省为仓库内 code/server/hanhai.db
    # （原先是写死的 E:\ 绝对路径，换机器就错——开发规范 §7）
    path = os.environ.get("HANHAI_DB_PATH") or str(
        pathlib.Path(__file__).resolve().parent.parent / "server" / "hanhai.db")
    return sqlite3.connect(path, timeout=10)
