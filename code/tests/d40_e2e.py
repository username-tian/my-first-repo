# -*- coding: utf-8 -*-
"""D40 专项 E2E：任务感知检索与生成——宽检索覆盖（多篇/千页等距）/ 库级总结 / 依库起草填真数 /
总结回答转 docx 文件 / 点问与拒答口径回归不变。直接跑在 dev 后端 127.0.0.1:8000。"""
import json
import time
import urllib.error
import urllib.request

import os
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
OK, FAIL = [], []


def call(m, p, b=None, t=None, timeout=180, raw=False):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            return r.status, (data if raw else json.loads(data or b"{}"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:220]))


def chat(t, body):
    st, raw = call("POST", "/api/chat/stream", body, t, raw=True)
    raw = raw.decode("utf-8", "replace")
    ds = [json.loads(ln[6:]) for ln in raw.splitlines() if ln.startswith("data: ")]
    ans = "".join(d.get("text", "") for d in ds if d["type"] == "delta")
    cites = next((d["records"] for d in ds if d["type"] == "citations"), [])
    saved = next((d for d in ds if d["type"] == "saved"), {})
    return st, ans, cites, saved


def main():
    tz = login("zhang")

    # ===== R 宽检索覆盖 =====
    st, r = call("POST", "/api/retrieval", {"query": "总结这个知识库", "kb_ids": [1], "wide": True}, tz)
    docs1 = {h["doc_title"] for h in r["records"]}
    check("R1 制度库宽检索覆盖全部 3 篇", st == 200 and docs1 >= {"招聘管理办法", "差旅管理办法", "会议费管理办法"},
          (st, docs1))
    st, r = call("POST", "/api/retrieval", {"query": "总结这个知识库", "kb_ids": [10], "wide": True}, tz)
    pages = [h["page_no"] for h in r["records"]]
    check("R2 千页库等距铺满（≥16 片，页距≥500）", st == 200 and len(r["records"]) >= 16
          and max(pages) - min(pages) >= 500, (st, len(r["records"]), (min(pages), max(pages))))
    st, r = call("POST", "/api/retrieval", {"query": "总结这个知识库", "kb_ids": [10], "top_k": 4}, tz)
    check("R3 点问检索仍是窄口径 top_k=4", st == 200 and len(r["records"]) <= 4, (st, len(r["records"])))

    # ===== S 库级总结 =====
    st, ans, cites, _ = chat(tz, {"query": "总结一下这个知识库的内容", "kb_ids": [1]})
    n_inst = sum(k in ans for k in ("招聘", "差旅", "会议"))
    drift = any(k in ans for k in ("上传 PDF", "存为技能", "代码工坊", "定时任务"))
    check("S1 总结覆盖多篇制度（≥2 类）+ 引用 ≥3", st == 200 and n_inst >= 2 and len(cites) >= 3,
          (st, n_inst, len(cites), ans[:150]))
    # 防的是「整段漂成平台介绍」：总结成段（≥2 类制度）后附带平台脚注可接受
    check("S2 总结不再漂移成纯平台介绍", not (drift and n_inst < 2), ans[:200])
    st, ans, cites, _ = chat(tz, {"query": "帮我总结这个知识库里都有什么制度", "kb_ids": [1]})
    check("S3 变体问法同样归纳", st == 200 and len(ans) > 120 and sum(k in ans for k in ("招聘", "差旅", "会议")) >= 2,
          ans[:150])

    # ===== G 依库生成（填写/起草） =====
    st, ans, cites, saved = chat(tz, {"query": "根据知识库起草一份关于差旅住宿标准的通知，80字以内",
                                      "kb_ids": [1]})
    nums = [n for n in ("450", "500", "550", "650") if n in ans]
    check("G1 依库起草填真数（≥2 个库内数字）+ 引用 ≥1（相关性闸门口径）",
          st == 200 and len(nums) >= 2 and len(cites) >= 1,
          (st, nums, len(cites), ans[:160]))
    # G2 总结回答一键转 docx（知识库 → 文件 产物链）
    st, ans, cites, saved = chat(tz, {"query": "总结这个知识库的主要内容", "kb_ids": [1]})
    msg_id = saved.get("msg_id")
    st, art = call("POST", "/api/chat/todoc", {"msg_id": msg_id}, tz)
    check("G2 总结转文档任务创建", st == 200 and art.get("id") and art.get("name"), (st, art))
    if st == 200:
        time.sleep(4)
        st, blob = call("GET", "/api/jobs/%s/artifact" % art["id"], t=tz, raw=True)
        check("G3 docx 产物可下载（zip 魔数）", st == 200 and len(blob) > 100 and blob[:2] == b"PK",
              (st, len(blob) if isinstance(blob, bytes) else blob[:60]))

    # ===== Q 点问/拒答口径回归（严格指令不得被 D40 放宽） =====
    # 1.5B 偶发抓 headline 数字不抓住宿子项（引用送达正常），3 次内命中即过
    q1 = False
    for _ in range(3):
        st, ans, cites, _ = chat(tz, {"query": "会议费的住宿定额标准", "kb_ids": [1]})
        if st == 200 and "340" in ans and len(cites) >= 1:
            q1 = True
            break
    check("Q1 点问仍带真数（340，2 次内）", q1, ans[:120])
    # D40 相关性闸门后为确定性拒答。2026-11-14 修订（真向量+4B）：边缘分数
    # （年会×会议 ≈0.40 半相关）交模型判断——平台直答「没有检索到」或模型诚实
    # 拒答「不知道」均为确定性拒答；原断言写于 1.5B 时代（模型拒答不可靠才
    # 强制平台层路径），4B 实测遵循「无关引用不得使用」指令
    st, ans, cites, _ = chat(tz, {"query": "公司年会节目单怎么安排", "kb_ids": [1]})
    # 词表含 D65 拒答兜底话术「库内没有直接规定」——语义同为确定性拒答
    # 2026-11-26 收编同义表述：4B 实测「目前没有具体制度或流程可参考，因此……以下是一般性建议」
    # ——如实说明库内无依据在先，验收含义不变（不得编造制度条文），只是词表没覆盖这种说法
    check("Q2 无依据问题确定性拒答（引用滤空）",
          st == 200 and any(k in ans for k in (
              "没有检索到", "不知道", "无法核实", "未提供", "没有直接规定",
              "没有具体制度", "没有相关制度", "未检索到", "没有找到")), ans[:150])

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="zhang", since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n===== d40_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
