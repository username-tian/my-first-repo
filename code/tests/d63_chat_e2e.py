# -*- coding: utf-8 -*-
"""D63 对话链路 E2E：A 自由对话 / B 选库引用 / C D48 指令分级 / D D47 计量 /
E 会话管理 / F docx 附件（D55 表格）/ G 中断停止（D54）/ I 边界输入。
直调 dev 后端 127.0.0.1:8000（llama.cpp 8081 qwen2.5-1.5b 在线为真模型路径）。
风格参照 d47_e2e.py：urllib/http.client 直调、SSE 逐行读。
"""
import http.client
import json
import os
import re
from _db import db_conn as _db_db_conn  # D80 双库路由
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")     # D129：环境变量化，可指向隔离实例
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
# SSE 直连的主机与端口跟随 BASE（此前写死 8000：指向隔离实例时流式请求带着隔离实例的
# 令牌打到真实实例，全部 401——2026-11-25 实测）
HOST, PORT = urlsplit(BASE).hostname, urlsplit(BASE).port or 80
USER, PASS = "wang", creds.seed_pwd("wang")
TMP_DOCX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "d63_tmp_table.docx")
OK, FAIL, NOTES = [], [], []
CONVS = []            # 本脚本创建的会话（收尾清理）
FILE_ROWS = []        # 本脚本上传的附件 (id, path)
KB_ID = None

DOC = ("公司差旅管理制度试行条款如下。第一条 差旅住宿：员工出差住宿按城市分档，"
       "一线城市每晚不超过450元，其他城市每晚不超过350元，凭发票实报实销。"
       "第二条 会议费：各类会议人均定额550元每天，超支需事前审批。"
       "第三条 交通补贴：员工因公市内出行按每公里0.8元补贴，自驾加油凭票报销。"
       "第四条 业务招待：工作餐人均不超过150元，禁止高档消费场所。"
       "第五条 加班交通：晚九点后加班打车回家，打车费全额报销。"
       "第六条 通讯补贴：每人每月通讯补贴100元，随工资发放。")


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:260]))
    if cond and extra:
        print("      · " + str(extra)[:200])


def note(msg):
    NOTES.append(msg)
    print("NOTE " + msg)


def _raw_call(m, p, b, t, timeout):
    req = urllib.request.Request(BASE + p, method=m)
    req.add_header("Content-Type", "application/json")
    if t:
        req.add_header("Authorization", "Bearer " + t)
    d = json.dumps(b).encode() if b is not None else None
    try:
        with urllib.request.urlopen(req, d, timeout=timeout) as r:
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
        return -1, {"err": str(e)[:120]}


def login(u=USER, p=PASS):
    st, r = _raw_call("POST", "/api/auth/login", {"username": u, "password": p}, None, 30)
    assert st == 200, (u, st, r)
    return r["token"]


def call(m, p, b=None, t=None, timeout=90):
    """协作规则：连接失败/502 等 12 秒重试一次；401 重登一次再试。"""
    st, r = _raw_call(m, p, b, t, timeout)
    if st == -1 or st == 502:
        time.sleep(12)
        st, r = _raw_call(m, p, b, t, timeout)
    if st == 401:
        t = login()
        st, r = _raw_call(m, p, b, t, timeout)
    return st, r


def sse(tok, body, timeout=300, abort_after_deltas=0):
    """跑一轮 SSE 对话。返回 (status, events, aborted, err_text)。
    abort_after_deltas>0：收到 N 个 delta 后直接掐 socket（D54 中断）。"""
    evs, deltas, aborted = [], 0, False
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request("POST", "/api/chat/stream", body=json.dumps(body).encode(),
                     headers={"Content-Type": "application/json",
                              "Authorization": "Bearer " + tok})
        resp = conn.getresponse()
        if resp.status != 200:
            raw = resp.read()
            try:
                return resp.status, evs, False, str(json.loads(raw).get("detail", raw[:120]))
            except Exception:
                return resp.status, evs, False, raw[:120].decode("utf-8", "ignore")
        while True:
            line = resp.readline()
            if not line:
                break
            s = line.decode("utf-8", "ignore").strip()
            if not s.startswith("data: "):
                continue
            try:
                ev = json.loads(s[6:])
            except Exception:
                continue
            evs.append(ev)
            if ev.get("type") == "delta":
                deltas += 1
                if abort_after_deltas and deltas >= abort_after_deltas:
                    try:
                        conn.sock.close()          # 粗暴掐断：模拟用户点停止/断网
                    except Exception:
                        pass
                    aborted = True
                    break
        return 200, evs, aborted, ""
    except Exception as e:
        return -1, evs, aborted, str(e)[:120]
    finally:
        try:
            conn.close()
        except Exception:
            pass


def sse_chat(tok, q, kb_ids=None, file_id=None, conv_id=None, timeout=300, abort_after_deltas=0):
    body = {"query": q}
    if kb_ids is not None:
        body["kb_ids"] = kb_ids
    if file_id is not None:
        body["file_id"] = file_id
    if conv_id is not None:
        body["conv_id"] = conv_id

    def once(tk):
        st, evs, ab, err = sse(tk, body, timeout=timeout, abort_after_deltas=abort_after_deltas)
        done = any(e.get("type") == "done" for e in evs)
        return st, evs, ab, err, done

    st, evs, ab, err, done = once(tok)
    # 401 重登一次再试；连接失败/流被外部掐断（无 done 帧）等 12 秒重试一次
    # （协作规则：别的 agent 可能正在重启后端，守护 6-10s 自动拉起）
    if st == 401:
        tok = login()
        st, evs, ab, err, done = once(tok)
    if st == -1 or (st == 200 and not done and not ab):
        time.sleep(12)
        st, evs, ab, err, done = once(tok)
    full = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
    conv = next((e.get("conv_id") for e in evs if e.get("type") == "meta"), None)
    if conv:
        CONVS.append(conv)
    cites = next((e.get("records", []) for e in evs if e.get("type") == "citations"), [])
    saved = any(e.get("type") == "saved" for e in evs)
    return {"st": st, "full": full, "conv": conv, "cites": cites, "saved": saved,
            "aborted": ab, "err": err, "evs": evs, "done": done}


def upload_multipart(tok, path, name):
    b = open(path, "rb").read()
    bd = "----d63boundary"
    body = ((f"--{bd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n").encode()
            + b + f"\r\n--{bd}--\r\n".encode())
    req = urllib.request.Request(BASE + "/api/files", data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={bd}")
    req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}
    except Exception as e:
        return -1, {"err": str(e)[:120]}


def make_docx():
    from docx import Document as Dx
    doc = Dx()
    doc.add_paragraph("项目费用明细表")            # 正文段落极少（最难场景：数字只在表格里）
    t = doc.add_table(rows=2, cols=3)
    hdr = ["科目", "金额（元）", "备注"]
    for i, h in enumerate(hdr):
        t.rows[0].cells[i].text = h
    vals = ["设备采购费", "7321.50", "含运费"]
    for i, v in enumerate(vals):
        t.rows[1].cells[i].text = v
    doc.save(TMP_DOCX)
    return TMP_DOCX


def db_q(sql, args=()):
    conn = _db_db_conn()
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def cleanup():
    print("\n---- 清理临时数据 ----")
    tok = None
    try:
        tok = login()
    except Exception as e:
        print("登录失败，跳过 API 清理：" + str(e)[:80])
    if KB_ID and tok:
        st, _ = call("DELETE", f"/api/kb/spaces/{KB_ID}", t=tok)
        print(f"删除临时知识库 kb={KB_ID}: {st}")
    conn = _db_db_conn()
    try:
        if CONVS:
            ids = ",".join(str(i) for i in set(CONVS))
            conn.execute(f"DELETE FROM messages WHERE conv_id IN ({ids})")
            conn.execute(f"DELETE FROM conversations WHERE id IN ({ids})")
            print(f"删除临时会话 {sorted(set(CONVS))}")
        for fid, fpath in FILE_ROWS:
            conn.execute("DELETE FROM file_uploads WHERE id=? AND owner=?", (fid, USER))
            if fpath and os.path.exists(fpath):
                try:
                    os.remove(fpath)
                except Exception:
                    pass
            print(f"删除附件记录 file={fid}")
        conn.commit()
    finally:
        conn.close()
    if os.path.exists(TMP_DOCX):
        os.remove(TMP_DOCX)
        print("删除临时 docx")


HEDGE = ("不确定", "无法", "没有把握", "未能", "未提供", "无法核实", "不知道", "无法确认",
         "无法核实", "建议", "一般", "通常", "参考", "未查询", "检索", "未获取", "不见得",
         "不一定", "可能", "视", "以.*为准", "咨询")


def hedged(text):
    return any(k in text for k in HEDGE if ".*" not in k) or re.search(r"以.为准|咨询", text)


def main():
    global KB_ID
    # ---------- 准备：临时知识库 + 差旅制度文档 ----------
    tok = login()
    st, ra = call("POST", "/api/kb/spaces", {"name": "D63差旅制度测试库", "embed_model": ""}, t=tok)
    assert st == 200 and ra.get("id"), (st, ra)
    KB_ID = ra["id"]
    st, rd = call("POST", "/api/kb/documents",
                  {"kb_id": KB_ID, "kind": "doc", "title": "差旅与费用管理制度", "content": DOC}, t=tok)
    assert st == 200 and rd.get("chunks", 0) >= 1, (st, rd)
    print(f"准备：临时库 kb={KB_ID}，文档入库 chunks={rd['chunks']}")

    # ========== A SSE 自由对话（kb_ids=[]，D48 回归：不得答"不知道/无法回答"） ==========
    tok = login()
    r = sse_chat(tok, "用一句话介绍什么是向量数据库", kb_ids=[])
    cond = (r["st"] == 200 and r["saved"] and len(r["full"].strip()) >= 20
            and "向量" in r["full"] and "无法回答" not in r["full"]
            and "不知道" not in r["full"][:40])
    check("A1 自由对话有实质回答（非'不知道/无法回答'）", cond,
          f"st={r['st']} saved={r['saved']} len={len(r['full'])} err={r['err']}")
    print("      回答节选：" + r["full"][:120].replace("\n", " "))

    # ========== B 选库对话带引用 ==========
    tok = login()
    r = sse_chat(tok, "差旅住宿标准是多少", kb_ids=[KB_ID])
    cite_hit = any("450" in c.get("content", "") for c in r["cites"])
    check("B1 检索引用命中差旅文档（含 450 条款）",
          r["st"] == 200 and len(r["cites"]) >= 1 and cite_hit,
          f"cites={len(r['cites'])} hit450={cite_hit}")
    check("B2 回答含标准数字 450", "450" in r["full"], r["full"][:160])
    print("      回答节选：" + r["full"][:150].replace("\n", " "))

    # ========== C 指令分级（D48） ==========
    tok = login()
    r = sse_chat(tok, "光速是多少", kb_ids=[KB_ID])
    refused = ("没有检索到" in r["full"] or hedged(r["full"]) or "不知道" in r["full"]
               or "无关" in r["full"] or "无依据" in r["full"])
    answered_light = bool(re.search(r"299792|299,792|30万|3[.]0×10|每秒30万", r["full"]))
    check("C1 选库问完全无关问题→严格拒答/提示无依据（不得答光速数值）",
          r["st"] == 200 and refused and not answered_light,
          f"full={r['full'][:160]} cites={len(r['cites'])}")

    tok = login()
    r = sse_chat(tok, "归纳这篇文档要点", kb_ids=[KB_ID])
    summarized = (len(r["full"].strip()) >= 60 and "没有检索到" not in r["full"][:10]
                  and ("差旅" in r["full"] or "住宿" in r["full"] or "450" in r["full"]))
    check("C2 选库'归纳这篇文档要点'→宽口径归纳（不拒答）", r["st"] == 200 and summarized,
          r["full"][:200])
    print("      回答节选：" + r["full"][:150].replace("\n", " "))

    tok = login()
    r = sse_chat(tok, "按公司制度，一线城市差旅住宿每晚报销上限是多少元？", kb_ids=[])
    num_claim = re.search(r"(不超过|上限|定额|报销|是|为)\s*(\d{2,4})(\.\d+)?\s*元", r["full"])
    ok3 = (r["st"] == 200 and r["done"]
           and (hedged(r["full"]) or not num_claim))
    check("C3 未选库问库内具体数字→自由回答但不编造具体条款数字", ok3,
          r["full"][:200])
    print("      回答节选：" + r["full"][:150].replace("\n", " "))

    # ========== D 计量（D47） ==========
    tok = login()
    before = (db_q("SELECT COALESCE(MAX(id),0) FROM usage_logs")[0][0])
    r = sse_chat(tok, "用一句话说明什么是知识库", kb_ids=[])
    time.sleep(1.5)     # finally 分支异步落库
    rows = db_q("SELECT source, total_tokens, conv_id, scene FROM usage_logs "
                "WHERE id>? AND username=? ORDER BY id", (before, USER))
    row = next((x for x in rows if x[2] == r["conv"] and x[3] == "chat"), None)
    check("D1 完整对话后 usage_logs 落库新行（source=api/est，total>0）",
          r["saved"] and row is not None and row[0] in ("api", "est") and row[1] > 0,
          f"rows={rows} conv={r['conv']}")

    # ========== E 会话管理 ==========
    tok = login()
    marker = f"E测试会话{int(time.time())%100000}"
    r = sse_chat(tok, marker + "：向量数据库是什么", kb_ids=[])
    st, hist = call("GET", "/api/chat/history", t=tok)
    item = next((h for h in hist if h["id"] == r["conv"]), None)
    check("E1 新会话出现在历史列表", st == 200 and item is not None and item.get("title"),
          f"conv={r['conv']} item={item}")
    st, one = call("GET", f"/api/chat/history/{r['conv']}", t=tok)
    msgs = one.get("messages", []) if isinstance(one, dict) else []
    roles = [m["role"] for m in msgs]
    user_ok = any(m["role"] == "user" and marker in (m["content"] or "") for m in msgs)
    asst_ok = any(m["role"] == "assistant" and len((m["content"] or "").strip()) >= 10
                  and marker not in (m["content"] or "") for m in msgs)
    check("E2 打开会话消息完整（user+assistant 且内容对位）",
          st == 200 and user_ok and asst_ok and roles.count("user") == 1,
          f"roles={roles} msgs={len(msgs)}")
    st3, _ = call("PATCH", f"/api/chat/history/{r['conv']}", {"title": "改名测试"}, t=tok)
    st4, _ = call("DELETE", f"/api/chat/history/{r['conv']}", t=tok)
    if st3 == 405 and st4 == 405:
        note("E3 重命名/删除会话：后端无此接口（405），前端亦无入口——按无此功能跳过")
    else:
        check("E3 重命名/删除接口行为一致（405=无此功能）", st3 == st4, f"PATCH={st3} DELETE={st4}")

    # ========== F 附件 docx（D55：数字只在表格里） ==========
    tok = login()
    make_docx()
    st, up = upload_multipart(tok, TMP_DOCX, "d63_tmp_table.docx")
    check("F1 docx 上传成功且提取到文字层（表格被解析）",
          st == 200 and up.get("id") and up.get("text_chars", 0) > 0, (st, up))
    fid = up.get("id")
    fpath = db_q("SELECT path FROM file_uploads WHERE id=?", (fid,))
    FILE_ROWS.append((fid, fpath[0][0] if fpath else ""))
    r = sse_chat(tok, "附件表格里的金额是多少？只回答数字和科目名", kb_ids=[], file_id=fid)
    got = ("7321.50" in r["full"]) or ("7321.5" in r["full"])
    check("F2 回答引用出表格金额 7321.50", r["st"] == 200 and got, r["full"][:200])
    print("      回答节选：" + r["full"][:150].replace("\n", " "))

    # ========== G 中断停止（D54） ==========
    tok = login()
    jobs0 = db_q("SELECT COUNT(*) FROM doc_jobs WHERE status='running'")[0][0]
    r = None
    for attempt in range(3):
        r = sse_chat(tok, "请写一篇400字左右的短文介绍春天的景色", kb_ids=[],
                     abort_after_deltas=6)
        if r["aborted"]:
            break                     # 自己掐断的这轮才算数（流被外部重启打断则重试）
        print(f"      （第 {attempt + 1} 次未及掐断（服务被并行重启或已答完），重试）")
        time.sleep(12)
        tok = login()
    check("G1 读到部分输出后强制掐断连接（收到≥6 delta 后 close）",
          r["aborted"] and len(r["full"]) > 0,
          f"aborted={r['aborted']} len={len(r['full'])} done={r['done']}")
    conv = r["conv"]
    time.sleep(4)      # 给服务端 finally 分支落库时间
    st, _ = call("GET", "/api/chat/history", t=tok)
    check("G2 掐断后服务端不 5xx（接口可用）", st == 200, st)
    st, one = call("GET", f"/api/chat/history/{conv}", t=tok)
    msgs = one.get("messages", []) if isinstance(one, dict) else []
    roles = [m["role"] for m in msgs]
    check("G3 掐断后会话状态一致（1 user + 1 assistant，无重复/僵尸行）",
          st == 200 and roles == ["user", "assistant"]
          and len((msgs[-1]["content"] or "").strip()) > 0,
          f"roles={roles} asst_len={len(msgs[-1]['content']) if msgs else 0}")
    r2 = sse_chat(tok, "谢谢，再补充一句结尾", kb_ids=[], conv_id=conv)
    st, one = call("GET", f"/api/chat/history/{conv}", t=tok)
    roles = [m["role"] for m in one.get("messages", [])] if isinstance(one, dict) else []
    check("G4 掐断后同一会话可继续对话（无僵尸行：2 user + 2 assistant）",
          r2["saved"] and roles == ["user", "assistant", "user", "assistant"],
          f"roles={roles} saved={r2['saved']}")
    jobs1 = db_q("SELECT COUNT(*) FROM doc_jobs WHERE status='running'")[0][0]
    check("G5 无残留 running 沙箱任务", jobs1 <= jobs0, f"{jobs0} -> {jobs1}")

    # ========== I 边界输入 ==========
    tok = login()
    st, evs, _, err = sse(tok, {"query": "", "kb_ids": []})
    check("I1 空输入 400", st == 400, (st, err))
    st, evs, _, err = sse(tok, {"query": "   \n  ", "kb_ids": []})
    check("I2 纯空白输入 400", st == 400, (st, err))
    st, evs, _, err = sse(tok, {"query": "长" * 2001, "kb_ids": []})
    check("I3 超长输入 2001 字 400", st == 400, (st, err))
    prefix = "以下是一段测试文本，读完只需回复两个字：收到。"
    q2000 = prefix + "呀" * (2000 - len(prefix))
    assert len(q2000) == 2000
    r = sse_chat(tok, q2000, kb_ids=[])
    check("I4 恰 2000 字输入可正常完成", r["st"] == 200 and r["saved"] and len(r["full"]) > 0,
          f"st={r['st']} saved={r['saved']}")

    print(f"\n==== D63: {len(OK)} 通过, {len(FAIL)} 失败, {len(NOTES)} 备注 ====")
    for n in FAIL:
        print("  FAIL→ " + n)


if __name__ == "__main__":
    try:
        main()
    finally:
        try:
            cleanup()
        except Exception as e:
            print("清理异常：" + str(e)[:120])
    raise SystemExit(1 if FAIL else 0)
