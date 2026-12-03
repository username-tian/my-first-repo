"""D156 专项 E2E：内置专家 / 技能从一句话改成完整设定；自建专家 / 技能可绑定知识库；专家包导入导出。

背景（用户反馈「内置的这些技能和专家会不会太简单了，感觉很简陋」「这个专家再创建的时候应该是能调用知识库的」）：
此前 3 个内置专家、8 个内置技能都只有一句话；自建专家没有任何知识库字段。本版（学 Octop / RAGFlow 等的思路、
自己实现，不搬源码）：10 个内置专家、11 个内置技能，每个都是「角色 → 适用 → 工作方法 → 输出 → 依据与边界 → 自检」
的完整设定；自建专家 / 技能可绑定知识库（依据 / 参考两种用途），对话里自动带上；专家包可导出 / 导入。

验证（全部走 http，只打本机回环地址的隔离实例；模型一律 glm-5.3-flash）：
A 内置专家：/api/experts 卡片；10 个专家各问一句，回答像该专家的交付物（结构词齐、不自称平台助手、自检不外泄）；
  汇报演示专家没说「PPT」也直接出 PPT 文件；
B 新增的三个技能（工作总结 / 工作方案 / 信息稿）各问一句；
C 知识库绑定：依据库（等同选了库）、参考库（照常写作并带上素材）、不可见的库不能绑、编辑清空、导出 → 导入原样读回、
  AI 起草按六段骨架；
D 源码锚点：前端卡片改从接口取、表单有绑定知识库、导出 / 模板；后端PERSONAS 不再写在 chat.py。

用法：python -X utf8 d156_experts_e2e.py  [BASE=http://127.0.0.1:8765] [ONLY=A|B|C|D]
账号：D156_USER（默认 d146tmp）/ PWD_D156_USER。"""
import http.client
import io
import json
import os
import sys
import time
import zipfile
from urllib.parse import urlparse

_pars = urlparse(os.environ.get("BASE", "http://127.0.0.1:8765"))
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
HOST, PORT = _pars.hostname, _pars.port or 80
assert _pars.scheme == "http" and HOST in ("127.0.0.1", "localhost"), "BASE 只允许本机回环地址（http://127.0.0.1:端口）"
ONLY = os.environ.get("ONLY", "")
PASS = [0, 0]
OWNER = os.environ.get("D156_USER", "d146tmp")
PWD = creds.iso_tmp_pwd("PWD_D156_USER")
GLM = os.environ.get("D156_GLM", "glm-5.3-flash")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "/api/"
WEB = {"agent": "auto", "i2t": True}      # 网页端随流上送的能力开关（Chat.vue）
CONVS, KBS, AGENTS = [], [], []


def want(tag):
    tags = [t for t in ONLY.replace(",", " ").split() if t]
    return not tags or tag in tags or tag.lower() in [t.lower() for t in tags]


def check(name, cond, extra=""):
    PASS[0 if cond else 1] += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:500]))
    sys.stdout.flush()


def call(m, p, b=None, t=None, timeout=90, raw=False):
    if not p.startswith(API):
        raise ValueError("只允许调用 /api/ 下的接口")
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request(m, p, body=json.dumps(b, ensure_ascii=False).encode() if b is not None else None,
                     headers={"Content-Type": "application/json",
                              **({"Authorization": "Bearer " + t} if t else {})})
        resp = conn.getresponse()
        data = resp.read()
        return (resp.status, data) if raw else (resp.status, json.loads(data or b"{}"))
    finally:
        conn.close()


def upload(tok, p, filename, blob):
    """multipart 上传（导入专家包）。"""
    bd = "----hhd156" + str(int(time.time() * 1000))
    body = (f"--{bd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
            f"Content-Type: application/zip\r\n\r\n").encode() + blob + f"\r\n--{bd}--\r\n".encode()
    conn = http.client.HTTPConnection(HOST, PORT, timeout=60)
    try:
        conn.request("POST", p, body=body, headers={"Content-Type": f"multipart/form-data; boundary={bd}",
                                                     "Authorization": "Bearer " + tok})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read() or b"{}")
    finally:
        conn.close()


def login():
    st, r = call("POST", API + "auth/login", {"username": OWNER, "password": PWD})
    assert st == 200, (st, r)
    return r["token"]


def stream(tok, query, model=None, extra=None, timeout=480):
    body = {"query": query, "kb_ids": [], "model": model or GLM, "caps": WEB}
    body.update(extra or {})
    out = {"conv_id": None, "artifact": None, "text": "", "error": None, "tools": [], "secs": 0.0, "cites": 0,
           "status": "", "model": ""}
    t0 = time.time()
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request("POST", API + "chat/stream", body=json.dumps(body, ensure_ascii=False).encode(),
                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
        resp = conn.getresponse()
        while True:
            ln = resp.readline()
            if not ln:
                break
            ln = ln.decode("utf-8", "replace").strip()
            if not ln.startswith("data: "):
                continue
            try:
                d = json.loads(ln[6:])
            except ValueError:
                continue
            tp = d.get("type")
            if tp == "meta":
                out["conv_id"] = d.get("conv_id")
                if out["conv_id"]:
                    CONVS.append(out["conv_id"])
            elif tp == "artifact":
                out["artifact"] = d
            elif tp == "delta":
                out["text"] += d.get("text", "") or ""
            elif tp == "tool":
                out["tools"].append(d.get("label", ""))
            elif tp == "error":
                out["error"] = d
            elif tp == "citations":
                out["cites"] = len(d.get("records") or [])
            elif tp == "answered":
                out["status"] = d.get("status", "")
            elif tp == "stats":
                out["model"] = d.get("model") or ""
    finally:
        conn.close()
    out["secs"] = round(time.time() - t0, 1)
    print(f"   「{query[:20]}」{out['secs']}s · 工具 {len(out['tools'])} · 引用 {out['cites']} · 正文 {len(out['text'])} 字"
          + (f" · 产物 {out['artifact'].get('ext')}" if out["artifact"] else ""))
    return out


def ok(r):
    """一轮的通用底线：没报错、有正文、没自称平台助手、自检清单没写进回答、探测协议字没漏进来。"""
    t = r["text"].strip()
    return (not r["error"] and len(t) >= 60 and "需要工具" not in t[:16] and "【工具探测】" not in t[:40]
            and not t.startswith(("我是瀚海明微", "我是「瀚海明微」", "作为瀚海明微", "作为 AI", "作为一个 AI"))
            and "【自检】" not in t and "内部完成" not in t)


EXPERT_CASES = [
    # (scene, 问题, 回答里必须出现的词（任一命中即可的分组），最少字数, 附带的参数)
    ("expert_zhidu", "加班餐补的标准是多少？请注明出处", [["35"]], 60, {"kb_ids": "KB"}),
    ("expert_gongwen", "起草一份关于做好年终安全检查工作的通知", [["通知如下", "现将", "有关事项"], ["各部门", "各单位", "处室"]], 200, {}),
    ("expert_guzhang", "打印机卡纸后一直报错，帮我排查", [["原因", "步骤", "排查"]], 150, {}),
    ("expert_huiyi", "把这段记录整理成纪要：3月4日上午办公室开会，张主任主持，李科、王科参加。讨论了档案数字化进度，"
                     "李科建议先做1980到1990年的；王科认为扫描服务还没定。会议决定本月内完成招标，李科负责，王科配合。", 
     [["议定", "决定", "李科"]], 150, {}),
    ("expert_shuju", "分析这组数据并给出结论：一月 120 万元，二月 135 万元，三月 128 万元", [["120", "135"], ["结论", "发现"]], 120, {}),
    ("expert_hetong", "帮我审查这份条款：乙方应在验收后 90 日内付款；违约金为合同总额的 50%；争议提交乙方所在地法院。"
                      "指出风险并给修改建议", [["违约"], ["风险", "建议"]], 150, {}),
    ("expert_biaoshu", "招标要求：近三年类似业绩不少于 3 个，具备 ISO9001 认证。我方情况：业绩 2 个，有 ISO9001。"
                       "请对照检查并列出偏离项", [["偏离"], ["ISO9001", "9001"]], 120, {}),
    ("expert_xuanchuan", "根据这些素材写一篇 500 字的消息：3月5日办公室组织公文写作培训，各单位 60 人参加，"
                         "课后满意度调查优良率 96%", [["培训"], ["60", "96"]], 200, {}),
    ("expert_zongjie", "根据素材写一份上半年工作总结：完成制度修订 12 项，组织培训 8 场，覆盖 300 人次；"
                       "问题是培训覆盖不均；下半年计划新增线上课程", [["下一步", "下步"], ["12"]], 250, {}),
]


def run(tok):
    kb_id = None
    if want("A") or want("C"):
        # 供制度问答与绑定测试用的库：一条别处不会有的事实
        st, r = call("POST", API + "kb/spaces", {"name": "D156专家绑定库"}, t=tok)
        assert st == 200 and r.get("id"), (st, r)
        kb_id = r["id"]
        KBS.append(kb_id)
        st, r = call("POST", API + "kb/documents", {"kb_id": kb_id, "kind": "doc", "title": "D156 测试单位加班餐补办法",
                                                    "content": "第一条 为规范加班餐补管理，制定本办法。\n"
                                                               "第五条 加班餐补标准为每人每餐 35 元，加班到 20 点以后的可以申领，"
                                                               "由部门负责人审批后随当月工资发放。\n"
                                                               "第六条 申领时须在办公系统填写加班餐补单。"}, t=tok, timeout=300)
        assert st == 200 and r.get("chunks", 0) >= 1, (st, r)
        time.sleep(1)

    # ---------- A：内置专家 ----------
    if want("A"):
        print("== A 内置专家（glm-5.3-flash）")
        st, cards = call("GET", API + "experts", t=tok)
        keys = [c.get("key") for c in cards] if st == 200 else []
        check("A1 /api/experts 返回 10 张专家卡片、不含提示词", st == 200 and len(cards) == 10
              and all("prompt" not in c for c in cards) and len(set(keys)) == 10, (st, keys))
        check("A1 老的三个键还在（历史消息回显）+ 新增七个", {"expert_zhidu", "expert_gongwen", "expert_guzhang"} <= set(keys)
              and {"expert_huiyi", "expert_ppt", "expert_shuju", "expert_hetong", "expert_biaoshu", "expert_xuanchuan",
                   "expert_zongjie"} <= set(keys), keys)
        check("A1 首页入口仍是最初三个；只有制度问答要知识库；汇报演示选中即出 PPT",
              sum(1 for c in cards if c.get("home")) == 3 and [c["key"] for c in cards if c.get("needKb")] == ["expert_zhidu"]
              and [c["key"] for c in cards if c.get("ppt")] == ["expert_ppt"], cards)
        st, sk = call("GET", API + "skills", t=tok)
        names = {s["key"] for s in sk if s.get("builtin")}
        check("A2 /api/skills 内置技能 11 个（新增 zongjie / fangan / xinxigao）",
              st == 200 and {"zongjie", "fangan", "xinxigao", "pptmake", "gwdraft"} <= names and len(names) == 11, names)
        for i, (scene, q, wants, minlen, extra) in enumerate(EXPERT_CASES, 1):
            ex = dict(extra)
            if ex.get("kb_ids") == "KB":
                ex["kb_ids"] = [kb_id]
            r = stream(tok, q, extra={"scene": scene, **ex})
            hit = all(any(w in r["text"] for w in grp) for grp in wants)
            check(f"A{2 + i} {scene}：{q[:14]}… 回答像该专家的交付物", ok(r) and len(r["text"]) >= minlen and hit,
                  {"text": r["text"][:200], "want": wants, "error": r["error"]})
        r = stream(tok, "做一份十页的人工智能发展趋势汇报", extra={"scene": "expert_ppt"})
        art = r["artifact"] or {}
        check("A12 汇报演示专家：话里没说「PPT」也直接出 PPT 文件", ok(r) and art.get("ext") == "pptx"
              and bool(art.get("job_id") or art.get("file_id")) and "## " in r["text"], {"artifact": art, "error": r["error"]})
        # 落库的消息记了专家名（提问气泡上回显「专家 · ××」用）
        if r["conv_id"]:
            st, hist = call("GET", f"{API}chat/history/{r['conv_id']}", t=tok)
            um = next((m for m in (hist.get("messages") or []) if m.get("role") == "user"), {})
            check("A13 用户消息的 meta 记了本轮场景 expert_ppt", st == 200 and (um.get("scene") or (um.get("meta") or {}).get("scene")) == "expert_ppt",
                  um.get("scene") or um.get("meta"))

    # ---------- B：新增技能 ----------
    if want("B"):
        print("== B 新增的三个内置技能（glm-5.3-flash）")
        for i, (skill, q, wants, minlen) in enumerate([
                ("zongjie", "根据这些素材写一份第二季度工作总结：完成设备巡检 46 次，处理故障工单 23 张，平均响应 12 分钟",
                 [["下一步", "下步"], ["46", "23"]], 250),
                ("fangan", "写一份开展档案数字化工作的实施方案", [["目标"], ["步骤", "阶段"], ["保障"]], 250),
                ("xinxigao", "给这次活动写一篇消息：4 月 18 日单位组织消防演练，180 人参加，演练用时 40 分钟",
                 [["消防演练", "演练"], ["180", "40"]], 150)]):
            r = stream(tok, q, extra={"skill": skill})
            hit = all(any(w in r["text"] for w in grp) for grp in wants)
            check(f"B{i} 技能 {skill}：结构齐、素材数字用上了", ok(r) and len(r["text"]) >= minlen and hit,
                  {"text": r["text"][:200], "want": wants})

    # ---------- C：知识库绑定 ----------
    if want("C"):
        print("== C 自建专家绑定知识库（glm-5.3-flash）")
        base = {"kind": "assistant", "name": "D156 加班制度专员", "desc": "回答加班餐补等制度问题",
                "prompt": "【角色】你是本单位的加班制度咨询员。\n【适用】回答加班、餐补、审批权限的制度问题。\n"
                          "【工作方法】只依据本轮给出的知识库引用作答，先定位条款再引用原文关键句。\n"
                          "【输出】第一句给结论，再分条列依据「[编号]《文件名》第 X 条：原文摘录」。\n"
                          "【知识、依据与边界】引用里没有的一律回答「库内没有相关规定」，禁止凭常识补数字。\n"
                          "【自检】内部完成，不写进回答：每个数字都能在引用里找到原句。", "chips": ["加班餐补标准是多少"]}
        st, r = call("POST", API + "agents", {**base, "kb_ids": [kb_id], "kb_mode": "basis"}, t=tok)
        check("C1 创建专家时绑定知识库（依据）", st == 200 and r.get("id"), (st, r))
        aid = r.get("id")
        if aid:
            AGENTS.append(aid)
            st, lst = call("GET", API + "agents?kind=assistant", t=tok)
            me = next((a for a in lst if a["id"] == aid), {})
            check("C2 列表回显绑定（id + 用途 + 我看得见的库名）", me.get("kb_ids") == [kb_id] and me.get("kb_mode") == "basis"
                  and me.get("kb_names") == ["D156专家绑定库"] and "prompt" not in me, me)
            st, d = call("GET", f"{API}agents/{aid}", t=tok)
            check("C3 详情接口：创建者能取回提示词（编辑回填用）", st == 200 and d.get("prompt") == base["prompt"].strip()
                  and d.get("kb_ids") == [kb_id], (st, (d or {}).get("prompt", "")[:40]))
            r = stream(tok, "加班餐补的标准是多少？", extra={"scene": f"agent:{aid}"})      # 用户没选库
            check("C4 依据库：没选库也在绑定的库里查到了（引用 ≥ 1、答出 35 元）", ok(r) and r["cites"] >= 1 and "35" in r["text"],
                  {"cites": r["cites"], "text": r["text"][:160], "error": r["error"]})
            r = stream(tok, "光速是多少？", extra={"scene": f"agent:{aid}"})
            # 依据库按 strict 口径：只说明库内没有，不按常识报数（全局默认的 answer 口径会标注后简答，这里不走它）
            check("C5 依据库：库内没有的问题只明说「没有检索到」，不按常识报数",
                  not r["error"] and bool(r["text"].strip()) and "没有检索到" in r["text"][:80] and "299" not in r["text"],
                  r)
        st, r = call("POST", API + "agents", {**base, "name": "D156 餐补写作专员", "kb_ids": [kb_id], "kb_mode": "ref",
                                              "prompt": "【角色】你是本单位的公文写作专家。\n【适用】起草与加班餐补有关的通知。\n"
                                                        "【工作方法】先写标题、主送机关，正文分条写要求。\n"
                                                        "【输出】标题 → 主送 → 正文 → 落款。\n"
                                                        "【知识、依据与边界】涉及标准、审批的只依据知识库引用，没有的写「____」。\n"
                                                        "【自检】内部完成，不写进正文。"}, t=tok)
        rid = r.get("id") if st == 200 else None
        if rid:
            AGENTS.append(rid)
            r = stream(tok, "写一份关于规范加班餐补申领的通知", extra={"scene": f"agent:{rid}"})
            check("C6 参考库：写作类专家带上了库里的素材（引用 ≥ 1、正文照常成稿）", ok(r) and r["cites"] >= 1
                  and len(r["text"]) >= 150 and "通知" in r["text"], {"cites": r["cites"], "text": r["text"][:160]})
        else:
            check("C6 创建参考库专家", False, (st, r))
        st, r = call("POST", API + "agents", {**base, "name": "D156 越权绑定", "kb_ids": [999999]}, t=tok)
        check("C7 绑定不存在 / 无权访问的库 → 400", st == 400, (st, r))
        st, r = call("POST", API + "agents", {**base, "name": "D156 用途回落", "kb_ids": [kb_id], "kb_mode": "nonsense"}, t=tok)
        if r.get("id"):
            AGENTS.append(r["id"])
        st2, d2 = call("GET", f"{API}agents/{r.get('id')}", t=tok) if r.get("id") else (0, {})
        check("C8 用途不认识 → 按「参考」", st == 200 and d2.get("kb_mode") == "ref", (st, d2.get("kb_mode")))
        if aid:
            st, blob = call("GET", f"{API}agents/{aid}/export", t=tok, raw=True)
            names = zipfile.ZipFile(io.BytesIO(blob)).namelist() if st == 200 else []
            check("C9 导出专家包（manifest.json + SOUL.md）", st == 200 and blob[:2] == b"PK" and set(names) == {"manifest.json", "SOUL.md"},
                  (st, names))
            st2, d = upload(tok, API + "agents/import", "pack.zip", blob) if st == 200 else (0, {})
            check("C10 导入原样读回（名称 / 提示词 / 建议问题）", st2 == 200 and d.get("prompt") == base["prompt"].strip()
                  and d.get("name") == base["name"] and d.get("chips") == ["加班餐补标准是多少"] and d.get("packaged") is True, (st2, str(d)[:200]))
            st, r = call("POST", f"{API}agents/{aid}/update", {"name": base["name"], "desc": base["desc"], "prompt": base["prompt"],
                                                               "chips": [], "model": "", "kb_ids": []}, t=tok)
            st2, d = call("GET", f"{API}agents/{aid}", t=tok)
            check("C11 编辑时传空列表＝清空绑定", st == 200 and d.get("kb_ids") == [], (st, d.get("kb_ids")))
            r = stream(tok, "加班餐补的标准是多少？", extra={"scene": f"agent:{aid}"})
            # 清空后不再预检索：回到自由对话口径——要查库得模型自己调工具（D155 探测轮），查到了照样有引用
            check("C12 清空绑定后回到自由对话口径（预检索不再发生，要查库由模型自己调工具）",
                  ok(r) and (len(r["tools"]) >= 1 or r["cites"] == 0), {"tools": r["tools"], "cites": r["cites"], "text": r["text"][:120]})
        st, r = call("POST", API + "agents/draft", {"desc": "把各处室报来的周报素材整理成一份单位周报的专家", "kind": "assistant"}, t=tok, timeout=240)
        pr = (r or {}).get("prompt") or ""
        heads = [h for h in ("【角色】", "【适用】", "【工作方法】", "【输出】", "【依据与边界】", "【知识、依据与边界】", "【自检】") if h in pr]
        check("C13 AI 起草按六段骨架给（≥4 段、≥300 字、自检不外泄）", st == 200 and r.get("name") and len(heads) >= 4
              and len(pr) >= 300 and "不写进" in pr, (st, heads, pr[:160]))

    if want("D"):
        print("== D 源码锚点")
        def src(rel):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                return f.read()
        sc, st_js, cv, av, hv = (src("portal/src/scenes.js"), src("portal/src/store.js"), src("portal/src/views/Chat.vue"),
                                 src("portal/src/views/Assistant.vue"), src("portal/src/views/Help.vue"))
        cp, ex, ag, dbp = (src("server/hanhai_server/routers/chat.py"), src("server/hanhai_server/experts.py"),
                           src("server/hanhai_server/routers/agents.py"), src("server/hanhai_server/db.py"))
        check("D1 前端不再抄一份专家文案（scenes.js 无专家卡片条目，只留图标）",
              "expert_zhidu: {" not in sc and "制度检索助手" not in sc and "公文校核助手" not in sc
              and "EXPERT_ICON" in sc and "PROMPT_TEMPLATES" in sc)
        check("D2 store 经接口取专家卡片", "loadExperts" in st_js and "/api/experts" in st_js, "")
        check("D3 对话页：首页入口 / 气泡回显用 store.expertOf，绑定库预选", "store.expertOf" in cv and "EXPERT_ICON" in cv
              and "c.kbIds" in cv and "SCENES" not in cv)
        check("D4 专家页：表单有绑定知识库 + 用途、模板、导出、编辑回填", all(k in av for k in ("绑定知识库", "KB_MODES", "fillTemplate", "exportAgent", "kb_ids", "loadKbs")))
        check("D5 帮助页说明了绑定知识库", "绑定知识库" in hv)
        check("D6 后端：专家设定只在 experts.py，chat.py 从那里取", "PERSONAS = {" not in cp and "from ..experts import" in cp
              and "PERSONAS = {e[\"key\"]: e[\"prompt\"]" in ex and "is_ppt_expert" in cp)
        check("D7 后端：agents 表有 kb_ids / kb_mode，chat 有绑定解析与参考说明", "kb_ids: Mapped[list]" in dbp
              and "kb_mode: Mapped[str]" in dbp and "_bound_kbs" in cp and "_KB_REF_NOTE" in cp and "_check_kbs" in ag)
        check("D8 收尾要求只加一次；PPT 判定两处合一", "if skill_sys:\n        skill_sys += _ROLE_SUFFIX\n    elif persona:" in cp
              and "_want_ppt = _ppt_turn" in cp)

    # ---------- 清理（会话没有删除接口，留在隔离实例的临时账号下，账号删除时一并清掉） ----------
    for a in AGENTS:
        call("DELETE", f"{API}agents/{a}", t=tok)
    for k in KBS:
        call("DELETE", f"{API}kb/spaces/{k}", t=tok)


def main():
    tok = login()
    try:
        run(tok)
    finally:
        call("POST", API + "auth/logout", {}, t=tok)      # 释放会话（D57 单会话互斥）
    print(f"\n===== d156_experts_e2e：{PASS[0]} 通过 / {PASS[1]} 失败 =====")
    return 1 if PASS[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
