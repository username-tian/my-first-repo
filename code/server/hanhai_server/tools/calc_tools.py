"""精确计算工具插件（D107）：四则/百分比/日期差——模型算数不可靠（幻觉数字
是防幻觉体系的痛点），涉密数字场景（金额/天数/占比）一律交给本工具算。

零依赖安全求值：ast 解析 + 白名单节点（仅 BinOp/Add/Sub/Mult/Div/Pow/USub
与常数），禁一切名字/属性/调用——非算式输入直接拒绝，无注入面。
"""
import ast
import datetime as dt
import json
import operator as _op

from .registry import tool

_OPS = {ast.Add: _op.add, ast.Sub: _op.sub, ast.Mult: _op.mul,
        ast.Div: _op.truediv, ast.Pow: _op.pow, ast.USub: _op.neg}


def _safe_eval(node):
    """递归求值：白名单节点之外一律 ValueError（拒绝）。
    Pow 先验指数（>10^4 拒绝）——先算后查会让 10**10**10 这类炸弹真的算起来
    （百亿位大整数幂吃满一核，D107 套件 C6 实锤）。"""
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        if isinstance(node.op, ast.Pow):
            exp = _safe_eval(node.right)
            if abs(exp) > 10_000:
                raise ValueError("指数过大（上限 10^4）")
            return _safe_eval(node.left) ** exp
        return _OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.operand))
    raise ValueError("非纯算式")


@tool("calc",
      desc="精确计算器：四则运算、百分比、乘方。凡是需要得出具体数字的计算"
           "（金额合计、天数差、占比、单价×数量）必须调用本工具，不要心算。"
           "表达式用纯算式（如 450*12 或 (8600-4500)/4500*100）。",
      params={"type": "object", "properties": {
          "expr": {"type": "string", "description": "纯算式（数字与 + - * / ( ) ，支持 % 结尾表百分比）"},
          "note": {"type": "string", "description": "这串算式算的是什么（可选）"}},
          "required": ["expr"]},
      label="精确计算", timeout=10)
async def calc(args: dict, ctx) -> dict:
    expr = str(args.get("expr", "")).strip()
    note = str(args.get("note", "")).strip()[:80]
    if not expr:
        return {"result": json.dumps({"error": "expr 必填"}, ensure_ascii=False)}
    is_pct = expr.endswith("%")
    body = expr[:-1].strip() if is_pct else expr
    body = body.replace("×", "*").replace("÷", "/").replace("，", "").replace(",", "")
    try:
        val = _safe_eval(ast.parse(body, mode="eval"))
        if abs(val) > 1e15:          # 防乘方炸弹（10**10**10 级会吃 CPU）
            raise ValueError("结果超出可表示范围")
        if is_pct:
            val = val / 100.0 if "%" not in body else val
        out = round(float(val), 6)
        val_str = f"{out:g}" + ("%" if is_pct else "")
    except (ValueError, SyntaxError, ZeroDivisionError, TypeError, OverflowError) as e:
        return {"result": json.dumps(
            {"error": f"算式无法计算（{type(e).__name__}: {e}）",
             "hint": "只支持数字与 + - * / ( ) 的纯算式"}, ensure_ascii=False)}
    return {"label": f"计算 {note or expr}",
            "result": json.dumps({"expr": expr, "value": val_str}, ensure_ascii=False)}


@tool("date_calc",
      desc="日期计算：两个日期相差多少天，或某日期加减 N 天后是哪天。"
           "涉及期限、倒计时、账期天数时调用。日期格式 YYYY-MM-DD。",
      params={"type": "object", "properties": {
          "date1": {"type": "string", "description": "起始日期 YYYY-MM-DD"},
          "date2": {"type": "string", "description": "结束日期（求差时给）"},
          "add_days": {"type": "integer", "description": "加减天数（求新日期时给，可为负）"}},
          "required": ["date1"]},
      label="日期计算", timeout=10)
async def date_calc(args: dict, ctx) -> dict:
    def _d(s):
        return dt.date.fromisoformat(str(s).strip()[:10])
    try:
        d1 = _d(args.get("date1"))
        if args.get("date2"):
            days = (_d(args["date2"]) - d1).days
            return {"label": f"日期差 {days} 天",
                    "result": json.dumps({"from": str(d1), "to": str(_d(args['date2'])),
                                          "days": days}, ensure_ascii=False)}
        if args.get("add_days") is not None:
            nd = d1 + dt.timedelta(days=int(args["add_days"]))
            return {"label": f"日期推算 → {nd}",
                    "result": json.dumps({"from": str(d1),
                                          "add_days": int(args["add_days"]),
                                          "result": str(nd)}, ensure_ascii=False)}
        return {"result": json.dumps({"error": "date2（求差）或 add_days（推算）必填其一"},
                                     ensure_ascii=False)}
    except ValueError as e:
        return {"result": json.dumps({"error": f"日期格式无效：{e}"}, ensure_ascii=False)}
