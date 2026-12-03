"""数据库版本化迁移的命令行（D160）：python -m hanhai_server.migrate status|upgrade。

与后端进程读同一套数据库配置（HANHAI_PG_URL / .env.pg / HANHAI_FORCE_SQLITE，见 config.py），所以要在和
服务相同的环境变量下执行；config 的生产启动闸（缺 PG 连接、缺 JWT 密钥）在这里同样生效。
输出不打印连接串（里面有口令）。退出码：成功 0，迁移失败 / 连不上 1。
Docker 交付的入口顺序：先 upgrade，再起服务（见 docs/升级与迁移.md）。
"""
import argparse
import asyncio
import sys

_PROMPT = "[hanhai-migrate]"


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m hanhai_server.migrate",
        description="数据库版本化迁移（D160）：查看当前版本与待执行的迁移，或把库升到最新版本")
    ap.add_argument("command", choices=("status", "upgrade"), help="status=只读查看；upgrade=升到最新（失败即停）")
    ap.add_argument("-v", "--all", action="store_true", help="status 时列出已应用的每一条（应用时间、应用时的版本号）")
    args = ap.parse_args(argv)
    try:
        from . import migrations
    except Exception as e:  # noqa: BLE001
        print(f"{_PROMPT} 失败：{type(e).__name__}: {e}")
        return 1

    async def run():
        try:
            if args.command == "status":
                return _print_status(await migrations.status(), args.all)
            res = await migrations.upgrade()
            for m in res.applied:
                print(f"  已应用 {m.name}  {m.doc}")
            for m in res.skipped:
                print(f"  已由其他进程应用 {m.name}")
            for w in res.warnings:
                print(f"  告警：{w}")
            print(f"{_PROMPT} {res.summary() or f'数据库已是最新（{res.current:03d}），无需迁移'}")
            return 0
        except migrations.MigrationError as e:
            print(f"{_PROMPT} {e}")
            return 1
        except Exception as e:  # noqa: BLE001
            # 连不上库、配置闸没过……给一行结论而不是整屏 traceback；文案过一遍抹口令
            detail = migrations.hide_secrets(e).strip() or "（没有错误文案）"
            print(f"{_PROMPT} 失败：{type(e).__name__}: {detail}")
            return 1
        finally:
            try:
                await migrations.close()
            except Exception:  # noqa: BLE001
                pass            # 配置闸没过时引擎都没建起来，没有连接池可关（原因上面已经打过）

    return asyncio.run(run())


def _print_status(st, show_all: bool) -> int:
    print(f"{_PROMPT} 数据库：{st.database}")
    if st.rows:
        print(f"{_PROMPT} 当前版本：{st.current:03d}（已应用 {len(st.rows)} 条）")
    else:
        why = "老库尚未纳入版本管理" if st.has_tables else "库还是空的"
        print(f"{_PROMPT} 当前版本：无记录（{why}）")
    if show_all:
        for r in st.rows:
            print(f"  {r.version:03d} {r.name}  {r.applied_at}  应用时版本 {r.app_version or '?'}")
    if st.pending:
        print(f"{_PROMPT} 待执行：{len(st.pending)} 条")
        for m in st.pending:
            print(f"  {m.name}  {m.doc}")
    else:
        print(f"{_PROMPT} 待执行：无")
    for w in st.warnings:
        print(f"{_PROMPT} 告警：{w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
