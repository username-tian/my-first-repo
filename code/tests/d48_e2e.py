# -*- coding: utf-8 -*-
"""D48 专项 E2E：对话指令按场景分级——未选知识库=自由对话放开（能写的直接写），
选库点问=严格防幻觉口径原样不动。复现口径：用户未选库起草通知被「引用为空→不知道」
自我捆死（glm-5.3 思考段实录），根因是兜底指令把自由对话也套上「仅依据引用」。"""
import os
import json
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
OK, FAIL = [], []


def call(m, p, b=None, t=None, timeout=180):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, str(e)


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:200]))


def chat(tok, q, kb_ids, timeout=180):
    """跑完整轮 SSE，拼回答正文"""
    req = urllib.request.Request(BASE + "/api/chat/stream", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + tok)
    body = json.dumps({"query": q, "kb_ids": kb_ids,
                       "model": os.environ.get("MODEL", "qwen3-4b")}).encode()   # 钉 4B（注册表已标 strong，F3 按强档口径断言）
    ans = ""
    with urllib.request.urlopen(req, body, timeout=timeout) as r:
        for line in r.read().decode().splitlines():
            if line.startswith("data: ") and '"delta"' in line:
                try:
                    ans += json.loads(line[6:])["text"]
                except Exception:
                    pass
    return ans


def main():
    st, r = call("POST", "/api/auth/login",
                 {"username": "zhang", "password": creds.seed_pwd("zhang")})
    tok = json.loads(r)["token"]

    # F1 未选库自由起草（用户原题）：应直接产出，不拒答
    ans = chat(tok, "起草一份关于加强四季度安全生产工作的通知", [])
    check("F1 未选库自由起草直接产出（≥80 字且非拒答）",
          len(ans.strip()) >= 80 and not ans.startswith("知识库中没有检索到")
          and not ans.strip().startswith("不知道"), ans[:100].replace("\n", " "))

    # F2 未选库常识问答：正常作答（不再被「仅依据引用」捆死）
    ans2 = chat(tok, "一句话说明什么是知识库管理系统", [])
    check("F2 未选库常识问答正常作答", len(ans2.strip()) >= 10
          and not ans2.strip().startswith("不知道"), ans2[:80].replace("\n", " "))

    # F3 选库点问无关问题：防幻觉红线不动——声明库内无依据 + 不编造天气。
    # 断言修订（D144 后，同 d42 F13 的 D105 模式）：注册表 qwen3-4b 已标 strong（D106 全平台双档 agent），
    # D66 强档豁免平台罐头拒答，回答从固定开头「知识库中没有检索到」变为模型自行措辞
    # （12-02 实测「我无法提供明天天气情况…知识库中不包含天气信息」）。验收含义不降级：
    # 仍须声明知识库无此信息，且不得给出任何具体天气 / 温度。
    st, sp = call("GET", "/api/kb/spaces", t=tok)
    kbs = json.loads(sp)
    kid = next((k["id"] for k in kbs if k.get("mine") or k.get("writable")), kbs[0]["id"] if kbs else None)
    if kid:
        ans3 = chat(tok, "明天天气怎么样", [kid])
        _declines3 = any(k in ans3 for k in ("知识库中没有检索到", "没有检索到", "未找到", "无法找到", "不包含",
                                             "不涵盖", "未涉及", "不涉及", "无法提供", "无法依据", "没有直接相关",
                                             "没有相关信息", "无法回答"))
        _no_fab3 = not any(k in ans3 for k in ("℃", "气温", "多云", "晴转", "小雨", "大雨", "降水概率", "风力"))
        check("F3 选库无关问：声明库内无依据、不编造天气（强档口径）",
              _declines3 and _no_fab3, ans3[:100].replace("\n", " "))
    else:
        check("F3 跳过（无可见库）", True)

    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("convs", owner="zhang", since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    print(f"\n==== D48: {len(OK)} 通过, {len(FAIL)} 失败 ====")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
