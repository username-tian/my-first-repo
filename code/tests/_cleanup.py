# -*- coding: utf-8 -*-
"""测试造数登记与清理（本轮「自动清理」）：套件造数据时 register()，收尾 run() 删掉。

两种用法：
  1) 套件自己在 main() 末尾（建议 try/finally）调 `run()`——单独跑也能清干净；
  2) run_all.py 在每套结束后统一调 `run()`——套件半路崩了（注册已落日志文件）也能清。
登记会同步落盘到 out/run_all/cleanup_journal.json（进程崩了登记不丢，run() 成功后才清除）。

登记口径（kind → 删除方式）：
  user/ kb/ agent/ sched/ team/ memory/ role/ codelab     → 走平台 API（权限经 _creds 登录）
  convs/ files/ agent_tasks/ research_tasks/ bid_tasks/
  gen_jobs/ doc_jobs/ notifications                        → 直读临时库 SQL（owner + since 时间戳，
                                                             只删 since 之后该 owner 名下的行；
                                                             会话没有删除接口，d66 起就是这个做法）
原则：只删测试造的数据，不碰种子数据。SQL 只在 HANHAI_FORCE_SQLITE=1 + 明确的临时库路径下执行；
拒绝指向仓库生产库 code/server/hanhai.db；对线上 (:8000) 需显式 allow_live=True。
兜底（无登记的套件）：run_all 先 snapshot() 记各表 rowid 高水位与账号清单，结束后 fallback()
删「新增账号（API 级联删）」与「带测试标记（E2E/tmp/dNNN/时间戳 等）的新增行」，其余新增行只报不删。
"""
import datetime as dt
import json
import os
import pathlib
import re
import time
import urllib.error
import urllib.request

import _creds

_DIR = pathlib.Path(__file__).resolve().parent
JOURNAL = pathlib.Path(os.environ.get("HANHAI_CLEANUP_JOURNAL") or
                       _DIR / "out" / "run_all" / "cleanup_journal.json")
DEFAULT_DB = _DIR.parent / "server" / "hanhai.db"          # 生产/开发库，禁止兜底删
SEED_USERS = set(_creds.SEED_USERS) | {"chateval", "d146tmp", "sys", "sec", "admin"}
# 带这类标记的新增行视为测试造的数据（兜底口径）；无标记的只报不删
TAG_RE = re.compile(
    r"(?i)e2e|tmp|演练|测试|验证|自动删除|d\d{2,3}[-_]|d\d{2,3}tmp|cliso|\d{4}[-/]\d{1,2}[-/]\d{1,2}|"
    r"\d{1,2}-\d{1,2} \d{1,2}:\d{2}|xtest|xdel|hax|bugfix|d101x")

_REG = []          # 本次进程内登记
_TOKENS = {}       # username -> token（一次 run 内复用）
_HI_AT_IMPORT = {}  # 模块被导入（=套件开跑）时各表的 rowid 高水位——since_id 以此为基准


def _db_path_safe(db_path):
    if not db_path:
        return None
    p = pathlib.Path(db_path).resolve()
    if str(p) == str(DEFAULT_DB.resolve()):
        return None               # 生产/开发库，禁止兜底删
    return str(p)


def _snapshot_hi():
    path = _db_path_safe(os.environ.get("HANHAI_DB_PATH", ""))
    if not path or not pathlib.Path(path).is_file():
        return
    try:
        import sqlite3
        con = sqlite3.connect(path, timeout=10)
        for t in ("conversations", "file_uploads", "agent_tasks", "research_tasks",
                  "bid_tasks", "gen_jobs", "doc_jobs", "notifications"):
            try:
                _HI_AT_IMPORT[t] = int(con.execute(
                    f"SELECT max(rowid) FROM [{t}]").fetchone()[0] or 0)
            except Exception:
                pass
        con.close()
    except Exception:
        pass


_snapshot_hi()


# ---------- 登记 ----------

def register(kind, **ident):
    """登记一条待删对象。kind 见模块头；ident 至少带 id/username/name 之一 + owner（SQL 类还要 since）。
    SQL 类登记若没给 since_id，且本进程拿得到临时库，自动补「rowid 高水位」——按 id 精确圈定
    本轮新增行，避免分钟粒度时间戳把同分钟内的既有行误圈进来。"""
    ident = dict(ident)
    _HI_TABLE = {"convs": "conversations", "files": "file_uploads", "agent_tasks": "agent_tasks",
                 "research_tasks": "research_tasks", "bid_tasks": "bid_tasks",
                 "gen_jobs": "gen_jobs", "doc_jobs": "doc_jobs", "notifications": "notifications"}
    if kind in _HI_TABLE and ident.get("since_id") is None and not ident.get("_no_hi"):
        # 优先用「模块导入时」的高水位（=套件开跑前，才能圈住本轮新建的行）；
        # register() 发生在套件收尾，此刻的 max(id) 已包含本轮造的数据，不能用
        hid = _HI_AT_IMPORT.get(_HI_TABLE[kind])
        if hid is None:
            hid = hi_id(_HI_TABLE[kind])     # 导入时没拿到库（如后来才设 env）的兜底
        if hid is not None:
            ident["since_id"] = hid
    item = {"kind": kind, "ts": time.time(), **ident}
    _REG.append(item)
    try:
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        data = []
        if JOURNAL.is_file():
            try:
                data = json.loads(JOURNAL.read_text(encoding="utf-8"))
            except Exception:
                data = []
        data.append(item)
        JOURNAL.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass                      # 日志写不进去不拦测试；进程内登记仍在
    return item


def journal_size():
    """当前待清理登记条数（run_all 在每套开始前读，用于识别「套件已自清」）。"""
    try:
        if JOURNAL.is_file():
            return len(json.loads(JOURNAL.read_text(encoding="utf-8")))
    except Exception:
        pass
    return 0


def stamp() -> str:
    """与 conversations/file_uploads/gen_jobs/research/bid 的 created_at 同格式（"%m-%d %H:%M"）。"""
    return dt.datetime.now().strftime("%m-%d %H:%M")


def hi_id(table):
    """表 rowid 高水位（integer pk 当前最大值）；拿不到临时库返回 None（退回时间戳口径）。"""
    path = _db_path_safe(os.environ.get("HANHAI_DB_PATH", ""))
    if not path or not pathlib.Path(path).is_file():
        return None
    try:
        import sqlite3
        con = sqlite3.connect(path, timeout=10)
        v = con.execute(f"SELECT max(rowid) FROM [{table}]").fetchone()[0] or 0
        con.close()
        return int(v)
    except Exception:
        return None


def stamp_hm() -> str:
    """doc_jobs 的 created_at 格式（"%H:%M"）。"""
    return dt.datetime.now().strftime("%H:%M")


def stamp_full() -> str:
    """agent_tasks 的 created_at 格式（"%Y-%m-%d %H:%M:%S"）。"""
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------- HTTP ----------

def _call(method, path, token=None, timeout=30):
    req = urllib.request.Request(_creds.base() + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"err": str(e)[:120]}


def _login_as(user):
    """按账号名推断口令（seed/chateval/d146tmp），登录失败返回 None。"""
    if user in _TOKENS:
        return _TOKENS[user]
    tries = []
    if user in _creds.SEED_USERS:
        tries.append(_creds.seed_pwd(user))
    elif user == "chateval":
        tries.append(_creds.eval_pwd())
    elif user == "d146tmp":
        tries.append(_creds.iso_tmp_pwd())
    token = None
    for p in tries:
        if not p:
            continue
        req_body = json.dumps({"username": user, "password": p}).encode()
        req = urllib.request.Request(_creds.base() + "/api/auth/login", method="POST", data=req_body)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                token = json.loads(r.read() or "{}").get("token")
                break
        except Exception:
            continue
    if token:
        _TOKENS[user] = token
    return token


def _sys_token():
    return _login_as("sunlei")


def _sec_token():
    """账号生命周期归保密管理员（D93）：删号走 zhaomin；sunlei 只有 sys 权限会 403。"""
    if "zhaomin" in _TOKENS:
        return _TOKENS["zhaomin"]
    tok = None
    req_body = json.dumps({"username": "zhaomin", "password": _creds.sec_pwd()}).encode()
    req = urllib.request.Request(_creds.base() + "/api/auth/login", method="POST", data=req_body)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            tok = json.loads(r.read() or "{}").get("token")
    except Exception:
        tok = None
    if tok:
        _TOKENS["zhaomin"] = tok
    return tok


# ---------- API 类删除 ----------

def _api_delete(kind, ident, rep):
    owner = ident.get("owner") or ""
    user = ident.get("username") or ident.get("key") or ""
    if kind == "user":
        tok = _sec_token() or _sys_token()
        if not tok:
            return rep.fail(kind, ident, "sec/sys 登录失败")
        st, r = _call("DELETE", f"/api/admin/users/{user}", tok)
    elif kind == "kb":
        tok = _login_as(owner)
        st, r = (401, {}) if not tok else _call("DELETE", f"/api/kb/spaces/{ident['id']}", tok)
    elif kind == "agent":
        tok = _login_as(owner)
        st, r = (401, {}) if not tok else _call("DELETE", f"/api/agents/{ident['id']}", tok)
    elif kind == "sched":
        tok = _login_as(owner)
        st, r = (401, {}) if not tok else _call("DELETE", f"/api/sched/{ident['id']}", tok)
    elif kind == "team":
        tok = _sec_token() or _sys_token()
        st, r = (401, {}) if not tok else _call("DELETE", f"/api/org/teams/{ident['id']}", tok)
    elif kind == "memory":
        tok = _login_as(owner)
        st, r = (401, {}) if not tok else _call("DELETE", f"/api/memory/{ident['id']}", tok)
    elif kind == "role":
        tok = _sec_token() or _sys_token()
        st, r = (401, {}) if not tok else _call("DELETE", f"/api/roleperm/roles/{ident['key']}", tok)
    elif kind == "codelab":
        tok = _login_as(owner)
        st, r = (401, {}) if not tok else _call("DELETE", f"/api/codelab/project?name={ident['name']}", tok)
    elif kind == "codelab_prefix":
        # 项目名带自动后缀（projB、projB_2…）拿不到精确名：列工作区按前缀删
        tok = _login_as(owner)
        if not tok:
            return rep.fail(kind, ident, "owner 登录失败")
        st, files = _call("GET", "/api/codelab/files", tok)
        tops = sorted({(f.get("name") or "").split("/")[0] for f in (files or [])
                       if (f.get("name") or "").startswith(ident.get("prefix", "")) and "/" in f.get("name", "")})
        n = 0
        for t in tops:
            st2, _r = _call("DELETE", f"/api/codelab/project?name={t}", tok)
            if st2 in (200, 404):
                n += 1
        rep.ok(kind, extra=f"{n}proj")
    else:
        return rep.fail(kind, ident, f"未知 API kind {kind}")
    if st in (200, 404):          # 404=已经不在（前一轮删过 / 级联删了）＝达意
        rep.ok(kind)
    else:
        rep.fail(kind, ident, f"HTTP {st} {str(r)[:100]}")


# ---------- SQL 类删除 ----------

def _sql_delete(kind, ident, rep, db_path, epoch, allow_live=False):
    path = _db_path_safe(db_path)
    if not path:
        return rep.fail(kind, ident, "无可用临时库路径（或指向生产库，拒绝）")
    if os.environ.get("HANHAI_FORCE_SQLITE") != "1" and not allow_live:
        return rep.fail(kind, ident, "HANHAI_FORCE_SQLITE!=1，SQL 清理只对临时 SQLite 开放")
    owner = ident.get("owner")
    since = ident.get("since")
    since_id = ident.get("since_id")
    if kind in ("convs", "files", "agent_tasks", "research_tasks", "bid_tasks",
                "gen_jobs", "doc_jobs", "notifications"):
        if not owner or (since is None and since_id is None):
            return rep.fail(kind, ident, "SQL 类登记需要 owner + since/since_id")
    import sqlite3

    def _flt(extra=""):           # 行圈定：优先 rowid 高水位（精确），否则时间戳（分钟粒度兜底）
        if since_id is not None:
            return " AND id>?" + extra, [owner, int(since_id)]
        return " AND created_at>=?" + extra, [owner, since]

    try:
        con = sqlite3.connect(path, timeout=15)
        cur = con.cursor()
        if kind == "convs":
            f, a = _flt()
            cur.execute("DELETE FROM messages WHERE conv_id IN "
                        "(SELECT id FROM conversations WHERE username=?" + f + ")", a)
            n_msg = cur.rowcount
            cur.execute("DELETE FROM conversations WHERE username=?" + f, a)
            rep.ok(kind, extra=f"{max(cur.rowcount, 0)}conv/{max(n_msg, 0)}msg")
        elif kind == "files":
            f, a = _flt()
            cur.execute("SELECT id,path FROM file_uploads WHERE owner=?" + f, a)
            rows = cur.fetchall()
            n = 0
            for _id, p in rows:
                try:
                    if p and os.path.isfile(p) and os.path.getmtime(p) >= epoch - 5:
                        os.remove(p)
                except OSError:
                    pass
                n += 1
            cur.execute("DELETE FROM file_uploads WHERE owner=?" + f, a)
            rep.ok(kind, extra=f"{n}files")
        elif kind == "agent_tasks":
            f, a = _flt()
            cur.execute("DELETE FROM agent_tasks WHERE username=?" + f, a)
            rep.ok(kind)
        elif kind == "research_tasks":
            f, a = _flt()
            cur.execute("DELETE FROM research_tasks WHERE owner=?" + f, a)
            rep.ok(kind)
        elif kind == "bid_tasks":
            f, a = _flt()
            cur.execute("DELETE FROM bid_tasks WHERE owner=?" + f, a)
            rep.ok(kind)
        elif kind in ("gen_jobs", "doc_jobs"):
            tbl = kind
            f, a = _flt()
            cur.execute(f"SELECT artifact FROM {tbl} WHERE owner=?" + f, a)
            for (p,) in cur.fetchall():
                try:
                    if p and os.path.isfile(p) and os.path.getmtime(p) >= epoch - 5:
                        os.remove(p)
                except OSError:
                    pass
            cur.execute(f"DELETE FROM {tbl} WHERE owner=?" + f, a)
            rep.ok(kind)
        elif kind == "notifications":
            title = ident.get("title")
            if title:
                cur.execute("DELETE FROM notifications WHERE username=? AND title=?", [owner, title])
            elif since_id is not None:
                cur.execute("DELETE FROM notifications WHERE username=? AND id>?",
                            [owner, int(since_id)])
            else:
                cur.execute("DELETE FROM notifications WHERE username=? AND ts>=?", [owner, since])
            rep.ok(kind)
        elif kind == "agent_rows":
            # 按 owner+名字删自建技能/助手（导入技能类套件拿不到 id）；先删共享授权再删本体
            cur.execute("DELETE FROM agent_shares WHERE agent_id IN "
                        "(SELECT id FROM agents WHERE owner=? AND name=?)", [owner, ident["name"]])
            cur.execute("DELETE FROM agents WHERE owner=? AND name=?", [owner, ident["name"]])
            rep.ok(kind)
        elif kind == "doc_rows":
            # 删入库到既有库的测试文档（先 chunks 后 documents，与 admin 级联同序）
            cur.execute("DELETE FROM chunks WHERE doc_id IN "
                        "(SELECT id FROM documents WHERE kb_id=? AND title=?)",
                        [ident["kb_id"], ident["title"]])
            cur.execute("DELETE FROM documents WHERE kb_id=? AND title=?",
                        [ident["kb_id"], ident["title"]])
            rep.ok(kind)
        else:
            return rep.fail(kind, ident, f"未知 SQL kind {kind}")
        con.commit()
        con.close()
    except Exception as e:
        rep.fail(kind, ident, str(e)[:140])


# ---------- run() ----------

class _Report:
    def __init__(self):
        self.ok_n = {}
        self.failures = []

    def ok(self, kind, extra=""):
        self.ok_n[kind] = self.ok_n.get(kind, 0) + 1
        print(f"  [cleanup] {kind} ok {extra}".rstrip())

    def fail(self, kind, ident, why):
        self.failures.append({"kind": kind, "ident": ident, "why": why})
        print(f"  [cleanup] {kind} FAIL: {why}")


def run(base=None, db_path=None, allow_live=False):
    """清空登记（进程内 + 日志文件），逐条删除。返回 {"ok":…, "fail":…}；不抛异常。"""
    items = list(_REG)
    try:
        if JOURNAL.is_file():
            seen = {json.dumps(x, sort_keys=True, ensure_ascii=False) for x in items}
            for x in json.loads(JOURNAL.read_text(encoding="utf-8")):
                k = json.dumps(x, sort_keys=True, ensure_ascii=False)
                if k not in seen:
                    items.append(x)
                    seen.add(k)
    except Exception:
        pass
    if base:
        os.environ["BASE"] = base
    rep = _Report()
    epoch = min([x.get("ts", time.time()) for x in items], default=time.time())
    # 先删具体对象，最后删账号（账号删除会级联其名下数据）
    order = {"kb": 0, "agent": 0, "sched": 0, "team": 0, "memory": 0, "role": 0,
             "codelab": 0, "user": 2}
    items.sort(key=lambda x: order.get(x["kind"], 1))
    for ident in items:
        kind = ident["kind"]
        try:
            if kind in ("convs", "files", "agent_tasks", "research_tasks", "bid_tasks",
                        "gen_jobs", "doc_jobs", "notifications", "agent_rows", "doc_rows"):
                _sql_delete(kind, ident, rep, db_path, epoch, allow_live=allow_live)
            elif kind == "user":
                _api_delete(kind, ident, rep)
            else:
                _api_delete(kind, ident, rep)
        except Exception as e:
            rep.fail(kind, ident, str(e)[:140])
    # 清空登记与日志文件（删除是幂等的：404 视为成功；个别失败项下次 run_all 再试时
    # 由套件重新登记或由兜底 snapshot 覆盖——日志只保留最近一次，避免无限重放）
    _REG.clear()
    try:
        if JOURNAL.is_file():
            JOURNAL.write_text("[]", encoding="utf-8")
    except Exception:
        pass
    return {"ok": rep.ok_n, "fail": rep.failures}


# ---------- 兜底：行数快照 ----------

DATA_TABLES = ("conversations", "messages", "agents", "agent_shares", "agent_tasks",
               "research_tasks", "bid_tasks", "gen_jobs", "doc_jobs", "file_uploads",
               "notifications", "memories", "sched_tasks", "sched_runs", "kb_spaces",
               "documents", "friendships", "kb_shares", "kb_grants", "account_requests")
_OWNER_COL = {"conversations": "username", "agents": "owner",
              "agent_tasks": "username", "research_tasks": "owner", "bid_tasks": "owner",
              "gen_jobs": "owner", "doc_jobs": "owner", "file_uploads": "owner",
              "notifications": "username", "memories": "username", "sched_tasks": "username"}


def snapshot(db_path):
    """各表 rowid 高水位 + 现有账号清单（run_all 每套开始前调）。非 SQLite/库不存在返回 None。"""
    path = _db_path_safe(db_path)
    if not path or not pathlib.Path(path).is_file():
        return None
    import sqlite3
    con = sqlite3.connect(path, timeout=15)
    cur = con.cursor()
    tables = [r[0] for r in cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    hi = {}
    for t in tables:
        try:
            hi[t] = cur.execute(f"SELECT max(rowid) FROM [{t}]").fetchone()[0] or 0
        except Exception:
            pass
    try:
        users = [r[0] for r in cur.execute("SELECT username FROM users").fetchall()]
    except Exception:
        users = []
    con.close()
    return {"hi": hi, "users": users, "ts": time.time()}


def fallback(db_path, snap, allow_live=False):
    """兜底清理：删新增账号（API 级联）+ 带测试标记的新增行；其余新增行只报不删。"""
    out = {"users_deleted": [], "rows_deleted": {}, "left": {}}
    path = _db_path_safe(db_path)
    if not path or not snap:
        out["error"] = "无临时库快照"
        return out
    import sqlite3
    con = sqlite3.connect(path, timeout=15)
    cur = con.cursor()
    # 1) 新增账号：优先 API 删（级联最全），API 不通再 SQL 兜底
    try:
        users_now = [r[0] for r in cur.execute("SELECT username FROM users").fetchall()]
    except Exception:
        users_now = []
    new_users = [u for u in users_now if u not in set(snap["users"])]
    for u in new_users:
        tok = _sec_token() or _sys_token()
        st = 0
        if tok:
            st, _r = _call("DELETE", f"/api/admin/users/{u}", tok)
        if st in (200, 404):
            out["users_deleted"].append(u)
        elif os.environ.get("HANHAI_FORCE_SQLITE") == "1":
            try:
                cur.execute("DELETE FROM users WHERE username=? AND role='user'", [u])
                if cur.rowcount:
                    out["users_deleted"].append(u)
                    con.commit()
            except Exception:
                pass
    # 2) 新增行：属于新增账号或带测试标记的删掉，其余只报。messages 不直扫（随 conversations 连带删）
    for t in DATA_TABLES:
        if t == "messages":
            continue
        base_id = snap["hi"].get(t, 0)
        try:
            rows = cur.execute(f"SELECT rowid, * FROM [{t}] WHERE rowid>?", [base_id]).fetchall()
        except Exception:
            continue
        if not rows:
            continue
        cols = [d[0] for d in cur.execute(f"SELECT * FROM [{t}] LIMIT 0").description]
        owner_i = cols.index(_OWNER_COL[t]) if _OWNER_COL.get(t) in cols else None
        text_i = [i for i, c in enumerate(cols)
                  if c in ("title", "name", "goal", "input_name", "filename", "content", "query")]
        keep, drop = [], []
        for r in rows:
            owner = r[owner_i] if owner_i is not None else ""
            hay = " ".join(str(r[i]) for i in text_i if i < len(r))
            if (owner and owner not in snap["users"]) or TAG_RE.search(hay):
                drop.append(r[0])
            else:
                keep.append(r[0])
        for rid in drop:
            try:
                if t == "conversations":
                    cur.execute("DELETE FROM messages WHERE conv_id=?", [rid])
                cur.execute(f"DELETE FROM [{t}] WHERE rowid=?", [rid])
                out["rows_deleted"][t] = out["rows_deleted"].get(t, 0) + 1
            except Exception:
                pass
        if keep:
            out["left"][t] = len(keep)
    # 新增 messages（会话本身没被删的）只计数上报
    try:
        n = cur.execute("SELECT count(*) FROM messages WHERE rowid>?",
                        [snap["hi"].get("messages", 0)]).fetchone()[0]
        if n:
            out["left"]["messages"] = n
    except Exception:
        pass
    con.commit()
    con.close()
    return out
