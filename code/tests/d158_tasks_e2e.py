"""D158 专项 E2E：智能任务 / 定时任务——新建任务可多选知识库、可选模型，产出物有下载入口。

背景（用户反馈「新建任务不能多选知识库，智能任务的产出物没有下载地址，这两个任务不能选模型，
页面再点击的时候会左右移动」）：智能任务页原先没有知识库与模型选择框；产出物只在步骤行末尾有一个
不带扩展名的「下载」，且执行详情渲染在整个列表最下方；定时任务只能选一个库、固定走账号默认模型。
本版：/api/agent/run 与 /api/sched 都收 kb_ids（多选，越权的库整单 403）与 model（须在该账号对话
名单内）；产物步骤带来源，列表与详情给产出物清单；页面就地展开详情、产出物独立成区。

验证（全部走 http，只打本机回环地址的隔离实例；模型一律 glm-5.3-flash）：
A 智能任务：越权库 403 / 模型不在名单 400；限定单库时只在该库内检索（另一库的同主题数字不出现）；
  多库 + 出文档：产出物清单带来源，按 /api/jobs 下载得到真 docx（PK 头、正文含两库的数字）；
B 定时任务：多库建任务、列表回带全部库名与模型、立即运行的命中覆盖两个库；单库旧写法仍可用；
  越权 403 / 没选库 400 / 模型 400；删掉其中一个库后任务保留并只摘掉该库（有站内通知）；
C 源码锚点：两个页面的多选 / 模型选择 / 产出物区、滚动条槽位、构建产物与源码同步。

用法：python -X utf8 d158_tasks_e2e.py  [BASE=http://127.0.0.1:8765] [ONLY=A|B|C]
账号：D158_USER（默认 d146tmp）/ PWD_D158_USER。"""
import http.client
import io
import json
import os
import re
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
OWNER = os.environ.get("D158_USER", "d146tmp")
PWD = creds.iso_tmp_pwd("PWD_D158_USER")
GLM = os.environ.get("D158_GLM", "glm-5.3-flash")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "/api/"
KBS, TASKS = [], []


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
        if raw:
            return resp.status, data, dict(resp.headers)
        try:
            return resp.status, json.loads(data or b"{}")
        except ValueError:
            return resp.status, {"raw": data.decode("utf-8", "replace")[:200]}
    finally:
        conn.close()


def login():
    st, r = call("POST", API + "auth/login", {"username": OWNER, "password": PWD})
    assert st == 200, (st, r)
    return r["token"]


def src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def docx_text(blob: bytes) -> str:
    """docx 正文纯文本（只解包 document.xml 去标签，不依赖 python-docx）。"""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    return re.sub(r"<[^>]+>", "", xml)


def wait_task(tok, tid, timeout=480):
    t0 = time.time()
    d = {}
    while time.time() - t0 < timeout:
        st, d = call("GET", f"{API}agent/tasks/{tid}", t=tok)
        if st == 200 and d.get("status") != "running":
            break
        time.sleep(3)
    print(f"   任务 #{tid} {d.get('status')} · {len(d.get('steps') or [])} 步 · {round(time.time() - t0, 1)}s · "
          f"工具 {sorted({s.get('tool') for s in d.get('steps') or []})}")
    return d


def fetch_artifact(tok, a, tries=30):
    """按来源下载产出物：出稿走 /api/jobs/{id}/artifact（渲染中回 409，稍候重试）。"""
    p = f"{API}files/{a['id']}" if a.get("src") == "file" else f"{API}jobs/{a['id']}/artifact"
    for _ in range(tries):
        st, data, hdr = call("GET", p, t=tok, raw=True, timeout=180)
        if st != 409:
            return st, data, hdr
        time.sleep(2)
    return st, data, hdr


def run(tok):
    # ---------- 准备：两个库各放一篇「同主题、不同数字」的差旅办法，用来证明检索范围真的受限 ----------
    def mk_kb(name, title, body):
        st, r = call("POST", API + "kb/spaces", {"name": name}, t=tok)
        assert st == 200 and r.get("id"), (st, r)
        kid = r["id"]                      # 库 id（下面加文档的响应里 id 是文档 id，别混）
        KBS.append(kid)
        st, r = call("POST", API + "kb/documents", {"kb_id": kid, "kind": "doc", "title": title, "content": body}, t=tok)
        assert st == 200, (st, r)
        return kid

    st, ms = call("GET", API + "llm/models", t=tok)
    check("A0 模型名单接口可用，glm-5.3-flash 在该账号对话名单内", st == 200 and GLM in (ms.get("models") or []), ms)
    kb_a = mk_kb("D158甲单位制度库", "D158甲单位差旅费管理办法",
                 "第一条 为规范差旅费管理，依据有关规定制定本办法。\n"
                 "第二条 甲单位工作人员出差，住宿费标准为每人每天 480 元，伙食补助费为每人每天 130 元。\n"
                 "第三条 出差由部门负责人审批，返程后十个工作日内报销。")
    kb_b = mk_kb("D158乙单位制度库", "D158乙单位差旅费管理办法",
                 "第一条 为规范差旅费管理，依据有关规定制定本办法。\n"
                 "第二条 乙单位工作人员出差，住宿费标准为每人每天 650 元，伙食补助费为每人每天 180 元。\n"
                 "第三条 出差由分管领导审批，返程后十五个工作日内报销。")

    if want("A"):
        base = {"goal": "查一下差旅住宿费标准是每人每天多少元，只回答这一条并注明是哪个单位的办法。"}
        st, r = call("POST", API + "agent/run", {**base, "kb_ids": [kb_a, 999999]}, t=tok)
        check("A1 选了不可见的库：整单 403，不建任务", st == 403, (st, r))
        st, r = call("POST", API + "agent/run", {**base, "kb_ids": [kb_a], "model": "no-such-model-d158"}, t=tok)
        check("A2 模型不在该账号对话名单：400", st == 400, (st, r))

        st, r = call("POST", API + "agent/run", {**base, "kb_ids": [kb_a], "model": GLM}, t=tok)
        assert st == 200 and r.get("id"), (st, r)
        TASKS.append(r["id"])
        d = wait_task(tok, r["id"])
        tools = [s.get("tool") for s in d.get("steps") or []]
        check("A3 限定单库的任务跑完，详情回带所选库与模型", d.get("status") == "done" and d.get("kb_ids") == [kb_a]
              and d.get("kb_names") == ["D158甲单位制度库"] and d.get("model") == GLM, (d.get("status"), d.get("kb_ids"), d.get("model")))
        check("A4 任务过程里检索过知识库", "kb_search" in tools, tools)
        ans = d.get("answer") or ""
        check("A5 只在所选库内作答：答甲单位的 480，乙单位的 650 不出现", "480" in ans and "650" not in ans, ans[:300])
        check("A6 没出文件的任务：产出物清单为空数组（页面据此说明情况）", d.get("artifacts") == [], d.get("artifacts"))

        goal = ("对比甲、乙两个单位工作人员出差的住宿费标准分别是每人每天多少元，"
                "生成一份 Word 文档，标题《差旅住宿费标准对比说明》，正文列明两个单位的标准。")
        st, r = call("POST", API + "agent/run", {"goal": goal, "kb_ids": [kb_a, kb_b], "model": GLM}, t=tok)
        assert st == 200 and r.get("id"), (st, r)
        TASKS.append(r["id"])
        d = wait_task(tok, r["id"])
        arts = d.get("artifacts") or []
        check("A7 多库任务跑完并出了文件", d.get("status") == "done" and len(arts) >= 1,
              (d.get("status"), d.get("err"), [s.get("tool") for s in d.get("steps") or []]))
        if arts:
            a = arts[0]
            check("A8 产出物带来源与扩展名（出稿 = job / docx）", a.get("src") == "job" and a.get("ext") == "docx"
                  and a.get("name") and a.get("id"), a)
            st, blob, hdr = fetch_artifact(tok, a)
            check("A9 产出物按来源地址可下载，拿到的是真 docx（PK 头）", st == 200 and blob[:2] == b"PK" and len(blob) > 2000,
                  (st, len(blob), blob[:8]))
            cd = hdr.get("content-disposition", "") or hdr.get("Content-Disposition", "")
            text = docx_text(blob) if st == 200 and blob[:2] == b"PK" else ""
            check("A10 下载文件名带 .docx；正文写明两个单位的标准（480 与 650）",
                  ".docx" in cd.lower() and "480" in text and "650" in text, (cd, text[:200]))
        st, rows = call("GET", API + "agent/tasks?limit=5", t=tok)
        check("A11 列表行回带产出物 / 所选库 / 模型字段，行内可直接下载",
              st == 200 and rows and all(("arts" in x and "kb_ids" in x and "model" in x) for x in rows)
              and any(x.get("arts") for x in rows), (st, rows[:1]))

    if want("B"):
        body = {"name": "D158双库巡检", "query": "甲、乙两个单位差旅住宿费标准分别是每人每天多少元？",
                "kb_ids": [kb_a, kb_b], "model": GLM, "rule": {"kind": "interval", "hours": 6}}
        st, r = call("POST", API + "sched", body, t=tok)
        assert st == 200 and r.get("id"), (st, r)
        tid = r["id"]
        st, rows = call("GET", API + "sched", t=tok)
        row = next((x for x in rows if x["id"] == tid), {})
        check("B1 定时任务可多选知识库：列表回带全部库与模型", row.get("kb_ids") == [kb_a, kb_b]
              and row.get("kb_names") == ["D158甲单位制度库", "D158乙单位制度库"] and row.get("model") == GLM, row)
        st, r = call("POST", f"{API}sched/{tid}/run", None, t=tok, timeout=240)
        st2, runs = call("GET", f"{API}sched/{tid}/runs", t=tok)
        recs = (runs[0].get("records") if st2 == 200 and runs else []) or []
        titles = {x.get("doc_title") for x in recs}
        check("B2 立即运行成功，命中覆盖两个库的文档", st == 200 and r.get("ok") is True
              and {"D158甲单位差旅费管理办法", "D158乙单位差旅费管理办法"} <= titles, (st, r.get("err"), titles))
        ans = (r.get("answer") or "")
        check("B3 回答里两个单位的标准都有（480 与 650）", "480" in ans and "650" in ans, ans[:300])

        st, r = call("POST", API + "sched", {"name": "D158单库旧写法", "query": "差旅住宿费标准是多少", "kb_id": kb_a,
                                             "rule": {"kind": "interval", "hours": 6}}, t=tok)
        st2, rows = call("GET", API + "sched", t=tok)
        row2 = next((x for x in rows if x["id"] == r.get("id")), {})
        check("B4 只传 kb_id 的旧写法仍可建任务", st == 200 and row2.get("kb_ids") == [kb_a], (st, row2))
        if r.get("id"):
            call("DELETE", f"{API}sched/{r['id']}", t=tok)

        st, _ = call("POST", API + "sched", {**body, "name": "x", "kb_ids": [kb_a, 999999]}, t=tok)
        st2, _ = call("POST", API + "sched", {**body, "name": "x", "kb_ids": []}, t=tok)
        st3, _ = call("POST", API + "sched", {**body, "name": "x", "kb_ids": [kb_a], "model": "no-such-model-d158"}, t=tok)
        check("B5 越权库 403 / 没选库 400 / 模型不在名单 400", (st, st2, st3) == (403, 400, 400), (st, st2, st3))

        # 删掉其中一个库：多库任务保留并只摘掉它
        st, _ = call("DELETE", f"{API}kb/spaces/{kb_b}", t=tok)
        KBS.remove(kb_b)
        st, rows = call("GET", API + "sched", t=tok)
        row = next((x for x in rows if x["id"] == tid), None)
        check("B6 删库后多库任务保留，只摘掉被删的库", st == 200 and row is not None and row.get("kb_ids") == [kb_a]
              and row.get("kb_names") == ["D158甲单位制度库"] and row.get("kb_id") == kb_a, row)
        st, notes = call("GET", API + "notifications", t=tok)
        titles = [x.get("title") for x in (notes.get("items") or [])]
        check("B7 任务主收到「定时任务已调整」站内通知", "定时任务已调整" in titles, titles[:8])
        st, r = call("POST", f"{API}sched/{tid}/run", None, t=tok, timeout=240)
        st2, runs = call("GET", f"{API}sched/{tid}/runs", t=tok)
        titles = {x.get("doc_title") for x in ((runs[0].get("records") if runs else []) or [])}
        check("B8 再运行：只在剩下的库里检索", st == 200 and r.get("ok") is True and titles == {"D158甲单位差旅费管理办法"},
              (st, r.get("err"), titles))
        kb_b = None

    if want("C"):
        av, sv, lv, ap = (src("portal/src/views/AgentTasks.vue"), src("portal/src/views/Sched.vue"),
                          src("portal/src/views/Layout.vue"), src("portal/src/api.js"))
        check("C1 智能任务页：知识库多选 + 模型选择 + 产出物区 + 预览",
              'v-model="kbIds" multiple' in av and 'v-model="model"' in av and "产出物" in av
              and "downloadFile" in av and "downloadArtifact" in av and "previewBlob" in av and "list_kbs: '列库'" in av)
        check("C2 智能任务页：详情就地展开（不再固定在列表底部），下载文件名带扩展名",
              'class="detail" @click.stop' in av and "artLabel" in av and "a.ext || 'docx'" in av)
        check("C3 定时任务页：知识库多选 + 回答模型 + 行内列出全部库名",
              'v-model="form.kb_ids" multiple' in sv and "回答模型" in sv and "kb_ids: form.kb_ids" in sv and "kbLine(row)" in sv)
        check("C4 布局：主区滚动条槽位常驻（点击展开/收起不再左右挪）", "scrollbar-gutter: stable" in lv
              and ".main.bare { padding: 0; overflow: hidden; scrollbar-gutter: auto; }" in lv)
        check("C5 接口层：发起任务带 kb_ids 与 model", "kb_ids: opts.kbIds || []" in ap and "model: opts.model || ''" in ap)
        at, sc = src("server/hanhai_server/routers/agent_tasks.py"), src("server/hanhai_server/routers/sched.py")
        dbp = src("server/hanhai_server/db.py")
        check("C6 后端：两张任务表有 kb_ids / model，智能任务经 ctx.kb_ids 限定检索",
              dbp.count("kb_ids: Mapped[list]") >= 3 and "kb_ids: list[int] | None = None      # D158" in at
              and "SimpleNamespace(user=ctx_user, kb_ids=kb_ids or None)" in at)
        check("C7 后端：定时任务运行时逐库复核授权、用任务指定的模型",
              "_task_kbs(t) if k in vis" in sc and "t.model or cfg.user_default_model(t.username)" in sc)
        import glob
        built = ""
        for p in glob.glob(os.path.join(ROOT, "portal", "dist", "assets", "*.js")):
            with open(p, encoding="utf-8", errors="replace") as f:
                built += f.read()
        check("C8 构建产物与源码同步（产出物区 / 回答模型 / 滚动条槽位已进 dist）",
              "产出物" in built and "回答模型" in built and "scrollbar-gutter:stable" in built)


def main():
    tok = login()
    try:
        run(tok)
    finally:
        for k in KBS:
            call("DELETE", f"{API}kb/spaces/{k}", t=tok)
        call("POST", API + "auth/logout", {}, t=tok)      # 释放会话（D57 单会话互斥）
    print(f"\n===== d158_tasks_e2e：{PASS[0]} 通过 / {PASS[1]} 失败 =====")
    return 1 if PASS[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
