# -*- coding: utf-8 -*-
"""speccache（投机检索缓存）单元测试：键 = 账号 + 问题，命中须可见库未变。"""
from hanhai_server import speccache as sc


def test_hit_requires_same_user_and_same_visible_set():
    out = {"result": "[]"}
    sc.put("zhang", "差旅住宿标准是多少", out, {1, 2})
    assert sc.get("zhang", "差旅住宿标准是多少", {2, 1}) is out      # 集合顺序无关
    assert sc.get("lisi", "差旅住宿标准是多少", {1, 2}) is None       # 他人同问不命中
    assert sc.get("zhang", "高铁二等座标准", {1, 2}) is None          # 改写不命中
    assert sc.get("zhang", "差旅住宿标准是多少", {1}) is None         # 授权收回即作废
    assert sc.get("zhang", "差旅住宿标准是多少", {1, 2, 3}) is None   # 新增可见库也不沿用旧结果


def test_query_is_stripped_not_fuzzy():
    out = {"result": "[]"}
    sc.put("zhang", "  差旅标准 ", out, {1})
    assert sc.get("zhang", "差旅标准", {1}) is out
    assert sc.get("zhang", "差旅", {1}) is None


def test_expiry_and_bounded_size():
    sc.put("zhang", "过期用例", {}, {1})
    key = ("zhang", "过期用例")
    ts, vis, val = sc._cache[key]
    sc._cache[key] = (ts - sc._TTL - 1, vis, val)
    assert sc.get("zhang", "过期用例", {1}) is None
    for i in range(sc._MAX + 5):
        sc.put("bulk", f"q{i}", {}, {1})
    assert len(sc._cache) <= sc._MAX + 2                         # 超限整体清空，不无界增长
