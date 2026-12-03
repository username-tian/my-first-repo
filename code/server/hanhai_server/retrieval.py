"""检索管线（A7）：prepare → recall → fuse → rerank → expand → assemble。

自 routers/kb.py 迁出（行为零变化）：可见性过滤、查询向量、BM25 + 向量 RRF 融合、
本机重排、D40 归纳宽取样。`/api/retrieval` 端点与 chat / kb_search / bid / research
的内部调用统一走 `retrieve()` → `Retriever.run()`；每阶段可被子类替换：

  prepare   查询准备（A1：有历史且命中触发规则 → 快档把追问改写成独立问句，失败回退原句）
  recall    可见性 → 加载切片 → 查询向量 → D80 SQL 向量腿候选
  fuse      向量 top-N ∪ BM25 top-N → RRF(k=60) 融合序
  rerank    本机 bge-reranker 精排（不可用则融合序即终序，保留向量分供闸门分档；D147 按预算只精排前段）
  expand    邻块扩展（D157：排第一的命中够强时，带上它在同一篇里的前后片，接在 top_k 之后）
  assemble  截断 top_k → records（+ 邻片）

宽取样（wide）不走融合/重排：按文档平衡取样即终序（D40）。
切片文本统一经 _ctext：带上下文行（D157「文档 › 章节」）的切片，BM25 / 记录正文都按「上下文行 + 正文」算。
"""
import asyncio
import base64
import logging
import math
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import config as cfg
from .audit import write as audit_write
from . import lexindex
from .db import (Chunk, Document, IS_PG, KbGrant, KbShare, KbSpace, Team, TeamMember,
                 User, async_session)
from .embedding import _PGVEC_DIM, _default_embed_model, query_vecs_for, true_embed_texts
from .seed import pseudo_vec
from .textproc import bm25_tokens as _bm25_tokens
from .textproc import indexed_text

log = logging.getLogger(__name__)


def _ctext(ch) -> str:
    """切片进 BM25 / 记录正文的文本：有上下文行（D157）就拼在正文前面（与向量化、词法倒排同一口径）。"""
    return indexed_text(getattr(ch, "ctx", "") or "", ch.content or "")


# ---------- 可见性（与 social.py 的共享/发布状态机、admin.py 的团队授权联动） ----------
#   - global/dept 且 published：全员可见
#   - personal：本人可见（任何发布状态）；组织发布通过后组织成员可见
#   - 共享（KbShare）：被共享好友可见（只读）
#   - 团队授权（KbGrant）：授权团队全员可见；can_edit 团队可维护内容

async def _my_team_ids(s: AsyncSession, username: str) -> set[int]:
    """本人所属团队（成员或组长）。"""
    ids = {t.team_id for t in (await s.execute(
        select(TeamMember).where(TeamMember.username == username))).scalars().all()}
    ids |= {t.id for t in (await s.execute(
        select(Team).where(Team.owner == username))).scalars().all()}
    return ids


async def visible_kbs(s: AsyncSession, u: User) -> list[KbSpace]:
    """当前用户可见的库列表（好友共享 / 团队授权 / 发布范围）。"""
    kbs = (await s.execute(select(KbSpace))).scalars().all()
    shared = {r.kb_id for r in (await s.execute(
        select(KbShare).where(KbShare.to_user == u.username))).scalars().all()}
    my_teams = await _my_team_ids(s, u.username)
    granted = {g.kb_id for g in (await s.execute(
        select(KbGrant).where(KbGrant.team_id.in_(my_teams)))).scalars().all()} if my_teams else set()
    out = []
    for k in kbs:
        if k.owner == u.username:
            out.append(k)
        elif k.scope == "global" and k.pub_status == "published":
            out.append(k)          # 全局公开库全员可见（“发布到全局”的产品语义）
        elif k.id in shared:
            out.append(k)
        elif k.id in granted:
            out.append(k)          # 部门/组织库走团队授权（DAP：不授权就看不到）
        elif (k.org_id and k.pub_status == "published" and k.org_id in my_teams):
            out.append(k)          # 双审通过后发布到本人所在组织
    return out


async def _visible_ids(s: AsyncSession, u: User) -> set[int]:
    return {k.id for k in await visible_kbs(s, u)}


class RetrQuery(BaseModel):
    query: str
    top_k: int = Field(4, ge=1, le=100)   # 负值会让切片倒截（[:-1]），越界值直接 422
    kb_ids: list[int] | None = None   # 对话输入卡的“知识库范围”：None=全部可见库
    wide: bool = False                # D40 归纳模式：按文档平衡取样（总结/生成类任务用）
    history: list[dict] | None = None   # A1：最近几轮 [{role, content}]（时间正序）供追问改写；None/[]=不改写


# ---------- 打分原语 ----------

def _cos(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return 0.0
    return float(a @ b / (na * nb))


def _rank(query: str, rows: list, top_k: int, qvs: dict | None = None) -> list[dict]:
    """余弦排序（rows: [(Chunk, Document)]），返回 top_k 命中。库内测试 / 定时任务口径。
    qvs=按切片维度预生成的查询向量（D47c）；缺省回退伪向量口径（兼容旧调用方）。"""
    if qvs is None:
        qvs = {2048: np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32)}
    scored = []
    for ch, doc in rows:
        v = np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)
        qv = qvs.get(len(v))
        if qv is None:
            continue           # 真向量端点此刻不可达：宁缺毋错
        scored.append((_cos(qv, v), ch, doc))
    scored.sort(key=lambda x: -x[0])
    # dim 随记录返回：chat 的相关性闸门按维度取阈值（2048 伪向量 / 1024 真向量分档）
    return [{"score": round(sc, 4), "dim": len(np.frombuffer(base64.b64decode(ch.embedding),
                                                             dtype=np.float32)),
             "content": _ctext(ch), "page_no": ch.page_no,
             "doc_title": doc.title, "doc_id": doc.id}
            for sc, ch, doc in scored[:top_k] if sc > 0.02]


def _rank_wide(query: str, rows: list, max_docs: int = 16,
               chunk_chars: int = 420, char_budget: int = 12000,
               qvs: dict | None = None) -> list[dict]:
    """归纳类任务的广覆盖检索（D40）：每篇文档取样数随文档数自适应（篇多取少、篇少取多），
    切片多的文档内按阅读顺序等距取样（伪向量 top-N 会聚在同一段），全局字符预算封顶——
    点问 top-k 只见局部，“总结整个库/依库起草”需要见到每篇文档。"""
    if qvs is None:
        qvs = {2048: np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32)}
    by_doc: dict = {}
    for ch, doc in rows:
        v = np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)
        qv = qvs.get(len(v))
        if qv is None:
            continue
        by_doc.setdefault(doc.id, (doc, []))[1].append((_cos(qv, v), ch))
    per_doc = 2 if len(by_doc) >= 8 else 4 if len(by_doc) >= 3 else 24
    docs = []
    for doc, lst in by_doc.values():
        seq = sorted(lst, key=lambda x: x[1].id)          # id 序≈阅读顺序
        if len(seq) > per_doc * 3:
            step = len(seq) / per_doc                     # 等距抽样铺满全篇
            top = [seq[min(len(seq) - 1, int(i * step))] for i in range(per_doc)]
        else:
            top = sorted(lst, key=lambda x: -x[0])[:per_doc]
        docs.append((max(sc for sc, _ in lst), doc, sorted(top, key=lambda x: -x[0])))
    docs.sort(key=lambda x: -x[0])
    out, used = [], 0
    for _best, doc, lst in docs[:max_docs]:
        for _sc, ch in lst:
            txt = _ctext(ch)[:chunk_chars]
            # 不带 score：归纳取样按覆盖选片，分数对用户无意义（显示 0 反而误导）
            out.append({"content": txt,
                        "page_no": ch.page_no, "doc_title": doc.title, "doc_id": doc.id})
            used += len(txt)
            if used >= char_budget:
                return out
    return out


# ---------- D67 混合检索 + 重排（开源栈吸收 B：LlamaIndex/Verba 混检模式 + llama.cpp 原生 /v1/rerank） ----------
# 向量检索语义强、BM25 精确词面强（制度编号/型号/专名）——两路召回 RRF 融合后，
# 本地 bge-reranker 交叉编码器精排 top 候选。重排端点不可用时融合序即终序，
# 检索永不因重排挂掉（降级链：rerank → vec/bm25 融合序 → 纯向量序）。

_BM25_K1, _BM25_B = 1.5, 0.75
# chunk.id → (文档长度 dl, 词频表 tf)。缓存的是打分真正需要的两项——原实现缓存整段
# token 列表，每次查询都要对全部可见切片重算一遍词频。词项字符串经 intern 共享
# （同一二元组全库只有一个字符串对象），缓存内存约为原 token 列表缓存的 1/3。
# 重解析=删旧插新，id 变化即失效。
_tf_cache: dict[int, tuple[int, dict]] = {}
_TF_CACHE_MAX = 50_000


def _bm25_rank(query: str, rows: list, top_n: int) -> list[tuple]:
    """BM25(k1=1.5, b=0.75) 打分（语料=本次可见切片集合，df 按集合统计）。

    得分与原逐词实现逐项相等，只改计算方式：① 每个切片的词频表按 chunk.id 缓存；
    ② 文档频率 df 只对「查询里出现过的词」统计（非查询词的 df 从不参与打分，原实现
    却对语料全部词项统计）。检索每次都把可见范围的全部切片载入后过这里——大库下
    这两项是每一问的固定 CPU 开销。"""
    if len(_tf_cache) > _TF_CACHE_MAX:
        _tf_cache.clear()
    q = _bm25_tokens(query)
    if not q or not rows:
        return []
    n_docs = len(rows)
    qset = set(q)
    df: dict[str, int] = {w: 0 for w in qset}
    tfs: list[tuple[int, dict]] = []
    total_dl = 0
    for ch, _doc in rows:
        _t = _ctext(ch)                 # D157：上下文行一起进词频（与词法倒排 / 向量化同一口径）
        _h = hash(_t)                   # D152：连同内容哈希校验——切片重切 / 删除后主键可能复用（SQLite），
        item = _tf_cache.get(ch.id)     # 只按 id 缓存会把旧词频安到新切片上
        if item is None or item[0] != _h:
            tf: dict[str, int] = {}
            for w in _bm25_tokens(_t):
                w = sys.intern(w)
                tf[w] = tf.get(w, 0) + 1
            item = (_h, sum(tf.values()), tf)   # 文档长度＝token 总数（含重复）
            _tf_cache[ch.id] = item
        tfs.append((item[1], item[2]))
        total_dl += item[1]
        ctf = item[2]
        for w in qset:
            if w in ctf:
                df[w] += 1
    avgdl = total_dl / n_docs or 1.0
    scored = []
    for (ch, doc), (dl, tf) in zip(rows, tfs):
        sc = 0.0
        for w in q:
            f = tf.get(w)
            if not f:
                continue
            d = df[w]
            idf = (n_docs - d + 0.5) / (d + 0.5)
            sc += (idf + 1) * f * (_BM25_K1 + 1) / (
                f + _BM25_K1 * (1 - _BM25_B + _BM25_B * dl / avgdl))
        if sc > 0:
            scored.append((sc, ch, doc))
    scored.sort(key=lambda x: -x[0])
    return scored[:top_n]


# D147 重排预算。本机 bge-reranker（CPU、8 线程）实测约 230 token/秒，4 个槽位并行没有增益——纯算力瓶颈，
# 时延 ≈ 送进去的字数；而重排在检索的关键路径上、超时 30 秒。此前每片截 800 字、点问 12 片 / 起草 24 片
# 全量送，真实文档一多必然超时（24×800 字实测 56 秒）：超时等于白等 30 秒再回落。8084 物理批放大
# （-ub 2048）之前这类请求被引擎秒拒（HTTP 500）、立刻回落；放大后变成「真算 + 超时」，反而更慢。
# 所以按预算只精排融合序最靠前的若干片：每片截 400 字，查询 + 各片合计约 1600 token（≈ 7 秒封顶），
# 至少送 4 片（点问 top_k=4 的前段必须都是重排分）。装不下的尾片不送，由 rerank 阶段按融合序接在后面。
# token 数按 0.7/字 上界估（中文实测 0.64–0.67）
_RERANK_DOC_CHARS = 400
_RERANK_BUDGET_TOKENS = 1600
_RERANK_MIN_DOCS = 4
_RERANK_TOKEN_PER_CHAR = 0.7

# D152 大库窄候选。此前 recall 每一问都把可见范围的全部切片连同向量（base64，1024 维约 5.4KB/片）载入内存，
# 再对全部切片算余弦、做 BM25：10 万切片 ≈ 1GB 向量 + 每问数秒 CPU，且随库线性变差。
# 超过 _BIG_CORPUS 片就不再全量载入：词法腿查词法倒排（lexindex：含任一查询词项的切片，命中的词项越多越靠前，
# 至多 _LEX_CANDIDATES 片；倒排还没补齐时回退 LIKE 扫描），向量腿 PostgreSQL 走 pgvector SQL（D80），
# SQLite 只在词法候选里算余弦（演示库不面向大库）。
# HANHAI_RETR_BIG=0 可强制走窄候选路径（压测 / 对比用）。
_BIG_CORPUS = int(os.environ.get("HANHAI_RETR_BIG", "8000"))
_LEX_CANDIDATES = 1000              # 进 BM25 的词法候选上限（再多只是让冷启动的分词更慢，不改变前几名）
_LIKE_TOKENS = 8
_LIKE_MISS = "\ue000\ue001"        # 占位词（私有区字符）：永远匹配不到，让 LIKE 回退的 SQL 文本固定为 8 个槽


async def _query_vecs_without_rows(query: str, model_hint: str = "") -> dict[int, np.ndarray]:
    """大库路径的查询向量：不靠载入切片推维度——2048 伪向量恒有，真向量按库配置 / 默认 embedding 模型试一次。"""
    out = {2048: np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32)}
    tried: set[str] = set()
    for cand in (model_hint, _default_embed_model()):
        if not cand or cand in tried:
            continue
        tried.add(cand)
        tv = await true_embed_texts(cand, [query])
        if tv:
            v = np.frombuffer(base64.b64decode(tv[0]), dtype=np.float32)
            if len(v) != 2048:
                out[len(v)] = v
            break
    return out


async def _like_candidate_ids(s: AsyncSession, query: str, vis: set[int], limit: int) -> list[int]:
    """词法腿的回退路径（词法倒排还没补齐时才用）：查询词项逐个 LIKE 扫正文，命中的词越多越靠前，至多 limit 片。
    LIKE 随库线性变慢（每模式扫 1 万片 100 ms），所以只取 _LIKE_TOKENS 个词项、在整句里均匀取样。
    没有可用词或可见范围为空返回 []。"""
    cand = lexindex.query_terms(query)
    if len(cand) > _LIKE_TOKENS:                   # 均匀取样：整句从头到尾都照顾到
        step = len(cand) / _LIKE_TOKENS
        cand = [cand[int(i * step)] for i in range(_LIKE_TOKENS)]
    toks = list(cand)
    if not vis or not toks:
        return []
    while len(toks) < _LIKE_TOKENS:
        toks.append(_LIKE_MISS)
    likes = [Chunk.content.ilike(f"%{t}%", escape="\\") for t in toks]
    hits = case((likes[0], 1), else_=0)
    for lk in likes[1:]:
        hits = hits + case((lk, 1), else_=0)
    stmt = (select(Chunk.id).join(Document, Chunk.doc_id == Document.id)
            .where(Document.status == "active",
                   Document.enabled == True,           # noqa: E712
                   Document.kb_id.in_(vis),
                   or_(*likes))
            .order_by(hits.desc(), Chunk.id)
            .limit(limit))
    return list((await s.execute(stmt)).scalars().all())


_SENT_END = re.compile(r"[。；！？!?;\n]")


def _rerank_window(query: str, doc: str) -> str:
    """重排器只看每片前 _RERANK_DOC_CHARS 字（D147 预算）。切片加长到 700 字（D152）后，命中段落在后半段时
    重排器根本看不到，闸门会把真相关的片判成无关。所以先按查询词项找正文里最值得看的窗口，以它为中心截
    （窗口起点对齐到句读），找不到任何词项就截开头。
    窗口打分不能只数命中个数：只出现一次的关键词（「保险」）比出现几十次的泛词（「试验」）更能定位——
    每个命中按「1 / 该词项在本文出现次数」计分，窗口里每多一个不同词项再加 0.5。"""
    width = _RERANK_DOC_CHARS
    if len(doc) <= width:
        return doc
    hits: list[tuple[int, str]] = []
    for t in lexindex.query_terms(query):
        if t.isascii() and not t.isalnum():        # 标点 / 符号不参与定位
            continue
        start = 0
        while len(hits) < 4000:
            i = doc.find(t, start)
            if i < 0:
                break
            hits.append((i, t))
            start = i + 1
    if not hits:
        return doc[:width]
    hits.sort()
    poss = [h[0] for h in hits]
    cnt: Counter = Counter(h[1] for h in hits)
    weight = [1.0 / cnt[h[1]] for h in hits]
    best_score, best_k, best_j = -1.0, 0, 0
    inside: Counter = Counter()
    sc, j = 0.0, 0
    for k in range(len(hits)):                     # 双指针滑窗：窗口 = [第 k 个命中, 第 k 个命中 + width)
        if j < k:
            j, inside, sc = k, Counter(), 0.0
        while j < len(hits) and poss[j] <= poss[k] + width - 1:
            inside[hits[j][1]] += 1
            sc += weight[j]
            j += 1
        total = sc + 0.5 * len(inside)
        if total > best_score:
            best_score, best_k, best_j = total, k, j
        inside[hits[k][1]] -= 1
        if not inside[hits[k][1]]:
            del inside[hits[k][1]]
        sc -= weight[k]
    lo, hi = poss[best_k], poss[best_j - 1]
    sent = _SENT_END.search(doc, hi)                                    # 最后一个命中所在的句子要完整进窗口
    min_start = max(0, (sent.end() if sent else hi + len(hits[best_j - 1][1])) - width)
    center = max(min_start, min((lo + hi) // 2 - width // 2, len(doc) - width))
    seg_start = max(min_start, center - 50)                             # 起点对齐到句读（最多回看 50 字）
    ends = list(_SENT_END.finditer(doc[seg_start:center]))
    return doc[(seg_start + ends[-1].end()) if ends else center:][:width]


def _rerank_plan(query: str, docs: list[str]) -> tuple[list[str], int]:
    """重排预算：返回 (逐片截窗后的前 n 片, n)——前 n 片送引擎，其余不送。docs 须按融合序传入。"""
    cut = [_rerank_window(query, d) for d in docs]
    room = _RERANK_BUDGET_TOKENS - int(len(query) * _RERANK_TOKEN_PER_CHAR)
    n = 0
    for d in cut:
        room -= int(len(d) * _RERANK_TOKEN_PER_CHAR)
        if room < 0 and n >= _RERANK_MIN_DOCS:
            break
        n += 1
    return cut[:n], n


async def _rerank_scores(query: str, docs: list[str]) -> list[float | None] | None:
    """本地重排：注册表 type=rerank 条目（D21 目录预留类型）→ llama.cpp /v1/rerank
    （bge-reranker-v2-m3，--reranking 起的 8084）。未配置/不可达 → None（融合序兜底）。
    D147：返回与 docs 等长的列表——送引擎的前 n 片是重排分，预算外的尾片为 None（见 _rerank_plan）。"""
    e = next((m for m in cfg.LLM_MODEL_ENTRIES
              if m.get("type") == "rerank" and m.get("enabled", True)
              and cfg.llm_target(m.get("name", ""))[0]
              and not cfg.model_blocked_offline(m)), None)
    if e is None or not docs:
        return None
    base = cfg.llm_target(e["name"])[0].rstrip("/")
    send, n = _rerank_plan(query, docs)
    if n < len(docs):
        log.info("重排预算：只精排融合序前 %d/%d 片（查询 %d 字）", n, len(docs), len(query))
    try:
        import httpx
        from .llm_client import _verify_ctx   # D141：同 _embed_request
        async with httpx.AsyncClient(timeout=30, verify=await _verify_ctx()) as cli:
            r = await cli.post(f"{base}/rerank",
                               json={"model": e["name"], "query": query, "documents": send})
            r.raise_for_status()
            out = [0.0] * n
            for it in r.json().get("results", []):
                if 0 <= it.get("index", -1) < len(out):
                    # llama.cpp 返回原始 logit（实测相关 +4、无关 -5~-11）：
                    # sigmoid 归一到 0-1，闸门阈值才可跨端点移植
                    out[it["index"]] = 1.0 / (1.0 + math.exp(
                        -max(-30.0, min(30.0, float(it.get("relevance_score", 0))))))
            return out + [None] * (len(docs) - n)
    except Exception as ex:  # noqa: BLE001 — 任何失败都回落融合序
        # D147：回退要可见。此前静默 return None——8084 物理批默认 512，查询 + 800 字切片超限即
        # HTTP 500，真实文档上重排从未生效、上线半个月无人发现（D142 顺手发现）。服务日志只收
        # WARNING 及以上，所以这里用 warning
        _sc = getattr(getattr(ex, "response", None), "status_code", "")
        log.warning("重排不可用，回退融合序：%s%s（端点 %s，%d 片）", type(ex).__name__,
                    f" HTTP {_sc}" if _sc else "", e["name"], len(docs))
        return None


def _rec(ch, doc, score, scorer: str) -> dict:
    return {"score": score,
            "dim": len(np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)),
            "content": _ctext(ch), "page_no": ch.page_no,
            "doc_title": doc.title, "doc_id": doc.id, "scorer": scorer}


async def _vec_topk_sql(s: AsyncSession, qv: np.ndarray, vis: set[int],
                        n: int) -> list[tuple[float, int]]:
    """D80 查询路径 SQL 化（仅向量腿）：pgvector 余弦距离（<=>）取 top-N，
    可见性/停用过滤与内存路径同口径（active + enabled + kb 白名单）。
    qv 传向量字面量字符串经 CAST，vis 传 list（asyncpg 原生数组 ↔ ANY）。
    返回 [(sim, chunk_id)]，按相似度降序（ORDER BY 距离升序）。"""
    lit = "[" + ",".join(f"{x:.6g}" for x in qv.tolist()) + "]"
    rows = (await s.execute(text(
        "SELECT c.id, 1 - (c.vec <=> CAST(:qv AS vector)) AS sim "
        "FROM chunks c JOIN documents d ON c.doc_id = d.id "
        "WHERE d.status = 'active' AND d.enabled AND d.kb_id = ANY(:vis) "
        "AND c.vec IS NOT NULL "
        "ORDER BY c.vec <=> CAST(:qv AS vector) LIMIT :n"),
        {"qv": lit, "vis": list(vis), "n": n})).all()
    # SELECT 列序是 (id, sim)——这里翻转为调用方约定的 (sim, chunk_id)
    return [(float(sim), cid) for cid, sim in rows]


# ---------- A1 查询改写（多轮指代消解） ----------
# 「那高铁呢」「这个要审批吗」——原句向量/词面都对不上目标切片，检索层空召回，模型再会消解也没引用。
# 有历史且命中触发规则时，用本地快档 few-shot 生成独立问句；温度 0、超时短（默认 1.5s），
# 任何失败（无快档 / 超时 / 端点故障 / 空输出）一律原句——检索永不因改写失败而中断或变慢太多。
# 超时默认 3.0s（文档写 1.5s；本机 4B 实测 1.35–2.0s/次、冷启 6.8s，1.5 会让一半改写超时回退）。
# 只走账号首选的本地对话模型（本机 = 4B；本机注册表里 4B 的 tier 也是 strong，所以不能按 tier 挑），
# 单候选不带备用链：改写绝不占 30B 槽。
# HANHAI_QUERY_REWRITE=0 整体关闭（回退开关）。
_REWRITE_MARKERS = ("那", "这个", "上面", "它")
_REWRITE_SHORT = 30
_REWRITE_TIMEOUT = float(os.environ.get("HANHAI_REWRITE_TIMEOUT", "5.0"))   # 冷预填 ≈2.5s + 解码 ≈1s（CPU 4B）留余量
_REWRITE_ON = os.environ.get("HANHAI_QUERY_REWRITE", "1") != "0"
_REWRITE_MAX_CHARS = 120
_REWRITE_SYS = ("你是对话检索的查询改写器：根据对话历史，把用户的最新提问改写成一个不依赖上下文、"
                "可独立理解的检索问句。只输出改写后的问句本身，不要解释、不要引号、不要前缀；"
                "提问本身已经完整时原样输出。")
_REWRITE_FEWSHOT = [
    (("用户：公司差旅住宿标准是多少？", "助手：员工出差住宿标准为每人每天 450 元，一线城市 600 元。"),
     "那高铁呢？", "公司差旅高铁票费用标准是多少？"),
    (("用户：采购申请流程是怎样的？", "助手：填写采购申请单，经部门负责人审批后交采购部统一采购。"),
     "这个需要总经理审批吗？", "采购申请需要总经理审批吗？"),
    (("用户：X 型密封件的耐温范围是多少？", "助手：X 型密封件耐温 -40℃ 至 200℃。"),
     "它的保质期多久", "X 型密封件的保质期是多久？"),
]
_REWRITE_PREFIX = re.compile(r"^(?:改写后|改写|独立问句|检索问句|问题|提问|助手|回答|Q|A)\s*[:：]\s*")


def _rewrite_may_apply(query: str) -> bool:
    """问题侧触发条件（不看历史）：< 30 字 或 含指代词。调用方先用它决定要不要去取历史。"""
    return bool(query) and (len(query) < _REWRITE_SHORT
                            or any(k in query for k in _REWRITE_MARKERS))


def _needs_rewrite(query: str, history) -> bool:
    return bool(history) and _rewrite_may_apply(query)


def _fast_chain(username: str) -> list[tuple]:
    """改写用的快档：账号首选（列表第一个）本地对话模型，单候选 [(name, base, key, entry)]——
    与 chat._summary_chain 同一取法，但不带备用链：改写绝不落到 30B。首选非本地 / 无 → []。"""
    names = cfg.user_model_names(username, "chat")
    if not names:
        return []
    base, key = cfg.llm_target(names[0])
    if not (base and cfg._base_is_local(base)):
        return []
    return [(names[0], base, key, cfg.model_entry(names[0]))]


def _rewrite_prompt(query: str, history) -> list[dict]:
    """历史段只取最近 2 轮、每条截 120 字：改写只需要「上一话题的实体」，而这段是每轮都变的
    未缓存部分——按 6 条×300 字拼时实测 218 个新 token、冷预填 3.8s（CPU 4B ≈58 tok/s），
    直接撞穿超时回退原句（12-01 conv 3140 实锤）；瘦身后新 token 约减半。"""
    msgs = [{"role": "system", "content": _REWRITE_SYS}]
    for (u_in, a_in), new_q, new_a in _REWRITE_FEWSHOT:
        msgs.append({"role": "user", "content": f"对话：\n{u_in}\n{a_in}\n提问：{new_q}"})
        msgs.append({"role": "assistant", "content": new_a})
    hist = "\n".join(f"{'用户' if m.get('role') == 'user' else '助手'}：{(m.get('content') or '').strip()[:120]}"
                     for m in (history or [])[-4:] if isinstance(m, dict))
    msgs.append({"role": "user", "content": f"对话：\n{hist}\n提问：{query}"})
    return msgs


def _clean_rewrite(out: str, original: str) -> str:
    """模型输出 → 检索串：首个非空行、去前缀/两端引号、封顶；空或无实义字符 → 原句。"""
    s = next((ln.strip() for ln in (out or "").splitlines() if ln.strip()), "")
    s = _REWRITE_PREFIX.sub("", s).strip().strip("「」『』“”\"'")
    if not re.search(r"[\w\u4e00-\u9fff]", s):
        return original
    return s[:_REWRITE_MAX_CHARS]


async def _rewrite_query(query: str, history, username: str) -> str:
    """快档生成独立问句；超时 / 异常 / 空输出 → 原句。"""
    chain = _fast_chain(username)
    if not chain:
        return query
    from .llm_client import complete
    _t0 = time.monotonic()
    try:
        out = await asyncio.wait_for(
            complete(_rewrite_prompt(query, history), chain, temperature=0.0,
                     think=False, max_tokens=64, utility=True),   # D145：改写是无前缀小调用，走工具槽不碰会话槽
            timeout=_REWRITE_TIMEOUT)
    except Exception as e:    # noqa: BLE001 — 超时/端点故障都回原句（CancelledError 是 BaseException，照常上抛）
        # 回退要可见：后台任务（记忆蒸馏 / 上一轮追问建议）与改写抢同一引擎时会超时，日志是排查线索
        log.warning("A1 改写回退原句：%s（%.0f ms，快档 %s）", type(e).__name__,
                    (time.monotonic() - _t0) * 1000, chain[0][0])
        return query
    return _clean_rewrite(out, query)


# ---------- 管线 ----------

@dataclass
class RetrContext:
    """一次检索的全部中间态；阶段之间只经由它传递。"""
    q: RetrQuery
    u: User
    query: str = ""                          # 检索串（A1 起可与 q.query 不同）
    vis: set[int] = field(default_factory=set)
    rows: list = field(default_factory=list)             # [(Chunk, Document)]
    qvs: dict = field(default_factory=dict)              # dim → 查询向量
    vec_cand: list | None = None             # D80 SQL 向量腿 [(sim, ch, doc)]；None=内存余弦
    order: list = field(default_factory=list)            # 融合序 [rrf, ch, doc, vec_score]
    ranked: list = field(default_factory=list)           # 精排序 [(score, scorer, ch, doc)]
    neighbours: list = field(default_factory=list)       # D157 邻片 [(score, "neighbor", ch, doc)]
    records: list[dict] = field(default_factory=list)    # 终序
    elapsed_ms: int = 0
    narrow: bool = False       # D152：走了大库窄候选路径（压测 / 诊断用）

    def as_dict(self) -> dict:
        """/api/retrieval 响应体：{records, elapsed_ms}；追问改写生效时多一个 rewrite（实际检索串）。"""
        d = {"records": self.records, "elapsed_ms": self.elapsed_ms}
        if self.query != self.q.query:
            d["rewrite"] = self.query
        return d


class Retriever:
    """检索管线。每阶段一个方法，子类按需替换（A1 改 prepare、A4 改 expand）。"""

    async def run(self, s: AsyncSession, u: User, q: RetrQuery) -> RetrContext:
        t0 = time.time()
        ctx = RetrContext(q=q, u=u)
        await self.prepare(ctx, s)
        await self.recall(ctx, s)
        if q.wide:
            # D40 归纳宽取样：按文档平衡取样即终序，不走融合/重排
            ctx.records = _rank_wide(ctx.query, ctx.rows, qvs=ctx.qvs)
        else:
            await self.fuse(ctx)
            await self.rerank(ctx)
            await self.expand(ctx, s)
            self.assemble(ctx)
        ctx.elapsed_ms = int((time.time() - t0) * 1000)
        return ctx

    async def prepare(self, ctx: RetrContext, s: AsyncSession) -> None:
        """阶段 1 · 查询准备。A1：有历史且命中触发规则 → 快档把追问改写成独立问句（ctx.query，
        后续向量 / BM25 / 重排同一串）；原句留在 ctx.q.query（展示 / 审计）。失败回退原句。"""
        ctx.query = ctx.q.query
        if _REWRITE_ON and _needs_rewrite(ctx.q.query, ctx.q.history):
            ctx.query = await _rewrite_query(ctx.q.query, ctx.q.history, ctx.u.username)

    async def recall(self, ctx: RetrContext, s: AsyncSession) -> None:
        """阶段 2 · 召回准备：可见性过滤在 SQL 内完成；停用条目不进检索。"""
        q, u = ctx.q, ctx.u
        vis = await _visible_ids(s, u)
        if q.kb_ids is not None:      # None=全部可见库；[]=不检索（自由对话）
            vis &= set(q.kb_ids)
        ctx.vis = vis
        n_vis = (await s.execute(
            select(func.count()).select_from(Chunk)
            .join(Document, Chunk.doc_id == Document.id)
            .where(Document.status == "active",
                   Document.enabled == True,           # noqa: E712
                   Document.kb_id.in_(vis)))).scalar() or 0
        if n_vis > _BIG_CORPUS and not q.wide:
            await self.recall_big(ctx, s)              # D152：大库不全量载入
            return
        ctx.rows = (await s.execute(
            select(Chunk, Document)
            .join(Document, Chunk.doc_id == Document.id)
            .where(Document.status == "active",
                   Document.enabled == True,           # noqa: E712
                   Document.kb_id.in_(vis)))).all()    # in_(空集) 安全返回空
        # 真向量库的查询口径：取目标库里第一个配了 embedding 模型的（多库混检以主库为准）
        hint = ""
        if q.kb_ids:
            sp = (await s.execute(
                select(KbSpace).where(KbSpace.id.in_(q.kb_ids),
                                      KbSpace.embed_model != ""))).scalars().first()
            hint = sp.embed_model if sp else ""
        ctx.qvs = await query_vecs_for(ctx.query, ctx.rows, hint)
        # D80 pgvector 向量腿 SQL 化：IS_PG 且 qvs 里存在与库内真向量同维（1024）的
        # 查询向量时，向量腿候选取 _vec_topk_sql 的 top-N，按 chunk_id 从已加载 rows
        # 映射回 (sim, ch, doc)（rows 留在内存供 BM25/重排；映射不到的 id 忽略）；
        # SQLite 或无匹配维度向量时保持原 Python 余弦路径不动。SQL 腿异常（vec 列/
        # 扩展未就绪、绑定问题）同样回落内存路径——检索不因 SQL 腿挂掉。
        ctx.vec_cand = None
        # 覆盖率护栏：本批 rows 中 1024 维真向量占比 ≥95% 才启用 SQL 腿——
        # 全库重嵌入的过渡期（pg_vectorize 断点续跑中）走内存路径保证不丢候选
        _cov = (sum(1 for ch, _d in ctx.rows
                    if len(ch.embedding or "") > 5000) / len(ctx.rows)) if ctx.rows else 0
        if (IS_PG and not q.wide and ctx.rows and _PGVEC_DIM in ctx.qvs
                and _cov >= 0.95):
            try:
                by_id = {ch.id: (ch, doc) for ch, doc in ctx.rows}
                n_cand = max(q.top_k * 3, 12)     # 与 fuse 的 n_cand 同式
                top = await _vec_topk_sql(s, ctx.qvs[_PGVEC_DIM], vis, n_cand)
                ctx.vec_cand = [(sim, *by_id[cid]) for sim, cid in top if cid in by_id]
            except Exception:
                ctx.vec_cand = None

    async def recall_big(self, ctx: RetrContext, s: AsyncSession) -> None:
        """阶段 2b · 大库窄候选（D152，见 _BIG_CORPUS 注释）：只把词法预筛 ∪ 向量 SQL 腿的候选行载入内存，
        后续 fuse / rerank / assemble 口径不变（BM25 的文档频率按候选集统计，是全量统计的近似）。"""
        q = ctx.q
        hint = ""
        if q.kb_ids:
            sp = (await s.execute(
                select(KbSpace).where(KbSpace.id.in_(q.kb_ids),
                                      KbSpace.embed_model != ""))).scalars().first()
            hint = sp.embed_model if sp else ""
        ctx.qvs = await _query_vecs_without_rows(ctx.query, hint)
        n_cand = max(q.top_k * 3, 12)
        top: list = []
        if IS_PG and _PGVEC_DIM in ctx.qvs:
            try:
                top = await _vec_topk_sql(s, ctx.qvs[_PGVEC_DIM], ctx.vis, n_cand)   # [(sim, chunk_id)]
            except Exception:
                top = []
        ids = await lexindex.candidate_ids(s, ctx.query, ctx.vis, _LEX_CANDIDATES)
        if ids is None:                   # 词法倒排还没补齐（升级后首次启动的存量）：回退 LIKE，功能不断档
            ids = await _like_candidate_ids(s, ctx.query, ctx.vis, _LEX_CANDIDATES)
        ids = set(ids)
        ids |= {cid for _sim, cid in top}
        ctx.rows = (await s.execute(
            select(Chunk, Document)
            .join(Document, Chunk.doc_id == Document.id)
            .where(Chunk.id.in_(list(ids))))).all() if ids else []
        if top:
            by_id = {ch.id: (ch, doc) for ch, doc in ctx.rows}
            ctx.vec_cand = [(sim, *by_id[cid]) for sim, cid in top if cid in by_id]
        else:
            ctx.vec_cand = None          # SQLite / 无真向量：在已载入的候选里走内存余弦
        ctx.narrow = True

    async def fuse(self, ctx: RetrContext) -> None:
        """阶段 3 · 向量 top-N ∪ BM25 top-N → RRF(k=60) 融合序。
        vec_cand（D80 SQL 向量腿）传入时替代 Python 余弦循环；融合/闸门阈值不因候选来源变化。"""
        q, rows, qvs = ctx.q, ctx.rows, ctx.qvs
        n_cand = max(q.top_k * 3, 12)
        if qvs is None:
            qvs = {2048: np.frombuffer(base64.b64decode(pseudo_vec(ctx.query)), dtype=np.float32)}
        vec: list[tuple] = []
        if ctx.vec_cand is not None:
            vec = list(ctx.vec_cand)
        else:
            for ch, doc in rows:
                v = np.frombuffer(base64.b64decode(ch.embedding), dtype=np.float32)
                qv = qvs.get(len(v))
                if qv is not None:
                    vec.append((_cos(qv, v), ch, doc))
        vec.sort(key=lambda x: -x[0])
        # D157：纯 BM25 命中的片也带上它真实的余弦——重排不可用 / 超出重排预算时它们按向量分过闸门，
        # 此前恒记 0 分被直接丢掉（编号、型号这类词面精确命中恰恰常是纯 BM25 命中）
        cos_all = {ch.id: sc for sc, ch, _doc in vec}
        vec = vec[:n_cand]
        bm = _bm25_rank(ctx.query, rows, n_cand)
        fused: dict[int, list] = {}             # chunk.id → [rrf, ch, doc, vec_score]
        for rank, (sc, ch, doc) in enumerate(vec):
            fused.setdefault(ch.id, [0.0, ch, doc, sc])[0] += 1.0 / (60 + rank + 1)
        for rank, (_sc, ch, doc) in enumerate(bm):
            fused.setdefault(ch.id, [0.0, ch, doc, cos_all.get(ch.id, 0.0)])[0] += 1.0 / (60 + rank + 1)
        ctx.order = sorted(fused.values(), key=lambda x: -x[0])[:n_cand]

    async def rerank(self, ctx: RetrContext) -> None:
        """阶段 4 · 重排模型精排；不可用则融合序即终序（向量分 > 0.02 才保留，供闸门分档）。
        D147：只精排预算内的前段；预算外的尾段按融合序接在后段，口径同回落。"""
        order = ctx.order
        rs = await _rerank_scores(ctx.query, [ch.content for _r, ch, _d, _v in order])
        out = []
        if rs is not None:
            head = sorted(((sc, it) for sc, it in zip(rs, order) if sc is not None),
                          key=lambda x: -x[0])
            out += [(round(float(sc), 4), "rerank", it[1], it[2]) for sc, it in head]
            out += [(round(it[3], 4), "vec" if it[3] else "bm25", it[1], it[2])
                    for sc, it in zip(rs, order) if sc is None and it[3] > 0.02]
        else:
            for _r, ch, doc, vsc in order:
                if vsc > 0.02:
                    out.append((round(vsc, 4), "vec" if vsc else "bm25", ch, doc))
        ctx.ranked = out

    async def expand(self, ctx: RetrContext, s: AsyncSession) -> None:
        """阶段 5 · 邻片扩展（D157）。排第一的命中够强（重排分 ≥ _NB_MIN）时，把它在同一篇文档里的前后片
        带上（合计不超过 _NB_CHARS 字、至多 2 片、已在结果里的不重复带），接在 top_k 之后——条款 / 表格被切在
        两片里时，模型能读到完整的前后文。重排不可用时融合序的向量分与重排分不可比，不扩展；
        归纳宽取样（top_k ≥ 8 的任务）本身片数多，也不扩展。HANHAI_RETR_NEIGHBORS=0 关闭。"""
        if not _NB_ON or not ctx.ranked or ctx.q.top_k >= 8:
            return
        score, scorer, ch, _doc = ctx.ranked[0]
        if scorer != "rerank" or score < _NB_MIN or not ch.chunk_no:
            return
        have = {c.id for _s, _r, c, _d in ctx.ranked[:ctx.q.top_k]}     # 只避让进得了 top_k 的；排在后面的照带
        rows = (await s.execute(
            select(Chunk, Document).join(Document, Chunk.doc_id == Document.id)
            .where(Chunk.doc_id == ch.doc_id, Chunk.chunk_no.in_([ch.chunk_no - 1, ch.chunk_no + 1])))).all()
        nb, used = [], 0
        for c, d in sorted(rows, key=lambda x: x[0].chunk_no):
            if c.id in have:
                continue
            used += len(c.content or "")
            if used > _NB_CHARS:
                break
            nb.append((round(float(score) * 0.9, 4), "neighbor", c, d))
        ctx.neighbours = nb

    def assemble(self, ctx: RetrContext) -> None:
        """阶段 6 · 截断 top_k → records；邻片接在后面并带 nb=1。"""
        ctx.records = [_rec(ch, doc, sc, scorer)
                       for sc, scorer, ch, doc in ctx.ranked][:ctx.q.top_k]
        ctx.records += [{**_rec(ch, doc, sc, scorer), "nb": 1} for sc, scorer, ch, doc in ctx.neighbours]


_NB_MIN = 0.4        # 排第一的命中的重排分至少这么多才带邻片（弱命中带出来的多半是噪声）
_NB_CHARS = 900      # 邻片合计字数上限
_NB_ON = os.environ.get("HANHAI_RETR_NEIGHBORS", "1") != "0"


async def retrieve(q: RetrQuery, u: User) -> dict:
    """统一入口：/api/retrieval 端点与 chat / kb_search / bid / research 内部调用。
    跑一遍管线并写审计；返回 {"records": [...], "elapsed_ms": ms}。"""
    async with async_session() as s:
        ctx = await Retriever().run(s, u, q)
        extra = {"hits": len(ctx.records), "kbs": len(ctx.vis)}
        if ctx.query != q.query:
            extra["rewrite"] = ctx.query[:64]      # A1：原句在 detail，改写句记这里
        await audit_write(s, u.username, "retrieval", f"query={q.query[:32]}", extra)
        await s.commit()
        return ctx.as_dict()
