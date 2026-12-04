# -*- coding: utf-8 -*-
"""部署初始化命令：为空库创建管理账号（三员之一），不带任何演示数据。

用法（与后端进程相同的环境变量下执行；Docker 形态在 app 容器内执行）：
    python -m hanhai_server.bootstrap --role sys   --username <账号> [--display-name 姓名] [--dept 部门]
    python -m hanhai_server.bootstrap --role sec   --username <账号> [...]
    python -m hanhai_server.bootstrap --role audit --username <账号> [...]

口令交互式输入两遍（不回显）；非交互环境（docker exec -T / 自动化脚本）用
--password-stdin 从标准输入读一行。三个角色各执行一次。

审计链带签名（见 audit.py）：本命令写的那条审计用的是**这里环境变量里的**签名密钥
（HANHAI_AUDIT_KEY，未设时由 HANHAI_JWT_SECRET 派生），必须与后端进程一致——不要为了过
导入检查随手填一个 JWT 密钥，否则从这一行起链校验会报「签名不符」。

为什么需要它：三员账号不允许经界面创建或提任（D93：三员身份不由界面变更），此前
空库里产生管理账号的唯一途径是种子数据——而那 5 个账号是写死在源码里的固定口令。
生产默认不播种（HANHAI_SEED=0），空库就没有任何账号可用。本命令是「三员账号走部署
初始化」这条口径的落地：只建一个指定角色的管理账号，口令由部署人现场设定，动作入审计链。
"""
import argparse
import asyncio
import getpass
import re
import sys


async def create_admin(role: str, username: str, display_name: str, dept: str,
                       password: str) -> dict:
    """建表（幂等）→ 校验 → 写入一个管理账号并写审计。校验不过抛 SystemExit。"""
    from sqlalchemy import func, select

    from . import migrations
    from .audit import write
    from .config import ADMIN_ROLES
    from .db import User, async_session, engine
    from .security import hash_pwd

    if role not in ADMIN_ROLES:
        raise SystemExit(f"角色须为三员之一：{' / '.join(ADMIN_ROLES)}（业务账号请由保密员在界面创建）")
    if not re.fullmatch(r"[a-zA-Z0-9_]{3,32}", username):
        raise SystemExit("账号须为 3-32 位字母/数字/下划线")
    # 与界面建号同一条口令规则（security.py 口径）
    if len(password) < 8 or not any(c.isdigit() for c in password):
        raise SystemExit("口令至少 8 位且含数字")

    # 建表统一走版本化迁移（2026-12-04 打分 2-5）：与服务的启动路径同一套 001 基线 + 增量——
    # 此前这里裸 create_all，空库先 bootstrap 再起服务时表按「当前模型」建、迁移表里却无记录。
    # 幂等：已应用的版本只登记不重跑；老库第一次执行只登记、缺的补上。
    _mig = await migrations.upgrade()
    _msg = _mig.summary()
    if _msg:
        print(f"[bootstrap] {_msg}")
    try:
        async with async_session() as s:
            exists = (await s.execute(
                select(User.id).where(User.username == username))).scalar_one_or_none()
            if exists:
                raise SystemExit(f"账号「{username}」已存在，未做任何改动")
            same_role = (await s.execute(
                select(func.count()).select_from(User).where(User.role == role))).scalar() or 0
            s.add(User(username=username, display_name=display_name or username,
                       dept=(dept or "")[:64], role=role,
                       pwd=await asyncio.to_thread(hash_pwd, password)))
            await write(s, username, "account_bootstrap",
                        f"部署初始化：创建管理账号 role={role}")
            await s.commit()
    finally:
        await engine.dispose()
    return {"username": username, "role": role, "same_role_before": same_role}


def _read_password(args) -> str:
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    pw = getpass.getpass("设置口令（输入不回显；至少 8 位且含数字）：")
    if not pw:
        raise SystemExit("口令不能为空")
    if pw != getpass.getpass("再输一遍："):
        raise SystemExit("两次输入不一致，未创建账号")
    return pw


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m hanhai_server.bootstrap",
        description="为空库创建管理账号（三员之一），不带演示数据")
    ap.add_argument("--role", required=True, help="sec（安全保密管理员）/ audit（审计员）/ sys（系统管理员）")
    ap.add_argument("--username", required=True, help="登录账号：3-32 位字母/数字/下划线")
    ap.add_argument("--display-name", default="", help="显示姓名（默认同账号）")
    ap.add_argument("--dept", default="", help="部门（可空）")
    ap.add_argument("--password-stdin", action="store_true",
                    help="从标准输入读一行作为口令（非交互环境用）")
    args = ap.parse_args(argv)

    username = args.username.strip()
    display_name = (args.display_name or "").strip()[:64]
    dept = (args.dept or "").strip()[:64]
    password = _read_password(args)
    try:
        r = asyncio.run(create_admin(args.role.strip(), username, display_name, dept, password))
    except SystemExit as e:
        print(f"[bootstrap] 失败：{e}")
        return 1
    print(f"[bootstrap] 已创建管理账号「{r['username']}」（role={r['role']}）——已写入审计链")
    if r["same_role_before"]:
        print(f"[bootstrap] 提示：该角色此前已有 {r['same_role_before']} 个账号")
    print("[bootstrap] 请对三员的其余角色各执行一次；业务账号由保密员登录后在「用户管理」创建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
