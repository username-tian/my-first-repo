# -*- coding: utf-8 -*-
"""PostgreSQL 升级演练（D160）——用项目自带的 PostgreSQL 二进制在本机另起一个临时实例（127.0.0.1:54329，
临时数据目录），全程不碰真实库的数据；对真实库只做一次只读的「仅结构」导出。

  0. initdb + pg_ctl 起临时实例；建一个与线上同权限的业务角色（非超管、不可建库）
  A. 线上库的真实结构（pg_dump --schema-only，只读）→ 还原到临时实例
     → 新代码 migrate status / upgrade（老库纳入版本管理）→ 结构差异只允许是「新增」
     → 新代码起服务 → healthz / 登录 / 审计链 / 系统状态
     （还原时导出文件里带着 CREATE EXTENSION IF NOT EXISTS vector，应用角色不是扩展属主，
       这一行必然报 must be owner of extension，属于预期；只把其他 ERROR 行算失败）
  B. 旧版本（默认 git HEAD，迁移框架之前）的服务端在临时实例建库 + 播种子 + 登录造审计
     → 新代码 migrate upgrade → 表结构指纹与各表行数不变 → 起服务做接口验证
  C. 空库 → migrate upgrade → 全部迁移执行并「登记满」（条数取自 migrate status 的
     待执行数 / schema_migrations 行数，不写死）→ 起服务
  最后：停实例、删临时数据目录

用法：python -X utf8 code/tests/pg_rehearsal.py [旧版本引用]
  旧版本引用只允许 [A-Za-z0-9_./-]（且不以 - 开头），用于 git archive <引用> code/server，默认 HEAD。
结果写 code/tests/out/pg_rehearsal/rehearsal.log（该目录已 gitignore）。输出不打印任何口令。
真实库连接参数经 sys.path 导入同目录 _db（_db._pg_url()）只读读取；读不到就跳过 A 段（SQLite 开发机）。
新代码从当前工作区镜像到 WORK/new（不写线上 uploads）。只访问本机四个固定端口的隔离实例。

安全写法（入库版，替代临时目录里的字符串拼接旧版）：
  - HTTP 一律 http.client.HTTPConnection，主机是写死的常量 127.0.0.1；只有端口与路径是参数，
    且路径必须匹配 _PATH_OK 白名单（/healthz 与 /api/ 下的接口）——不存在按 URL 字符串发请求的入口；
  - WORK 之下的服务日志与 git 归档包由 tempfile.NamedTemporaryFile 起名（目录固定在 WORK），
    其余要写到 WORK 之下的路径一律过 under_work()（resolve 后必须仍在 WORK 内）；
  - 库名 / 表名用 psycopg.sql.Identifier，ALTER ROLE … PASSWORD 的口令用 sql.Literal 转义；
  - pg_ctl start 不用管道接输出：它派生的 postgres 会继承句柄，管道会一直等到实例退出才返回。
"""
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

import psycopg
from psycopg import sql

REPO = Path(__file__).resolve().parents[2]
PG_BIN = REPO / "tools" / "pgsql" / "bin"
WORK = REPO / "code" / "tests" / "out" / "pg_rehearsal"
HOST = "127.0.0.1"                  # 唯一允许的主机：写死的常量（本机回环），不是参数
T_PORT = 54329                      # 临时实例端口
PORT_A, PORT_B, PORT_C = 8771, 8772, 8773
_PORTS = (PORT_A, PORT_B, PORT_C)
_PATH_OK = re.compile(r"^/(?:healthz|api/[A-Za-z0-9_\-/]*)(?:\?[A-Za-z0-9_=&%\-\.]*)?$")
_LOG_TAGS = ("a", "b_old", "b_new", "c_new")
OLD_REF_DEFAULT = "HEAD"
SECRET_BITS = []                    # 口令 / 用户名@主机 / 临时 JWT 密钥：落日志前一律抹掉
RESULTS = []
_LOG_FILES = {}                     # tag → 服务日志实际路径（tempfile 起名，都在 WORK 内）
_CRED = {}                          # 真实库连接参数（只用于只读导出），只在内存里
_APP_PWD = secrets.token_urlsafe(18)   # 临时实例里业务角色的口令
SECRET_BITS.append(_APP_PWD)


def scrub(s) -> str:
    s = str(s)
    for x in SECRET_BITS:
        if x and len(x) >= 4:
            s = s.replace(x, "***")
    return s


def say(*a):
    print(scrub(" ".join(str(x) for x in a)), flush=True)


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), scrub(detail)[:300]))
    say(("PASS " if ok else "FAIL ") + name + (f"  [{scrub(detail)[:220]}]" if detail else ""))
    return bool(ok)


def under_work(p: Path) -> Path:
    rp = p.resolve()
    if not rp.is_relative_to(WORK.resolve()):
        raise ValueError("path outside WORK")
    return rp


def rm_tree(p: Path):
    rp = under_work(p)
    if rp.exists():
        shutil.rmtree(rp)


def rand(n=8) -> str:
    return secrets.token_hex(n)


def new_pwd() -> str:
    return "Rz" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(12)) + "5b"


def parse_old_ref() -> str:
    """命令行第一个参数：git 历史引用（默认 HEAD）。限定字符集且不以 - 开头（不会被当成选项）。"""
    ref = sys.argv[1] if len(sys.argv) > 1 else OLD_REF_DEFAULT
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", ref) or ref.startswith("-") or len(ref) > 120:
        raise SystemExit("旧版本引用不合法：只允许 [A-Za-z0-9_./-]、不以 - 开头")
    return ref


def load_live_cred():
    """真实库连接参数：与测试助手 tests/_db.py 同一个读法、同一个解析式；只用于只读的结构导出。"""
    sys.path.insert(0, str(REPO / "code" / "tests"))
    import _db
    url = _db._pg_url()
    assert url, "没读到 PG 连接串"
    m = re.match(r"postgresql\+\w+://([^:]+):([^@]+)@([^:/]+):(\d+)/(\w+)", url)
    assert m, "连接串格式与 tests/_db.py 的解析式不一致"
    user, pwd, host, port, dbname = m.groups()
    _CRED.update(user=user, pwd=pwd, host=host, port=int(port), dbname=dbname)
    SECRET_BITS.extend([url, pwd, user + "@" + host])


def admin_conn():
    """临时实例的超管连接（本机 trust 认证，实例只活在本脚本运行期间）。"""
    return psycopg.connect(host=HOST, port=T_PORT, user="postgres", dbname="postgres", autocommit=True)


def app_url(dbname: str) -> str:
    if not re.fullmatch(r"[a-z_]{3,20}", dbname):
        raise ValueError("bad db name")
    return "postgresql+asyncpg://app:" + _APP_PWD + "@" + HOST + ":" + str(T_PORT) + "/" + dbname


def child_env(pg_url: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HANHAI_") and k != "PGPASSWORD"}
    jwt = secrets.token_urlsafe(48)
    SECRET_BITS.append(jwt)
    env.update(HANHAI_PG_URL=pg_url, HANHAI_JWT_SECRET=jwt, HANHAI_ALLOW_DEV="1",
               HANHAI_SEED="1", PYTHONUTF8="1")
    return env


def demo_pwd(old_pkg: Path) -> str:
    """演示口令从 seed.py 的文档字符串里取（「密码统一 ……）」），不写进本文件。"""
    m = re.search(r"密码统一\s*(\S+?)）", under_work(old_pkg / "seed.py").read_text(encoding="utf-8"))
    assert m, "seed.py 文档字符串里没找到演示口令"
    return m.group(1)


def mirror(src: Path, dst: Path):
    under_work(dst)
    n = 0
    for p in sorted(src.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        target = under_work(dst / p.relative_to(src))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
        n += 1
    return n


def target_ok(port, path) -> None:
    """出网前校验：主机是常量不可配，端口只认三个固定服务端口，路径过白名单。"""
    if port not in _PORTS or not isinstance(path, str) or not _PATH_OK.match(path):
        raise ValueError("unexpected target: 端口或路径不在白名单")


def call(port, method, path, token=None, body=None, timeout=40):
    """只打写死的本机主机（http.client 连接对象不接受 URL 字符串），端口与路径是唯一参数。"""
    target_ok(port, path)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    c = http.client.HTTPConnection(HOST, port, timeout=timeout)
    try:
        c.request(method, path,
                  body=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
                  headers=headers)
        r = c.getresponse()
        raw = r.read().decode("utf-8", "replace")
        try:
            return r.status, (json.loads(raw) if raw else None)
        except ValueError:
            return r.status, raw[:200]
    finally:
        c.close()


def login(port, user, pwd):
    st, r = call(port, "POST", "/api/auth/login", body={"username": user, "password": pwd})
    tok = (r or {}).get("token") if isinstance(r, dict) else None
    return st, tok, ((r or {}).get("user") if isinstance(r, dict) else None)


def launch(server_dir: Path, port: int, pg_url: str, tag: str):
    under_work(server_dir)
    if tag not in _LOG_TAGS or port not in _PORTS:
        raise ValueError("unexpected launch")
    # 日志文件名由 tempfile 起（目录钉死在 WORK 内），不再字符串拼路径
    fh = tempfile.NamedTemporaryFile(dir=WORK, prefix="rehearsal_" + tag + "_", suffix=".log", delete=False)
    _LOG_FILES[tag] = Path(fh.name)
    p = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "uvicorn", "hanhai_server.main:app",
                          "--host", HOST, "--port", str(port), "--log-level", "info"],
                         cwd=str(server_dir), env=child_env(pg_url), stdout=fh, stderr=subprocess.STDOUT)
    p._hh_log = fh
    return p


def stop(p):
    if p is None:
        return
    try:
        p.terminate()
        p.wait(15)
    except Exception:       # noqa: BLE001
        try:
            p.kill()
        except Exception:   # noqa: BLE001
            pass
    try:
        p._hh_log.close()
    except Exception:       # noqa: BLE001
        pass


def wait_health(port, p, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if p.poll() is not None:
            return False
        try:
            st, _r = call(port, "GET", "/healthz", timeout=4)
            if st == 200:
                return True
        except Exception:   # noqa: BLE001
            pass
        time.sleep(1)
    return False


def log_tail(tag, n=1800):
    if tag not in _LOG_TAGS:
        return "(bad tag)"
    f = _LOG_FILES.get(tag)
    return scrub(f.read_text(encoding="utf-8", errors="replace")[-n:]) if f and f.exists() else "(no log)"


def migrate(server_dir: Path, pg_url: str, cmd: str):
    under_work(server_dir)
    if cmd not in ("status", "upgrade"):
        raise ValueError("bad command")
    r = subprocess.run([sys.executable, "-X", "utf8", "-m", "hanhai_server.migrate", cmd],
                       cwd=str(server_dir), env=child_env(pg_url), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=900)
    return r.returncode, scrub(((r.stdout or "") + (r.stderr or "")).strip())


def fingerprint(ca, schema="public"):
    cols = ca.execute("""select table_name, column_name, data_type, is_nullable, column_default
                         from information_schema.columns where table_schema=%s
                         and table_name <> 'schema_migrations' order by 1, 2""", (schema,)).fetchall()
    idx = ca.execute("""select tablename, indexname, indexdef from pg_indexes
                        where schemaname=%s and tablename <> 'schema_migrations' order by 1, 2""",
                     (schema,)).fetchall()
    cons = ca.execute("""select conrelid::regclass::text, conname, pg_get_constraintdef(oid)
                         from pg_constraint where connamespace=%s::regnamespace
                         and conrelid::regclass::text <> 'schema_migrations' order by 1, 2""",
                      (schema,)).fetchall()
    cnt = {}
    # 表名来自库目录（不是外部输入），用标识符引用而不是拼字符串
    for (t,) in ca.execute("select tablename from pg_tables where schemaname=%s order by 1", (schema,)).fetchall():
        cnt[t] = ca.execute(sql.SQL("select count(*) from public.{}").format(sql.Identifier(t))).fetchone()[0]
    return cols, idx, cons, cnt


def digest(objs) -> str:
    return hashlib.sha256(repr(objs).encode("utf-8")).hexdigest()[:16]


def run_pg_tool(name, args, env_extra, capture=True):
    """capture=False 用于 pg_ctl start：它派生的 postgres 会继承句柄，用管道接输出会一直等到实例退出才返回。"""
    exe = PG_BIN / (name + ".exe")
    env = {k: v for k, v in os.environ.items() if not k.startswith("HANHAI_")}
    env.update(env_extra)
    kw = dict(capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300) if capture else \
        dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
    r = subprocess.run([str(exe), *args], env=env, **kw)
    out = (((r.stdout or "") + (r.stderr or "")).strip() if capture else "")
    return r.returncode, scrub(out)


def start_temp_pg(data_dir: Path):
    rm_tree(data_dir)
    rc, out = run_pg_tool("initdb", ["-D", str(data_dir), "-U", "postgres", "-A", "trust",
                                     "--encoding=UTF8", "--locale=C", "-E", "UTF8"], {})
    if rc != 0:
        say("initdb failed:", out[:400])
        return False
    rc, out = run_pg_tool("pg_ctl", ["-D", str(data_dir), "-l", str(under_work(WORK / "pg.log")),
                                     "-o", f"-p {T_PORT} -c listen_addresses=127.0.0.1", "-w", "-t", "60", "start"],
                          {}, capture=False)
    say("pg_ctl start ->", rc)
    return rc == 0


def stop_temp_pg(data_dir: Path):
    try:
        rc, out = run_pg_tool("pg_ctl", ["-D", str(data_dir), "-m", "fast", "-w", "-t", "60", "stop"], {})
        say("pg_ctl stop ->", rc, out[:160])
    except Exception as e:      # noqa: BLE001
        say("pg_ctl stop failed:", type(e).__name__)
    try:
        rm_tree(data_dir)
        say("temp data dir removed")
    except Exception as e:      # noqa: BLE001
        say("temp data dir not removed:", type(e).__name__, str(data_dir))


def main() -> int:
    old_ref = parse_old_ref()
    WORK.mkdir(parents=True, exist_ok=True)
    procs, opened = [], []
    data_dir = under_work(WORK / ("pgdata_" + rand()))
    started = False
    try:
        try:
            load_live_cred()
            have_live = True
        except Exception as e:  # noqa: BLE001
            have_live = False
            say("读不到真实库连接串（SQLite 开发机）——A 段跳过：", type(e).__name__)
        started = start_temp_pg(data_dir)
        if not check("0.1 临时 PostgreSQL 实例启动（127.0.0.1:" + str(T_PORT) + "）", started, ""):
            return 1
        adm = admin_conn()
        opened.append(adm)
        say("   temp PG:", adm.execute("show server_version").fetchone()[0],
            "| extensions available:", adm.execute("select count(*) from pg_available_extensions where name='vector'").fetchone()[0])
        adm.execute(sql.SQL("create role app login nosuperuser nocreatedb"))
        # ALTER ROLE 是实用语句、不接受绑定参数：口令由 psycopg 的 Literal 负责转义（值本身是 urlsafe 随机串）
        adm.execute(sql.SQL("alter role app with password {}").format(sql.Literal(_APP_PWD)))
        for dbn in ("hh_live_schema", "hh_old_seeded", "hh_fresh"):
            adm.execute(sql.SQL("create database {} owner app").format(sql.Identifier(dbn)))
        # 与线上一致：扩展由超管预先装好（应用角色装不了扩展）
        c = psycopg.connect(host=HOST, port=T_PORT, user="postgres", dbname="hh_live_schema", autocommit=True)
        opened.append(c)
        c.execute("create extension if not exists vector with schema public")
        c.close()
        role_priv = adm.execute("select rolsuper, rolcreatedb from pg_roles where rolname='app'").fetchone()
        check("0.2 业务角色与线上同权限（非超管、不可建库）", role_priv == (False, False), role_priv)

        # ---------- 新代码：镜像当前工作区（A / C 两段共用）----------
        new_srv = under_work(WORK / "new")
        rm_tree(new_srv)
        new_srv.mkdir(parents=True)
        n = mirror(REPO / "code" / "server" / "hanhai_server", new_srv / "hanhai_server")
        (new_srv / "static").mkdir(exist_ok=True)
        (new_srv / "static" / "index.html").write_text("<!doctype html><title>rehearsal</title>", encoding="utf-8")
        say("new code mirrored:", n, "files")
        import py_compile
        bad = []
        for f in (new_srv / "hanhai_server").rglob("*.py"):
            try:
                py_compile.compile(str(f), doraise=True)
            except Exception as e:  # noqa: BLE001
                bad.append(f.name + ": " + str(e))
        check("N0 新代码镜像可编译", not bad, "; ".join(bad)[:300])

        n_pending = 0
        if have_live:
            # ---------- A：线上库真实结构（只读导出，仅结构）----------
            dump = under_work(WORK / "live_schema.sql")
            rc, out = run_pg_tool("pg_dump", ["-h", _CRED["host"], "-p", str(_CRED["port"]), "-U", _CRED["user"],
                                              "-d", _CRED["dbname"], "--schema-only", "--no-owner", "--no-privileges",
                                              "-f", str(dump)], {"PGPASSWORD": _CRED["pwd"]})
            size = dump.stat().st_size if dump.exists() else 0
            if not check("A0 线上库结构只读导出成功", rc == 0 and size > 1000, (rc, size, out[:200])):
                return 1
            say("   dump size:", size, "bytes | CREATE TABLE:", sum(1 for ln in dump.read_text(encoding="utf-8", errors="replace").splitlines() if ln.startswith("CREATE TABLE ")))
            rc, out = run_pg_tool("psql", ["-h", HOST, "-p", str(T_PORT), "-U", "app", "-d", "hh_live_schema",
                                           "-v", "ON_ERROR_STOP=0", "-q", "-f", str(dump)],
                                   {"PGPASSWORD": _APP_PWD})
            ca = psycopg.connect(host=HOST, port=T_PORT, user="app", dbname="hh_live_schema",
                                 password=_APP_PWD, autocommit=True)
            opened.append(ca)
            errs = [ln for ln in out.splitlines()
                    if "ERROR" in ln and "must be owner of extension" not in ln]
            expected = sum(1 for ln in out.splitlines() if "must be owner of extension" in ln)
            say("   预期内 ERROR（扩展属主，导入文件自带 CREATE EXTENSION）行数:", expected)
            n_live_tables = ca.execute("select count(*) from pg_tables where schemaname='public'").fetchone()[0]
            check("A1 还原到临时实例（表数 > 20，除扩展属主外无 ERROR）", n_live_tables > 20 and not errs,
                  (n_live_tables, errs[:3]))
            has_mig = ca.execute("select count(*) from information_schema.tables where table_schema='public'"
                                 " and table_name='schema_migrations'").fetchone()[0]
            check("A2 线上结构里没有 schema_migrations 表（确是迁移前的库）", has_mig == 0, has_mig)
            f0 = fingerprint(ca)

            # ---------- A：线上结构 → 纳入版本管理（迁移条数不写死，从 status 读）----------
            rc, out = migrate(new_srv, app_url("hh_live_schema"), "status")
            m = re.search(r"待执行：(\d+) 条", out)
            n_pending = int(m.group(1)) if m else 0
            say("   [A] migrate status ->", rc, "|", out.replace("\n", " | ")[:400])
            check("A3 status 认出老库（无记录、有待执行迁移）",
                  rc == 0 and "无记录" in out and "老库" in out and n_pending > 0,
                  (rc, n_pending, out.replace("\n", " | ")[:200]))
            rc, out = migrate(new_srv, app_url("hh_live_schema"), "upgrade")
            say("   [A] migrate upgrade ->", rc, "|", out.replace("\n", " | ")[:900])
            check("A4 upgrade 成功（线上结构上）", rc == 0, rc)
            rows = ca.execute("select count(*) from schema_migrations").fetchone()[0]
            check("A5 schema_migrations 登记满（条数 = 升级前列出的待执行数）", rows == n_pending and rows > 0,
                  (rows, n_pending))
            f1 = fingerprint(ca)
            cols_lost = [x for x in f0[0] if x not in f1[0]]
            idx_lost = [x[:2] for x in f0[1] if x not in f1[1]]
            idx_added = [x[:2] for x in f1[1] if x not in f0[1]]
            check("A6 没有任何列 / 索引被删改", not cols_lost and not idx_lost, (cols_lost[:3], idx_lost[:3]))
            say("   新增索引：", idx_added)
            rc, out = migrate(new_srv, app_url("hh_live_schema"), "status")
            check("A7 再查 status：已是最新（待执行为空、登记条数一致）",
                  rc == 0 and "待执行：无" in out and f"已应用 {n_pending} 条" in out,
                  out.replace("\n", " | ")[:200])
            p_a = launch(new_srv, PORT_A, app_url("hh_live_schema"), "a")
            procs.append(p_a)
            if check("A8 新代码在线上结构的库上启动", wait_health(PORT_A, p_a), log_tail("a")):
                tail = log_tail("a", 8000)
                check("A9 启动日志无 ERROR / Traceback", not re.search(r"ERROR|Traceback", tail),
                      " | ".join(ln for ln in tail.splitlines() if "ERROR" in ln)[:300])
                say("   启动日志关键行：", " | ".join(ln for ln in tail.splitlines()
                                                 if "迁移" in ln or "Started server" in ln)[:600])
                DEMO = demo_pwd(new_srv / "hanhai_server")
                st, tok, _ = login(PORT_A, "zhang", DEMO)
                check("A10 空库播种后登录", st == 200 and bool(tok), st)
                st, atok, _ = login(PORT_A, "qianjin", DEMO)
                st, r = call(PORT_A, "GET", "/api/audit/verify", token=atok)
                check("A11 /api/audit/verify ok", st == 200 and isinstance(r, dict) and r.get("ok") is True, (st, str(r)[:200]))
                st, stok, _ = login(PORT_A, "sunlei", DEMO)
                st, r = call(PORT_A, "GET", "/api/sys/status", token=stok)
                check("A12 /api/sys/status", st == 200 and isinstance(r, dict), (st, str(r)[:120]))
            stop(p_a)
            procs.remove(p_a)
        else:
            say("A 段跳过：没有真实库结构可导出（SQLite 开发机）")

        # ---------- B：旧版本代码建库 + 造数据 → 升级 ----------
        old = under_work(WORK / "old")
        rm_tree(old)
        old.mkdir(parents=True)
        # 归档包由 tempfile 起名（目录钉死在 WORK），写完即删
        with tempfile.NamedTemporaryFile(dir=WORK, suffix=".tar", delete=False) as fh:
            arc = Path(fh.name)
            subprocess.run(["git", "-C", str(REPO), "archive", old_ref, "code/server"], stdout=fh, check=True)
        with tarfile.open(arc) as tf:
            tf.extractall(old, filter="data")        # 仓库自身归档，且按安全过滤模式解包
        arc.unlink()
        old_srv = under_work(old / "code" / "server")
        head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", old_ref],
                              capture_output=True, text=True).stdout.strip()
        say("old code:", old_ref, "->", head)
        (old_srv / "static").mkdir(exist_ok=True)
        (old_srv / "static" / "index.html").write_text("<!doctype html><title>rehearsal</title>", encoding="utf-8")
        DEMO = demo_pwd(old_srv / "hanhai_server")
        p_old = launch(old_srv, PORT_B, app_url("hh_old_seeded"), "b_old")
        procs.append(p_old)
        if not check("B1 旧代码建库 + 启动", wait_health(PORT_B, p_old), log_tail("b_old")):
            return 1
        for u in ("zhang", "wang", "zhaomin", "qianjin", "sunlei"):
            st, _, _ = login(PORT_B, u, DEMO)
            check(f"B2 旧库登录 {u}", st == 200, st)
        st, tok, _ = login(PORT_B, "zhang", DEMO)
        st, r = call(PORT_B, "POST", "/api/chat/conversations", token=tok, body={"title": "演练会话"})
        say("   旧库建会话 ->", st)
        stop(p_old)
        procs.remove(p_old)
        cb = psycopg.connect(host=HOST, port=T_PORT, user="app", dbname="hh_old_seeded",
                             password=_APP_PWD, autocommit=True)
        opened.append(cb)
        g0 = fingerprint(cb)
        say(f"   旧库：{len(g0[3])} 张表，审计 {g0[3].get('audit_logs')} 行，用户 {g0[3].get('users')} 行；指纹 {digest(g0[:3])}")
        rc, out = migrate(new_srv, app_url("hh_old_seeded"), "upgrade")
        say("   [B] migrate upgrade ->", rc, "|", out.replace("\n", " | ")[:600])
        check("B3 upgrade 成功", rc == 0, rc)
        g1 = fingerprint(cb)
        check("B4 表结构指纹不变（纳入版本管理不发 DDL）", digest(g0[:3]) == digest(g1[:3]),
              digest(g0[:3]) + " vs " + digest(g1[:3]))
        changed = {t: (g0[3].get(t), g1[3].get(t)) for t in g1[3]
                   if t != "schema_migrations" and g0[3].get(t) != g1[3].get(t)}
        check("B5 各表行数不变（升级不丢数据）", not changed, changed)
        p_b = launch(new_srv, PORT_B, app_url("hh_old_seeded"), "b_new")
        procs.append(p_b)
        if not check("B6 新代码在升级后的库上启动", wait_health(PORT_B, p_b), log_tail("b_new")):
            return 1
        tail = log_tail("b_new", 8000)
        check("B7 启动日志无 ERROR / Traceback", not re.search(r"ERROR|Traceback", tail),
              " | ".join(ln for ln in tail.splitlines() if "ERROR" in ln)[:300])
        st, tok, user = login(PORT_B, "zhang", DEMO)
        check("B8 业务账号登录（旧哈希照常验证）", st == 200 and bool(tok), st)
        st, r = call(PORT_B, "GET", "/api/notifications", token=tok)
        check("B9 业务接口", st == 200, st)
        st, atok, _ = login(PORT_B, "qianjin", DEMO)
        st, r = call(PORT_B, "GET", "/api/audit/verify", token=atok)
        check("B10 /api/audit/verify ok（签名链可验）", st == 200 and isinstance(r, dict) and r.get("ok") is True
              and r.get("signed_from"), (st, str(r)[:200]))
        # 并发登录 + 审计写入（advisory lock 路径）
        codes = []

        def _worker(i):
            cst, _, _ = login(PORT_B, ("wang", "zhang")[i % 2], DEMO if i % 3 else "wrong-pass-1")
            codes.append(cst)

        ths = [threading.Thread(target=_worker, args=(i,)) for i in range(16)]
        for t in ths:
            t.start()
        for t in ths:
            t.join(60)
        check("B11 16 路并发登录无 5xx", bool(codes) and all(x in (200, 401, 429) for x in codes), sorted(set(codes)))
        st, r = call(PORT_B, "GET", "/api/audit/verify", token=atok)
        check("B12 并发写入后审计链仍 ok", st == 200 and isinstance(r, dict) and r.get("ok") is True, str(r)[:200])
        # 登录锁定（用户名|IP 键）
        seq = []
        for _ in range(6):
            cst, _, _ = login(PORT_B, "wang", "wrong-pass-1")
            seq.append(cst)
        keys = [row[0] for row in cb.execute("select username from login_fails").fetchall()]
        check("B13 连错后锁定：429", seq[-1] == 429 and all(x in (401, 429) for x in seq), seq)
        check("B14 login_fails 键形如 wang|<16 位摘要>",
              any(k.startswith("wang|") and len(k) == 21 for k in keys), keys)
        # 重置口令 → 受限令牌 → 改口令
        st, sectok, _ = login(PORT_B, "zhaomin", DEMO)
        p1 = new_pwd()
        st, r = call(PORT_B, "POST", "/api/admin/users/reset_pwd", token=sectok,
                     body={"username": "zhang", "new_password": p1})
        check("B15 保密管理员重置业务账号口令", st == 200 and isinstance(r, dict) and r.get("ok"), (st, str(r)[:160]))
        st, rtok, ruser = login(PORT_B, "zhang", p1)
        check("B16 重置后登录拿到受限令牌", st == 200 and bool(rtok) and (ruser or {}).get("pwd_must_change") is True,
              (st, str(ruser)[:120]))
        st, r = call(PORT_B, "GET", "/api/notifications", token=rtok)
        code = (r.get("detail") or {}).get("code") if isinstance(r, dict) else None
        check("B17 受限令牌访问业务接口 403 PWD_MUST_CHANGE", st == 403 and code == "PWD_MUST_CHANGE", (st, code))
        time.sleep(0.05)
        p2 = new_pwd()
        st, r = call(PORT_B, "POST", "/api/me/password", token=rtok, body={"old_password": p1, "new_password": p2})
        check("B18 改口令", st == 200, (st, str(r)[:160]))
        st, tok2, ruser = login(PORT_B, "zhang", p2)
        st, r = call(PORT_B, "GET", "/api/notifications", token=tok2)
        check("B19 新口令正常使用业务功能", st == 200 and (ruser or {}).get("pwd_must_change") is False, st)
        st, atok, _ = login(PORT_B, "qianjin", DEMO)
        st, r = call(PORT_B, "GET", "/api/audit/verify", token=atok)
        check("B20 重置 / 改口令后审计链仍 ok", st == 200 and isinstance(r, dict) and r.get("ok") is True, str(r)[:200])
        # 篡改一行 → 校验必须失败并指到坏记录
        bad_id = cb.execute("select max(id) from audit_logs").fetchone()[0]
        cb.execute("update audit_logs set object = object || '#' where id = %s", (bad_id,))
        st, r = call(PORT_B, "GET", "/api/audit/verify", token=atok)
        check("B21 库里改一行后校验失败并指到该行",
              st == 200 and isinstance(r, dict) and r.get("ok") is False and r.get("first_bad_id") == bad_id,
              (st, str(r)[:220]))
        stop(p_b)
        procs.remove(p_b)

        # ---------- C：空库 → 全量迁移（登记满与否看 status / schema_migrations，不写死条数）----------
        rc, out = migrate(new_srv, app_url("hh_fresh"), "upgrade")
        n_applied = sum(1 for ln in out.splitlines() if "已应用" in ln)
        rc2, out2 = migrate(new_srv, app_url("hh_fresh"), "status")
        check("C1 空库 upgrade 应用全部迁移并登记满",
              rc == 0 and n_applied > 0 and rc2 == 0
              and f"已应用 {n_applied} 条" in out2 and "待执行：无" in out2,
              (rc, n_applied, out2.replace("\n", " | ")[:300]))
        p_c = launch(new_srv, PORT_C, app_url("hh_fresh"), "c_new")
        procs.append(p_c)
        if check("C2 新代码在全新库上启动", wait_health(PORT_C, p_c), log_tail("c_new")):
            st, tok, _ = login(PORT_C, "zhang", DEMO)
            check("C3 全新库种子账号可登录", st == 200 and bool(tok), st)
            check("C4 启动日志无 ERROR / Traceback", not re.search(r"ERROR|Traceback", log_tail("c_new", 8000)),
                  " | ".join(ln for ln in log_tail("c_new", 8000).splitlines() if "ERROR" in ln)[:300])
        stop(p_c)
        return 0
    except Exception as e:      # noqa: BLE001
        say("ABORT:", type(e).__name__, scrub(e)[:500])
        return 1
    finally:
        for p in procs:
            stop(p)
        for c in opened:
            try:
                c.close()
            except Exception:   # noqa: BLE001
                pass
        if started:
            stop_temp_pg(data_dir)
        npass = sum(1 for r in RESULTS if r[1])
        say(f"SUMMARY pass={npass} fail={len(RESULTS) - npass}")
        (WORK / "rehearsal.log").write_text("\n".join(
            [("PASS " if ok else "FAIL ") + nm + (f"  [{d}]" if d else "") for nm, ok, d in RESULTS]
            + [f"SUMMARY pass={npass} fail={len(RESULTS) - npass}"]), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
