# -*- coding: utf-8 -*-
"""知识库结构化入库与检索（D157）。

- 版面解析 kbparse：无框线三线表在强（pdfplumber）/ 弱（pypdf）两个后端上还原一致；按文件头认类型；
  超页数 / 损坏 / 非文档回落并给出原因；Word 按文档顺序、标题样式、合并单元格不错位；
- 结构化切块 split_marked：标题路径进上下文行、页标记留在正文、表格行组带表头与分隔行、拼回再切幂等、
  问答不拆开；无标记的纯文本仍走原 split_chunks；
- 入库四处同一口径 _build_chunks：上下文行落 chunks.ctx，向量化的输入是「上下文行 + 正文」；
- 检索：记录正文带上下文行；纯 BM25 命中保留真实余弦；强命中带同篇邻片（nb=1）。
库是单元测试的临时 SQLite，向量是伪向量，不碰引擎。PDF 样例在测试里用 fpdf2 现生成。"""
import base64
import os
from types import SimpleNamespace

import numpy as np
import pytest
import sqlalchemy as sa
from conftest import run_async

from hanhai_server import db, kbparse as K, lexindex as L, retrieval as R, textproc as T
from hanhai_server.routers import kb as KB
from hanhai_server.seed import pseudo_vec

FIX_DOCX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures_upload", "policy.docx")
FONT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                    "server", "static", "fonts", "NotoSansSC-VF.ttf")
TABLE_HEAD = "| 人员类别 | 住宿费标准（元/人·天） | 伙食补助费（元/人·天） |"
TABLE_ROW = "| 司局级 | 650 | 130 |"

MARKED = """# 瀚海测试单位差旅费管理办法

【第1页】

瀚海明微发〔2026〕47号

## 第一章 总则

第1条 为规范差旅费管理，依据国家有关规定，结合本单位实际，制定本办法。

第2条 本办法适用于本单位全体在职职工因公出差发生的城市间交通费、伙食补助费和市内交通费。

""" + "\n\n".join(f"第{i}条 第{i}项具体规定内容，涉及金额{i}00 元以上的事项须经分管领导审批并留存书面记录。" for i in range(3, 30)) + """

【第2页】

## 第二章 开支标准

| 人员类别 | 住宿费标准 | 伙食补助费 |
| --- | --- | --- |
| 司局级 | 650 | 130 |
| 处级及以下 | 500 | 130 |
| 南方部分城市 | 200 | 50 |

## 第三章 附则

第30条 本办法自发布之日起施行。
"""
M_TABLE_HEAD = "| 人员类别 | 住宿费标准 | 伙食补助费 |"


@pytest.fixture(scope="module")
def sample_pdf(tmp_path_factory):
    """在测试里现生成一份「公文样」PDF：大字标题、两条正文、一张无框线三线表（第一列纵向居中 → 同一行的字
    y 错开 2.5pt，正是纯文字层读出错位两行的那种）、页脚孤行。不依赖开发机上的临时文件。"""
    pytest.importorskip("fpdf")
    if not os.path.isfile(FONT):
        pytest.skip("仓库里没有 NotoSansSC-VF.ttf，生成不了中文 PDF")
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.add_font("noto", "", FONT)
    pdf.add_page()
    pdf.set_font("noto", size=24)
    pdf.cell(0, 14, "瀚海测试单位差旅费管理办法", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("noto", size=11)
    pdf.multi_cell(0, 7, "第一条 为规范差旅费管理，依据国家有关规定，结合本单位实际，制定本办法。",
                   new_x="LMARGIN", new_y="NEXT")
    pdf.multi_cell(0, 7, "第二条 本办法适用于本单位全体职工出差发生的城市间交通费、住宿费和伙食补助费。",
                   new_x="LMARGIN", new_y="NEXT")
    rows = [("人员类别", "住宿费标准（元/人·天）", "伙食补助费（元/人·天）"), ("司局级", "650", "130"),
            ("处级及以下", "500", "130"), ("南方部分城市（另加）", "200", "50")]
    x0, y0, w, rh = 10, pdf.get_y() + 3, 55, 7                        # fpdf2 的坐标单位是毫米
    for r, cells in enumerate(rows):
        for c, text in enumerate(cells):
            pdf.set_xy(x0 + c * w, y0 + r * rh + (1.8 if c == 0 else 0))     # 第一列纵向居中：低 1.8mm ≈ 5pt
            pdf.cell(w, 4, text)
    pdf.set_xy(10, y0 + len(rows) * rh + 4)
    pdf.multi_cell(0, 7, "第三条 出差人员应当严格按规定乘坐交通工具。乘坐飞机的，须经单位领导批准。",
                   new_x="LMARGIN", new_y="NEXT")
    pdf.set_auto_page_break(False)                                     # 页脚贴着页底放：关掉自动分页
    pdf.set_xy(90, 276)
    pdf.cell(0, 6, "内部资料 注意保存")
    path = tmp_path_factory.mktemp("kbparse") / "差旅费管理办法.pdf"
    pdf.output(str(path))
    return str(path)


# ---------- 版面解析 ----------

@pytest.mark.skipif(K.pdfplumber is None, reason="未装 pdfplumber 时只验弱后端")
def test_pdf_borderless_table_is_restored_on_strong_backend(sample_pdf):
    txt, info = K.pdf_to_text(sample_pdf)
    assert txt.startswith("【第1页】") and info["backend"] == "pdfplumber" and info["tables"] == 1
    assert TABLE_HEAD in txt and TABLE_ROW in txt and "| 处级及以下 | 500 | 130 |" in txt
    assert "# 瀚海测试单位差旅费管理办法" in txt                       # 第 1 页顶部最大的字 = 文档标题
    assert "内部资料" not in txt                                        # 页脚孤行不进正文
    assert "第一条 为规范差旅费管理" in txt and "第三条 出差人员" in txt  # 「第一条」后的空隙保留、跨行段落拼回


def test_weak_backend_alone_still_finds_the_table(sample_pdf, monkeypatch):
    weak, winfo = K.pdf_to_text(sample_pdf, strong=False)
    assert winfo["backend"] == "pypdf" and winfo["tables"] == 1
    assert TABLE_HEAD in weak and TABLE_ROW in weak and "| 处级及以下 | 500 | 130 |" in weak
    monkeypatch.setattr(K, "pdfplumber", None)
    assert K.pdf_to_text(sample_pdf)[1]["backend"] == "pypdf"         # 自动选后端：没装 pdfplumber 就走 pypdf


def test_extract_structured_sniffs_type_and_reports_why(sample_pdf, tmp_path, monkeypatch):
    data = open(sample_pdf, "rb").read()
    txt, info = K.extract_structured(sample_pdf, data)
    assert txt and TABLE_ROW in txt and info["pages"] == 1 and info["ms"] >= 0
    assert K.extract_structured(sample_pdf, b"PK\x03\x04not-a-doc") == (None, {"skip": "type"})
    assert K.extract_structured(sample_pdf, b"plain text") == (None, {"skip": "type"})
    monkeypatch.setattr(K, "MAX_PAGES", 0)
    assert K.extract_structured(sample_pdf, data) == (None, {"skip": "limit", "why": "页数 1 超过 0，不做版面解析"})
    broken = tmp_path / "x.pdf"
    broken.write_bytes(b"%PDF-1.4 broken")
    assert K.extract_structured(str(broken), broken.read_bytes())[1]["skip"] == "error"


def test_docx_keeps_document_order_heading_levels_and_merges(tmp_path):
    from docx import Document
    doc = Document()
    doc.add_heading("瀚海测试单位费用报销办法", 0)                      # 「标题」样式 → #
    doc.add_paragraph("第一条 为规范报销管理，制定本办法。")
    doc.add_heading("一、报销标准", level=1)                            # 「标题 1」→ ##
    t = doc.add_table(rows=2, cols=3)
    a = t.cell(0, 0).merge(t.cell(0, 1))
    a.text = "费用类别"
    t.cell(0, 2).text = "标准"
    t.cell(1, 0).text = "打车"
    t.cell(1, 1).text = "据实"
    t.cell(1, 2).text = "80"
    doc.add_paragraph("第二条 本办法自发布之日起施行。")
    p = str(tmp_path / "报销.docx")
    doc.save(p)
    txt, info = K.docx_to_text(p)
    assert "# 瀚海测试单位费用报销办法" in txt and "## 一、报销标准" in txt
    assert "| 费用类别 |  | 标准 |" in txt and "| 打车 | 据实 | 80 |" in txt   # 合并单元格不重复、后面的列不错位
    assert txt.index("第一条") < txt.index("| 费用类别") < txt.index("第二条")   # 表格在文档原来的位置
    assert info["tables"] == 1 and info["headings"] == 2


def test_docx_fixture_table_and_header_footer_once():
    txt, info = K.docx_to_text(FIX_DOCX)
    assert TABLE_HEAD in txt and TABLE_ROW in txt and info["tables"] == 1
    assert txt.count("内部资料 注意保存") == 1 and "（页眉）" in txt      # 页眉页脚只在末尾出现一次


def test_docx_hard_wrapped_paragraph_is_joined(tmp_path):
    from docx import Document
    doc = Document()
    doc.add_paragraph("第5条 涉及金额一万元以上的采购事项必须经过招标程序，并按规定在指定媒体上公开公示，")
    doc.add_paragraph("公示期不得少于五个工作日。")
    doc.add_paragraph("第6条 另起一条。")
    p = str(tmp_path / "硬回车.docx")
    doc.save(p)
    txt, _info = K.docx_to_text(p)
    assert "公开公示，公示期不得少于五个工作日。" in txt and txt.count("第6条") == 1


# ---------- 结构化切块 ----------

def test_split_marked_carries_path_and_keeps_page_markers():
    assert T.has_markers(MARKED)
    ps = T.split_marked(MARKED, 700, 50, "改名后的文件名")
    assert all(len(p.content) <= 720 for p in ps) and len(ps) >= 3
    assert ps[0].ctx == "瀚海测试单位差旅费管理办法 › 第一章 总则"      # 「#」那一行是文档标题（覆盖文件名）
    assert ps[0].content.startswith("# 瀚海测试单位差旅费管理办法\n【第1页】\n")          # 标题行与页标记都留在正文
    assert sum(p.content.count("【第") for p in ps) == 2
    ch2 = next(p for p in ps if p.ctx.endswith("第二章 开支标准"))
    assert "## 第二章 开支标准" in ch2.content and M_TABLE_HEAD in ch2.content and TABLE_ROW in ch2.content
    ch3 = next(p for p in ps if p.ctx.endswith("第三章 附则"))
    assert "## 第三章 附则" in ch3.content and "第30条" in ch3.content
    assert not any(p.content.startswith("# ") for p in ps[1:])          # 「#」只在第一片


def test_split_marked_resplit_is_idempotent():
    for title in ("", "文件名"):
        ps = T.split_marked(MARKED, 700, 50, title)
        again = T.split_marked(KB._join_chunk_contents([p.content for p in ps]), 700, 50, title)
        assert [p.content for p in ps] == [p.content for p in again]
        assert [p.ctx for p in ps] == [p.ctx for p in again]            # 标题行留在正文里：重切后路径不变


def test_split_marked_table_row_groups_repeat_header():
    rows = "| 科目 | 金额 | 备注 |\n| --- | --- | --- |\n" + "\n".join(f"| 第{i}项 | {i}000 | 备注说明文字若干 |" for i in range(1, 90))
    ps = T.split_marked("## 明细表\n\n" + rows, 500, 50, "")
    assert len(ps) > 1 and all("| 科目 | 金额 | 备注 |" in p.content and "| --- | --- | --- |" in p.content for p in ps)
    assert "".join(p.content for p in ps).count("| 第") == 89            # 一行不丢
    assert ps[0].content.startswith("## 明细表")                        # 标题不单独成片


def test_split_marked_keeps_question_and_answer_together():
    qa = "# 常见问题\n\n" + "\n\n".join(
        f"问：第{i}条的办理时限是多久？\n\n答：第{i}条应当在{i}个工作日内办结。" for i in range(1, 13))
    ps = T.split_marked(qa, 300, 50, "")
    assert len(ps) == 2                                                 # 问答对不拆：六对一片
    assert all(not p.content.rstrip().split("\n")[-1].startswith("问：") for p in ps)


def test_plain_text_keeps_the_old_splitter():
    plain = "第一段内容。\n\n第二段内容。\n\n第三段内容。"
    assert not T.has_markers(plain)
    assert KB._split_for_kb(plain, "t", True) == [(c, "") for c in T.split_chunks(plain, 700, 50)]
    nopipe = "| a | b |\n| 1 | 2 |\n| 3 | 4 |"
    assert T.split_marked(nopipe, 700, 50, "")[0].content == nopipe     # 没有分隔行不是表：逐行当文字，一行不丢
    assert T.indexed_text("", "正文") == "正文" and T.indexed_text("甲 › 乙", "正文") == "甲 › 乙\n正文"


# ---------- 入库：上下文行落列、进索引 ----------

async def _wipe():
    async with db.async_session() as s:
        for r in (await s.execute(sa.select(db.Chunk))).scalars().all():
            await s.delete(r)
        for r in (await s.execute(sa.select(db.Document))).scalars().all():
            await s.delete(r)
        for r in (await s.execute(sa.select(db.KbSpace).where(db.KbSpace.name == "结构化验证库"))).scalars().all():
            await s.delete(r)
        await s.commit()


def test_build_chunks_stores_ctx_and_feeds_it_to_the_index(clean_db):
    run_async(_wipe())

    async def go():
        async with db.async_session() as s:
            k = db.KbSpace(name="结构化验证库", scope="global", owner="", pub_status="published",
                           embed_model="", max_classification=1)
            s.add(k)
            await s.flush()
            d = db.Document(kb_id=k.id, title="瀚海测试单位差旅费管理办法", version=1, enabled=True,
                            updated_at="2026-12-03", kind="doc", status="active",
                            meta={"filename": "x.pdf", "parse": {"backend": "pdfplumber", "tables": 1,
                                                                  "headings": 3, "pages": 2}})
            s.add(d)
            await s.flush()
            assert KB._is_structured(d.meta) and not KB._is_structured({"parse": {"skip": "limit"}}) \
                and not KB._is_structured(None)
            rows, einfo = await KB._build_chunks(d.id, MARKED, d.title, True, "")
            for r in rows:
                s.add(r)
            await s.flush()
            await L.add(s, rows)
            await s.commit()
            return k.id, rows
    try:
        kb_id, rows = run_async(go())
        first = next(r for r in rows if r.ctx)
        assert first.ctx == "瀚海测试单位差旅费管理办法 › 第一章 总则"
        assert pseudo_vec(T.indexed_text(first.ctx, first.content)) == first.embedding   # 向量化吃的是带上下文行的文本
        assert "总则" in set(L.terms_of(T.indexed_text(first.ctx, first.content)))
        u = SimpleNamespace(username="u1", clearance=3)
        R._tf_cache.clear()
        try:
            async def q():
                async with db.async_session() as s:
                    return await R.Retriever().run(s, u, R.RetrQuery(query="伙食补助费标准是多少", kb_ids=[kb_id], top_k=2))
            recs = run_async(q()).records
            assert recs and all(r["content"].startswith("瀚海测试单位差旅费管理办法 › ") for r in recs)
            assert any(TABLE_ROW in r["content"] for r in recs)
        finally:
            R._tf_cache.clear()
    finally:
        run_async(_wipe())
        L.mark_dirty()


# ---------- 检索：纯 BM25 命中的余弦、邻片 ----------

class _Chunk:
    """检索管线的切片替身：只用到 id / content / ctx / chunk_no / doc_id / embedding。"""

    def __init__(self, cid, vec, content):
        self.id, self.ctx, self.content, self.chunk_no, self.doc_id = cid, "", content, cid, 1
        self.embedding = base64.b64encode(np.asarray(vec, dtype=np.float32).tobytes()).decode()


def test_fuse_keeps_true_cosine_for_bm25_only_hits(monkeypatch):
    e = np.zeros(2048, dtype=np.float32)
    qv = e.copy()
    qv[0] = qv[1] = 1.0
    rows = []
    for j in range(1, 13):                                   # 12 片与查询共用第 0 维：向量前 12 名
        v = e.copy()
        v[0] = 1.0
        v[j + 1] = 1.0
        rows.append((_Chunk(j, v, f"普通切片{j}"), None))
    rare = e.copy()                                          # 第 13 片：与查询只有微弱共性，但词面精确命中
    rare[1], rare[20] = 0.3, 1.0
    rows.append((_Chunk(13, rare, "沪〔2023〕12号"), None))
    monkeypatch.setattr(R, "_bm25_rank", lambda query, rows_, n: [(9.0, rows_[12][0], None), (1.0, rows_[0][0], None)])
    # D161：伪向量 + 没配重排时默认走强化路径（词法腿换成 BM25F，这个替身不生效）——这里量的是原路径的 D157 口径；
    # 强化路径下纯词法命中的保留见 test_retrieval_lexboost.py
    monkeypatch.setenv("HANHAI_RETR_LEXBOOST", "off")
    ctx = R.RetrContext(q=R.RetrQuery(query="沪〔2023〕12号", top_k=4), u=None, rows=rows, qvs={2048: qv})
    run_async(R.Retriever().fuse(ctx))
    by_id = {it[1].id: it for it in ctx.order}
    assert 13 in by_id                                                      # 纯 BM25 命中进了融合序
    expect = float(qv @ rare / (np.linalg.norm(qv) * np.linalg.norm(rare)))
    assert abs(by_id[13][3] - expect) < 1e-6 and expect > 0.02              # 带的是真实余弦，不是 0


async def _seed_neighbour_doc():
    await _wipe()
    async with db.async_session() as s:
        k = db.KbSpace(name="结构化验证库", scope="global", owner="", pub_status="published",
                       embed_model="", max_classification=1)
        s.add(k)
        await s.flush()
        d = db.Document(kb_id=k.id, title="制度", version=1, enabled=True, updated_at="2026-12-03",
                        kind="doc", status="active")
        s.add(d)
        await s.flush()
        parts = ["第1条 第一条的内容讲的是立项审批的基本流程与时限要求。",
                 "第2条 涉及金额一万元以上的采购事项必须经过招标程序并公开公示。",
                 "第3条 差旅住宿标准为每人每天四百五十元，一线城市六百元。",
                 "第4条 报销时须提供原始发票与审批单据。", "第5条 本制度自发布之日起施行。"]
        for i, c in enumerate(parts, 1):
            s.add(db.Chunk(doc_id=d.id, chunk_no=i, page_no=i, content=c, embedding=pseudo_vec(c)))
        await s.commit()
        return k.id


def _fake_rerank(scores):
    async def fake(query, docs):
        return scores
    return fake


def test_expand_adds_neighbours_for_a_strong_top_hit(clean_db, monkeypatch):
    kb = run_async(_seed_neighbour_doc())
    u = SimpleNamespace(username="u1", clearance=3)

    async def run(top_k=1):
        async with db.async_session() as s:
            return await R.Retriever().run(s, u, R.RetrQuery(query="差旅住宿标准是多少", kb_ids=[kb], top_k=top_k))
    R._tf_cache.clear()
    try:
        monkeypatch.setattr(R, "_rerank_scores", _fake_rerank([0.9, 0.1, 0.05, 0.02, 0.01]))
        ctx = run_async(run())
        assert len(ctx.records) == 3 and [r.get("nb") for r in ctx.records] == [None, 1, 1]
        assert ctx.records[0]["page_no"] == 3 and "四百五十元" in ctx.records[0]["content"]
        assert [r["page_no"] for r in ctx.records[1:]] == [2, 4] and all(r["scorer"] == "neighbor" for r in ctx.records[1:])
        assert ctx.records[1]["score"] == round(0.9 * 0.9, 4) < ctx.records[0]["score"]
        monkeypatch.setattr(R, "_rerank_scores", _fake_rerank([0.3, 0.1, 0.05, 0.02, 0.01]))
        assert all(not r.get("nb") for r in run_async(run()).records)       # 弱命中不带邻片
        monkeypatch.setattr(R, "_rerank_scores", _fake_rerank(None))
        assert all(not r.get("nb") for r in run_async(run()).records)       # 重排不可用：不扩展
        monkeypatch.setattr(R, "_rerank_scores", _fake_rerank([0.9, 0.1, 0.05, 0.02, 0.01]))
        assert all(not r.get("nb") for r in run_async(run(top_k=8)).records)   # 归纳宽取样不扩展
        monkeypatch.setattr(R, "_NB_ON", False)
        assert all(not r.get("nb") for r in run_async(run()).records)       # 开关可关
    finally:
        R._tf_cache.clear()
        run_async(_wipe())
        L.mark_dirty()
