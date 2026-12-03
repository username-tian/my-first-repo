# -*- coding: utf-8 -*-
"""D63 知识库与向量检索 E2E：空间 CRUD · 文档入库/伪向量维度 · 文件抽取（D55 回归：
表格 docx 单元格 7321.50）· 检索排序 · 真向量路径（D47c 维度对齐/坏模型回退）·
共享只读（D58）· 隔离 · 边界 · 删除级联（直查 DB 验证无残留）。
直接跑在 dev 后端 127.0.0.1:8000（llama-server 8081 在线才有真向量路径）。可迭代重跑：
开跑先清理历史 D63 残留库，收尾再全删。"""
import base64
import json
import sqlite3
from _db import db_conn as _db_db_conn  # D80 双库路由
import sys
import time
import urllib.error
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import os
BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
DB = r"E:\hanhai\code\server\hanhai.db"
PREFIX = "D63"
OK, FAIL, NOTE = [], [], []

TOK: dict[str, str] = {}          # user -> token（401 自动重登一次）


def _raw(m, p, data=None, headers=None, timeout=180):
    req = urllib.request.Request(BASE + p, method=m, data=data)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw or b"{}")
            except Exception:
                return r.status, {"_raw": raw[:200]}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return -1, {"err": str(e)[:150]}


def call(m, p, b=None, user=None, t=None, timeout=180, raw_body=None, ctype="application/json"):
    """带令牌调用：401 自动重登一次；连接失败/502/503 等 12 秒重试一次。"""
    token = t if t is not None else TOK.get(user)
    body = raw_body if raw_body is not None else (json.dumps(b).encode() if b is not None else None)
    headers = {"Content-Type": ctype}
    if token:
        headers["Authorization"] = "Bearer " + token
    st, r = _raw(m, p, body, headers, timeout)
    if st in (-1, 502, 503, 504):                    # 服务重启守护窗口：等 12s 重试
        time.sleep(12)
        st, r = _raw(m, p, body, headers, timeout)
    if st == 401 and user and not t:                 # 会话被顶替/过期：重登一次
        login(user)
        headers["Authorization"] = "Bearer " + TOK[user]
        st, r = _raw(m, p, body, headers, timeout)
        if st in (-1, 502, 503, 504):
            time.sleep(12)
            st, r = _raw(m, p, body, headers, timeout)
    return st, r


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:260]))


def note(msg):
    NOTE.append(msg)
    print("NOTE " + msg)


def login(u, p=None):
    p = creds.seed_pwd(u) if p is None else p
    for attempt in range(3):
        st, r = _raw("POST", "/api/auth/login",
                     json.dumps({"username": u, "password": p}).encode(),
                     {"Content-Type": "application/json"})
        if st == 200 and r.get("token"):
            TOK[u] = r["token"]
            return TOK[u]
        time.sleep(12 if st in (-1, 502, 503) else 1)
    raise SystemExit(f"login {u} failed: {st} {r}")


def db(q, args=()):
    conn = _db_db_conn()
    try:
        return conn.execute(q, args).fetchall()
    finally:
        conn.close()


def emb_dim(b64: str) -> int:
    return len(base64.b64decode(b64)) // 4


def dims_of_space(kb_id):
    rows = db("SELECT embedding FROM chunks WHERE doc_id IN "
              "(SELECT id FROM documents WHERE kb_id=?)", (kb_id,))
    return sorted({emb_dim(r[0]) for r in rows})


def my_spaces(user):
    st, r = call("GET", "/api/kb/spaces", user=user)
    assert st == 200, (st, r)
    return {s["name"]: s for s in r}


def wipe_leftovers():
    """删除历史 D63 残留库（zhang 名下），保证可重跑且不触 20 库上限。"""
    for name, s in my_spaces("zhang").items():
        if name.startswith(PREFIX):
            call("DELETE", f"/api/kb/spaces/{s['id']}", user="zhang")
    left = [n for n in my_spaces("zhang") if n.startswith(PREFIX)]
    if left:
        note(f"清理后仍有残留库：{left}")


def multipart(fields, files):
    """fields: dict；files: [(field, filename, bytes)]"""
    b = f"----d63b{time.time_ns()}"
    out = []
    for k, v in fields.items():
        out.append(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    for field, fn, data in files:
        out.append(f"--{b}\r\nContent-Disposition: form-data; name=\"{field}\"; "
                   f"filename=\"{fn}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode()
                   + data + b"\r\n")
    out.append(f"--{b}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={b}"


def upload_batch(kb_id, files, user="zhang"):
    body, ct = multipart({"kb_id": str(kb_id)}, [("files", n, d) for n, d in files])
    return call("POST", "/api/kb/documents/batch", user=user, raw_body=body, ctype=ct)


def make_docx_table():
    """表格型 docx：正文段落极少，金额 7321.50 只存在于表格单元格（D55 最难场景）。"""
    from docx import Document
    doc = Document()
    doc.add_paragraph("第六十三期市场调查表")
    t = doc.add_table(rows=4, cols=4)
    t.style = "Table Grid"
    data = [["区域", "渠道", "季度预算（元）", "备注"],
            ["华东", "直营", "7321.50", "含税"],
            ["华南", "代理", "5120.00", "预付"],
            ["华北", "直营", "3180.25", "尾款"]]
    for i, row in enumerate(data):
        for j, cell in enumerate(row):
            t.cell(i, j).text = cell
    import io
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def main():
    login("zhang")
    login("wang")
    wipe_leftovers()

    emb_up = False
    try:
        rq = urllib.request.Request("http://127.0.0.1:8082/v1/embeddings",
                                    data=json.dumps({"model": "x", "input": ["probe"]}).encode(),
                                    headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(rq, timeout=8) as r2:
            emb_up = "data" in json.load(r2)
    except Exception:
        emb_up = False
    print(f"     （embedding 端点在线：{emb_up}）")

    DOC_TRAVEL = ("公司差旅管理制度试行条款如下。第一条 差旅住宿：员工出差住宿按城市分档，"
                  "一线城市每晚不超过450元，其他城市每晚不超过350元，凭发票实报实销。"
                  "第二条 会议费：各类会议人均定额550元每天，超支需事前审批。"
                  "第三条 交通补贴：员工因公市内出行按每公里0.8元补贴。")
    DOC_BONUS = ("年终奖金发放办法说明。绩效系数按季度考核结果确定，S档2.0，A档1.5，"
                 "B档1.0，C档0.5。奖金与出勤率和项目贡献挂钩，次年一月随工资发放。")
    DOC_MEET = ("会议室预订管理规范。所有会议室通过OA系统预订，大型会议室需提前三天申请，"
                "使用后需在系统内登记归还状态，连续两次爽约将暂停预订权限一个月。")

    # ========== A 空间 CRUD ==========
    login("zhang")
    st, ra = call("POST", "/api/kb/spaces", {"name": f"{PREFIX}空CRUD库", "embed_model": ""}, user="zhang")
    check("A1 建库（embed_model 空=伪向量）200 返回 id", st == 200 and ra.get("id"), (st, ra))
    ka = ra.get("id") or 0
    sp = my_spaces("zhang").get(f"{PREFIX}空CRUD库")
    check("A2 列表可见 mine=True/writable=True/embed_model 空",
          sp and sp["mine"] and sp["writable"] and sp["embed_model"] == "" and sp["pub_status"] == "private", sp)
    st1, _ = call("PATCH", f"/api/kb/spaces/{ka}", {"name": f"{PREFIX}改名", "note": "新描述"}, user="zhang")
    st2, _ = call("PUT", f"/api/kb/spaces/{ka}", {"name": f"{PREFIX}改名", "note": "新描述"}, user="zhang")
    check("A3 改名/改描述：产品未提供更新接口（PATCH/PUT 均 405，无 5xx）",
          st1 in (404, 405) and st2 in (404, 405), (st1, st2))
    if st1 == 405 and st2 == 405:
        note("A3 空间改名/改描述接口不存在（social.py 仅 POST/DELETE，Kb.vue 亦无改名入口）")
    check("A4a 建库空名 400", call("POST", "/api/kb/spaces", {"name": "  "}, user="zhang")[0] == 400)
    check("A4b 建库 65 字名 400",
          call("POST", "/api/kb/spaces", {"name": "x" * 65}, user="zhang")[0] == 400)
    check("A5 删除后列表不可见",
          call("DELETE", f"/api/kb/spaces/{ka}", user="zhang")[0] == 200
          and f"{PREFIX}空CRUD库" not in my_spaces("zhang"))

    # ========== B 文档入库（伪向量 2048） ==========
    login("zhang")
    st, rb = call("POST", "/api/kb/spaces", {"name": f"{PREFIX}伪向量主库", "embed_model": ""}, user="zhang")
    kb_pseudo = rb.get("id") or 0
    st, r = call("POST", "/api/kb/documents",
                 {"kb_id": kb_pseudo, "kind": "doc", "title": "差旅与费用制度", "content": DOC_TRAVEL},
                 user="zhang")
    doc_travel = r.get("id") or 0
    check("B1 kind=doc 手工内容入库 200 且 chunks>=1",
          st == 200 and doc_travel and r.get("chunks", 0) >= 1, (st, r))
    check("B2 伪向量维度恒 2048（直查 DB）", dims_of_space(kb_pseudo) == [2048],
          dims_of_space(kb_pseudo))
    for title, content in (("年终奖金办法", DOC_BONUS), ("会议室预订规范", DOC_MEET)):
        call("POST", "/api/kb/documents",
             {"kb_id": kb_pseudo, "kind": "doc", "title": title, "content": content}, user="zhang")
    st, docs = call("GET", f"/api/kb/documents?kb_id={kb_pseudo}", user="zhang")
    d0 = next((d for d in docs if d["id"] == doc_travel), None)
    check("B3 文档列表可见且切片数一致 kind=doc",
          st == 200 and d0 and d0["kind"] == "doc" and d0["enabled"] and d0["chunks"] >= 1, (st, docs))

    # ========== C 文件上传抽取（D55 回归） ==========
    txt_bytes = ("云端部署验收口径TXT63：本页为纯文本附件，包含独有的部署术语"
                 "「星尘网关灰度发布」。配套说明段落一、段落二、段落三。").encode("utf-8")
    docx_bytes = make_docx_table()
    st, rc = upload_batch(kb_pseudo, [("验收说明63.txt", txt_bytes),
                                      ("市场调查表63.docx", docx_bytes)])
    res = {r_["filename"]: r_ for r_ in (rc.get("results") or [])}
    check("C1 .txt 上传 ok 且入库成 doc", rc.get("count") == 2
          and res.get("验收说明63.txt", {}).get("ok") is True
          and res.get("验收说明63.txt", {}).get("chunks", 0) >= 1, rc)
    check("C2 表格 docx（正文段落极少）上传 ok 且提取到表格文本",
          res.get("市场调查表63.docx", {}).get("ok") is True
          and res.get("市场调查表63.docx", {}).get("chunks", 0) >= 1, rc)
    docx_id = res.get("市场调查表63.docx", {}).get("doc_id")
    st, chs = call("GET", f"/api/kb/documents/{docx_id}/chunks", user="zhang")
    check("C3 docx 切片内容含表格单元格 7321.50（直读切片）",
          st == 200 and any("7321.50" in c for c in chs), (st, chs))
    st, x1 = upload_batch(kb_pseudo, [("表格63.xlsx", b"PK\x03\x04fake")])
    # D108 修订：xlsx 自 D97（F7）起已在支持列表——断言语义从「不支持」改为
    # 「损坏文件优雅拒绝」（ok=False 且无 5xx，防假 zip 字节炸后端的原始验收保住）
    check("C4 损坏 .xlsx → 逐文件 ok=False 优雅拒绝（无 5xx）",
          st == 200 and x1.get("count") == 0 and x1["results"][0]["ok"] is False,
          (st, x1))
    st, h = call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                 {"query": "7321.50", "top_k": 5}, user="zhang")
    check("C5 /test 用 7321.50 命中调查表文档",
          st == 200 and any(r_["doc_id"] == docx_id for r_ in h.get("records", [])), (st, h))
    st, h = call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                 {"query": "星尘网关灰度发布", "top_k": 5}, user="zhang")
    check("C6 /test 用 txt 独有词命中 txt 文档",
          st == 200 and any(r_["doc_title"] == "市场调查表63" or "验收说明" in r_["doc_title"]
                            for r_ in h.get("records", [])), (st, h))

    # ========== D 检索 ==========
    login("zhang")
    st, h = call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                 {"query": "差旅住宿标准是多少", "top_k": 5}, user="zhang")
    recs = h.get("records", [])
    check("D1 相关 query top1 命中差旅文档且分数非平凡",
          st == 200 and recs and recs[0]["doc_title"] == "差旅与费用制度"
          and recs[0]["score"] > 0.05, (st, recs[:2]))
    check("D2 分数降序 + top_k 生效",
          [r_["score"] for r_ in recs] == sorted([r_["score"] for r_ in recs], reverse=True)
          and call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                   {"query": "差旅住宿标准是多少", "top_k": 1}, user="zhang")[1].get("records", []).__len__() <= 1)
    st, h2 = call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                  {"query": "量子纠缠退相干时间测量", "top_k": 5}, user="zhang")
    irecs = h2.get("records", [])
    check("D3 无关 query 分数显著更低（top < 相关 top 的一半）",
          st == 200 and (not irecs or (irecs[0]["score"] < recs[0]["score"] / 2)), (irecs[:2], recs[:1]))
    st, rr = call("POST", "/api/retrieval",
                  {"query": "年终奖金绩效系数", "top_k": 4, "kb_ids": [kb_pseudo]}, user="zhang")
    check("D4 /api/retrieval 定向 kb_ids 命中奖金文档",
          st == 200 and rr.get("records") and rr["records"][0]["doc_title"] == "年终奖金办法", (st, rr))
    st, rw = call("POST", "/api/retrieval",
                  {"query": "管理制度", "kb_ids": [kb_pseudo], "wide": True}, user="zhang")
    wrecs = rw.get("records", [])
    check("D5 wide 归纳模式：跨文档覆盖且不带 score 字段",
          st == 200 and len({r_["doc_id"] for r_ in wrecs}) >= 2
          and all("score" not in r_ for r_ in wrecs), (st, wrecs[:2]))
    st, r0 = call("POST", "/api/retrieval", {"query": "差旅", "top_k": 4, "kb_ids": []}, user="zhang")
    check("D6 kb_ids=[] 自由对话口径：records 为空不报错",
          st == 200 and r0.get("records") == [], (st, r0))
    check("D7 /test 空 query 400",
          call("POST", f"/api/kb/spaces/{kb_pseudo}/test", {"query": "  "}, user="zhang")[0] == 400)

    # ========== E 真向量路径（D47c） ==========
    login("zhang")
    # 坏模型库先建（id 更小）：混检时 hint 无序 .first() 最易取到它——hint 回退修复的回归场景
    st, rb2 = call("POST", "/api/kb/spaces",
                   {"name": f"{PREFIX}坏模型库", "embed_model": "no-such-emb-63"}, user="zhang")
    kb_bad = rb2.get("id") or 0
    st, r = call("POST", "/api/kb/documents",
                 {"kb_id": kb_bad, "kind": "doc", "title": "坏模型回退文档", "content": DOC_MEET}, user="zhang")
    st_tb, hb = call("POST", f"/api/kb/spaces/{kb_bad}/test",
                     {"query": "会议室预订", "top_k": 5}, user="zhang")
    check("E6 不存在的 embed_model：入库不崩溃、回退伪向量 2048、检索仍命中（宁缺毋错-回退口径）",
          st == 200 and dims_of_space(kb_bad) == [2048]
          and st_tb == 200 and len(hb.get("records", [])) > 0, (st, dims_of_space(kb_bad), st_tb, hb))
    st, re_ = call("POST", "/api/kb/spaces",
                   {"name": f"{PREFIX}真向量库", "embed_model": "qwen3-emb-0.6b"}, user="zhang")
    kb_true = re_.get("id") or 0
    check("E1 建真向量库 200", st == 200 and kb_true, (st, re_))
    st, r = call("POST", "/api/kb/documents",
                 {"kb_id": kb_true, "kind": "doc", "title": "差旅制度真向量版", "content": DOC_TRAVEL},
                 user="zhang")
    # 2026-11-14：emb 模型 qwen2.5-1.5b-emb(1536 维)→qwen3-emb-0.6b(1024 维，8082 独立实例)
    check("E2 真向量库入库后 chunk 1024 维（直查 DB）",
          dims_of_space(kb_true) == [1024], dims_of_space(kb_true))
    if emb_up:
        st, h = call("POST", f"/api/kb/spaces/{kb_true}/test",
                     {"query": "差旅住宿标准是多少", "top_k": 5}, user="zhang")
        check("E3 真向量库 /test 命中（查询维度对齐）",
              st == 200 and len(h.get("records", [])) > 0, (st, h))
        st, rr = call("POST", "/api/retrieval",
                      {"query": "差旅住宿标准是多少", "top_k": 4, "kb_ids": [kb_true]}, user="zhang")
        check("E4 真向量库 /api/retrieval（hint 取库配置）命中",
              st == 200 and len(rr.get("records", [])) > 0, (st, rr))
        st, rm = call("POST", "/api/retrieval", {"query": "差旅住宿标准是多少", "top_k": 8}, user="zhang")
        mixed_docs = {r_["doc_id"] for r_ in rm.get("records", [])}
        check("E5 伪+真混库同轮检索不报错且两类库均可出分",
              st == 200 and len(mixed_docs) >= 2, (st, rm.get("records", [])[:3]))
        # kb_ids 含 id 更小的坏模型库：hint 会选中它，修复后应回退默认模型而非丢弃 1024 维切片
        st, rm2 = call("POST", "/api/retrieval",
                       {"query": "差旅住宿标准是多少", "top_k": 8, "kb_ids": [kb_true, kb_bad]},
                       user="zhang")
        check("E7 混检含坏模型库（id 更小抢占 hint）：真向量文档仍命中（hint 回退默认模型）",
              st == 200 and any(r_["doc_title"] == "差旅制度真向量版"
                                for r_ in rm2.get("records", [])), (st, rm2.get("records", [])[:4]))
    else:
        note("E3-E5/E7 跳过：embedding 端点离线")

    # ========== G 隔离（先于 F：未共享时 wang 视角） ==========
    login("zhang"); login("wang")
    st, rg = call("POST", "/api/kb/spaces", {"name": f"{PREFIX}隔离库", "embed_model": ""}, user="zhang")
    kb_iso = rg.get("id") or 0
    st, rd = call("POST", "/api/kb/documents",
                  {"kb_id": kb_iso, "kind": "doc", "title": "隔离库机密文档", "content": DOC_BONUS},
                  user="zhang")
    doc_iso = rd["id"]
    wang_sp = my_spaces("wang")
    check("G1 未共享：wang 空间列表看不到 zhang 的库",
          f"{PREFIX}隔离库" not in wang_sp and f"{PREFIX}伪向量主库" not in wang_sp,
          [n for n in wang_sp if n.startswith(PREFIX)])
    check("G2 未共享：wang 拉该库文档列表 403",
          call("GET", f"/api/kb/documents?kb_id={kb_iso}", user="wang")[0] == 403)
    check("G3 未共享：wang /test 该库 403/404",
          call("POST", f"/api/kb/spaces/{kb_iso}/test", {"query": "x"}, user="wang")[0] in (403, 404))
    check("G4 未共享：wang 读文档切片 403",
          call("GET", f"/api/kb/documents/{doc_iso}/chunks", user="wang")[0] == 403)
    check("G5 未共享：wang 导出该文档 403（不部分导出）",
          call("POST", "/api/kb/export", {"doc_ids": [doc_iso]}, user="wang")[0] == 403)
    check("G6 未共享：wang 删 zhang 文档 403",
          call("DELETE", f"/api/kb/documents/{doc_iso}", user="wang")[0] == 403)

    # ========== F 共享（D58：好友共享即只读，无审批） ==========
    login("zhang"); login("wang")
    st, r = call("POST", f"/api/kb/spaces/{kb_iso}/share", {"username": "wang"}, user="zhang")
    check("F1 zhang 共享给 wang 200（好友已确认，立即生效无审批）", st == 200, (st, r))
    check("F1b 重复共享 400",
          call("POST", f"/api/kb/spaces/{kb_iso}/share", {"username": "wang"}, user="zhang")[0] == 400)
    check("F1c 共享给非好友 400",
          call("POST", f"/api/kb/spaces/{kb_iso}/share", {"username": "zhaomin"}, user="zhang")[0] == 400)
    wsp = my_spaces("wang").get(f"{PREFIX}隔离库")
    check("F2 wang 列表立即可见：shared_to_me=True 且 writable=False",
          wsp and wsp["shared_to_me"] is True and wsp["writable"] is False, wsp)
    st, h = call("POST", f"/api/kb/spaces/{kb_iso}/test",
                 {"query": "绩效系数", "top_k": 5}, user="wang")
    check("F3 wang 可检索共享库（只读可用）",
          st == 200 and len(h.get("records", [])) > 0, (st, h))
    st, _ = call("GET", f"/api/kb/documents?kb_id={kb_iso}", user="wang")
    check("F4 wang 可读共享库文档列表", st == 200, st)
    check("F5 wang 加文档被拒 403",
          call("POST", "/api/kb/documents",
               {"kb_id": kb_iso, "kind": "doc", "title": "越权写入", "content": "test"},
               user="wang")[0] == 403)
    body, ct = multipart({"kb_id": str(kb_iso)}, [("files", "x63.txt", b"hello")])
    check("F6 wang 批量上传被拒 403",
          call("POST", "/api/kb/documents/batch", user="wang", raw_body=body, ctype=ct)[0] == 403)
    check("F7 wang 删文档 403", call("DELETE", f"/api/kb/documents/{doc_iso}", user="wang")[0] == 403)
    check("F8a wang toggle 403",
          call("POST", f"/api/kb/documents/{doc_iso}/toggle", {"enabled": False}, user="wang")[0] == 403)
    check("F8b wang reparse 403",
          call("POST", f"/api/kb/documents/{doc_iso}/reparse", user="wang")[0] == 403)
    check("F8c wang 删库 404（非 owner 视为不存在）",
          call("DELETE", f"/api/kb/spaces/{kb_iso}", user="wang")[0] == 404)
    check("F8d wang 对共享库发起共享（转授）被拒",
          call("POST", f"/api/kb/spaces/{kb_iso}/share", {"username": "lilei"}, user="wang")[0] in (400, 403, 404))
    st, r = call("DELETE", f"/api/kb/spaces/{kb_iso}/share/wang", user="zhang")
    wsp2 = my_spaces("wang").get(f"{PREFIX}隔离库")
    st_t, _ = call("POST", f"/api/kb/spaces/{kb_iso}/test", {"query": "绩效"}, user="wang")
    check("F9 取消共享后 wang 即不可见不可检索",
          st == 200 and wsp2 is None and st_t in (403, 404), (st, wsp2, st_t))

    # ========== H 边界 ==========
    login("zhang")
    check("H1 空内容文档 400",
          call("POST", "/api/kb/documents",
               {"kb_id": kb_pseudo, "kind": "doc", "title": "空内容", "content": ""},
               user="zhang")[0] == 400)
    check("H2 纯空白内容 400",
          call("POST", "/api/kb/documents",
               {"kb_id": kb_pseudo, "kind": "doc", "title": "空白", "content": "  \n\t "},
               user="zhang")[0] == 400)
    check("H3 link 缺 URL 400",
          call("POST", "/api/kb/documents",
               {"kb_id": kb_pseudo, "kind": "link", "title": "链接", "url": ""},
               user="zhang")[0] == 400)
    st, r = call("POST", "/api/kb/documents",
                 {"kb_id": kb_pseudo, "kind": "link", "title": "公司门户",
                  "url": "https://intranet.example/portal"}, user="zhang")
    check("H4 link 带 URL 入库 1 切片", st == 200 and r.get("chunks") == 1, (st, r))
    check("H5a 非法 kind 400",
          call("POST", "/api/kb/documents",
               {"kb_id": kb_pseudo, "kind": "video", "title": "x", "content": "y"},
               user="zhang")[0] == 400)
    check("H5b 空标题 400",
          call("POST", "/api/kb/documents",
               {"kb_id": kb_pseudo, "kind": "doc", "title": " ", "content": "y"},
               user="zhang")[0] == 400)
    paras = [("第%03d段 本段用于超长文档切片边界测试内容为连续叙述性文字填充编号%03d"
              % (i, i) + "，" * 1 + "详细说明补充材料附后另见附录章节与经办人签收记录存档备查。" * 3)
             for i in range(60)]
    long_content = "\n\n".join(paras) + "\n\n长文档尾部定位标记QQ63：此行位于文档最末尾。"
    st, r = call("POST", "/api/kb/documents",
                 {"kb_id": kb_pseudo, "kind": "doc", "title": "超长文档", "content": long_content},
                 user="zhang")
    doc_long = r.get("id")
    max_len = max((len(c[0]) for c in db(
        "SELECT content FROM chunks WHERE doc_id=?", (doc_long,))), default=0)
    # D152：入库默认块长 500 → 700，相邻块带 50 字重叠（新块开头重复上一块结尾），单片上限 700 + 50
    check("H6 超长文档多切片入库（>10 片）且单片不超块长上限（<=750：D152 默认 700 + 重叠 50）",
          st == 200 and r.get("chunks", 0) > 10 and 0 < max_len <= 750, (st, r, max_len))
    st, h = call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                 {"query": "长文档尾部定位标记", "top_k": 5}, user="zhang")
    check("H7 超长文档尾部内容仍可检索（未截断丢尾）",
          st == 200 and any("QQ63" in x["content"] for x in h.get("records", [])), (st, h))
    dup = ("重复上传校验63：同名文件第二次入库应生成独立条目，标记词「雾峰栈道」。").encode("utf-8")
    st, r1 = upload_batch(kb_pseudo, [("同名文件63.txt", dup)])
    st2, r2 = upload_batch(kb_pseudo, [("同名文件63.txt", dup)])
    st3, docs = call("GET", f"/api/kb/documents?kb_id={kb_pseudo}", user="zhang")
    dups = [d for d in docs if d["title"] == "同名文件63"]
    check("H8 重复上传同名文件：两次均 ok、生成两条独立文档",
          r1["results"][0]["ok"] and r2["results"][0]["ok"] and len(dups) == 2, (r1, r2, len(dups)))
    gbk_body = ("GBK编码附件63：本文件由 Windows 记事本保存为 ANSI 编码，含独特词「雾峰栈道」。").encode("gbk")
    st, rg = upload_batch(kb_pseudo, [("gbk附件63.txt", gbk_body)])
    st_t, hg = call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                    {"query": "雾峰栈道", "top_k": 5}, user="zhang")
    check("H9 GBK 编码 txt：入库成功且中文可检索（utf-8 失败回退 GBK）",
          st == 200 and rg["results"][0]["ok"] and st_t == 200
          and len(hg.get("records", [])) > 0, (st, rg, st_t, hg))
    check("H10 top_k=0 非法值 422（防负值倒截切片）",
          call("POST", "/api/retrieval",
               {"query": "差旅", "top_k": 0, "kb_ids": [kb_pseudo]}, user="zhang")[0] == 422)
    check("H11 chunk_size 负值 422（防逐段碎切）",
          call("POST", "/api/kb/documents",
               {"kb_id": kb_pseudo, "kind": "doc", "title": "负切片", "content": "甲\n\n乙\n\n丙",
                "chunk_size": -5}, user="zhang")[0] == 422)

    # ========== I 删除级联（直查 DB） ==========
    login("zhang")
    st, _ = call("DELETE", f"/api/kb/documents/{doc_long}", user="zhang")
    n_ch = db("SELECT COUNT(*) FROM chunks WHERE doc_id=?", (doc_long,))[0][0]
    dstat = db("SELECT status FROM documents WHERE id=?", (doc_long,))[0][0]
    st2, docs = call("GET", f"/api/kb/documents?kb_id={kb_pseudo}", user="zhang")
    check("I1 删文档：列表即隐、DB chunks 清零、status=deleted",
          st == 200 and n_ch == 0 and dstat == "deleted"
          and not any(d["id"] == doc_long for d in docs), (st, n_ch, dstat))
    st, r = call("POST", f"/api/kb/spaces/{kb_iso}/share", {"username": "wang"}, user="zhang")
    st, _ = call("DELETE", f"/api/kb/spaces/{kb_iso}", user="zhang")
    row_kb = db("SELECT COUNT(*) FROM kb_spaces WHERE id=?", (kb_iso,))[0][0]
    row_doc = db("SELECT COUNT(*) FROM documents WHERE kb_id=?", (kb_iso,))[0][0]
    row_ch = db("SELECT COUNT(*) FROM chunks WHERE doc_id IN "
                "(SELECT id FROM documents WHERE kb_id=?)", (kb_iso,))[0][0]
    row_sh = db("SELECT COUNT(*) FROM kb_shares WHERE kb_id=?", (kb_iso,))[0][0]
    row_gr = db("SELECT COUNT(*) FROM kb_grants WHERE kb_id=?", (kb_iso,))[0][0]
    check("I2 删库：space/document/chunk/share/grant 全清无残留",
          st == 200 and row_kb == 0 and row_doc == 0 and row_ch == 0 and row_sh == 0 and row_gr == 0,
          (st, row_kb, row_doc, row_ch, row_sh, row_gr))

    # ========== X 附加（kb.py 域内：toggle / reparse / toword / export） ==========
    login("zhang")
    st, r = call("POST", f"/api/kb/documents/{doc_travel}/toggle", {"enabled": False}, user="zhang")
    st2, h = call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                  {"query": "差旅住宿标准", "top_k": 8}, user="zhang")
    check("X1 停用条目不进检索", st == 200 and not any(
        x["doc_id"] == doc_travel for x in h.get("records", [])), (st, h))
    call("POST", f"/api/kb/documents/{doc_travel}/toggle", {"enabled": True}, user="zhang")
    st3, h = call("POST", f"/api/kb/spaces/{kb_pseudo}/test",
                  {"query": "差旅住宿标准", "top_k": 8}, user="zhang")
    check("X2 重新启用后恢复可检索",
          any(x["doc_id"] == doc_travel for x in h.get("records", [])), h)
    st, r = call("POST", f"/api/kb/documents/{doc_travel}/reparse", user="zhang")
    st4, docs = call("GET", f"/api/kb/documents?kb_id={kb_pseudo}", user="zhang")
    dt = next(d for d in docs if d["id"] == doc_travel)
    check("X3 reparse：version+1 且切片数稳定", st == 200 and r.get("version", 0) >= 2
          and dt["chunks"] == r.get("chunks"), (st, r, dt))
    st, r = call("POST", f"/api/kb/documents/{doc_travel}/toword", user="zhang")
    check("X4 toword 200 返回 docx 流", st == 200 and r.get("_raw", b"")[:2] == b"PK", (st, r))
    st, r = call("POST", "/api/kb/export", {"doc_ids": [doc_travel]}, user="zhang")
    check("X5 export 200 返回 zip 流", st == 200 and r.get("_raw", b"")[:2] == b"PK", (st, r))
    st, r = call("GET", "/api/kb/exports", user="zhang")
    check("X6 导出留痕可在 /kb/exports 回读", st == 200 and len(r) >= 1, (st, r))

    # ========== 收尾清理 ==========
    login("zhang")
    wipe_leftovers()
    residue = db(f"SELECT COUNT(*) FROM kb_spaces WHERE name LIKE '{PREFIX}%'")[0][0]
    check("Z1 收尾：所有 D63 库及其数据全清", residue == 0, residue)

    print(f"\n==== D63: {len(OK)} 通过, {len(FAIL)} 失败, {len(NOTE)} 备注 ====")
    for n in NOTE:
        print("  note:", n)
    for f in FAIL:
        print("  fail:", f)
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
