# -*- coding: utf-8 -*-
"""config.effective_menus：保存过矩阵的业务角色不得丢恒有菜单（D129）。
背景：set_menus 写出的 override 只含「dash + 可分配项」，而默认菜单里的 组织与团队 / 外观 /
定时任务 不在可分配池——线上 user 角色保存过一次矩阵后这三项就从导航里消失了。"""
import pytest

from hanhai_server import config as cfg


@pytest.fixture
def restore():
    saved = dict(cfg.ROLE_MENU_OVERRIDES)
    yield
    cfg.ROLE_MENU_OVERRIDES.clear()
    cfg.ROLE_MENU_OVERRIDES.update(saved)


def test_default_business_role_has_fixed_menus(restore):
    m = cfg.effective_menus("user")
    assert set(cfg.FIXED_BUSINESS_MENUS) <= set(m) and "dash" in m


def test_stored_override_without_fixed_menus_is_healed(restore):
    """存量配置（线上库里的旧 override 没有这三项）无需迁移，读取时自动补齐。"""
    cfg.ROLE_MENU_OVERRIDES["user"] = ["dash", "chat", "kb", "codelab"]
    m = cfg.effective_menus("user")
    assert {"org", "appearance", "sched"} <= set(m)
    assert m.count("org") == 1 and m.count("dash") == 1           # 不重复


def test_fixed_menus_not_duplicated_when_stored(restore):
    cfg.ROLE_MENU_OVERRIDES["data"] = ["dash", "org", "appearance", "sched", "kb"]
    m = cfg.effective_menus("data")
    assert m.count("sched") == 1 and "kb" in m


def test_custom_role_keeps_only_what_was_assigned(restore):
    """自定义角色不在 BUSINESS_PRESET 内：恒有项不适用（工作台恒有 + 勾选项）。"""
    cfg.ROLE_MENU_OVERRIDES["viewer"] = ["dash", "chat"]
    assert cfg.effective_menus("viewer") == ["dash", "chat"]


def test_admin_roles_are_locked(restore):
    cfg.ROLE_MENU_OVERRIDES["sys"] = ["dash", "chat"]               # 即便被误写进配置也不生效
    assert cfg.effective_menus("sys") == cfg.ROLE_MENUS["sys"]


def test_fixed_menus_are_not_assignable_and_not_in_rows():
    """恒有项既不进可分配池，也不该出现在矩阵行里（保密员看不到开关 = 关不掉）。"""
    from hanhai_server.routers.admin import MENU_ROWS
    assert not set(cfg.FIXED_BUSINESS_MENUS) & set(cfg.ASSIGNABLE_MENUS)
    assert not set(cfg.FIXED_BUSINESS_MENUS) & set(MENU_ROWS)
