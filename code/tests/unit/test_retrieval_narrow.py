# -*- coding: utf-8 -*-
"""检索的大库窄候选路径（D152）：切片数超过 _BIG_CORPUS 时不再每问载入全部切片与向量。

- recall_big：只载入「词法倒排候选 ∪ 向量 SQL 腿」的候选行，后续融合 / 重排不变；
  窄路径的结果是全量结果的子集（全量里凑 top_k 的无关片不再出现）；倒排没补齐时回退 LIKE，结果不变；
- BM25 词频缓存连同内容校验：切片重切后主键复用也不会沿用旧词频；
- 阈值之内仍走原路径（narrow=False）。库是单元测试的临时 SQLite，向量是伪向量，不碰引擎。
词法倒排本身的测试见 test_lexindex.py。"""
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import db, lexindex as L, retrieval as R
from hanhai_server.seed import pseudo_vec

TRAVEL = ["员工出差住宿标准为每人每天 450 元，一线城市 600 元，凭发票报销。",
          "差旅交通补贴按高铁二等座计，市内交通每天 80 元。",
          "出差审批：部门负责人审批后报财务备案。"]
PURCHASE = ["采购申请填写后交采购部统一采购，单笔超过五万元须招标。",
            "供应商入库需要提供营业执照与三年业绩。",
            "验收不合格的货物一律退货并记入供应商档案。"]
KB_NAME = "窄候选验证库"
UNKNOWN = "qqzzxxww"


async def _reset(seed: bool):
    """清掉上一轮的切片 / 文档 / 验证库；seed=True 时重新灌 3 条差旅 + 3 条采购，返回库 id。"""
    async with db.async_session() as s:
        for r in (await s.execute(sa.select(db.Chunk))).scalars().all():
            await s.delete(r)
        for r in (await s.execute(sa.select(db.Document))).scalars().all():
            await s.delete(r)
        for r in (await s.execute(sa.select(db.KbSpace).where(db.KbSpace.name == KB_NAME))).scalars().all():
            await s.delete(r)
        await s.commit()
        if not seed:
            return 0
        k = db.KbSpace(name=KB_NAME, scope="global", owner="", pub_status="published",
                       embed_model="", max_classification=1)
        s.add(k)
        await s.flush()
        d = db.Document(kb_id=k.id, title="制度汇编", version=1, enabled=True, updated_at="2026-12-02",
                        kind="doc", status="active")
        s.add(d)
        await s.flush()
        for i, c in enumerate(TRAVEL + PURCHASE, 1):
            s.add(db.Chunk(doc_id=d.id, chunk_no=i, page_no=i, content=c, embedding=pseudo_vec(c)))
        await s.commit()
        return k.id


def test_narrow_path_matches_full_path_and_flags_itself(clean_db, monkeypatch):
    from types import SimpleNamespace
    kb = run_async(_reset(True))
    assert run_async(L.backfill_missing()) == 6
    u = SimpleNamespace(username="u1", clearance=3)

    async def run_once(needle):
        async with db.async_session() as s:
            return await R.Retriever().run(s, u, R.RetrQuery(query=needle, kb_ids=[kb], top_k=3))
    try:
        R._tf_cache.clear()
        monkeypatch.setattr(R, "_BIG_CORPUS", 8000)
        full = run_async(run_once("差旅住宿标准是多少"))
        assert not full.narrow and len(full.records) == 3 and "450" in full.records[0]["content"]
        assert any(r["content"] in PURCHASE for r in full.records)           # 全量路径拿无关片凑满 top_k
        monkeypatch.setattr(R, "_BIG_CORPUS", 0)                      # 强制走窄候选
        narrow = run_async(run_once("差旅住宿标准是多少"))
        full_contents = [r["content"] for r in full.records]
        got = [r["content"] for r in narrow.records]
        assert narrow.narrow and got == [c for c in full_contents if c in TRAVEL] and "450" in got[0]
        assert not any(c in PURCHASE for c in got)                    # 子集、相对顺序不变、无关片不再出现
        assert all(r["scorer"] == "vec" for r in narrow.records) and len(narrow.rows) == 2   # 只载入命中的 2 片
        assert run_async(run_once(UNKNOWN)).records == []             # 库里没有的词：压根没有候选
        L._state = "incomplete"                                      # 倒排未补齐：回退 LIKE，结果不变
        fb = run_async(run_once("差旅住宿标准是多少"))
        assert fb.narrow and [r["content"] for r in fb.records] == got
    finally:
        R._tf_cache.clear()
        run_async(_reset(False))
        L.mark_dirty()


def test_tf_cache_is_checked_against_content(clean_db):
    run_async(_reset(True))

    async def go():
        async with db.async_session() as s:
            rows = [x for x in (await s.execute(
                sa.select(db.Chunk, db.Document).join(db.Document, db.Chunk.doc_id == db.Document.id))).all()]
        target = next(ch for ch, _d in rows if "450" in ch.content)
        R._tf_cache[target.id] = (hash("别的内容"), 1, {})             # 同一 id、内容对不上：必须重算
        ranked = R._bm25_rank("差旅住宿标准", rows, 5)
        assert ranked and ranked[0][1].id == target.id
        assert R._tf_cache[target.id][0] == hash(target.content) and R._tf_cache[target.id][2]
    try:
        R._tf_cache.clear()
        run_async(go())
    finally:
        R._tf_cache.clear()
        run_async(_reset(False))


def test_rerank_window_centres_on_query_hits():
    filler = "本条款规定相关事项按流程办理并报备。" * 30                  # 480 字无关内容
    tail = filler + "员工出差住宿标准为每人每天 480 元，一线城市上浮 50%，凭发票报销。" + filler
    assert len(tail) > R._RERANK_DOC_CHARS
    win = R._rerank_window("出差住宿标准是多少", tail)
    assert len(win) == R._RERANK_DOC_CHARS and 60 < win.index("住宿标准") < 300   # 命中段落落在窗口中段
    assert R._rerank_window("出差住宿标准是多少", "短文本") == "短文本"             # 短片不动
    assert R._rerank_window("量子物理", tail) == tail[:R._RERANK_DOC_CHARS]       # 没有命中：截开头
    head = filler + "加班餐补标准为每人每餐 30 元。" + filler
    assert "加班餐补" in R._rerank_window("加班餐补多少钱", head)                # 旧口径只看前 400 字，这里看不到
    plan, n = R._rerank_plan("出差住宿标准是多少", [tail, "短"])
    assert plan[0] == win and plan[1] == "短" and n == 2                         # 接进了重排预算
    noisy = ("本试验节点由项目负责人核对后报计划处备案。" * 40) + FACT + ("试验经费预算经分管领导审批后纳入考核。" * 40)
    win = R._rerank_window("无人机外场试验要买多少保险", noisy)
    assert "保险金额" in win                                                   # 「试验」几十次、「保险」一次：稀有词项才定位
    assert "保险金额" in R._rerank_window("无人机外场试验要买多少保险", noisy[400:-400])   # 命中在正文中段也一样
    end = filler + FACT                                                   # 命中在片的末尾：句读对齐不能把它挤出窗口
    win = R._rerank_window("无人机外场试验要买多少保险", end)
    assert len(win) == R._RERANK_DOC_CHARS and FACT.strip() in win and win.endswith(FACT.strip())


FACT = "无人机外场试验的保险金额不得低于试验装备合同价的百分之十五。"
