# -*- coding: utf-8 -*-
"""测试口令唯一来源（本轮「测试口令集中」）：所有套件 / 脚本从这里取账号口令，
源码里不再出现可用口令字面量。

取值优先级：环境变量 > 隔离实例种子口令默认值。
安全闸：`BASE` 指向 :8000（线上实例）时，**没有显式环境变量就拒绝返回默认口令**
（raise RuntimeError）——线上演示账号口令会被用户轮换，默认值只对隔离实例的种子库成立。
环境变量一览（都可只设一个总闸 E2E_DEMO_PWD 覆盖全部种子号）：
  E2E_DEMO_PWD   种子/演示账号（zhang/wang/zhaomin/qianjin/sunlei）
  PWD_<NAME>     单账号覆盖（如 PWD_ZHANG / PWD_SUNLEI / PWD_ADMIN），优先于总闸
  E2E_EVAL_PWD   巡检号 chateval（PWD_EVAL 亦认）
  E2E_NEW_PWD    套件新建业务号的初始口令（原 hanhai1234）
  E2E_NEW_PWD2   改密流程里「改过去」的口令（原 hanhai12345）
  E2E_TMP_PWD    套件临时号 dNNtmp 的口令（原 Hanhai{NN}X 形态）
  E2E_TMP146_PWD 隔离实例常驻测试号 d146tmp（各套件原 PWD_D1xx_USER 亦认）
  E2E_VM_PWD     QEMU 练习机 SSH 口令（与平台无关，不设闸）
"""
import os

DEFAULT_SEED = "hanhai123"        # 仅隔离实例种子库成立；线上必须显式给环境变量
DEFAULT_EVAL = "Eval#Chat123"     # chateval 巡检号
DEFAULT_CREATED = "hanhai1234"    # 套件新建业务号初始口令
DEFAULT_ROTATED = "hanhai12345"   # 改密流程「改过去」的口令
DEFAULT_ISO_TMP = "Tmp#D14699"    # 隔离实例常驻测试号 d146tmp
DEFAULT_VM = "hanhai123"          # QEMU 练习机 ubuntu 账号（非平台账号）

SEED_USERS = ("zhang", "wang", "zhaomin", "qianjin", "sunlei")


def base() -> str:
    return os.environ.get("BASE", "http://127.0.0.1:8000").rstrip("/")


def is_live() -> bool:
    """BASE 指向 8000 端口（线上实例）即视为线上。"""
    b = base()
    return b.rsplit(":", 1)[-1] == "8000"


def _pick(env_names, default, guard=True, what=""):
    for n in env_names:
        v = os.environ.get(n)
        if v:
            return v
    if guard and is_live():
        raise RuntimeError(
            "BASE 指向线上实例(:8000)：" + (what or "该账号") + "的口令必须显式用环境变量给出"
            + ("（" + "/".join(env_names) + "）" if env_names else "")
            + "，拒绝使用默认值（默认口令只对隔离实例种子库成立）。")
    return default


def seed_pwd(name=None):
    """种子/演示账号口令。name 给账号名时先认 PWD_<NAME>（既有单账号覆盖习惯）。"""
    envs = ["E2E_DEMO_PWD"]
    if name:
        envs = [f"PWD_{name.upper()}", "E2E_DEMO_PWD"]
    return _pick(envs, DEFAULT_SEED, what=f"种子账号 {name or '(默认)'}")


def sys_pwd():
    """系统管理员 sunlei 的口令（PWD_SYS / SYS_PWD / SYSP 优先，兼容既有习惯）。"""
    return _pick(["PWD_SYS", "SYS_PWD", "SYSP", "E2E_DEMO_PWD"], DEFAULT_SEED,
                 what="系统管理员 sunlei")


def sec_pwd():
    """保密员 zhaomin 的口令（PWD_SEC 优先，兼容既有习惯）。"""
    return _pick(["PWD_SEC", "E2E_DEMO_PWD"], DEFAULT_SEED, what="保密员 zhaomin")


def eval_pwd():
    """巡检号 chateval 的口令。"""
    return _pick(["E2E_EVAL_PWD", "PWD_EVAL", "PWD_CHATEVAL", "PWD_EV"], DEFAULT_EVAL,
                 what="巡检号 chateval")


def created_pwd():
    """套件新建业务号的初始口令（审批建号 / admin 建号后立刻用它登录）。"""
    return _pick(["E2E_NEW_PWD"], DEFAULT_CREATED, what="新建测试账号")


def rotated_pwd():
    """改密流程测试里「改过去」的口令（与 created_pwd 区分，避免自缴）。"""
    return _pick(["E2E_NEW_PWD2"], DEFAULT_ROTATED, what="改密流程目标口令")


def tagged_pwd(tag):
    """套件临时号口令（d82tmp/d86tmp… 原 Hanhai{tag}X 形态）。E2E_TMP_PWD 可整体覆盖。"""
    return _pick(["E2E_TMP_PWD"], f"Hanhai{tag}X", what=f"临时号 d{tag}tmp")


def iso_tmp_pwd(env=None):
    """隔离实例常驻测试号 d146tmp 的口令。env 给套件原有单套件变量名（PWD_D154_USER 等）优先认。"""
    envs = [e for e in (env, "E2E_TMP146_PWD") if e]
    return _pick(envs, DEFAULT_ISO_TMP, what="隔离实例测试号 d146tmp")


def vm_pwd():
    """QEMU 练习机 ubuntu SSH 口令（非平台账号，不设 :8000 闸）。"""
    return _pick(["E2E_VM_PWD"], DEFAULT_VM, guard=False)
