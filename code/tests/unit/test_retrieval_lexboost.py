# -*- coding: utf-8 -*-
"""D161 没有专用模型时的检索强化（HANHAI_RETR_LEXBOOST=auto|norank|off）。

库里的向量全是伪向量（没配向量模型）、又没配重排模型时，融合序就是终序。这里钉住：
- 生效范围：默认（auto）只在「全是伪向量 + 没配重排」时生效；配了重排 / 真向量时原路径逐项不变；
  norank 只要没配重排就生效；off 永不生效；
- 强化内容：问句去套话只影响伪向量那一路的名次，记录的余弦（闸门看的就是它）仍是原查询算的；
  BM25F 标题路径 ×3、正文 ×1；迷你重排按「公共子串 > 词项覆盖 > 标题路径 > 意图」定终序；
  词法证据够强的片即使余弦为 0 也留下，纯噪声照旧丢掉；
- 确定性、不调模型、够快；记录的结构不变；
- retrieval_mode：给系统设置 / 知识库页的档位。"""
import base64
import time
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import _wipe, run_async
from hanhai_server import retrieval as R
from hanhai_server.seed import pseudo_vec
from hanhai_server.textproc import indexed_text

KEYS = {"score", "dim", "content", "page_no", "doc_title", "doc_id", "scorer"}
ROWS = [
    (1, "公务接待标准：处级及以下人员每人每天伙食补助 130 元，住宿限额 450 元；接待对象超过 10 人的须提前报批。",
     "接待管理办法 › 一、开支标准"),
    (2, "接待标准-测试图", ""),
    (3, "差旅住宿标准按城市分档：处级及以下人员省会城市每人每天 450 元，北京上海 500 元。", "差旅管理办法 › 二、住宿标准"),
    (4, "红烧肉做法：五花肉焯水后慢炖", ""),
]


def _b64(v):
    return base64.b64encode(np.asarray(v, dtype=np.float32).tobytes()).decode()


def _row(cid, content, did, title="制度", ctx="", vec=None):
    text = indexed_text(ctx, content)
    return (SimpleNamespace(id=cid, content=content, ctx=ctx, page_no=1,
                            embedding=pseudo_vec(text) if vec is None else _b64(vec)),
            SimpleNamespace(id=did, title=title))


PSEUDO = [_row(c, t, 100 if c != 4 else 101, ctx=ctx) for c, t, ctx in ROWS]


@pytest.fixture(autouse=True)
def _isolation(monkeypatch):
    R._tf_cache.clear()
    if hasattr(R, "_lex_cache"):
        R._lex_cache.clear()
    monkeypatch.delenv("HANHAI_RETR_LEXBOOST", raising=False)
    monkeypatch.setattr(R.cfg, "llm_target", lambda n: ("", ""))
    yield
    R._tf_cache.clear()
    if hasattr(R, "_lex_cache"):
        R._lex_cache.clear()


def _rr_entry(monkeypatch):
    """注册表里配一个可用的重排条目（不打端点：只看配置）。"""
    monkeypatch.setattr(R.cfg, "LLM_MODEL_ENTRIES",
                        [{"name": "rr", "type": "rerank", "enabled": True, "base_url": "http://127.0.0.1:9"}])
    monkeypatch.setattr(R.cfg, "llm_target", lambda n: ("http://127.0.0.1:9", ""))
    monkeypatch.setattr(R.cfg, "model_blocked_offline", lambda m: False)


def _ctx(rows, query, qv=None, top_k=4):
    vec = np.asarray(qv, dtype=np.float32) if qv is not None else np.frombuffer(
        base64.b64decode(pseudo_vec(query)), dtype=np.float32)
    return R.RetrContext(q=R.RetrQuery(query=query, top_k=top_k), u=None, query=query, rows=rows,
                         qvs={len(vec): vec})


def _run(rows, query, qv=None, top_k=4):
    ctx = _ctx(rows, query, qv, top_k)
    run_async(R.Retriever().fuse(ctx))
    run_async(R.Retriever().rerank(ctx))
    R.Retriever().assemble(ctx)
    return ctx


def _cos(a, b):
    a, b = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


def _vec(row):
    return np.frombuffer(base64.b64decode(row[0].embedding), dtype=np.float32)


# ---------- 生效范围 ----------

def test_policy_auto_only_for_pseudo_vectors_without_rerank(monkeypatch):
    assert R._lexboost_policy() == "auto"
    assert R._lexboost_on(PSEUDO) and R._lexboost_on([]) is False
    true_rows = [_row(1, "甲乙丙丁", 1, vec=np.ones(1024)), _row(2, "戊己庚辛", 1, vec=np.ones(1024))]
    assert not R._lexboost_on(true_rows)                        # 真向量：原路径
    assert not R._lexboost_on(PSEUDO[:1] + true_rows[:1])       # 过渡期混着：原路径
    _rr_entry(monkeypatch)
    assert not R._lexboost_on(PSEUDO)                           # 配了重排：原路径（重排定终序）
    monkeypatch.setenv("HANHAI_RETR_LEXBOOST", "off")
    assert not R._lexboost_on(PSEUDO)
    monkeypatch.setattr(R.cfg, "LLM_MODEL_ENTRIES", [])         # 没配重排了
    monkeypatch.setenv("HANHAI_RETR_LEXBOOST", "norank")
    assert R._lexboost_on(true_rows) and R._lexboost_on(PSEUDO[:1] + true_rows[:1])   # 只看有没有重排
    assert R._lexboost_policy() == "norank"


def test_original_fusion_is_untouched_when_boost_is_off(monkeypatch):
    """原路径逐项不变：关掉强化（或配了重排）时，融合序就是两路等权 RRF，向量分随融合序保留。"""
    query = "差旅住宿标准是多少"
    n_cand = 12
    qv = np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32)
    vec = sorted(((_cos(qv, _vec(r)), r[0].id) for r in PSEUDO), key=lambda x: -x[0])[:n_cand]
    fused: dict = {}
    for rank, (_sc, cid) in enumerate(vec):
        fused.setdefault(cid, [0.0])[0] += 1 / (60 + rank + 1)
    for rank, (_sc, ch, _d) in enumerate(R._bm25_rank(query, PSEUDO, n_cand)):
        fused.setdefault(ch.id, [0.0])[0] += 1 / (60 + rank + 1)
    expect = [cid for cid, _v in sorted(fused.items(), key=lambda kv: -kv[1][0])[:n_cand]]
    monkeypatch.setenv("HANHAI_RETR_LEXBOOST", "off")
    ctx = _run(PSEUDO, query)
    assert [e[1].id for e in ctx.order] == expect and not ctx.lexical and ctx.pseudo and ctx.mode == "lexical"
    cos = {cid: sc for sc, cid in vec}
    assert all(abs(e[3] - cos[e[1].id]) < 1e-6 for e in ctx.order)
    monkeypatch.delenv("HANHAI_RETR_LEXBOOST")
    _rr_entry(monkeypatch)
    monkeypatch.setattr(R, "_rerank_scores", _none)
    ctx = _run(PSEUDO, query)
    assert [e[1].id for e in ctx.order] == expect and not ctx.lexical and ctx.mode == "lexical"
    assert all(set(r) == KEYS for r in ctx.records) and ctx.as_dict() == {"records": ctx.records, "elapsed_ms": 0}


async def _none(query, docs):
    return [None] * len(docs)          # 重排条目配了但一片都没排上（预算外 / 引擎没回）：按回落口径接


def test_short_caption_no_longer_outranks_the_real_chunk(monkeypatch):
    """回归：问「接待标准是多少」时，只有标题的图片说明（「接待标准-测试图」）在伪向量那一路名次很高，
    等权 RRF 的并列名次被它带偏。强化后真正写了标准的片排第一；记录的分数仍是原查询的余弦。"""
    query = "接待标准是多少"
    monkeypatch.setenv("HANHAI_RETR_LEXBOOST", "off")
    assert [e[1].id for e in _run(PSEUDO, query).order][:1] == [2]
    monkeypatch.delenv("HANHAI_RETR_LEXBOOST")
    ctx = _run(PSEUDO, query)
    assert [e[1].id for e in ctx.order][:2] == [1, 2] and ctx.lexical and ctx.mode == "lexical+boost"
    raw = _cos(np.frombuffer(base64.b64decode(pseudo_vec(query)), dtype=np.float32), _vec(PSEUDO[0]))
    assert ctx.records[0]["doc_id"] == 100 and ctx.records[0]["score"] == round(raw, 4)
    assert (ctx.records[0]["scorer"], ctx.records[0]["dim"]) == ("vec", 2048) and set(ctx.records[0]) == KEYS
    assert ctx.as_dict() == {"records": ctx.records, "elapsed_ms": 0}   # 响应结构不变


def test_norank_with_true_vectors_blends_lexical_and_semantic(monkeypatch):
    """真向量 + 没配重排（norank）：词法证据定终序，语义相似度仍算一份；没有词面重合的强语义片照留、分数不变。"""
    lex = _row(1, "差旅住宿标准按城市分档", 1, vec=[0.3, 0.1, 0.0])
    sem = _row(2, "出差期间的城市间交通费凭票报销", 2, vec=[1.0, 0.0, 0.0])
    assert not _run([lex, sem], "差旅住宿标准", qv=[1, 0, 0]).lexical   # auto：真向量走原路径
    monkeypatch.setenv("HANHAI_RETR_LEXBOOST", "norank")
    ctx = _run([lex, sem], "差旅住宿标准", qv=[1, 0, 0])
    assert [e[1].id for e in ctx.order] == [1, 2] and ctx.mode == "hybrid+boost"
    assert [(r["score"], r["scorer"]) for r in ctx.records] == [(0.9487, "vec"), (1.0, "vec")]


# ---------- 强化的各个部件 ----------

def test_q_clean_removes_only_question_phrases_and_punctuation():
    assert R._q_clean("请问差旅住宿标准是多少？") == "差旅住宿标准"
    assert R._q_clean("接待标准是什么，需要哪些材料") == "接待标准需要材料"   # 动词性的功能词可能正是正文用词，不动
    assert R._q_clean("沪〔2023〕12号") == "沪〔2023〕12号" and R._q_clean("多少") == "多少" and R._q_clean("") == ""


def test_common_substring_runs():
    assert R._runs("差旅住宿标准", "差旅住宿费标准如下") == [4, 2]           # 「差旅住宿」「标准」，中间断开
    assert R._runs("abc", "xxabcyyabc") == [3] and R._runs("甲乙", "丙丁") == []


def test_bm25f_weights_heading_path_three_times():
    """同一个词只在标题路径里出现（×3）比只在正文里出现得分高；没有上下文行时与原 BM25 逐项相等。"""
    body = "各处室应当于每季度末将执行情况报财务处备案，不得逾期。"
    head = _row(1, body, 1, ctx="接待管理办法 › 一、开支标准")
    text = _row(2, body + "开支标准另定。", 1)
    plain, other = _row(3, body, 1), _row(4, "无关的内容", 2)
    got = {ch.id: sc for sc, ch, _d in R._lex_rank("开支标准", [head, text], 10)}
    assert got[1] > got[2] > 0
    lex = R._lex_rank("执行情况报财务处备案", [plain, other], 10)
    old = R._bm25_rank("执行情况报财务处备案", [plain, other], 10)
    assert [(round(sc, 9), ch.id) for sc, ch, _d in lex] == [(round(sc, 9), ch.id) for sc, ch, _d in old]


def test_mini_rerank_features():
    mini = R._mini
    q, c = "住宿限额是多少", R._q_clean("住宿限额是多少")
    assert c == "住宿限额"
    table = "| 城市 | 限额 |\n| --- | --- |\n| 北京 | 500 元 |"
    prose = "住宿限额按照出差目的地和人员职级分档执行，具体由财务处每年核定一次并通知各部门。"
    full = mini(q, c, "", prose, 1.0, 1.0)
    assert full > 0.5 and mini(q, c, "", prose, 0.0, 1.0) < full                 # 整句命中；词项覆盖算一份
    assert mini(q, c, "差旅管理办法 › 二、住宿限额", prose, 1.0, 1.0) > full      # 标题路径命中
    same = mini("接待标准是多少", "接待标准", "", "接待标准", 1.0, 1.0)
    assert mini("接待标准是多少", "接待标准", "", "接待标准：" + table, 1.0, 1.0) > same     # 问数量 → 表格行
    assert mini("报销流程怎么走", "报销流程走", "", "报销流程走：第一步填写申请单；第二步部门负责人审批。",
                1.0, 1.0) > same                                                   # 问做法 → 分步列表


def test_strong_lexical_hit_survives_zero_cosine_but_noise_does_not():
    """纯词法命中（余弦为 0）只要迷你重排分过线就留下，分数如实记 0；没有词面证据的片照旧丢掉。"""
    ortho, qv = np.zeros(2048, dtype=np.float32), np.zeros(2048, dtype=np.float32)
    ortho[-1] = qv[0] = 1.0                                   # 查询向量与切片向量正交：余弦全是 0
    rows = [_row(1, "沪〔2023〕12号", 1, vec=ortho), _row(2, "红烧肉做法", 2, vec=ortho)]
    ctx = _run(rows, "沪〔2023〕12号", qv=qv)
    assert ctx.lexical and [e[1].id for e in ctx.order] == [1, 2]      # 两片余弦相同，都进了候选
    assert [(r["score"], r["scorer"], r["doc_id"]) for r in ctx.records] == [(0.0, "bm25", 1)]   # 只留下有词面证据的那片
    assert _run(rows, "量子色动力学", qv=qv).records == []


def test_deterministic_and_fast():
    """确定性、不调模型、够快：200 片 × 20 问，两遍结果逐项相同；热缓存每问几毫秒。"""
    rows = [_row(i + 1, f"第{i + 1}条规定：出差应当填报审批单，住宿费按职级分档，处级每天 {300 + i} 元；"
                        "报销须附发票与行程单。", i // 20 + 1, ctx=f"管理办法 › 第{i % 20 + 1}章 费用")
            for i in range(200)]
    queries = [f"处级住宿费每天多少元，第{i % 20 + 1}章怎么规定" for i in range(20)]
    assert R._lexboost_on(rows)
    _run(rows, queries[0])                                    # 冷缓存：第一问要把全部切片的词频建出来
    t0 = time.perf_counter()
    outs = [[e[1].id for e in _run(rows, q).order] for q in queries * 2]
    per = (time.perf_counter() - t0) / 40 * 1000
    assert outs[:20] == outs[20:] and per < 40, f"每问 {per:.1f} ms"


# ---------- 档位 ----------

async def _seed(db, vecs):
    """一个库、一篇文档、若干片（按给定的向量）。"""
    async with db.async_session() as s:
        kb = db.KbSpace(name="档位库", scope="global", owner="", pub_status="published", embed_model="", note="")
        s.add(kb)
        await s.flush()
        doc = db.Document(kb_id=kb.id, title="制度", version=1, enabled=True, updated_at="2026-12-04",
                          kind="doc", status="active", meta={})
        s.add(doc)
        await s.flush()
        for i, v in enumerate(vecs, 1):
            s.add(db.Chunk(doc_id=doc.id, chunk_no=i, page_no=1, content=f"第{i}条内容", embedding=v))
        await s.commit()


def _mode(**expect):
    """当前档位（只比对给出的键）。"""
    from hanhai_server import db

    async def go():
        async with db.async_session() as s:
            return await R.retrieval_mode(s)
    m = run_async(go())
    assert {k: m[k] for k in expect} == expect, m
    return m


def test_retrieval_mode_tiers(clean_db, monkeypatch):
    true_vec, pseudo = _b64(np.ones(1024)), pseudo_vec("第一条内容")
    run_async(_seed(clean_db, []))
    _mode(mode="lexical", vectors="none", boost=False)                         # 空库：按配置报
    run_async(_seed(clean_db, [pseudo, pseudo]))
    _mode(mode="lexical", vectors="pseudo", embed_model="", rerank=False, rerank_model="", boost=True, policy="auto")
    _rr_entry(monkeypatch)                                                      # 配了重排：重排定终序
    _mode(mode="lexical", vectors="pseudo", rerank=True, rerank_model="rr", boost=False)
    monkeypatch.setattr(R.cfg, "LLM_MODEL_ENTRIES", [{"name": "emb", "type": "embedding", "enabled": True}])
    _mode(embed_model="emb", vectors="pseudo", boost=True)                      # 配了向量模型但库里还是伪向量
    run_async(_wipe())
    run_async(_seed(clean_db, [true_vec, true_vec]))
    _mode(mode="hybrid", vectors="true", boost=False)
    _rr_entry(monkeypatch)
    _mode(mode="hybrid+rerank", vectors="true", rerank=True, boost=False)
    run_async(_seed(clean_db, [pseudo]))
    _mode(mode="hybrid+rerank", vectors="mixed", boost=False)                   # 过渡期：新入库的已是真向量
    monkeypatch.setattr(R.cfg, "LLM_MODEL_ENTRIES", [])                         # 摘掉重排条目
    monkeypatch.setenv("HANHAI_RETR_LEXBOOST", "norank")
    _mode(rerank=False, boost=True, policy="norank")
    monkeypatch.setenv("HANHAI_RETR_LEXBOOST", "off")
    _mode(boost=False, policy="off")
