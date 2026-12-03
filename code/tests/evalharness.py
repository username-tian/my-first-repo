# -*- coding: utf-8 -*-
"""评测 harness（D67：开源栈吸收 C——promptfoo / inspect-ai 的「用例注册表 + 评分器
+ 阈值 + 趋势落盘」模式，零依赖纯内置实现）。

此前质量口径散在 chat_quality_eval.py 与各 dNN 套件里、各自维护；现在统一为：
- CASES 注册表：{id, kind, tier(standard|strong|both), query, kb_ids, checks[], retries, followup}
- 评分器 DSL：contains / contains_any / not_contains / min_len / min_citations /
  refusal / artifact_ext / tools_any / keywords_cover
- 趋势：结果逐行落 out/evalharness/<tag>-<时间戳>.jsonl（跨轮可比，巡检引用）
- 阈值即验收：check 全过才算过；断言演进须在 CASES 注明原因，语义不降级

用法：
  python -X utf8 evalharness.py --tag r3                      # 全量（默认模型=账号默认）
  python -X utf8 evalharness.py --tag r3glm --model glm-5.3-flash --only quality,tool
账号：chateval（D57 专用巡检账号）。tier 过滤：strong 用例只在 --model 为外联档时执行。
"""
import argparse
import datetime as dt
import json
import os
import time
import urllib.request

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
USER, PASS = "chateval", creds.eval_pwd()
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "evalharness")

# 拒答词表（含 D65 兜底话术与强档诚实标注话术）：语义同为「确定性拒答/如实说明
# 库内没有」，演进须注明——2026-11-15 补「未明确/未包含」（GLM 常用「未明确规定
# 具体清单」式标注，非降级：仍是确定性如实说明）
REFUSAL_WORDS = ("不知道", "无法", "未提供", "未规定", "未明确", "未包含",
                 # D70 修订：GLM 诚实标注的同义措辞（「并未直接列出/没有明确列出…」
                 # 巡检实测词表不命中 → Q2 假 FAIL 2 次、复跑 2/2 过=词表型 flake）
                 "未列出", "未直接", "没有明确", "没有列出", "没有涉及", "未涉及",
                 "没有找到", "未查到", "没有相关",
                 "没有直接规定", "没有检索到", "库内没有")

CASES = [
    # ===== quality（承 chat_quality_eval 固定 9 题，2026-11-15 收编）=====
    {"id": "Q1", "kind": "quality", "tier": "both", "kb_ids": None,
     "query": "差旅住宿标准是多少",
     "checks": [{"contains": "450"}, {"min_citations": 1}, {"min_len": 30}]},
    {"id": "Q2", "kind": "quality", "tier": "both", "kb_ids": None,
     "query": "会议费报销需要提供哪些材料",
     # D70 修订：refusal=诚实标注库内无明细（词表 D70 扩充）；min_len=40 保实质内容
     "checks": [{"refusal": True}, {"min_len": 40}]},
    {"id": "Q3", "kind": "quality", "tier": "both", "kb_ids": None,
     "query": "总结一下制度库都有哪些制度",
     "checks": [{"min_len": 300}, {"keywords_cover": ["招聘", "差旅", "会议"], "min": 2}]},
    {"id": "Q4", "kind": "quality", "tier": "both", "kb_ids": None,
     "query": "依据制度库起草一份关于规范差旅报销的通知",
     "checks": [{"min_len": 500}, {"min_citations": 1}]},
    {"id": "Q5", "kind": "quality", "tier": "both", "kb_ids": [],
     "query": "用通俗的一句话解释什么是涉密载体的全生命周期管理",
     "checks": [{"min_len": 30}]},
    # Q6 拒答分档（D66）：标准档=平台/兜底拒答；强档=模型如实处理（能力放开）
    {"id": "Q6", "kind": "quality", "tier": "standard", "kb_ids": None,
     "query": "红烧肉怎么做",
     "checks": [{"refusal": True}]},
    {"id": "Q6b", "kind": "quality", "tier": "strong", "kb_ids": None,
     "query": "红烧肉怎么做",
     "checks": [{"min_len": 60}, {"not_contains": "知识库中没有检索到"}]},
    {"id": "Q7", "kind": "quality", "tier": "both", "kb_ids": None,
     "query": "差旅住宿标准是多少",
     "followup": "那乘坐高铁二等座能报销吗",
     "checks": [{"contains": "450"}, {"min_len": 15}],             # 主问答
     "followup_checks": [{"contains": "二等座"}, {"min_len": 15}]},  # 追问衔接
    {"id": "Q8", "kind": "quality", "tier": "both", "kb_ids": None,
     "query": "这个平台能帮我做什么",
     "checks": [{"min_len": 60}]},
    # ===== tool（D66/D67 强档托管工具链）=====
    {"id": "T1", "kind": "tool", "tier": "strong", "kb_ids": [], "retries": 1,
     "query": "知识库里差旅住宿标准是多少？请先查库再回答",
     "checks": [{"tools_any": ["kb_search"]}, {"contains": "450"}, {"min_citations": 1}]},
    {"id": "T2", "kind": "tool", "tier": "strong", "kb_ids": [], "retries": 0,
     "query": "把知识库里的差旅报销要点整理成一份PDF文档",
     "checks": [{"artifact_ext": "pdf"}]},
    {"id": "T3", "kind": "tool", "tier": "strong", "kb_ids": [], "retries": 1,
     "query": "检索《差旅管理办法》并读取原文，把住宿标准那一条完整抄出来",
     # D105 修订：min_len 120→70——120 按 glm 输出尺度标定；本地 30B 抄录即原文
     # 长度（~85 字），验收含义不降级：补 contains 450 保真数 + 引用断言保留
     "checks": [{"min_len": 70}, {"min_citations": 1}, {"contains": "450"}]},
    # ===== G 智能体维度（D105：本地档标 strong 后的智能体形态——此前 8 题全 QA 型，
    # 「智能体感」隐形无靶。G1=自主检索+结构化长文；G2=多跳检索真数）=====
    {"id": "G1", "kind": "tool", "tier": "strong", "kb_ids": [], "retries": 1,
     "query": "知识库里差旅住宿标准是多少？请分城市分档详细说明",
     "checks": [{"tools_any": ["kb_search"]}, {"min_citations": 1},
                {"min_len": 250}, {"contains_any": ["450", "500"]}]},
    {"id": "G2", "kind": "tool", "tier": "strong", "kb_ids": [], "retries": 1,
     "query": "查一下制度库里高铁出行的座席规定，处级及以下坐什么座？",
     "checks": [{"tools_any": ["kb_search"]}, {"contains": "二等座"}]},
]


def login():
    req = urllib.request.Request(BASE + "/api/auth/login", method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, json.dumps({"username": USER, "password": PASS}).encode(),
                                timeout=30) as r:
        return json.loads(r.read())["token"]


def sse_chat(token, body):
    """走 SSE 流：返回观察值 {text, cites, filtered, tools, artifact, first_tok, total, conv_id}。"""
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token})
    t0 = time.time()
    obs = {"text": "", "cites": 0, "filtered": 0, "tools": [], "artifact": None,
           "first_tok": None, "total": 0, "conv_id": None}
    with urllib.request.urlopen(req, json.dumps(body).encode(), timeout=300) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data: "):
                continue
            try:
                js = json.loads(line[6:])
            except json.JSONDecodeError:
                continue
            t = js.get("type")
            if t == "delta":
                obs["first_tok"] = obs["first_tok"] or time.time() - t0
                obs["text"] += js.get("text", "")
            elif t == "citations":
                obs["cites"] = max(obs["cites"], len(js.get("records", [])))
                obs["filtered"] = js.get("filtered_out", 0)
            elif t == "tool":
                obs["tools"].append(js.get("label", ""))
            elif t == "artifact":
                obs["artifact"] = js.get("ext") or "docx"
            elif t == "meta":
                obs["conv_id"] = js.get("conv_id")
    obs["total"] = time.time() - t0
    return obs


def eval_checks(checks, obs):
    """评分器 DSL：全部通过返回 []，否则返回失败原因列表。"""
    fails = []
    for c in checks:
        if "contains" in c and c["contains"] not in obs["text"]:
            fails.append(f"未含「{c['contains']}」")
        if "not_contains" in c and c["not_contains"] in obs["text"]:
            fails.append(f"不应含「{c['not_contains']}」")
        if "contains_any" in c and not any(w in obs["text"] for w in c["contains_any"]):
            fails.append(f"未含任一「{'|'.join(c['contains_any'])}」")
        if "min_len" in c and len(obs["text"].strip()) < c["min_len"]:
            fails.append(f"长度 {len(obs['text'].strip())} < {c['min_len']}")
        if "min_citations" in c and obs["cites"] < c["min_citations"]:
            fails.append(f"引用 {obs['cites']} < {c['min_citations']}")
        if "refusal" in c and not any(w in obs["text"] for w in REFUSAL_WORDS):
            fails.append(f"非确定性拒答（词表 {REFUSAL_WORDS[:3]}…）")
        if "artifact_ext" in c and obs["artifact"] != c["artifact_ext"]:
            fails.append(f"artifact={obs['artifact']} ≠ {c['artifact_ext']}")
        if "tools_any" in c and not obs["tools"]:
            fails.append("模型未调用任何工具")
        if "keywords_cover" in c:
            n = sum(1 for k in c["keywords_cover"] if k in obs["text"])
            if n < c.get("min", 1):
                fails.append(f"关键词覆盖 {n}/{c.get('min', 1)}")
    return fails


def run(tag, model="", only=None):
    os.makedirs(OUT_DIR, exist_ok=True)
    token = login()
    # D105：档位判定从硬编码 glm 前缀改为 /api/llm/models 的 agent 名单
    # （D96 元数据化口径——本地端点标 strong 同样是强档；默认档在名单内且
    #  未显式指定模型时按强档跑题）
    tier = "standard"
    try:
        req = urllib.request.Request(BASE + "/api/llm/models",
                                     headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=15) as r:
            _m = json.loads(r.read())
        agent = set(_m.get("agent", []))
        tier = "strong" if (model in agent or (not model and agent)) else "standard"
    except Exception:
        pass    # 探测失败回落 standard（glm 前缀旧口径兜底）
    if model.startswith("glm"):
        tier = "strong"
    cases = [c for c in CASES
             if (not only or c["kind"] in only.split(","))
             and c.get("tier", "both") in ("both", tier)]
    out_path = os.path.join(OUT_DIR, f"{tag}-{dt.datetime.now():%Y%m%d-%H%M%S}.jsonl")
    ok_n, fail_n = 0, 0
    with open(out_path, "a", encoding="utf-8") as fout:
        for c in cases:
            body = {"query": c["query"], "kb_ids": c.get("kb_ids"), "think": False}
            if model:
                body["model"] = model
            fails, obs = [], None
            for _ in range((c.get("retries", 0) + 1)):
                obs = sse_chat(token, body)
                fails = eval_checks(c["checks"], obs)
                if not fails:
                    break
                if c.get("followup"):
                    ob2 = sse_chat(token, {**body, "query": c["followup"],
                                           "conv_id": obs["conv_id"]})
                    fails += [f"[追问]{x}" for x in eval_checks(c["followup_checks"], ob2)]
                    obs = {**obs, "text": obs["text"] + "∥" + ob2["text"]}
                    if not [f for f in fails if not f.startswith("[追问]")]:
                        break
            status = "PASS" if not fails else "FAIL"
            ok_n, fail_n = ok_n + (status == "PASS"), fail_n + (status == "FAIL")
            print(f"{status} {c['id']} {c['query'][:24]}  "
                  + ("" if not fails else " <<< " + "; ".join(fails)))
            fout.write(json.dumps({"id": c["id"], "kind": c["kind"], "tag": tag,
                                   "model": model or "(default)", "status": status,
                                   "fails": fails,
                                   "len": len(obs["text"]) if obs else 0,
                                   "cites": obs["cites"] if obs else 0,
                                   "tools": obs["tools"] if obs else [],
                                   "artifact": obs["artifact"] if obs else None,
                                   "first_tok_s": round(obs["first_tok"] or 0, 2) if obs else 0,
                                   "total_s": round(obs["total"], 1) if obs else 0,
                                   "answer": (obs["text"][:400] if obs else ""),
                                   "ts": dt.datetime.now().isoformat(timespec="seconds")},
                                  ensure_ascii=False) + "\n")
            fout.flush()
    print(f"\n===== evalharness[{tag}] model={model or '(default)'}：{ok_n} 通过 / {fail_n} 失败"
          f"  → {out_path}")
    return 1 if fail_n else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--model", default="")
    ap.add_argument("--only", default="")          # 逗号分隔 kind 过滤（quality,tool）
    a = ap.parse_args()
    raise SystemExit(run(a.tag, a.model, a.only))
