# -*- coding: utf-8 -*-
"""词法倒排（D152，lexindex）：大库窄候选的词法腿按词项做索引查找，不再 LIKE 扫全文。

- terms_of / query_terms：切片词项 = 二元组 / 英文词去重（没有可用词项记一条空词项）；查询词项去功能词、英文词优先；
- candidate_ids：只挑含查询词项的切片、命中的词项越多越靠前；没补齐返回 None（调用方回退 LIKE）；
- backfill_missing：存量补一遍即「补齐」，重复执行幂等；
- 入库顺手写词项（add）；删切片靠外键级联删词项。
库是单元测试的临时 SQLite，不碰引擎。"""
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
KB_NAME = "词法倒排验证库"
DOC_TITLE = "制度汇编"
ADDED_NO = 7                                   # 测试里追加的那一片的序号
ADDED_TEXT = "加班餐补标准为每人每餐 30 元。"
UNKNOWN = "qqzzxxww"
LONG_ASK = "请问公司关于员工出差住宿的报销标准是怎么规定的"      # 关键词都在问句后半段
NEEDLES = ("差旅住宿标准是多少", LONG_ASK, "高铁", "营业执照 业绩", UNKNOWN)


async def _reset(seed: bool):
    """清掉上一轮的切片 / 文档 / 验证库；seed=True 时重新灌 3 条差旅 + 3 条采购。"""
    async with db.async_session() as s:
        for r in (await s.execute(sa.select(db.Chunk))).scalars().all():
            await s.delete(r)
        for r in (await s.execute(sa.select(db.Document))).scalars().all():
            await s.delete(r)
        for r in (await s.execute(sa.select(db.KbSpace).where(db.KbSpace.name == KB_NAME))).scalars().all():
            await s.delete(r)
        await s.commit()
        if not seed:
            return
        k = db.KbSpace(name=KB_NAME, scope="global", owner="", pub_status="published",
                       embed_model="", max_classification=1)
        s.add(k)
        await s.flush()
        d = db.Document(kb_id=k.id, title=DOC_TITLE, version=1, enabled=True, updated_at="2026-12-02",
                        kind="doc", status="active")
        s.add(d)
        await s.flush()
        for i, c in enumerate(TRAVEL + PURCHASE, 1):
            s.add(db.Chunk(doc_id=d.id, chunk_no=i, page_no=i, content=c, embedding=pseudo_vec(c)))
        await s.commit()


async def _probe():
    """在同一个会话里：切片 id → 正文表、验证库的可见范围、各问句在倒排 / LIKE 两条路径上的候选 id。"""
    async with db.async_session() as s:
        contents = {c.id: c.content for c in (await s.execute(sa.select(db.Chunk))).scalars().all()}
        vis = {k.id for k in (await s.execute(
            sa.select(db.KbSpace).where(db.KbSpace.name == KB_NAME))).scalars().all()}
        out = {"contents": contents}
        for i, needle in enumerate(NEEDLES):
            out[f"idx{i}"] = await L.candidate_ids(s, needle, vis, 100)
            out[f"like{i}"] = await R._like_candidate_ids(s, needle, vis, 100)
        out["idx_stop"] = await L.candidate_ids(s, "请问是多少", vis, 100)
        out["like_stop"] = await R._like_candidate_ids(s, "请问是多少", vis, 100)
        out["idx_novis"] = await L.candidate_ids(s, "差旅", set(), 100)
        out["like_novis"] = await R._like_candidate_ids(s, "差旅", set(), 100)
        out["idx_empty"] = await L.candidate_ids(s, "", vis, 100)
        out["like_empty"] = await R._like_candidate_ids(s, "", vis, 100)
        out["idx_added"] = await L.candidate_ids(s, "加班餐补", vis, 100)
        out["like_added"] = await R._like_candidate_ids(s, "加班餐补", vis, 100)
    return out


def test_terms_of_and_query_terms():
    assert L.terms_of("出差住宿标准 PDF") == sorted(["出差", "差住", "住宿", "宿标", "标准", "pdf"])
    assert L.terms_of("标") == [""] and L.terms_of("") == [""] and L.terms_of("a b") == [""]
    assert "请问" not in L.query_terms("请问是多少是多少") and "多少" not in L.query_terms("多少")   # 功能词剔除
    assert L.query_terms("GG-2026-041 号文")[:2] == ["gg", "2026"]             # 英文 / 数字词优先
    assert L.query_terms("差旅住宿标准是多少") == ["差旅", "旅住", "住宿", "宿标", "标准", "准是", "是多"]
    assert len(L.query_terms("制度" * 40)) <= L.TERM_MAX


def test_candidates_fallback_and_backfill(clean_db):
    run_async(_reset(True))
    L.mark_dirty()
    try:
        got = run_async(_probe())
        texts = got["contents"]
        like = [texts[i] for i in got["like0"]]
        assert got["idx0"] is None and len(like) == 2 and "450" in like[0]      # 还没补齐 → 回退信号
        assert like[0] == TRAVEL[0] and all(c in TRAVEL for c in like), like
        assert all(texts[i] in TRAVEL for i in got["like1"])                    # 问句后半段的关键词也能命中
        assert got["like4"] == [] and got["like_novis"] == [] and got["like_empty"] == []
        assert got["idx4"] is None and got["idx_novis"] == [] and got["idx_empty"] == []   # 没补齐一律回退信号
        assert run_async(L.backfill_missing()) == 6                             # 存量 6 片补齐
        got = run_async(_probe())
        for i in range(len(NEEDLES)):
            assert got[f"idx{i}"] == got[f"like{i}"], i                         # 倒排与回退一致
        assert got["idx0"] and got["contents"][got["idx0"][0]] == TRAVEL[0]
        assert got["idx_stop"] == got["like_stop"] == []                        # 只剩功能词的问句：两条路径都没有候选
        assert run_async(L.backfill_missing()) == 0                             # 幂等
    finally:
        run_async(_reset(False))
        L.mark_dirty()


def test_index_follows_writes_and_deletes(clean_db):
    run_async(_reset(True))
    try:
        assert run_async(L.backfill_missing()) == 6

        async def add_chunk():
            async with db.async_session() as s:
                docs = [x for x in (await s.execute(
                    sa.select(db.Document).where(db.Document.title == DOC_TITLE))).scalars().all()]
                nc = db.Chunk(doc_id=docs[0].id, chunk_no=ADDED_NO, page_no=ADDED_NO, content=ADDED_TEXT, embedding="")
                s.add(nc)
                await s.flush()
                n = await L.add(s, [nc])                                       # 入库顺手写词项
                await s.commit()
            return n
        assert run_async(add_chunk()) == len(L.terms_of(ADDED_TEXT)) > 5
        got = run_async(_probe())
        assert got["idx_added"] == got["like_added"] and got["contents"][got["idx_added"][0]] == ADDED_TEXT

        async def remove_chunk():
            async with db.async_session() as s:
                target = [x for x in (await s.execute(
                    sa.select(db.Chunk).where(db.Chunk.chunk_no == ADDED_NO))).scalars().all()][0]
                cid = target.id
                await s.delete(target)
                await s.commit()
            async with db.async_session() as s:
                return [x for x in (await s.execute(
                    sa.select(db.ChunkTerm).where(db.ChunkTerm.chunk_id == cid))).scalars().all()]
        assert run_async(remove_chunk()) == []                                 # 外键级联：词项随切片删
        got = run_async(_probe())
        assert got["idx_added"] == [] == got["like_added"]
    finally:
        run_async(_reset(False))
        L.mark_dirty()
