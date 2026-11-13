"""NL2SQL 白名单模板：对话「数据问答」场景在 chat.py 内实查。

数据看板页与 /stats/overview 聚合端点已下线；本模块只保留模板数据供 chat.py 使用。
"""

# ---------- 数据问答（NL2SQL 白名单模板，真实查库）----------
NL_TEMPLATES = [
    (["完成率", "完成情况", "完成多少"],
     "SELECT model AS 型号, COUNT(*) AS 计划数, "
     "SUM(CASE WHEN status='完成' THEN 1 ELSE 0 END) AS 完成数 "
     "FROM trials GROUP BY model",
     "各型号试验计划数与完成数"),
    (["进行中", "未完成", "还在做"],
     "SELECT id, model AS 型号, plan_date AS 计划日期, status AS 状态 "
     "FROM trials WHERE status='进行中'",
     "进行中的试验"),
    (["A 型", "A型"],
     "SELECT id, plan_date AS 计划日期, status AS 状态 FROM trials "
     "WHERE model='A 型'", "A 型试验明细"),
    (["B 型", "B型"],
     "SELECT id, plan_date AS 计划日期, status AS 状态 FROM trials "
     "WHERE model='B 型'", "B 型试验明细"),
    (["C 型", "C型"],
     "SELECT id, plan_date AS 计划日期, status AS 状态 FROM trials "
     "WHERE model='C 型'", "C 型试验明细"),
]
