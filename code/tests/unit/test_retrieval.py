"""A7 检索管线单测：阶段可替换（A1 改 prepare、A4 改 expand）之前，先把
融合 / 重排 / 回退 / 宽取样 / BM25 的数值口径钉死——迁出 kb.py 行为零变化。"""
import base64
import json
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from conftest import run_async
from hanhai_server import llm_client as LC
from hanhai_server import retrieval as R
from hanhai_server.textproc import bm25_tokens

REAL_CLIENT = httpx.AsyncClient


def _b64(v):
    return base64.b64encode(np.asarray(v, dtype=np.float32).tobytes()).decode()


def _row(cid, content, vec, did, title="制度"):
    return (SimpleNamespace(id=cid, content=content, embedding=_b64(vec), page_no=1),
            SimpleNamespace(id=did, title=title))


ROWS = [
    _row(1, "差旅住宿标准：处级以下每晚上限 500 元", [1, 0, 0, 0], 100),
    _row(2, "差旅交通：高铁二等座凭票报销", [0.8, 0.2, 0, 0], 100),
    _row(3, "红烧肉做法：五花肉焯水后慢炖", [0, 1, 0, 0], 101, "菜谱"),
    _row(4, "请假流程：事假需部门负责人审批", [0, 0, 1, 0], 102, "人事"),
    _row(5, "报销材料：发票、审批单、行程单", [0.3, 0, 0.7, 0], 102, "人事"),
]
QV = [1.0, 0.0, 0.0, 0.0]
VECS = {1: [1, 0, 0, 0], 2: [0.8, 0.2, 0, 0], 3: [0, 1, 0, 0], 4: [0, 0, 1, 0], 5: [0.3, 0, 0.7, 0]}


@pytest.fixture(autouse=True)
def _fresh_tf_cache():
    R._tf_cache.clear()          # 词频缓存按 chunk.id 跨用例常驻，逐例清空避免串味


def _ctx(rows=ROWS, qv=QV, top_k=4, query="差旅住宿标准", wide=False):
    q = R.RetrQuery(query=query, top_k=top_k, wide=wide)
    return R.RetrContext(q=q, u=None, query=query, rows=rows,
                         qvs={len(qv): np.asarray(qv, dtype=np.float32)})


def _cos(a, b):
    a, b = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


def test_retrquery_bounds():
    with pytest.raises(ValueError):
        R.RetrQuery(query="x", top_k=0)          # 负值/零会让切片倒截，越界直接 422


def test_fuse_is_rrf_of_two_legs():
    ctx = _ctx()
    run_async(R.Retriever().fuse(ctx))
    n_cand = max(ctx.q.top_k * 3, 12)
    vec = sorted(((_cos(QV, VECS[ch.id]), ch.id) for ch, _ in ctx.rows), key=lambda x: -x[0])[:n_cand]
    bm = R._bm25_rank(ctx.query, ctx.rows, n_cand)
    fused: dict = {}
    for rank, (sc, cid) in enumerate(vec):
        fused.setdefault(cid, [0.0, sc])[0] += 1 / (60 + rank + 1)
    for rank, (_sc, ch, _d) in enumerate(bm):
        fused.setdefault(ch.id, [0.0, 0.0])[0] += 1 / (60 + rank + 1)
    expect = [cid for cid, _ in sorted(fused.items(), key=lambda kv: -kv[1][0])[:n_cand]]
    assert [e[1].id for e in ctx.order] == expect
    assert all(abs(e[3] - fused[e[1].id][1]) < 1e-6 for e in ctx.order)   # 向量分随融合序保留


def test_fuse_with_sql_vec_cand_skips_python_cosine():
    """D80 SQL 腿候选直接作为向量腿：不再对 rows 做余弦（BM25 腿不命中时融合序只含候选）。"""
    ctx = _ctx(query="量子色动力学")                       # 与语料无词面重叠 → BM25 腿为空
    ctx.vec_cand = [(0.9, ROWS[2][0], ROWS[2][1])]        # 只给 3 号
    run_async(R.Retriever().fuse(ctx))
    assert [e[1].id for e in ctx.order] == [3]
    assert ctx.order[0][3] == 0.9


def test_rerank_order_and_score_rounding(monkeypatch):
    async def fake(query, docs):
        assert docs == [ch.content for _r, ch, _d, _v in ctx.order]      # 截短在 _rerank_scores 内做
        return [0.1] * len(docs)
    ctx = _ctx()
    run_async(R.Retriever().fuse(ctx))
    monkeypatch.setattr(R, "_rerank_scores", fake)
    run_async(R.Retriever().rerank(ctx))
    assert [(s, sc) for s, sc, _c, _d in ctx.ranked] == [(0.1, "rerank")] * len(ctx.order)
    assert [c.id for _s, _sc, c, _d in ctx.ranked] == [e[1].id for e in ctx.order]   # 稳定排序


def test_rerank_fallback_keeps_vec_gate(monkeypatch):
    async def none(query, docs):
        return None
    ctx = _ctx()
    run_async(R.Retriever().fuse(ctx))
    monkeypatch.setattr(R, "_rerank_scores", none)
    run_async(R.Retriever().rerank(ctx))
    vec_scores = {e[1].id: e[3] for e in ctx.order}
    keep = [(cid, v) for cid, v in vec_scores.items() if v > 0.02]
    assert [(c.id, s) for s, _sc, c, _d in ctx.ranked] == [(cid, round(v, 4)) for cid, v in keep]
    assert all(sc == "vec" for _s, sc, _c, _d in ctx.ranked)


# ---------- D147 重排预算：只精排融合序前段，尾段按回落口径接在后段 ----------

def test_rerank_plan_keeps_fusion_head_within_budget():
    docs = ["制" * 700] * 24                                   # 起草任务：24 片长切片
    send, n = R._rerank_plan("差旅住宿标准是多少", docs)
    assert R._RERANK_MIN_DOCS <= n < 24 and len(send) == n
    assert all(len(d) == R._RERANK_DOC_CHARS for d in send)    # 逐片截短
    est = (int(len("差旅住宿标准是多少") * R._RERANK_TOKEN_PER_CHAR)
           + sum(int(len(d) * R._RERANK_TOKEN_PER_CHAR) for d in send))
    assert est <= R._RERANK_BUDGET_TOKENS                      # 估算 token 不超预算 → 时延有上界
    assert R._rerank_plan("短", ["甲乙丙", "丁"]) == (["甲乙丙", "丁"], 2)     # 小库全量送


def test_rerank_plan_keeps_min_docs_even_with_long_query():
    _send, n = R._rerank_plan("问" * 300, ["制" * 700] * 24)
    assert n == R._RERANK_MIN_DOCS                             # 长问句挤占预算也不低于下限


def _rerank_env(monkeypatch):
    """重排端点走 MockTransport：记录送进来的请求体，每片回 logit -5（无关）。"""
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        k = len(seen["body"]["documents"])
        return httpx.Response(200, json={"results": [{"index": i, "relevance_score": -5.0} for i in range(k)]})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=transport, **kw))
    monkeypatch.setattr(R.cfg, "LLM_MODEL_ENTRIES",
                        [{"name": "rr", "type": "rerank", "enabled": True, "base_url": "http://127.0.0.1:8084"}])
    monkeypatch.setattr(R.cfg, "llm_target", lambda n: ("http://127.0.0.1:8084", ""))
    monkeypatch.setattr(R.cfg, "model_blocked_offline", lambda m: False)

    async def no_verify():
        return False
    monkeypatch.setattr(LC, "_verify_ctx", no_verify)
    return seen


def test_rerank_scores_sends_only_budgeted_prefix(monkeypatch):
    seen = _rerank_env(monkeypatch)
    docs = [f"第{i}片" + "制" * 700 for i in range(24)]
    out = run_async(R._rerank_scores("差旅住宿标准是多少", docs))
    sent = seen["body"]["documents"]
    assert len(sent) == R._rerank_plan("差旅住宿标准是多少", docs)[1] < 24
    assert sent[0] == docs[0][:R._RERANK_DOC_CHARS]            # 送的是融合序最靠前、截短后的片
    assert len(out) == 24                                     # 返回与 docs 等长
    assert all(isinstance(x, float) and 0 <= x < 0.01 for x in out[:len(sent)])
    assert all(x is None for x in out[len(sent):])             # 预算外的尾片为 None


def test_rerank_stage_appends_unscored_tail_in_fusion_order(monkeypatch):
    async def partial(query, docs):
        return [0.2, 0.9] + [None] * (len(docs) - 2)
    monkeypatch.setattr(R, "_rerank_scores", partial)
    ctx = _ctx()
    run_async(R.Retriever().fuse(ctx))
    run_async(R.Retriever().rerank(ctx))
    head = ctx.ranked[:2]
    assert [(s, sc) for s, sc, _c, _d in head] == [(0.9, "rerank"), (0.2, "rerank")]
    assert [c.id for _s, _sc, c, _d in head] == [ctx.order[1][1].id, ctx.order[0][1].id]     # 前段按重排分
    tail = ctx.ranked[2:]
    assert [(c.id, s) for s, _sc, c, _d in tail] == [
        (c.id, round(v, 4)) for _r, c, _d, v in ctx.order[2:] if v > 0.02]                   # 尾段同回落口径
    assert all(sc in ("vec", "bm25") for _s, sc, _c, _d in tail)


def test_assemble_truncates_top_k():
    ctx = _ctx(top_k=2)
    ctx.ranked = [(0.5, "rerank", ch, doc) for ch, doc in ROWS]
    R.Retriever().assemble(ctx)
    assert [r["doc_id"] for r in ctx.records] == [100, 100]
    r = ctx.records[0]
    assert set(r) == {"score", "dim", "content", "page_no", "doc_title", "doc_id", "scorer"}
    assert r["dim"] == 4 and ctx.as_dict() == {"records": ctx.records, "elapsed_ms": 0}


def _rows_more():
    out, cid = [], 100
    docs = [(1, "差旅住宿标准 处级 每晚上限"), (1, "差旅交通 高铁 报销 凭票"),
            (2, "红烧肉 做法 五花肉"), (2, "请假 审批 负责人"), (2, "报销 发票 审批单"),
            (3, "会议 管理 制度"), (3, "差旅 住宿 标准 总监"), (3, "印章 使用 审批")]
    for did, txt in docs:
        cid += 1
        out.append(_row(cid, txt, [1, 0, 0, 0, 0, 0], did))
    return out


def test_bm25_matches_naive_reference():
    rows = _rows_more()
    q = "差旅 住宿 标准 报销"
    got = R._bm25_rank(q, rows, 50)
    # 朴素 BM25(k1=1.5,b=0.75)：逐词、df 按语料统计（非查询词的 df 不参与打分，结果相同）
    toks = {ch.id: bm25_tokens(ch.content) for ch, _ in rows}
    avgdl = sum(len(t) for t in toks.values()) / len(toks)
    ref = {}
    for ch, _ in rows:
        t = toks[ch.id]
        sc = 0.0
        for w in bm25_tokens(q):
            f = t.count(w)
            if not f:
                continue
            d = sum(1 for tt in toks.values() if w in tt)
            idf = (len(rows) - d + 0.5) / (d + 0.5)
            sc += (idf + 1) * f * 2.5 / (f + 1.5 * (1 - 0.75 + 0.75 * len(t) / avgdl))
        if sc > 0:
            ref[ch.id] = sc
    assert [ch.id for _s, ch, _d in got] == sorted(ref, key=lambda k: -ref[k])
    for s, ch, _d in got:
        assert abs(s - ref[ch.id]) < 1e-9


def test_rank_wide_balances_per_doc_and_has_no_score():
    rows = _rows_more()                       # 3 篇文档 → 每篇最多 4 片
    out = R._rank_wide("总结", rows, qvs={6: np.ones(6, dtype=np.float32)})
    per_doc: dict = {}
    for r in out:
        per_doc[r["doc_id"]] = per_doc.get(r["doc_id"], 0) + 1
        assert "score" not in r and "scorer" not in r
    assert per_doc == {1: 2, 2: 3, 3: 3}
    many = [_row(i, f"文{i}", [1, 0], i) for i in range(10)]        # ≥8 篇 → 每篇 2 片
    assert len(R._rank_wide("x", many, qvs={2: np.ones(2, dtype=np.float32)})) == 10


def test_rank_skips_heterogeneous_and_low_scores():
    rows = [ROWS[0], ROWS[2]]                  # 第二条与查询正交（cos=0）
    got = R._rank("x", rows, 5, {4: np.asarray(QV, dtype=np.float32)})
    assert [r["doc_id"] for r in got] == [100] and got[0]["score"] == 1.0
    assert R._rank("x", rows, 5, {8: np.ones(8, dtype=np.float32)}) == []   # 维度不匹配：宁缺毋错


def test_pipeline_wide_bypasses_fuse_rerank(monkeypatch):
    called = []

    async def boom(self, ctx, *a):
        called.append(1)

    async def fake_recall(self, ctx, s):
        ctx.rows = _rows_more()
        ctx.qvs = {6: np.ones(6, dtype=np.float32)}
    monkeypatch.setattr(R.Retriever, "fuse", boom)
    monkeypatch.setattr(R.Retriever, "rerank", boom)
    monkeypatch.setattr(R.Retriever, "recall", fake_recall)
    ctx = run_async(R.Retriever().run(None, None, R.RetrQuery(query="总结", wide=True)))
    assert not called and ctx.records and "score" not in ctx.records[0]


def test_pipeline_point_path_runs_all_stages_in_order(monkeypatch):
    """子类按阶段替换/观测：点问路径依次经过 prepare→recall→fuse→rerank→expand→assemble。"""
    stages = []

    class Tracing(R.Retriever):
        async def prepare(self, ctx, s):
            stages.append("prepare")
            await super().prepare(ctx, s)

        async def recall(self, ctx, s):
            stages.append("recall")
            ctx.rows = _rows_more()
            ctx.qvs = {6: np.ones(6, dtype=np.float32)}

        async def fuse(self, ctx):
            stages.append("fuse")
            await super().fuse(ctx)

        async def rerank(self, ctx):
            stages.append("rerank")
            await super().rerank(ctx)          # 单测环境无重排端点 → 向量分回退

        async def expand(self, ctx, s):
            stages.append("expand")

        def assemble(self, ctx):
            stages.append("assemble")
            super().assemble(ctx)

    ctx = run_async(Tracing().run(None, None, R.RetrQuery(query="差旅", top_k=3)))
    assert stages == ["prepare", "recall", "fuse", "rerank", "expand", "assemble"]
    assert len(ctx.records) == 3 and ctx.query == "差旅" and ctx.elapsed_ms >= 0
    assert all(r["scorer"] == "vec" for r in ctx.records)


def test_explicit_empty_kb_ids_means_no_retrieval(clean_db):
    """kb_ids=[]（用户显式选“不检索”）→ 可见集取交为空 → rows 为空、records 为空。"""
    async def go():
        async with clean_db.async_session() as s:
            u = SimpleNamespace(username="u1")
            ctx = await R.Retriever().run(s, u, R.RetrQuery(query="差旅", kb_ids=[]))
            assert ctx.rows == [] and ctx.records == [] and ctx.vis == set()
    run_async(go())


# ---------- A1 查询改写：触发规则 / 净化 / 回退路径 / 快档选择 / 审计 ----------

_LONG_NO_MARKER = "请详细说明公司差旅住宿标准与交通费用报销的具体规定和审批流程"   # 30 字、无指代词
_HIST = [{"role": "user", "content": "公司差旅住宿标准是多少？"},
         {"role": "assistant", "content": "员工出差住宿标准为每人每天 450 元。"}]


def test_rewrite_trigger_rules():
    assert R._rewrite_may_apply("那高铁呢")                    # 短句
    assert R._rewrite_may_apply("公司采购申请这个需要总经理审批吗，具体流程和材料是什么")   # 含「这个」
    assert not R._rewrite_may_apply(_LONG_NO_MARKER)
    assert not R._rewrite_may_apply("")
    assert not R._needs_rewrite("那高铁呢", []) and not R._needs_rewrite("那高铁呢", None)
    assert R._needs_rewrite("那高铁呢", _HIST)


def test_clean_rewrite_normalizes_model_output():
    assert R._clean_rewrite("改写后：公司差旅高铁票费用标准是多少？", "原") == "公司差旅高铁票费用标准是多少？"
    assert R._clean_rewrite("「公司差旅高铁票标准」\n（说明：略）", "原") == "公司差旅高铁票标准"
    assert R._clean_rewrite("", "原句") == "原句"
    assert R._clean_rewrite("「」", "原句") == "原句"
    assert len(R._clean_rewrite("问" * 300, "原")) == R._REWRITE_MAX_CHARS


def test_rewrite_prompt_has_fewshot_and_history():
    msgs = R._rewrite_prompt("那高铁呢", _HIST)
    assert msgs[0]["role"] == "system" and len(msgs) == 1 + 2 * len(R._REWRITE_FEWSHOT) + 1
    assert msgs[-1]["content"].endswith("提问：那高铁呢") and "450 元" in msgs[-1]["content"]
    assert [m["role"] for m in msgs[1:-1]] == ["user", "assistant"] * len(R._REWRITE_FEWSHOT)
    # 历史段瘦身：只取最近 4 条、每条 120 字（未缓存 token 决定冷预填耗时，见 _rewrite_prompt 注释）
    long = [{"role": "assistant", "content": "甲" * 500}] + [{"role": "user", "content": f"q{i}"} for i in range(4)]
    tail = R._rewrite_prompt("那呢", long)[-1]["content"]
    assert "甲" not in tail and "q0" in tail and "q3" in tail
    one = R._rewrite_prompt("那呢", [{"role": "user", "content": "乙" * 300}])[-1]["content"]
    assert "乙" * 120 in one and "乙" * 121 not in one


def test_prepare_rewrites_only_with_history_and_switch(monkeypatch):
    async def fake(q, h, u):
        return "公司差旅高铁票费用标准是多少？"
    monkeypatch.setattr(R, "_rewrite_query", fake)
    q = R.RetrQuery(query="那高铁呢", history=_HIST)
    ctx = R.RetrContext(q=q, u=SimpleNamespace(username="u1"))
    run_async(R.Retriever().prepare(ctx, None))
    assert ctx.query == "公司差旅高铁票费用标准是多少？" and ctx.as_dict()["rewrite"] == ctx.query
    ctx2 = R.RetrContext(q=R.RetrQuery(query="那高铁呢"), u=None)      # 无历史：恒等、响应结构不变
    run_async(R.Retriever().prepare(ctx2, None))
    assert ctx2.query == "那高铁呢" and set(ctx2.as_dict()) == {"records", "elapsed_ms"}
    monkeypatch.setattr(R, "_REWRITE_ON", False)                          # 回退开关
    ctx3 = R.RetrContext(q=q, u=SimpleNamespace(username="u1"))
    run_async(R.Retriever().prepare(ctx3, None))
    assert ctx3.query == "那高铁呢"


def test_rewrite_query_fallback_paths(monkeypatch):
    import asyncio
    import hanhai_server.llm_client as LC
    called = []

    async def boom(*a, **k):
        called.append(1)
        raise RuntimeError("端点故障")
    monkeypatch.setattr(LC, "complete", boom)
    monkeypatch.setattr(R, "_fast_chain", lambda u: [])                  # ① 无快档 → 原句、不调模型
    assert run_async(R._rewrite_query("那高铁呢", _HIST, "u1")) == "那高铁呢" and not called
    monkeypatch.setattr(R, "_fast_chain", lambda u: [("m", "http://127.0.0.1:1", "", {})])
    assert run_async(R._rewrite_query("那高铁呢", _HIST, "u1")) == "那高铁呢" and called   # ② 异常 → 原句

    async def slow(*a, **k):
        await asyncio.sleep(1)
        return "x"
    monkeypatch.setattr(LC, "complete", slow)
    monkeypatch.setattr(R, "_REWRITE_TIMEOUT", 0.01)
    assert run_async(R._rewrite_query("那高铁呢", _HIST, "u1")) == "那高铁呢"  # ③ 超时 → 原句

    async def ok(*a, **k):
        return "改写：「公司差旅高铁票费用标准是多少？」"
    monkeypatch.setattr(LC, "complete", ok)
    assert run_async(R._rewrite_query("那高铁呢", _HIST, "u1")) == "公司差旅高铁票费用标准是多少？"  # ④ 正常


def test_fast_chain_first_local_single_candidate(monkeypatch):
    monkeypatch.setattr(R.cfg, "user_model_names", lambda u, k: ["30b", "qwen4b"])
    monkeypatch.setattr(R.cfg, "llm_target",
                        lambda n: ("http://127.0.0.1:8083" if n == "30b" else "http://127.0.0.1:8081", ""))
    monkeypatch.setattr(R.cfg, "model_entry", lambda n: {"name": n})
    ch = R._fast_chain("u1")
    assert [c[0] for c in ch] == ["30b"] and len(ch) == 1        # 首选本地模型；单候选不带备用链
    monkeypatch.setattr(R.cfg, "llm_target", lambda n: ("https://api.example.com/v1", ""))
    assert R._fast_chain("u1") == []                              # 首选非本地 → 不改写（不走云端）
    monkeypatch.setattr(R.cfg, "user_model_names", lambda u, k: [])
    assert R._fast_chain("u1") == []


def test_retrieve_records_rewrite_in_audit_and_response(clean_db, monkeypatch):
    from sqlalchemy import select
    from hanhai_server.db import AuditLog
    from hanhai_server.textproc import content_hash8, content_sig

    async def prep(self, ctx, s):
        ctx.query = "公司差旅高铁票费用标准是多少？"
    monkeypatch.setattr(R.Retriever, "prepare", prep)
    monkeypatch.setattr(R, "async_session", clean_db.async_session)

    async def go():
        out = await R.retrieve(R.RetrQuery(query="那高铁呢", kb_ids=[]), SimpleNamespace(username="u1"))
        assert out["rewrite"] == "公司差旅高铁票费用标准是多少？"
        async with clean_db.async_session() as s:
            row = (await s.execute(select(AuditLog).where(AuditLog.action == "retrieval"))).scalar_one()
        # 三员分立：审计的 object 与 detail 只带内容签名（len+h），不落问题 / 改写句原文
        assert row.object == content_sig("那高铁呢")
        assert row.detail["rewrite_sig"] == content_sig("公司差旅高铁票费用标准是多少？")
        assert "那高铁呢" not in row.object and "rewrite" not in row.detail
        assert row.detail["rewrite_sig"].endswith(content_hash8("公司差旅高铁票费用标准是多少？"))
    run_async(go())
