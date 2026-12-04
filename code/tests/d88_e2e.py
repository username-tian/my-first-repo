# -*- coding: utf-8 -*-
"""D88 E2E：会话重命名 + 编辑重发联动标题。

背景（用户截图实锤）：历史会话标题取自首问前 32 字，首问 IME 半拼打错字
（「生辰一条龙的托i按」）标题跟着错，且界面无任何自助修正入口；技能列表
另有 E2E 残留（「回归测试技能3971」，已另行清理）。

断言：PATCH 重命名生效+审计+边界 400/越权 404；编辑重发改的是会话首问时
标题同步更新（DB 真值），非首问编辑不动标题；前端铅笔入口存在。
账号：sec 现场建 d88tmp，结束回收。
"""
import json
import os
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
PWD_SEC = creds.sec_pwd()
TMP, TMP_PWD = "d88tmp", creds.tagged_pwd("88")
OK, FAIL = [], []


def call(m, p, b=None, t=None, timeout=300, raw=False):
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


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("[PASS] " if cond else "[FAIL] ") + name + ("" if cond else f"  <<< {str(extra)[:240]}"))


def login(u, p):
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, ("登录失败", st)
    return r["token"]


def chat_open(t, query, conv_id=None, regen=False, regen_query=""):
    """发一轮对话 → 返回 conv_id（读到 meta 帧即可断开：本轮断言不依赖回答正文）。"""
    body = {"query": query, "kb_ids": [], "think": False}
    if conv_id:
        body["conv_id"] = conv_id
    if regen:
        body.update({"regen": True, "regen_query": regen_query})
    st, raw = call("POST", "/api/chat/stream", body, t, raw=True)
    txt = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else ""
    conv = next((json.loads(ln[6:]).get("conv_id")
                 for ln in txt.splitlines()
                 if ln.startswith("data: ") and '"meta"' in ln), None)
    return st, conv


def conv_title(conv_id):
    from _db import db_conn
    db = db_conn()
    t = db.execute("SELECT title FROM conversations WHERE id=?", (conv_id,)).fetchone()
    db.close()
    return t[0] if t else None


def audit_has(marker):
    from _db import db_conn
    db = db_conn()
    n = db.execute('SELECT COUNT(*) FROM audit_logs WHERE action=? AND "object" LIKE ?',
                   ("conv_rename", f"%{marker}%")).fetchone()[0]
    db.close()
    return n


def main():
    t_sec = login("zhaomin", PWD_SEC)
    call("POST", "/api/admin/users",
         {"username": TMP, "display_name": "D88测试", "dept": "测试部",
          "role": "user", "password": TMP_PWD}, t=t_sec)
    tok = login(TMP, TMP_PWD)

    # ---- T1 重命名：改标题生效 + 审计 ----
    st, conv = chat_open(tok, "D88首问：会话标题从首问截取")
    check("T1a 新会话标题=首问前缀", st == 200 and conv and
          (conv_title(conv) or "").startswith("D88首问"), conv_title(conv))
    st, r = call("PATCH", f"/api/chat/convs/{conv}",
                 {"title": "D88重命名后的标题"}, t=tok)
    check("T1b PATCH 重命名 200", st == 200 and r.get("title") == "D88重命名后的标题", (st, r))
    check("T1c DB 标题已更新", conv_title(conv) == "D88重命名后的标题")
    st, rows = call("GET", "/api/chat/history", t=tok)
    check("T1d history 列表返回新标题",
          any(c["title"] == "D88重命名后的标题" for c in rows))
    check("T1e 审计 conv_rename", audit_has("D88重命名后的标题") >= 1)

    # ---- T2 边界与越权 ----
    st, _ = call("PATCH", f"/api/chat/convs/{conv}", {"title": "   "}, t=tok)
    check("T2a 空标题 400", st == 400, st)
    st, _ = call("PATCH", f"/api/chat/convs/{conv}", {"title": "长" * 41}, t=tok)
    check("T2b 超长标题 400", st == 400, st)
    st, _ = call("PATCH", "/api/chat/convs/2254", {"title": "越权改名"}, t=tok)
    check("T2c 他人会话 404", st == 404, st)

    # ---- T3 编辑重发联动：改会话首问 → 标题同步 ----
    st, conv3 = chat_open(tok, "D88乱码扥i按测试首问")
    before = conv_title(conv3)
    st, _ = chat_open(tok, "D88改写后的首问：标题应跟着变", conv_id=conv3,
                      regen=True, regen_query="D88改写后的首问：标题应跟着变")
    after = conv_title(conv3)
    check("T3 编辑首问 → 标题同步更新",
          st == 200 and after == "D88改写后的首问：标题应跟着变", (before, after))

    # ---- T4 非首问编辑不动标题 ----
    st, _ = chat_open(tok, "D88第二条提问：编号问题", conv_id=conv3)
    t_before = conv_title(conv3)
    st, _ = chat_open(tok, "D88第二条改写：不影响标题", conv_id=conv3,
                      regen=True, regen_query="D88第二条改写：不影响标题")
    check("T4 编辑非首问 → 标题不变", st == 200 and conv_title(conv3) == t_before,
          (t_before, conv_title(conv3)))

    # ---- T5 源码锚点 ----
    cp = open(r"E:\hanhai\code\server\hanhai_server\routers\chat.py", encoding="utf-8").read()
    check("T5a 后端重命名端点+审计", 'patch("/chat/convs' in cp and "conv_rename" in cp)
    check("T5b 首问联动标题", "_first_uid == last_user.id" in cp)
    # 2026-11-24 工作台改版：会话列表由 Chat.vue 迁入应用侧栏（Layout.vue），重命名铅笔随之迁移
    lv = open(r"E:\hanhai\code\portal\src\views\Layout.vue", encoding="utf-8").read()
    check("T5c 侧栏铅笔入口+renameConv", "renameConv(c)" in lv and 'title="重命名"' in lv)

    call("DELETE", f"/api/admin/users/{TMP}", t=t_sec)

    print(f"\n==== D88: {len(OK)} PASS / {len(FAIL)} FAIL ====")
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
