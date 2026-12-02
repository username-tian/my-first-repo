"""知识库 Agent 化工具（F-C，D97 批）：kb_create / kb_ingest / kb_classify / kb_health。

用户口径：「既然都是 agent，知识库为什么还要自己手动创建」。
三硬条件（2026-11-17 用户确认，全部落死在代码里）：
① 只随强档工具循环启用——本包仅注册工具，档位闸门（model_tier）天然管控；
② 全程以调用者身份落审计（与既有端点同 action 名，审计链可回放建库/入库动作）；
③ 权限只能往下不能往上：kb_create 仅个人库（升组织库仍走发布双审，工具不可绕，
   不提供 scope 参数即为此）；kb_ingest 仅本人可写的库（owner 或团队授权 can_edit，
   复用 kb._writable_check）。
"""
import datetime as dt
import json

from .. import lexindex
from .registry import tool


def _err(msg: str, hint: str = "") -> dict:
    return {"result": json.dumps({"error": msg, **({"hint": hint} if hint else {})},
                                 ensure_ascii=False)}


@tool("kb_create",
      desc="创建一个知识库（个人库）。用户说「帮我建个库/把这批文档整理成库」时调用；"
           "建好后可用 kb_ingest 逐条入库。注意：只能建个人库；升为组织库须走发布审批，"
           "工具不能代办——需要时提示用户在知识库页发起发布申请。",
      params={"type": "object", "properties": {
          "name": {"type": "string", "description": "库名（1-64 字）"},
          "note": {"type": "string", "description": "库简介（可选）"},
          "embed_model": {"type": "string", "description": "向量化模型名（可选，留空用平台默认）"}},
          "required": ["name"]},
      label="创建知识库", timeout=15)
async def kb_create(args: dict, ctx) -> dict:
    from sqlalchemy import select
    from ..audit import write
    from ..db import KbSpace, async_session
    name = str(args.get("name", "")).strip()
    if not (1 <= len(name) <= 64):
        return _err("库名须为 1-64 字")
    note = str(args.get("note", "")).strip()[:120]
    embed = str(args.get("embed_model", "")).strip()[:64]
    async with async_session() as s:
        mine = (await s.execute(
            select(KbSpace.id).where(KbSpace.owner == ctx.user.username))).all()
        if len(mine) >= 20:
            return _err("个人库数量已达上限（20）", "可先整理或删除旧库")
        kb = KbSpace(name=name, scope="personal", owner=ctx.user.username,
                     pub_status="private", embed_model=embed,
                     note=note or f"个人库 · {getattr(ctx.user, 'display_name', ctx.user.username)}")
        s.add(kb)
        await write(s, ctx.user.username, "kb_create",
                    name + (f"（agent 建·向量：{embed}）" if embed else "（agent 建）"))
        await s.commit()
        return {"label": f"建库「{name}」",
                "result": json.dumps({"ok": True, "id": kb.id, "name": name,
                                      "scope": "personal",
                                      "note": "个人库；升组织库须走发布双审（工具不可绕）"},
                                     ensure_ascii=False)}


@tool("kb_ingest",
      desc="把一篇文档内容入库到指定知识库（须是本人可写的库：自己的库或团队授权可编辑的库）。"
           "「帮我把这些内容/制度/表格存进库」时调用；内容较长时分批调用。",
      params={"type": "object", "properties": {
          "kb_name": {"type": "string", "description": "目标库名（先 list_kbs 确认）"},
          "title": {"type": "string", "description": "文档标题"},
          "content": {"type": "string", "description": "文档正文（Markdown；表格用 Markdown 表）"},
          "kind": {"type": "string", "enum": ["doc", "table"],
                   "description": "doc 普通文档 / table 表格数据，默认 doc"}},
          "required": ["kb_name", "title", "content"]},
      label="文档入库", timeout=120)
async def kb_ingest(args: dict, ctx) -> dict:
    from ..db import Chunk, Document, async_session
    from ..routers.kb import (_visible_ids, _writable_check, embed_chunks,
                              _sync_vec)
    from ..textproc import KB_CHUNK_OVERLAP, KB_CHUNK_SIZE, split_chunks
    from ..audit import write
    from sqlalchemy import select
    from ..db import KbSpace
    kb_name = str(args.get("kb_name", "")).strip()[:64]
    title = str(args.get("title", "")).strip()[:120]
    content = str(args.get("content", ""))[:200_000]
    kind = args.get("kind") if args.get("kind") in ("doc", "table") else "doc"
    if not kb_name or not title or not content.strip():
        return _err("kb_name / title / content 均必填")
    async with async_session() as s:
        vis = await _visible_ids(s, ctx.user)
        kb = (await s.execute(
            select(KbSpace).where(KbSpace.id.in_(vis), KbSpace.name == kb_name)
            .limit(1))).scalar_one_or_none()
        if not kb:
            return _err(f"没有名为「{kb_name}」的可写知识库", "可先 list_kbs 查看，或 kb_create 新建")
        await _writable_check(s, ctx.user, kb)     # 复用端点同款可写校验（不可绕）
        meta = {"rows": content.count("\n") + 1} if kind == "table" else {"agent": True}
        doc = Document(kb_id=kb.id, title=title, version=1, enabled=True,
                       updated_at=dt.datetime.now().strftime("%Y-%m-%d"),
                       kind=kind, meta=meta)
        s.add(doc)
        await s.flush()
        if kind == "table":
            lines = [ln for ln in content.splitlines() if ln.strip()]
            chunks = [", ".join(lines)] if lines else []
        else:
            chunks = split_chunks(content, KB_CHUNK_SIZE, KB_CHUNK_OVERLAP)
        embs = await embed_chunks(kb.embed_model or "", chunks)
        new_chunks = []
        for i, c in enumerate(chunks, 1):
            nc = Chunk(doc_id=doc.id, chunk_no=i, content=c, page_no=i,
                       embedding=embs[i - 1])
            s.add(nc)
            new_chunks.append(nc)
        await s.flush()
        await _sync_vec(s, new_chunks)
        await lexindex.add(s, new_chunks)   # D152 词法倒排
        await write(s, ctx.user.username, "kb_upload",
                    f"doc={title}", {"kb": kb.name, "kind": kind,
                                     "chunks": len(chunks), "agent": True})
        await s.commit()
        return {"label": f"入库《{title[:24]}》",
                "result": json.dumps({"ok": True, "doc_id": doc.id, "kb": kb.name,
                                      "chunks": len(chunks)}, ensure_ascii=False)}


@tool("kb_classify",
      desc="对某知识库（或全部可见库）的文档做自动分组建议：按内容相似度聚类并给出"
           "每组高频词。用户说「帮我把这堆文档分类/整理」时调用，分组名由你据高频词拟定后"
           "向用户确认，确认后再（如需）迁移。",
      params={"type": "object", "properties": {
          "kb_name": {"type": "string", "description": "目标库名（空=全部可见库）"}},
          "required": []},
      label="文档分类建议", timeout=20)
async def kb_classify(args: dict, ctx) -> dict:
    from ..db import Chunk, Document, async_session
    from ..retrieval import visible_kbs
    from ..textproc import bm25_tokens
    from sqlalchemy import select
    kb_name = str(args.get("kb_name", "")).strip()[:64]
    async with async_session() as s:
        kbs = await visible_kbs(s, ctx.user)
        if kb_name:
            kbs = [k for k in kbs if k.name == kb_name]
            if not kbs:
                return _err(f"没有名为「{kb_name}」的可见知识库")
        kb_ids = [k.id for k in kbs]
        docs = (await s.execute(
            select(Document).where(Document.status == "active",
                                   Document.enabled == True,          # noqa: E712
                                   Document.kb_id.in_(kb_ids)).limit(200))).scalars().all()
        chunk_txt = {}
        for d in docs:
            cs = (await s.execute(
                select(Chunk.content).where(Chunk.doc_id == d.id).limit(4))).scalars().all()
            chunk_txt[d.id] = " ".join(cs)
    # 朴素聚类：bm25 二元组重合度（Jaccard>0.22 归同组）；组名高频词由模型拟
    toks = {d.id: set(bm25_tokens(chunk_txt.get(d.id, "")[:1200])) for d in docs}
    clusters: list = []          # [{terms:set, docs:[title]}]
    for d in sorted(docs, key=lambda x: x.id):
        t = toks[d.id]
        placed = False
        for c in clusters:
            inter = len(t & c["terms"])
            union = len(t | c["terms"]) or 1
            if inter / union > 0.22:
                c["docs"].append(d.title)
                c["terms"] |= t
                placed = True
                break
        if not placed:
            clusters.append({"terms": set(t), "docs": [d.title]})
    out = []
    for c in clusters[:20]:
        top = sorted(c["terms"], key=lambda x: -len(x))[:8]     # 长词优先（信息量大）
        out.append({"suggest_keywords": top,
                    "docs": c["docs"][:30], "count": len(c["docs"])})
    return {"label": f"分类建议（{len(docs)} 篇 → {len(out)} 组）",
            "result": json.dumps({"groups": out, "hint": "分组名由你根据关键词拟定后向用户确认"},
                                 ensure_ascii=False)}


@tool("kb_health",
      desc="知识库体检：列出空库、零切片文档（检索命不中）、已停用条目与库容量——"
           "用户问「我的库健不健康/为什么搜不到」时先调这个定位。",
      params={"type": "object", "properties": {}},
      label="知识库体检", timeout=15)
async def kb_health(args: dict, ctx) -> dict:
    from sqlalchemy import func, select
    from ..db import Chunk, Document, async_session
    from ..retrieval import visible_kbs
    async with async_session() as s:
        kbs = await visible_kbs(s, ctx.user)
        cnt = dict((await s.execute(
            select(Chunk.doc_id, func.count()).group_by(Chunk.doc_id))).all())
        docs = (await s.execute(
            select(Document).where(Document.status == "active",
                                   Document.kb_id.in_([k.id for k in kbs]))
            .limit(500))).scalars().all()
    per_kb = {}
    for k in kbs:
        kd = [d for d in docs if d.kb_id == k.id]
        per_kb[k.name] = {"docs": len(kd),
                          "zero_chunk": [d.title for d in kd if cnt.get(d.id, 0) == 0][:10],
                          "disabled": [d.title for d in kd if not d.enabled][:10],
                          "chunks": sum(cnt.get(d.id, 0) for d in kd)}
    empty = [n for n, v in per_kb.items() if v["docs"] == 0]
    return {"label": "知识库体检",
            "result": json.dumps({"empty_kbs": empty, "per_kb": per_kb,
                                  "hint": "零切片文档=空文本，检索永远命不中，建议重解析或补正文"},
                                 ensure_ascii=False)}
