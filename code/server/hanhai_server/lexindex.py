# -*- coding: utf-8 -*-
"""D152 词法倒排（大库窄候选的词法腿）。

检索的 BM25 口径是「中文相邻二元组 + 英文 / 数字词」（textproc.bm25_tokens）。窄候选若用 LIKE 逐片扫正文，
每个模式扫 1 万片要 100 ms（SQLite 实测），10 万片就是秒级、随库线性变差——不是真正的预筛。
这里把每片去重后的词项落到 chunk_terms(term, chunk_id)：词法腿变成按词项的索引查找，与库大小无关；
后续 BM25 仍对载入的候选精排，口径不变。

- 写：切片 flush 拿到 id 后调用 add；删除靠外键级联（删切片即删词项，SQLite 主键复用也不会留下旧词项）；
- 存量：启动后后台 backfill_missing 只补没有词项的切片；补齐前 candidate_ids 返回 None，调用方回退 LIKE；
- 没有可用词项的切片记一条空词项（term=""），这样「是否补齐」只看有没有词项行，查询永远不会匹配到它。"""
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from .db import Chunk, ChunkTerm, Document, async_session
from .textproc import bm25_tokens, indexed_text

TERM_MAX = 16
_state = "unknown"       # unknown=下次查询时查库 / complete=全部切片都有词项 / incomplete=补齐中

# 疑问 / 功能性二元组：命中成千上万片却不含任何信息，进预筛只会把真正含关键词的片挤出候选
_LEX_STOP = frozenset((
    "什么", "怎么", "怎样", "如何", "是否", "可以", "哪些", "哪个", "多少", "请问", "关于", "以及", "或者",
    "进行", "需要", "一下", "就是", "没有", "一个", "我们", "你们", "他们", "这个", "那个", "的话", "有没"))


def terms_of(content: str) -> list[str]:
    """一片正文的词项（去重、排序，便于复现）；没有可用词项时返回 [""]。"""
    ts = sorted({t for t in bm25_tokens(content or "") if len(t) >= 2})
    return ts or [""]


def query_terms(query: str) -> list[str]:
    """查询的词项：去重、去功能词；英文 / 数字词优先（最挑剔），二元组按出现顺序补足，至多 TERM_MAX 个。"""
    toks: list[str] = []
    for t in bm25_tokens(query or ""):
        if len(t) >= 2 and t not in toks and t not in _LEX_STOP:
            toks.append(t)
    words = [t for t in toks if t.isascii()]
    return (words + [t for t in toks if not t.isascii()])[:TERM_MAX]


def mark_dirty() -> None:
    global _state
    _state = "unknown"


async def add(s: AsyncSession, items) -> int:
    """给刚入库的切片写词项。items：[(chunk_id, content)] / [(chunk_id, content, ctx)] 或带 id / content
    （/ ctx）属性的 Chunk 对象；有上下文行的按「上下文行 + 正文」取词项（D157，与 BM25 / 向量化同一口径）。
    返回写了几行。"""
    rows = []
    for it in items:
        if isinstance(it, tuple):
            cid, content = it[0], indexed_text(it[2], it[1]) if len(it) > 2 else it[1]
        else:
            cid, content = it.id, indexed_text(getattr(it, "ctx", ""), it.content)
        if cid is None:
            raise ValueError("切片还没有 id：先 flush 再写词项")
        rows += [ChunkTerm(term=t, chunk_id=cid) for t in terms_of(content)]
    if rows:
        s.add_all(rows)
    mark_dirty()
    return len(rows)


async def complete(s: AsyncSession) -> bool:
    """全部切片都有词项行（= 索引可用）。结果缓存在进程里，写切片 / 补齐后作废。"""
    global _state
    if _state != "unknown":
        return _state == "complete"
    missing = (await s.execute(
        sa.select(Chunk.id).outerjoin(ChunkTerm, ChunkTerm.chunk_id == Chunk.id)
        .where(ChunkTerm.chunk_id.is_(None)).limit(1))).first()
    _state = "complete" if missing is None else "incomplete"
    return _state == "complete"


async def candidate_ids(s: AsyncSession, query: str, vis: set[int], limit: int) -> list[int] | None:
    """词法腿候选：含任一查询词项的切片，命中的不同词项越多越靠前，至多 limit 片。
    索引尚未补齐返回 None（调用方回退 LIKE）；没有可用词或可见范围为空返回 []。"""
    toks = query_terms(query)
    if not vis or not toks:
        return []
    if not await complete(s):
        return None
    stmt = (sa.select(ChunkTerm.chunk_id, sa.func.count().label("hits"))
            .join(Chunk, ChunkTerm.chunk_id == Chunk.id)
            .join(Document, Chunk.doc_id == Document.id)
            .where(Document.status == "active",
                   Document.enabled == True,           # noqa: E712
                   Document.kb_id.in_(vis),
                   ChunkTerm.term.in_(toks))
            .group_by(ChunkTerm.chunk_id)
            .order_by(sa.desc("hits"), ChunkTerm.chunk_id)
            .limit(limit))
    return [cid for cid, _n in (await s.execute(stmt)).all()]


async def backfill_missing(batch: int = 500) -> int:
    """给还没有词项的存量切片补词项（按 id 游标推进，空正文的切片也不会卡住）。返回补了几片。"""
    total, last = 0, 0
    while True:
        async with async_session() as s:
            rows = (await s.execute(
                sa.select(Chunk.id, Chunk.content, Chunk.ctx)
                .outerjoin(ChunkTerm, ChunkTerm.chunk_id == Chunk.id)
                .where(ChunkTerm.chunk_id.is_(None), Chunk.id > last)
                .order_by(Chunk.id).limit(batch))).all()
            if not rows:
                break
            await add(s, rows)
            await s.commit()
            total += len(rows)
            last = rows[-1][0]
    mark_dirty()
    return total
