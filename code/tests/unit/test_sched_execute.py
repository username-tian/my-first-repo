# -*- coding: utf-8 -*-
"""定时任务执行引擎的授权复核（routers/sched._execute）：以创建人身份运行前的三道闸。
D129 新增：账号停用不执行（不产生失败通知）；角色被收回「定时任务 / 知识库」菜单不执行。"""
import datetime as dt

import sqlalchemy as sa

from conftest import run_async


def _seed(db, status="active", role="user"):
    async def go():
        async with db.async_session() as s:
            s.add(db.User(username="towner", display_name="任务主", role=role, status=status))
            await s.flush()
            s.add(db.KbSpace(id=1, name="制度库", owner="towner", scope="personal", pub_status="private"))
            s.add(db.SchedTask(id=1, username="towner", name="每日报送", query="差旅住宿标准",
                               kb_id=1, rule={"kind": "interval", "hours": 1},
                               enabled=True, next_run="2000-01-01 00:00"))
            await s.commit()
    run_async(go())


def _after(db):
    async def go():
        async with db.async_session() as s:
            runs = (await s.execute(sa.select(db.SchedRun))).scalars().all()
            task = await s.get(db.SchedTask, 1)
            audits = (await s.execute(sa.select(sa.text("action")).select_from(sa.text("audit_logs")))).scalars().all()
            notes = (await s.execute(sa.select(sa.text("count(*)")).select_from(sa.text("notifications")))).scalar()
            return [r.err for r in runs], task, audits, notes
    return run_async(go())


def test_disabled_owner_task_is_skipped_without_failure_noise(clean_db):
    from hanhai_server.routers import sched
    _seed(clean_db, status="disabled")
    run_async(sched._execute(1))
    errs, task, audits, notes = _after(clean_db)
    assert errs == [] and notes == 0                          # 不产生失败运行记录 / 通知
    assert "sched_skip" in audits
    assert task.enabled is True                               # 不自动停用：账号恢复后继续
    assert task.next_run != "2000-01-01 00:00"                # 推进 next_run，避免每个 tick 反复查库


def test_active_owner_without_menus_is_refused(clean_db):
    from hanhai_server import config as cfg
    from hanhai_server.routers import sched
    _seed(clean_db)
    saved = dict(cfg.ROLE_MENU_OVERRIDES)
    cfg.ROLE_MENU_OVERRIDES["user"] = ["dash", "chat"]         # 收回定时任务与知识库
    try:
        run_async(sched._execute(1))
    finally:
        cfg.ROLE_MENU_OVERRIDES.clear()
        cfg.ROLE_MENU_OVERRIDES.update(saved)
    errs, task, audits, notes = _after(clean_db)
    assert len(errs) == 1 and "菜单" in errs[0] and task.last_status == "failed" and notes == 1


def test_deleted_owner_disables_task(clean_db):
    from hanhai_server.routers import sched
    _seed(clean_db)
    run_async(_delete_user(clean_db))
    run_async(sched._execute(1))
    errs, task, audits, notes = _after(clean_db)
    assert task.enabled is False and "注销" in errs[0]


def _delete_user(db):
    async def go():
        async with db.async_session() as s:
            await s.execute(sa.text("DELETE FROM users"))
            await s.commit()
    return go()


def test_next_rule_time_is_monotonic():
    from hanhai_server.routers.sched import _next_run
    now = dt.datetime(2026, 11, 25, 10, 0, 0)
    assert _next_run({"kind": "daily", "time": "09:00"}, now) == "2026-11-26 09:00"
    assert _next_run({"kind": "interval", "hours": 1}, now) == "2026-11-25 11:00"
