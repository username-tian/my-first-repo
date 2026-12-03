"""知识库工具插件（D66 首批三个 + D67 新增 doc_read）。

从 chat.py 迁出为独立插件文件——「加工具不改对话核心」的验证：
doc_read（D67）就是只写本文件、零改动 chat.py 加进来的。
"""
import json

from sqlalchemy import select

from ..db import Chunk, Document, async_session
from .registry import tool
from ..retrieval import RetrQuery, retrieve, visible_kbs, _visible_ids   # A7


def _scope_ids(ctx, all_kbs) -> list | None:
    """D151：本轮选定的知识库 id（ctx.kb_ids，由 chat 按用户输入卡的选库传入）。
    返回 None = 不限——调用方没限定 / 用户没选库 / 模型显式传了 all_kbs。"""
    if all_kbs:
        return None
    try:
        sel = sorted({int(x) for x in (getattr(ctx, "kb_ids", None) or [])})
    except (TypeError, ValueError):
        return None
    return sel or None


@tool("kb_search",
      desc="检索平台知识库（本单位制度/文档原文）。问题涉及库内制度、标准、条款、"
           "流程，或需要引用原文出处时调用；可换不同关键词多次调用。"
           "用户在界面上选了知识库时，默认只在这些库里找：没有命中就如实说「所选库内没有相关内容」，"
           "不要去别的库找来凑答案（D151）。",
      params={"type": "object", "properties": {
          "query": {"type": "string", "description": "检索问句或关键词"},
          "kb_name": {"type": "string", "description": "限定知识库名（可选；用户选了库时须是所选库之一）"},
          "all_kbs": {"type": "boolean",
                      "description": "true = 不限本轮所选知识库，在全部可见库里检索。只在用户明确要查其它库时用；"
                                     "默认 false"}},
          "required": ["query"]},
      label="检索知识库", timeout=30)
async def kb_search(args: dict, ctx) -> dict:
    query = str(args.get("query", ""))[:200]
    kb_ids = None
    kb_name = str(args.get("kb_name") or "")
    scope = _scope_ids(ctx, args.get("all_kbs"))     # D151：本轮所选库（None = 不限）
    # D107 投机检索命中：chat 在 TTFT 窗口已按原始问句预跑，命中即免一次
    # 嵌入+检索往返（不限定库名时才可能命中——预跑不带 kb_name）。
    # D129：按「账号 + 问题」取，并复核当前可见库——他人的结果、授权收回后的旧结果都不返回。
    if not kb_name and query:
        from .. import speccache
        async with async_session() as s:
            vis = {k.id for k in await visible_kbs(s, ctx.user)}
        if scope:
            vis &= set(scope)
        hit = speccache.get(ctx.user.username, query, vis)
        if hit:
            return {**hit, "label": f"检索知识库「{query}」"}
    if kb_name:
        async with async_session() as s:
            kbs = await visible_kbs(s, ctx.user)
        hit = next((k for k in kbs if k.name == kb_name), None)
        if not hit:
            return {"result": json.dumps(
                {"error": f"没有名为「{kb_name}」的可见知识库",
                 "hint": "可先调用 list_kbs 查看库名"}, ensure_ascii=False)}
        if scope and hit.id not in scope:
            # D151：所选库之外的库不替用户决定——模型要跨库得显式传 all_kbs=true
            names = [k.name for k in kbs if k.id in scope]
            return {"result": json.dumps(
                {"error": f"「{kb_name}」不是本轮选定的知识库（本轮所选：{'、'.join(names)}）",
                 "hint": "本轮默认只在所选知识库内检索；所选库内没有依据就如实说明。"
                         "用户明确要查其它库时，带 all_kbs=true 重试"}, ensure_ascii=False)}
        kb_ids = [hit.id]
    elif scope:
        kb_ids = list(scope)     # D151：没点名库 → 只在本轮所选库内检索
    # A1：强档工具检索同样过 prepare——带对话历史片段时追问改写成独立问句（投机预跑与真调用同历史）
    r = await retrieve(RetrQuery(query=query, kb_ids=kb_ids, top_k=4,
                                 history=(getattr(ctx, "history", None) or None)), ctx.user)
    recs = [{"doc": x["doc_title"], "page": x["page_no"],
             "score": round(float(x.get("score", 0)), 3), "text": x["content"][:600]}
            for x in r["records"]]
    return {"label": f"检索知识库「{query}」",
            "result": json.dumps(recs if recs else "没有命中内容", ensure_ascii=False),
            "cites": r["records"]}


@tool("list_kbs",
      desc="列出当前账号可见的知识库名称与简介——先看有什么库再检索。"
           "用户在界面上选了知识库时，只列出所选的库。",
      params={"type": "object", "properties": {}},
      label="查看知识库列表", timeout=10)
async def list_kbs(args: dict, ctx) -> dict:
    # D158：本轮 / 本任务限定了库 → 只列所选库（范围用户已定，免得模型照着别的库点名再吃一次拒绝）
    _scope = _scope_ids(ctx, False)
    async with async_session() as s:
        kbs = await visible_kbs(s, ctx.user)
    if _scope:
        _sel = set(_scope)
        kbs = [k for k in kbs if k.id in _sel]
    return {"result": json.dumps([{"name": k.name, "note": (k.note or "")[:60]}
                                  for k in kbs], ensure_ascii=False)}


@tool("doc_read",
      desc="读取知识库中某篇文档的原文（按段）。kb_search 的摘录不够回答、需要核对"
           "全文或逐字引用原文时调用。",
      params={"type": "object", "properties": {
          "doc_title": {"type": "string", "description": "文档标题（可用 kb_search 命中的标题；"
                                                        "用户选了知识库时只在所选库内找）"},
          "page": {"type": "integer", "description": "段序号（可选，默认第 1 段，最多连续读 3 段）"}},
          "required": ["doc_title"]},
      label="读取文档原文", timeout=20)
async def doc_read(args: dict, ctx) -> dict:
    title = str(args.get("doc_title", "")).strip()[:120]
    try:
        page = max(1, int(args.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    _scope = _scope_ids(ctx, args.get("all_kbs_read"))     # D151：只在所选库内读（该工具没有跨库参数）
    async with async_session() as s:
        vis = await _visible_ids(s, ctx.user)
        if _scope:
            vis &= set(_scope)
        doc = (await s.execute(
            select(Document).where(Document.status == "active",
                                   Document.enabled == True,          # noqa: E712
                                   Document.kb_id.in_(vis),
                                   Document.title.like(f"%{title}%"))
            .order_by(Document.id).limit(1))).scalar_one_or_none()
        if not doc:
            return {"result": json.dumps(
                {"error": f"没有找到标题含「{title}」的{'所选知识库内' if _scope else '可见'}文档",
                 "hint": "可先 kb_search 拿到准确标题"}, ensure_ascii=False)}
        # 只取段号与正文：不把切片的向量大字段（数千字符 base64）一并载入内存
        rows = (await s.execute(
            select(Chunk.page_no, Chunk.content).where(Chunk.doc_id == doc.id)
            .order_by(Chunk.page_no, Chunk.id))).all()
    pages = sorted({p for p, _c in rows})
    page = min(page, pages[-1] if pages else 1)
    # 目标页起连续 ≤3 页、总字数 ≤4500（读全文会挤爆上下文，模型可翻页续读）
    want, used, out = {p for p in pages if page <= p < page + 3}, 0, []
    for pno, content in rows:
        if pno in want and used < 4500:
            out.append({"page": pno, "text": content[:1500]})
            used += min(len(content), 1500)
    recs = [{"doc_title": doc.title, "page_no": x["page"], "content": x["text"],
             "score": 1.0, "doc_id": doc.id} for x in out]
    return {"label": f"读取《{doc.title}》段{page}起",
            "result": json.dumps({"doc": doc.title, "total_pages": pages[-1] if pages else 0,
                                  "chunks": out} if out else "该文档没有可读文本",
                                 ensure_ascii=False),
            "cites": recs}
