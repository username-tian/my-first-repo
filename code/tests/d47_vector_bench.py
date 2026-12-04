# -*- coding: utf-8 -*-
"""D47c 真向量 vs 伪向量 严谨对照基准（回答「真向量和模拟向量有什么区别」的实测版）。

方法：同一份制度文档入两个库（A=伪向量 2048 维哈希词袋；B=真向量 llama.cpp embeddings
1536 维），探针集三类：原词（字面命中）、同义改写（语义泛化——真向量理论上限）、
无关陷阱（应低分/不命中）。各测 Recall@5 / MRR，逐探针打印，末尾对比结论。

陷阱类不进 MRR（无关问无正确答案），只记录两库是否错误给出高分命中。
直接跑在 dev 后端 127.0.0.1:8000（需 llama-server 8081 在线，否则只测伪向量库）。"""
import os
import json
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）

# 每条事实一个关键词标记（判命中用）；文档刻意写成「条款体」——伪向量的主场
FACTS = [
    ("差旅住宿", "员工出差住宿一线城市每晚不超过450元，其他城市每晚不超过350元，凭发票实报实销。"),
    ("会议费", "各类会议费人均定额550元每天，超支需事前审批并说明理由。"),
    ("交通补贴", "员工因公市内出行交通补贴按每公里0.8元计算，自驾出差汽油费凭票报销。"),
    ("业务招待", "业务招待工作餐人均不超过150元，不得安排高档消费场所。"),
    ("加班交通", "晚上九点以后加班下班打车回家，网约车费全额报销。"),
    ("通讯补贴", "每人每月通讯补贴100元，随当月工资统一发放。"),
    ("培训经费", "员工年度外部培训经费上限3000元每人，需部门负责人批准。"),
    ("办公设备", "笔记本电脑配置标准为每台不超过6500元，使用年限不少于四年。"),
]
DOC_TITLE = "差旅与费用管理制度（对照测试版）"
DOC = "公司差旅与费用管理制度（对照测试版）。" + "".join(f"第{['一','二','三','四','五','六','七','八'][i]}条 {t}：{c}" for i, (t, c) in enumerate(FACTS))

# 探针：原词（伪向量主场）
PROBES_LITERAL = [
    ("差旅住宿标准是多少", "差旅住宿"),
    ("会议费人均定额多少", "会议费"),
    ("通讯补贴每月多少钱", "通讯补贴"),
    ("办公电脑配置上限", "办公设备"),
]
# 探针：同义改写（真向量理论上限——问法与条文用词不同）
PROBES_PARA = [
    ("出差住酒店能报销多少", "差旅住宿"),
    ("办一场会的开销上限", "会议费"),
    ("自己开车公务加油怎么算", "交通补贴"),
    ("招待客人吃饭的标准", "业务招待"),
    ("加班晚了打车回去能报吗", "加班交通"),
    ("手机话费公司给报吗", "通讯补贴"),
    ("出去上课学习的钱有上限吗", "培训经费"),
    ("买笔记本电脑最多能花多少", "办公设备"),
]
# 陷阱：与制度无关（好系统应低分/无命中）
PROBES_TRAP = [
    "明天天气怎么样",
    "公司年会节目单怎么安排",
]
# 硬改写：问法与目标条款**零共享二元组**（通信≠通讯、房费≠住宿、宴请≠招待、进修≠培训）
# ——伪向量在此类问法下理论失效；真向量若语义建模成立才可能命中
PROBES_HARD = [
    ("通信开销的补助标准", "通讯补贴"),
    ("到外地办事过夜的房费限额", "差旅住宿"),
    ("宴请合作方的用餐花销上限", "业务招待"),
    ("进修花费最多能给多少", "培训经费"),
]


def call(m, p, b=None, t=None, timeout=60):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    with urllib.request.urlopen(req, d, timeout=timeout) as r:
        return r.status, json.loads(r.read() or b"{}")


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, r
    return r["token"]


def kb_query(tok, kid, q):
    st, r = call("POST", f"/api/kb/spaces/{kid}/test", {"query": q, "top_k": 5}, t=tok)
    return [x["content"] for x in r.get("records", [])]


def rank_of(hits, key):
    """正确 chunk 在命中列表的名次（1 起）；未命中 0"""
    for i, h in enumerate(hits, 1):
        if key in h:
            return i
    return 0


def mrr(hits, key):
    r = rank_of(hits, key)
    return 1.0 / r if r else 0.0


def main():
    tok = login("zhang")
    emb_up = True
    try:
        rq = urllib.request.Request("http://127.0.0.1:8081/v1/embeddings",
                                    data=json.dumps({"model": "x", "input": ["probe"]}).encode(),
                                    headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(rq, timeout=8) as r2:
            emb_up = "data" in json.load(r2)
    except Exception:
        emb_up = False
    print(f"embedding 端点在线：{emb_up}（离线则 B 库检索为空——宁缺毋错口径）\n")

    _, ra = call("POST", "/api/kb/spaces", {"name": "基准A·伪向量", "embed_model": ""}, t=tok)
    _, rb = call("POST", "/api/kb/spaces", {"name": "基准B·真向量", "embed_model": "qwen2.5-1.5b-emb"}, t=tok)
    ka, kb_ = ra["id"], rb["id"]
    for kid in (ka, kb_):
        call("POST", "/api/kb/documents", {"kb_id": kid, "kind": "doc", "title": DOC_TITLE, "content": DOC}, t=tok)

    def bench(name, kid):
        lit_r, par_r = [], []
        print(f"—— {name} ——")
        print(f"{'类别':<6}{'探针':<18}{'名次':<6}{'Recall@5'}")
        for q, key in PROBES_LITERAL:
            hits = kb_query(tok, kid, q)
            r = rank_of(hits, key)
            lit_r.append((r > 0, mrr(hits, key)))
            print(f"原词   {q:<18}{r:<6}{'√' if r else '×'}")
        for q, key in PROBES_PARA:
            hits = kb_query(tok, kid, q)
            r = rank_of(hits, key)
            par_r.append((r > 0, mrr(hits, key)))
            print(f"同义   {q:<18}{r:<6}{'√' if r else '×'}")
        hard_r = []
        for q, key in PROBES_HARD:
            hits = kb_query(tok, kid, q)
            r = rank_of(hits, key)
            hard_r.append((r > 0, mrr(hits, key)))
            print(f"硬改写 {q:<18}{r:<6}{'√' if r else '×'}")
        trap_hit = 0
        for q in PROBES_TRAP:
            hits = kb_query(tok, kid, q)
            if hits:
                trap_hit += 1
                print(f"陷阱   {q:<18}{'命中 ' + str(len(hits)) + ' 条（注意核对相关性）'}")
            else:
                print(f"陷阱   {q:<18}{'无命中（正确）'}")
        def agg(rs):
            return (sum(1 for h, _ in rs) / len(rs), sum(m for _, m in rs) / len(rs))
        lr, lm = agg(lit_r)
        pr, pm = agg(par_r)
        hr, hm = agg(hard_r)
        print(f"小计：原词 R@5={lr:.2f} MRR={lm:.2f} | 同义 R@5={pr:.2f} MRR={pm:.2f} | "
              f"硬改写 R@5={hr:.2f} MRR={hm:.2f} | 陷阱误命中 {trap_hit}/2\n")
        return {"lit_r": lr, "lit_m": lm, "par_r": pr, "par_m": pm,
                "hard_r": hr, "hard_m": hm, "trap": trap_hit}

    a = bench("A 库 · 伪向量（2048 维字符二元哈希词袋）", ka)
    if emb_up:
        b = bench("B 库 · 真向量（llama.cpp /v1/embeddings 1536 维）", kb_)
    else:
        b = None

    print("==== 对比结论 ====")
    print(f"{'指标':<22}{'伪向量':<10}{'真向量'}")
    print(f"{'原词 Recall@5':<22}{a['lit_r']:<10.2f}{('%.2f' % b['lit_r']) if b else '—'}")
    print(f"{'原词 MRR':<22}{a['lit_m']:<10.2f}{('%.2f' % b['lit_m']) if b else '—'}")
    print(f"{'同义改写 Recall@5':<18}{a['par_r']:<10.2f}{('%.2f' % b['par_r']) if b else '—'}")
    print(f"{'同义改写 MRR':<21}{a['par_m']:<10.2f}{('%.2f' % b['par_m']) if b else '—'}")
    print(f"{'硬改写 Recall@5':<19}{a['hard_r']:<10.2f}{('%.2f' % b['hard_r']) if b else '—'}")
    print(f"{'硬改写 MRR':<22}{a['hard_m']:<10.2f}{('%.2f' % b['hard_m']) if b else '—'}")
    print(f"{'陷阱误命中':<21}{a['trap']:<10}{(str(b['trap']) if b else '—')}")

    for kid in (ka, kb_):
        call("DELETE", f"/api/kb/spaces/{kid}", t=tok)


if __name__ == "__main__":
    main()
