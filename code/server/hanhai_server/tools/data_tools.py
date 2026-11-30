"""数据查询工具插件（F-A③，D97）：结构化数据填充源——入库表格文档（F7 的
Excel/CSV markdown 表化产物）的行级过滤/聚合/取样。

用户硬需求口径：「根据数据库去填写表格」——数字精确性靠行数据而非模型记忆。
可见性沿用 KB 权限链（kb._visible_ids），全程以调用者身份执行（涉密红线）；
平台自身业务表（用户/审计等）不在此工具射程内。
"""
import json

from .registry import tool


def _table_rows(text: str) -> list:
    """markdown 表块 → 行列表（跳过分隔行；不区分组，组头去重在调用方做）。"""
    out = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if s.startswith("|") and s.endswith("|") and len(s) > 2:
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not set("".join(cells)) <= set("-: "):
                out.append(cells)
    return out


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


_OPS = {
    "=": lambda a, b: a == b,
    "eq": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "contains": lambda a, b: str(b) in str(a),
    ">": lambda a, b: _cmp(a, b, lambda x, y: x > y),
    "<": lambda a, b: _cmp(a, b, lambda x, y: x < y),
    ">=": lambda a, b: _cmp(a, b, lambda x, y: x >= y),
    "<=": lambda a, b: _cmp(a, b, lambda x, y: x <= y),
}


def _cmp(a, b, op):
    """数值优先比较；两侧不可数值化时按字符串比较。"""
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return op(na, nb)
    return op(str(a), str(b))


@tool("query_data",
      desc="查询结构化数据（知识库里入库的 Excel/CSV 表格文档）：按列过滤、聚合、取样。"
           "回答需要精确数字（金额/数量/标准/台账）时必须调用本工具取数，不要凭记忆作答。",
      params={"type": "object", "properties": {
          "doc_title": {"type": "string",
                        "description": "表格文档标题（模糊匹配；不确定时先 kb_search 找标题）"},
          "where": {"type": "array", "description": "过滤条件列表 [{col,op,value}]，"
                    "op ∈ =、!=、>、<、>=、<=、contains（数值列自动按数值比较）",
                    "items": {"type": "object"}},
          "agg": {"type": "object", "description": "聚合 {col,fn}，fn ∈ count、sum、avg、min、max"},
          "columns": {"type": "array", "items": {"type": "string"},
                      "description": "只返回这些列（可选，默认全部）"},
          "limit": {"type": "integer", "description": "返回行数上限，默认 25"}},
          "required": ["doc_title"]},
      label="查询表格数据", timeout=20)
async def query_data(args: dict, ctx) -> dict:
    from sqlalchemy import select
    from ..db import async_session, Document, Chunk
    from ..routers.kb import _visible_ids
    title = str(args.get("doc_title", "")).strip()[:120]
    if not title:
        return {"result": json.dumps({"error": "doc_title 必填"}, ensure_ascii=False)}
    async with async_session() as s:
        vis = await _visible_ids(s, ctx.user)
        doc = (await s.execute(
            select(Document).where(Document.status == "active",
                                   Document.enabled == True,          # noqa: E712
                                   Document.kb_id.in_(vis),
                                   Document.title.like(f"%{title}%"))
            .order_by(Document.id).limit(1))).scalar_one_or_none()
        if not doc:
            return {"result": json.dumps(
                {"error": f"没有找到标题含「{title}」的可见表格文档",
                 "hint": "可先 kb_search 找准确标题"}, ensure_ascii=False)}
        # 只取正文列：不把切片的向量大字段（数千字符 base64）一并载入内存
        contents = (await s.execute(
            select(Chunk.content).where(Chunk.doc_id == doc.id)
            .order_by(Chunk.page_no, Chunk.id))).scalars().all()
    rows: list = []
    for c in contents:
        rows += _table_rows(c or "")
    if len(rows) < 2:
        return {"result": json.dumps(
            {"error": "该文档没有可解析的表格（仅支持入库的 Excel/CSV 表格文档）"},
            ensure_ascii=False)}
    header = [h or f"列{i+1}" for i, h in enumerate(rows[0])]
    n = len(header)
    data = [(list(r) + [""] * n)[:n] for r in rows[1:] if r != rows[0]]
    # 过滤
    for cond in (args.get("where") or [])[:12]:
        if not isinstance(cond, dict):
            continue
        col, op, val = str(cond.get("col", "")), str(cond.get("op", "=")), cond.get("value")
        if col not in header or op not in _OPS:
            continue
        ci = header.index(col)
        data = [r for r in data if _OPS[op](r[ci], val)]
    # 聚合
    agg_out = {}
    a = args.get("agg") or {}
    if isinstance(a, dict) and a.get("col") in header:
        ci = header.index(a["col"])
        fn = str(a.get("fn", "count")).lower()
        vals = [r[ci] for r in data]
        nums = [x for x in (_num(v) for v in vals) if x is not None]
        if fn == "count":
            agg_out = {"col": a["col"], "fn": "count", "value": len(vals)}
        elif fn == "sum" and nums:
            agg_out = {"col": a["col"], "fn": "sum", "value": round(sum(nums), 4)}
        elif fn == "avg" and nums:
            agg_out = {"col": a["col"], "fn": "avg", "value": round(sum(nums) / len(nums), 4)}
        elif fn == "min" and nums:
            agg_out = {"col": a["col"], "fn": "min", "value": min(nums)}
        elif fn == "max" and nums:
            agg_out = {"col": a["col"], "fn": "max", "value": max(nums)}
    # 列裁剪
    keep_names = args.get("columns") or None
    keep = [i for i, h in enumerate(header) if not keep_names or h in keep_names] or list(range(n))
    limit = max(1, min(int(args.get("limit") or 25), 200))
    out_rows = [[r[i] for i in keep] for r in data[:limit]]
    return {"label": f"查询《{doc.title}》",
            "result": json.dumps(
                {"columns": [header[i] for i in keep], "total": len(data),
                 "returned": len(out_rows), "rows": out_rows, **({"agg": agg_out} if agg_out else {})},
                ensure_ascii=False)}
