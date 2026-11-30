# -*- coding: utf-8 -*-
"""投机检索缓存（D107；D129 转正为独立模块）。

自由对话在 TTFT 窗口预跑 kb_search（原始问句），模型首轮真调用命中即免一次嵌入+检索
往返。原先是 routers/kb.py 里的私有名，被 chat 与工具插件跨层 import（违反开发规范
import 规则），且只按问题做键。本模块补两条边界：
- 键 = 账号 + 问题：检索结果按各人可见库过滤，只按问题做键会把甲的结果发给乙；
- 命中时复核可见库快照：预跑之后授权被收回（退组 / 解除共享 / 删库）即作废，不返回旧结果。
短 TTL + 仅进程内（不落库，非业务状态）。"""
import time

_TTL = 180.0
_MAX = 32
# (账号, 问题) → (写入时刻, 当时可见库 id 集合, 工具结果)
_cache: dict[tuple[str, str], tuple[float, frozenset, dict]] = {}


def put(username: str, query: str, out: dict, visible_ids=()) -> None:
    """写入预跑结果。visible_ids = 预跑时该账号可见的知识库 id（命中时据此复核）。"""
    if len(_cache) > _MAX:      # 简单防膨胀
        _cache.clear()
    _cache[(username, query.strip())] = (time.time(), frozenset(visible_ids), out)


def get(username: str, query: str, visible_ids=()) -> dict | None:
    """命中条件：同账号 + 精确同串（strip 后）+ 可见库未变。不做模糊匹配——模型改写
    query 是有意的检索意图，宽松命中会塞给它错误的结果集，宁可让它真跑一次。"""
    hit = _cache.get((username, query.strip()))
    if hit and time.time() - hit[0] < _TTL and hit[1] == frozenset(visible_ids):
        return hit[2]
    return None
