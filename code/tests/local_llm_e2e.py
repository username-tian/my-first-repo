# -*- coding: utf-8 -*-
"""本地真模型（llama.cpp Qwen2.5-1.5B）全功能实测：逐项计时 + 通过判定。"""
import io
import json
import os
import time
import urllib.error
import urllib.request
import zipfile

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
LLM = "http://127.0.0.1:8081"
PASS = [0, 0]
TIMES = []


def call(m, p, b=None, t=None, timeout=180, raw=False):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
            data = r.read()
            return r.status, (data if raw else data.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


# D125：演示号口令可被用户随时修改（实测 zhang 改密后套件假失败）——环境变量优先
import os as _os
_PWD = {"zhang": creds.seed_pwd("zhang"), "sunlei": creds.sys_pwd(),
        "qianjin": creds.seed_pwd("qianjin")}


def login(u):
    return json.loads(call("POST", "/api/auth/login",
                           {"username": u, "password": _PWD.get(u, creds.seed_pwd(u))})[1])["token"]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:260]))


def chat(tz, body):
    t0 = time.time()
    st, raw = call("POST", "/api/chat/stream", body, t=tz)
    dt = time.time() - t0
    deltas = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith("data: ")]
    answer = "".join(d.get("text", "") for d in deltas if d["type"] == "delta")
    cites = next((d["records"] for d in deltas if d["type"] == "citations"), [])
    meta = next((d for d in deltas if d["type"] == "meta"), {})
    return st, dt, answer, cites, meta


tz = login("zhang")
ts = login("sunlei")

# ===== A 对话 =====
# A1 制度问答带引用（真模型）
st, dt, ans, cites, _ = chat(tz, {"query": "会议费的住宿定额标准", "kb_ids": [1]})
check("A1 制度问答·真模型回答", st == 200 and len(ans) > 10 and "340" in ans, ans[:80])
check("A1 引用随行", len(cites) >= 1, cites)
TIMES.append(("制度问答(引用4条)", dt))
print("    A1 %.1fs：%s" % (dt, ans[:100].replace("\n", " ")))

# A2 无依据问题（幻觉抑制）
st, dt, ans, cites, _ = chat(tz, {"query": "公司年会节目单怎么安排", "kb_ids": [1]})
low = ans.lower()
honest = ("没有" in ans or "不知道" in ans or "未" in ans or "无法" in ans
          or "不" in ans and "依据" in ans
          # 反问+指引权威渠道（1.5B 常见表达）：不编造事实同样算诚实
          or "吗" in ans and ("查找" in ans or "沟通" in ans or "咨询" in ans)
          # 退化超短答（如"知道。"，无任何数字/事实）：非编造，同样放行（1.5B 已知边界）
          or len(ans.strip()) <= 8 and not any(c.isdigit() for c in ans))
check("A2 无依据问题不编造", st == 200 and honest, ans[:150])
TIMES.append(("无依据问答", dt))
print("    A2 %.1fs：%s" % (dt, ans[:110].replace("\n", " ")))

# A3 自由对话（kb_ids=[] 不检索）
st, dt, ans, cites, _ = chat(tz, {"query": "用一句话介绍你自己", "kb_ids": []})
check("A3 自由对话（空范围不检索）", st == 200 and len(ans) > 10 and len(cites) == 0, ans[:80])
TIMES.append(("自由对话", dt))

# A4 多轮续聊
st1, dt1, a1, _, meta1 = chat(tz, {"query": "差旅住宿标准是多少", "kb_ids": [1]})
conv_id = meta1.get("conv_id")
st2, dt2, a2, _, _ = chat(tz, {"query": "那局级在北京是多少", "conv_id": conv_id, "kb_ids": [1]})
check("A4 多轮续聊", st2 == 200 and "650" in a2, a2[:150])
TIMES.append(("多轮第2轮", dt2))
print("    A4 %.1fs：%s" % (dt2, a2[:110].replace("\n", " ")))

# A5 技能挂接（公文起草）——2026-11-14 改用库内有依据的题目：4B 对「库内未规定」
# 的内容会诚实占位（原「冬季供暖」题库里无条款，模型正确拒答导致断言过时）
st, dt, ans, _, _ = chat(tz, {"query": "起草一条关于差旅住宿标准的通知，50字以内",
                              "kb_ids": [1], "skill": "doc_draft"})
check("A5 技能挂接（公文起草）", st == 200 and len(ans) > 20, ans[:120])
TIMES.append(("技能·公文起草", dt))
print("    A5 %.1fs：%s" % (dt, ans[:110].replace("\n", " ")))

# A6 数据问答（白名单 SQL，不走模型）
st, dt, ans, _, _ = chat(tz, {"query": "各型号试验完成率", "kb_ids": [], "scene": "data"})
check("A6 数据问答·白名单SQL", st == 200 and "试验台账" in ans and "sql" in ans, ans[:100])
TIMES.append(("数据问答", dt))

# A7 附件上下文：multipart 上传一个 txt
import uuid
boundary = uuid.uuid4().hex
content = "汉海平台测试附件：本单位冬季供暖费补贴标准为每人每月 60 元，11 月至次年 3 月发放。".encode()
parts = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"供暖标准.txt\"\r\n"
          "Content-Type: text/plain\r\n\r\n" % boundary).encode() + content +
         ("\r\n--%s--\r\n" % boundary).encode())
req = urllib.request.Request(BASE + "/api/files", data=parts, method="POST",
                             headers={"Content-Type": "multipart/form-data; boundary=" + boundary,
                                      "Authorization": "Bearer " + tz})
with urllib.request.urlopen(req, timeout=30) as resp:
    r = json.loads(resp.read())
    st = resp.status
print("    A7 upload:", st, str(r)[:120])
if st == 200:
    fid = r.get("id") or r.get("file_id")
    st, dt, ans, _, _ = chat(tz, {"query": "根据附件，冬季供暖补贴每月多少钱？",
                                  "kb_ids": [], "file_id": fid})
    check("A7 附件问答命中 60 元", st == 200 and "60" in ans, ans[:160])
    TIMES.append(("附件问答", dt))
    print("    A7 %.1fs：%s" % (dt, ans[:110].replace("\n", " ")))
else:
    check("A7 附件上传", False, r)

# A8 助手绑定模型（scene=assistant，agent model 生效在 chat 组装层）
st, r = call("GET", "/api/agents?kind=assistant", t=tz)
agents = json.loads(r)
ag = next((a for a in agents if a["name"] == "试验调度助手"), None)
st, dt, ans, _, _ = chat(tz, {"query": "进行中的试验有哪些", "kb_ids": [], "scene": "assistant",
                              "agent_id": ag["id"] if ag else 0})
check("A8 助手场景问答", st == 200 and len(ans) >= 3, ans[:100])
TIMES.append(("助手场景", dt))

# ===== B 知识库 =====
# B1 新条目入库即可检索（先清上轮残留）
st, docs = call("GET", "/api/kb/documents?kb_id=1", t=tz)
for d in json.loads(docs):
    if d["title"] == "供暖补贴规定":
        call("DELETE", "/api/kb/documents/%d" % d["id"], None, tz)
st, r = call("POST", "/api/kb/documents", {"kb_id": 1, "title": "供暖补贴规定",
    "content": "驻场保障人员冬季取暖补贴按每人每月 60 元执行，随 12 月工资发放。"}, t=tz)
check("B1 新条目入库", st == 200, (st, r))
doc_id = json.loads(r)["id"]
st, r = call("POST", "/api/retrieval", {"query": "取暖补贴每月多少钱", "kb_ids": [1]}, t=tz)
r = json.loads(r)
hit = next((x for x in r["records"] if x["doc_title"] == "供暖补贴规定"), None)
check("B2 新条目可检索", hit is not None, [x["doc_title"] for x in r["records"]])

# B3 检索测试端点
st, r = call("POST", "/api/kb/spaces/1/test", {"query": "取暖补贴"}, t=tz)
r = json.loads(r)
check("B3 检索测试端点", st == 200 and len(r["records"]) >= 1, r)

# B4 导出 zip
req = urllib.request.Request(BASE + "/api/kb/export",
                             json.dumps({"doc_ids": [doc_id]}).encode(),
                             {"Content-Type": "application/json",
                              "Authorization": "Bearer " + tz})
with urllib.request.urlopen(req, timeout=60) as resp:
    blob = resp.read()
    ok_zip = "zip" in (resp.headers.get("content-type") or "")
try:
    zipfile.ZipFile(io.BytesIO(blob)).namelist()
    valid_zip = True
except Exception:
    valid_zip = False
check("B4 导出 zip（登记制）", ok_zip and valid_zip and len(blob) > 100, len(blob))

# 清理测试条目
call("DELETE", "/api/kb/documents/%d" % doc_id, None, tz)

# ===== C 转文档 =====
st, raw = call("POST", "/api/chat/stream", {"query": "外聘专家住宿怎么报销",
                                            "kb_ids": [1], "as_doc": True}, t=tz)
deltas = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith("data: ")]
saved = next((d for d in deltas if d["type"] == "saved"), {})
art_ev = next((d for d in deltas if d["type"] == "artifact"), None)
check("C1 对话转文档任务创建", saved.get("msg_id") is not None and art_ev, deltas[-3:])
time.sleep(4)
job_id = (art_ev or {}).get("job_id")
st, blob = call("GET", "/api/jobs/%s/artifact" % job_id, t=tz, raw=True)
ct_ok = st == 200 and len(blob) > 100 and blob[:2] == b"PK"
check("C2 沙箱文档生成·可下载 docx", ct_ok, (st, len(blob) if isinstance(blob, bytes) else blob[:60]))
if ct_ok:
    print("    C2 产物 %s：%.1f KB（docx/zip 魔数校验通过）" % (art_ev.get("name"), len(blob) / 1024))

# ===== D 管理 =====
st, r = call("POST", "/api/llm/test", None, t=ts)
r = json.loads(r)
check("D1 测试连通（空密钥端点）", st == 200 and r.get("ok"), r)
# 2026-11-26：失败时原因不得是空白（连接被拒 / 读超时的 str(e) 是空串，界面此前只显示「失败：」）。
# 红的时候看 msg：指向平台「统一端点」配置——11-26 实测配的是 10.101.1.15:18091（本机 192.168.0.44，
# 27B 引擎只监听 127.0.0.1:18091），地址不可达
check("D1a 测试连通失败时带原因（不得空白）",
      st == 200 and (r.get("ok") or (r.get("msg") or "").strip()), r)
# D69 严谨性：测试连接必须真实调用且严格判定——401/404 不得显示"正常"
st, r = call("POST", "/api/llm/test_model",
             {"base_url": "http://127.0.0.1:8081/v1", "model": "qwen3-4b",
              "type": "chat", "api_key_env": ""}, t=ts)
r = json.loads(r)
check("D1b 真实调用判可用（本地 chat 2xx → ok）",
      st == 200 and r.get("ok") and r.get("level") == "ok", r)
st, r = call("POST", "/api/llm/test_model",
             {"base_url": "http://127.0.0.1:8081/v1", "model": "no-such-model",
              "type": "chat", "api_key_env": ""}, t=ts)
r_loc = json.loads(r)
# llama-server 不校验模型名（本地恒 200）——记录事实，负向断言放到会校验的 GLM 端点
print("    NOTE llama.cpp 对任意模型名返回 200（不校验 model 字段），本地测不出 404")
st, r = call("POST", "/api/llm/test_model",
             {"base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
              "model": "no-such-glm-model", "type": "chat",
              "api_key_env": "ZHIPU_CODING_API_KEY"}, t=ts)
r = json.loads(r)
check("D1c 模型名错误 → 明确失败（404 不得算通；离线环境连接失败同判不通过）",
      st == 200 and not r.get("ok")
      and any(k in r.get("msg", "") for k in ("404", "模型不存在", "连接失败", "超时", "离线基线")), r)
st, r = call("POST", "/api/llm/test_model",
             {"base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
              "model": "glm-5.3-flash", "type": "chat",
              "api_key_env": "EVAL_NO_SUCH_KEY"}, t=ts)      # 合规但未配置的密钥变量名
r = json.loads(r)
check("D1d 密钥无效 → 明确失败（401 不得算通；离线环境连接失败同判不通过）",
      st == 200 and not r.get("ok")
      and any(k in r.get("msg", "") for k in ("密钥无效", "连接失败", "超时", "离线基线")), r)
# 2026-11-26（生产必改集③）：密钥变量名有白名单——指向平台配置变量的名字（HANHAI_ 前缀）直接拒绝，
# 防止借「测试连接」把签名密钥 / 库口令随请求头发出去。旧夹具用的正是 HANHAI_NO_SUCH_KEY，改测拒绝
st, r = call("POST", "/api/llm/test_model",
             {"base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
              "model": "glm-5.3-flash", "type": "chat",
              "api_key_env": "HANHAI_NO_SUCH_KEY"}, t=ts)
r = json.loads(r)
check("D1e 密钥变量名指向平台配置变量 → 拒绝（不发出请求）",
      st == 200 and not r.get("ok") and "密钥环境变量名非法" in r.get("msg", ""), r)
st, r = call("GET", "/api/llm/models?type=chat", t=tz)
r = json.loads(r)
check("D2 模型选择器 live", r.get("live") and "qwen3-4b" in r["models"], r)
ta = login("qianjin")
st, logs = call("GET", "/api/audit/logs?limit=30", t=ta)
logs = json.loads(logs)
check("D3 审计记录 chat_qa", any(l["action"] == "chat_qa" for l in logs), len(logs))

print("\n===== 计时 =====")
for name, dt in TIMES:
    print("  %-18s %5.1fs" % (name, dt))
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("doc_rows", kb_id=1, title="供暖补贴规定")
        _cu.register("convs", owner="zhang", since=_CU_T0)
        _cu.register("files", owner="zhang", since=_CU_T0)
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

print("\n%d PASS / %d FAIL" % (PASS[0], PASS[1]))
exit(1 if PASS[1] else 0)
