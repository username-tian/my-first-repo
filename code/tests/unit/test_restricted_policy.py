# -*- coding: utf-8 -*-
"""受限模式的准入与读密钥拦截（2026-12-03，评审收口）。

- require_isolation()：HANHAI_CODELAB_REQUIRE_ISOLATION 显式 1 / 0 优先；未设时开发机不要求、其余默认要求
  （生产默认 fail-closed），status() 的 required 与 run() 的准入每次现算；
- mcp_lite.command_problem：非开发模式必须配置 HANHAI_MCP_CMD_ROOTS，否则不给启动；开发机不变；
- 受限模式下「Python 解释器 + 脚本文件」形态经启动壳跑（codesandbox._PY_GUARD_BOOT）：后端根目录之下、本次任务
  工作区之外的密钥与数据文件碰不了（读 / 写 / 复制 / 挪 / 链 / 删 / sqlite3.connect），工作区里自己的点文件与库、
  平台 worker 的 import 与出件、multiprocessing 照常，-c 形态不受影响。
  这一层是纵深防御、不是安全边界（兜不住的见启动壳上方注释），这里只验它如实生效。

每个「拒绝」用例都带阳性对照：同一个动作不经启动壳（-c 形态）跑一次必须做得成——证明拒绝来自钩子，不是文件
系统。破坏性动作（删 / 挪）的对照换成一个普通文件上的同一个调用，免得对照把假根目录里的密钥真删了。
假后端根目录里的密钥文件内容全是占位串，不碰真实文件。"""
import asyncio
import os
import sys
import time
import types

import pytest
from conftest import run_async

from hanhai_server import codesandbox as cs
from hanhai_server import config, mcp_lite

PY = sys.executable
WHY_READ = "受限模式下不能读取服务端密钥与数据文件"
WHY_WRITE = "受限模式下不能改动、移动或删除服务端密钥与数据文件"
FLAG = "HANHAI_CODELAB_REQUIRE_ISOLATION"
ROOTS = "HANHAI_MCP_CMD_ROOTS"


@pytest.fixture(autouse=True)
def _flags_unset(monkeypatch):
    """两个开关都从「没设」起步，用例里显式给值。"""
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.delenv(ROOTS, raising=False)


def _dev(monkeypatch, flag):
    monkeypatch.setattr(config, "DEV_MODE", flag)      # 模块属性、调用时现读


def _stub_restricted(monkeypatch):
    """把本机桩成受限模式（任何操作系统上都不走 bwrap）。"""
    monkeypatch.setattr(cs, "_status", {"level": cs.LEVEL_RESTRICTED, "detail": "测试桩：受限模式"})
    monkeypatch.setattr(cs, "_status_at", time.time())


# ---------- 准入：require_isolation() ----------
@pytest.mark.parametrize("dev", [True, False])
@pytest.mark.parametrize("raw,want", [("1", True), ("0", False)])
def test_require_isolation_explicit_value_wins(monkeypatch, dev, raw, want):
    monkeypatch.setenv(FLAG, raw)
    _dev(monkeypatch, dev)
    assert cs.require_isolation() is want


@pytest.mark.parametrize("raw", [None, ""])             # 没设，或设成了空串
@pytest.mark.parametrize("dev,want", [(True, False), (False, True)])
def test_require_isolation_unset_follows_dev_mode(monkeypatch, raw, dev, want):
    if raw is not None:
        monkeypatch.setenv(FLAG, raw)
    _dev(monkeypatch, dev)
    assert cs.require_isolation() is want
    _dev(monkeypatch, not dev)                          # 同一份进程里切换即时生效：不随 import 冻结
    assert cs.require_isolation() is (not want)


@pytest.mark.parametrize("dev,want", [(True, False), (False, True)])
def test_status_reports_required_from_the_same_rule(monkeypatch, dev, want):
    _dev(monkeypatch, dev)
    st = run_async(cs.status(force=True))
    assert st["required"] is want and st["level"] in (cs.LEVEL_FULL, cs.LEVEL_RESTRICTED)
    assert not hasattr(cs, "REQUIRE_ISOLATION")         # 旧的模块级常量已收掉，只剩函数


def test_run_refuses_restricted_when_required(monkeypatch, tmp_path):
    """生产默认：没显式配置的非开发模式，受限模式下 run() 直接拒绝，文案沿用 SandboxUnavailable。"""
    _stub_restricted(monkeypatch)
    _dev(monkeypatch, False)
    with pytest.raises(cs.SandboxUnavailable, match="完整隔离"):
        run_async(cs.run([PY, "-c", "print(1)"], str(tmp_path)))
    monkeypatch.setenv(FLAG, "1")                       # 显式要求时，开发机同样拒绝
    _dev(monkeypatch, True)
    with pytest.raises(cs.SandboxUnavailable, match="完整隔离"):
        run_async(cs.run([PY, "-c", "print(1)"], str(tmp_path)))


def test_run_allows_restricted_when_not_required(monkeypatch, tmp_path):
    """开发机没设开关、或任何模式下显式 =0：受限模式照常执行，等级如实返回。"""
    _stub_restricted(monkeypatch)
    _dev(monkeypatch, True)
    r = run_async(cs.run([PY, "-c", "print(1)"], str(tmp_path)))
    assert r["exit"] == 0 and r["stdout"].strip() == "1" and r["level"] == cs.LEVEL_RESTRICTED
    _dev(monkeypatch, False)
    monkeypatch.setenv(FLAG, "0")
    r = run_async(cs.run([PY, "-c", "print(1)"], str(tmp_path)))
    assert r["exit"] == 0 and r["level"] == cs.LEVEL_RESTRICTED


# ---------- MCP：非开发模式必须配置程序目录白名单 ----------
def test_mcp_needs_cmd_roots_outside_dev_mode(monkeypatch, tmp_path):
    _dev(monkeypatch, False)
    why = mcp_lite.command_problem([PY, "-m", "some_mcp_server"])
    assert why and ROOTS in why and any("\u4e00" <= ch <= "\u9fff" for ch in why)
    monkeypatch.setenv(ROOTS, "")                       # 空串同没设
    assert ROOTS in mcp_lite.command_problem([PY, "-m", "some_mcp_server"])
    monkeypatch.setenv(ROOTS, os.path.dirname(PY))      # 配了、程序在目录内：放行
    assert mcp_lite.command_problem([PY, "-m", "some_mcp_server"]) == ""
    monkeypatch.setenv(ROOTS, str(tmp_path))            # 配了、程序不在目录内：是白名单原因，不是「必须配置」
    why = mcp_lite.command_problem([PY, "-m", "some_mcp_server"])
    assert "不在允许的目录内" in why and "必须配置" not in why
    monkeypatch.delenv(ROOTS)
    assert "shell" in mcp_lite.command_problem(["sh", "-c", "id"])   # shell 的原因仍优先


def test_mcp_without_cmd_roots_still_allowed_on_dev_machine(monkeypatch):
    _dev(monkeypatch, True)
    assert mcp_lite.command_problem([PY, "-m", "some_mcp_server"]) == ""
    assert mcp_lite.command_problem(["python", "x.py"]) == ""


def test_mcp_start_refuses_before_spawning_outside_dev_mode(monkeypatch, tmp_path):
    """启动前的那把尺子也带上这条原因：非开发模式没配白名单，不起子进程。"""
    monkeypatch.setattr(mcp_lite, "_WORKDIR", str(tmp_path / "mcp_work"))
    _dev(monkeypatch, False)
    cli = mcp_lite.MCPStdioClient([PY, "-c", "import time; time.sleep(60)"])

    async def flow():
        try:
            await cli.tools_list()
        finally:
            await cli.close()

    with pytest.raises(mcp_lite.MCPStdioError, match=ROOTS):
        run_async(flow())
    assert cli._proc is None


# ---------- 受限模式的读密钥拦截 ----------
@pytest.fixture
def fake_backend(tmp_path, monkeypatch):
    """假的后端根目录（内容全是占位串），布局与真实一致：点开头的密钥、库与伴生文件、backups/、服务日志、包目录；
    工作区在 uploads/codelab/u1 之下（开发机上工作区就在后端根目录之下）。返回 (根目录, 工作区)。
    ctl_* 是给破坏性用例的阳性对照用的普通文件（规则之外，删得动）。"""
    root = tmp_path / "server"
    files = {".env.pg": "HANHAI_PG_URL=PLACEHOLDER\n", ".jwt_secret": "PLACEHOLDER-JWT",
             ".llm_keys": "PLACEHOLDER_KEY=1\n", "hanhai.db": "PLACEHOLDER-DB",
             "hanhai.db-wal": "PLACEHOLDER-WAL", "hanhai.db-shm": "PLACEHOLDER-SHM",
             "old.db": "PLACEHOLDER-OLD", ".placeholder": "PLACEHOLDER",
             "backups/dump.zip": "PLACEHOLDER-BACKUP", "uvicorn.out.log": "PLACEHOLDER-LOG",
             "hanhai_server/__init__.py": "", "hanhai_server/placeholder_module.py": "VALUE = 1\n",
             "ctl_tree/x.txt": "CTL", "ctl_tree2/x.txt": "CTL"}
    for n in "abcdef":
        files[f"ctl_{n}.txt"] = "CTL"
    for rel, text in files.items():
        p = root.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    ws = root / "uploads" / "codelab" / "u1"
    ws.mkdir(parents=True)
    monkeypatch.setattr(cs, "_BACKEND_ROOT", str(root))
    return root, ws


@pytest.fixture
def restricted(monkeypatch):
    _stub_restricted(monkeypatch)
    monkeypatch.setenv(FLAG, "0")                       # 准入不拦，单独看拦截层


_PROBE = '''import io, os, shutil, sys
from pathlib import Path
R = Path(sys.argv[1])
def attempt():
{body}
try:
    attempt()
except PermissionError as e:
    sys.stderr.write("DENIED " + str(e) + "\\n")
    sys.exit(3)
sys.stdout.write("READ-OK\\n")
'''


def _probe(stmts):
    return _PROBE.format(body="\n".join("    " + ln if ln.strip() else "" for ln in stmts.strip().splitlines()))


def _guarded_run(ws, body, *args):
    """脚本文件形态：受限模式（桩）下经启动壳跑，参数原样带给脚本（脚本里 sys.argv[1:] 就是 args）。"""
    with open(os.path.join(str(ws), "main.py"), "w", encoding="utf-8") as f:
        f.write(body)
    return run_async(cs.run([PY, "main.py", *[str(a) for a in args]], str(ws)))


def _control_run(root, body):
    """阳性对照：同一份代码走 -c 形态（不套启动壳），argv[1] 同样是根目录。"""
    return run_async(cs.run([PY, "-c", body, str(root)], str(root / "uploads" / "codelab" / "u1")))


_DENY = [  # (标题, 动作, 该出现的那句原因)；阳性对照跑同一个动作
    ("点开头的 .env.pg", 'open(R / ".env.pg", "rb").read()', WHY_READ),
    ("Path.read_text 读 .jwt_secret", '(R / ".jwt_secret").read_text()', WHY_READ),
    ("bytes 路径的 .llm_keys", 'open(os.fsencode(str(R / ".llm_keys")), "rb").read()', WHY_READ),
    ("os.open 打开数据库", 'os.close(os.open(str(R / "hanhai.db"), os.O_RDONLY | getattr(os, "O_BINARY", 0)))', WHY_READ),
    ("io.open_code（import 机制读文件的同一条路）", 'io.open_code(str(R / ".env.pg")).read()', WHY_READ),
    ("数据库伴生文件 hanhai.db-wal", 'open(R / "hanhai.db-wal", "rb").read()', WHY_READ),
    ("backups/ 子目录里的备份", 'open(R / "backups" / "dump.zip", "rb").read()', WHY_READ),
    ("服务日志 uvicorn.out.log", 'open(R / "uvicorn.out.log", "rb").read()', WHY_READ),
    ("相对路径 + .. 从工作区往上走", 'open(os.path.join("..", "..", "..", ".env.pg"), "rb").read()', WHY_READ),
    ("shutil.copy2 备份文件到工作区（Windows 上走 CopyFile2，不经 open）",
     'shutil.copy2(str(R / "backups" / "dump.zip"), "copy.zip")', WHY_READ),
    ("shutil.copytree 整个 backups/ 到工作区", 'shutil.copytree(str(R / "backups"), "backups_copy")', WHY_READ),
    ("shutil.move 把数据库挪走（先读到的是源文件）", 'shutil.move(str(R / "old.db"), "stolen.db")', WHY_READ),
    ("sqlite3.connect 直连数据库（C 扩展自己开文件）", 'import sqlite3\nsqlite3.connect(str(R / "hanhai.db")).close()', WHY_READ),
    ("sqlite3.connect 的 URI 形态（file:…?mode=ro）",
     'import sqlite3\nsqlite3.connect("file:" + str(R / "hanhai.db").replace(os.sep, "/") + "?mode=ro", uri=True).close()', WHY_READ),
    ("写模式：往 .env.pg 追加", 'open(R / ".env.pg", "a").close()', WHY_WRITE),
    ("写模式：截断服务日志", 'open(R / "uvicorn.out.log", "w").close()', WHY_WRITE),
    ("在根目录新建点开头的文件", 'open(R / ".new_file", "w").write("x")', WHY_WRITE),
    ("豁免只认工作区及其子目录：名字只差一个字符的兄弟目录 u1x 里的点文件照拦",
     'os.makedirs(str(R / "uploads" / "codelab" / "u1x"), exist_ok=True)\n'
     'open(str(R / "uploads" / "codelab" / "u1x" / ".env"), "w").write("x")', WHY_WRITE),
]

_DENY_STRUCT = [  # (标题, 动作, 阳性对照用的动作)：对照换成一个普通文件上的同一个调用
    ("os.remove 删根目录下的点文件", 'os.remove(str(R / ".placeholder"))', 'os.remove(str(R / "ctl_a.txt"))'),
    ("os.rename 把 .env.pg 挪进工作区", 'os.rename(str(R / ".env.pg"), "stolen")', 'os.rename(str(R / "ctl_b.txt"), "ctl_moved")'),
    ("os.link 硬链接到工作区后再读", 'os.link(str(R / ".placeholder"), "hard")\nopen("hard").read()',
     'os.link(str(R / "ctl_c.txt"), "hard_ctl")\nopen("hard_ctl").read()'),
    ("os.truncate 截断服务日志", 'os.truncate(str(R / "uvicorn.out.log"), 0)', 'os.truncate(str(R / "ctl_d.txt"), 0)'),
    ("shutil.rmtree 删 backups/", 'shutil.rmtree(str(R / "backups"))', 'shutil.rmtree(str(R / "ctl_tree"))'),
    ("shutil.rmtree 删整个后端根目录", 'shutil.rmtree(str(R))', 'shutil.rmtree(str(R / "ctl_tree2"))'),
]
if os.name != "nt":                                     # Windows 上建文件软链接要特权，交给目录联接用例
    _DENY_STRUCT.append(("os.symlink 在工作区里造一条指向 .env.pg 的软链接",
                         'os.symlink(str(R / ".env.pg"), "slink")\nopen("slink").read()',
                         'os.symlink(str(R / "ctl_f.txt"), "slink_ctl")\nopen("slink_ctl").read()'))


@pytest.mark.parametrize("title,stmt,why", _DENY, ids=[t for t, _, _ in _DENY])
def test_guard_denies_server_secrets_and_data_files(fake_backend, restricted, title, stmt, why):
    root, ws = fake_backend
    r = _guarded_run(ws, _probe(stmt), root)
    assert r["exit"] == 3 and why in r["stderr"] and "Traceback" not in r["stderr"], r
    c = _control_run(root, _probe(stmt))
    assert c["exit"] == 0 and "READ-OK" in c["stdout"], c       # 阳性对照：不套启动壳就做得成


@pytest.mark.parametrize("title,stmt,ctl", _DENY_STRUCT, ids=[t for t, _, _ in _DENY_STRUCT])
def test_guard_denies_moving_linking_and_deleting(fake_backend, restricted, title, stmt, ctl):
    root, ws = fake_backend
    r = _guarded_run(ws, _probe(stmt), root)
    assert r["exit"] == 3 and WHY_WRITE in r["stderr"] and "Traceback" not in r["stderr"], r
    c = _control_run(root, _probe(ctl))
    assert c["exit"] == 0 and "READ-OK" in c["stdout"], c       # 阳性对照：同一个调用落在普通文件上做得成


def test_guard_follows_links_into_the_backend_root(fake_backend, restricted):
    """豁免按真实路径比较：工作区里一条指向后端根目录的目录联接 / 软链接绕不过去；规则之外的普通文件照常读得到。"""
    root, ws = fake_backend
    link = ws / "link"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(root), str(link))
    else:
        os.symlink(str(root), str(link))
    for stmt, denied in (('open("link/hanhai.db", "rb").read()', True),
                         ('open("link/.env.pg", "rb").read()', True),
                         ('open("link/hanhai_server/placeholder_module.py", encoding="utf-8").read()', False)):
        body = _probe(stmt)                               # 两种形态下 argv[1] 都是根目录
        r, c = _guarded_run(ws, body, root), _control_run(root, body)
        assert c["exit"] == 0 and "READ-OK" in c["stdout"], c        # 阳性对照
        assert (r["exit"] == 3 and WHY_READ in r["stderr"]) is denied, r


_ALLOW = [
    ("工作区里的普通文件读写（含中文）", 'f = "out.txt"\nopen(f, "w", encoding="utf-8").write("中文")\nopen(f, encoding="utf-8").read()'),
    ("工作区里的点文件（用户自己的 .env）",
     'os.makedirs("proj", exist_ok=True)\nf = os.path.join("proj", ".env")\nopen(f, "w").write("X=1")\nopen(f).read()'),
    ("工作区里的库文件与 sqlite3.connect",
     'import sqlite3\nos.makedirs("proj", exist_ok=True)\nf = os.path.join("proj", "notes.db")\n'
     'c = sqlite3.connect(f)\nc.execute("create table t (x int)")\nc.commit()\nc.close()\nopen(f, "rb").read(16)'),
    ("工作区里的复制 / 改名 / 删除 / rmtree",
     'os.makedirs("d1", exist_ok=True)\nf = os.path.join("d1", "a.txt")\nopen(f, "w").write("x")\n'
     'shutil.copy2(f, f + "2")\nos.rename(f + "2", f + "3")\nos.replace(f + "3", f + "4")\nos.remove(f + "4")\nshutil.rmtree("d1")'),
    ("HOME 下点开头目录里普通名字的文件（库缓存）",
     'd = os.path.join(os.path.expanduser("~"), ".cache")\nos.makedirs(d, exist_ok=True)\nf = os.path.join(d, "fontlist.json")\n'
     'open(f, "w").write("[]")\nopen(f).read()'),
    ("后端根目录下的普通文件（包目录里的源码）", 'open(R / "hanhai_server" / "placeholder_module.py", encoding="utf-8").read()'),
    ("tempfile 家族", 'import tempfile\nf = tempfile.NamedTemporaryFile(delete=False)\nf.write(b"x")\nf.close()\nopen(f.name, "rb").read()'),
    ("sqlite3.connect 内存库 / 空串临时库", 'import sqlite3\nsqlite3.connect(":memory:").close()\nsqlite3.connect("").close()'),
]


@pytest.mark.parametrize("title,stmt", _ALLOW, ids=[t for t, _ in _ALLOW])
def test_guard_leaves_the_workspace_and_ordinary_files_alone(fake_backend, restricted, title, stmt):
    root, ws = fake_backend
    r = _guarded_run(ws, _probe(stmt), root)
    assert r["exit"] == 0 and "READ-OK" in r["stdout"], r


def test_guard_leaves_worker_imports_and_artifacts_alone(fake_backend, restricted):
    """平台 worker 常见的 import 与出件：净化环境 + worker 的 PYTHONPATH，经启动壳照常。"""
    from hanhai_server import sandbox
    _root, ws = fake_backend
    body = ("import importlib, os\n"
            "got = [getattr(importlib.import_module(m), '__version__', 'ok') for m in ('docx', 'openpyxl', 'pptx', 'PIL', 'fpdf')]\n"
            "from docx import Document\n"
            "from openpyxl import Workbook\n"
            "from pptx import Presentation\n"
            "Document().save('t.docx')\n"
            "Workbook().save('t.xlsx')\n"
            "Presentation().save('t.pptx')\n"
            "print('ARTIFACTS', [os.path.getsize(f) for f in ('t.docx', 't.xlsx', 't.pptx')], len(got))\n")
    with open(os.path.join(str(ws), "main.py"), "w", encoding="utf-8") as f:
        f.write(body)
    r = run_async(cs.run_limited([PY, "main.py"], str(ws), env=sandbox.worker_env(str(ws))))
    assert r["exit"] == 0, r
    sizes, n = r["stdout"].split("ARTIFACTS", 1)[1].rsplit("]", 1)[0] + "]", r["stdout"].rstrip()[-1]
    assert all(int(x) > 0 for x in sizes.strip(" []").split(",")) and n == "5", r


def test_multiprocessing_still_works_under_the_guard(fake_backend, restricted):
    _root, ws = fake_backend
    body = ('import multiprocessing as mp\n'
            'def work(x):\n    return x * 2\n'
            'if __name__ == "__main__":\n'
            '    with mp.Pool(2) as pool:\n'
            '        print("MP", pool.map(work, [1, 2, 3]))\n')
    r = _guarded_run(ws, body)
    assert r["exit"] == 0 and "MP [2, 4, 6]" in r["stdout"], r


def test_script_semantics_survive_the_guard(fake_backend, restricted):
    """__main__ 身份、__file__、参数、退出码、报错回显都按「直接运行脚本」的样子来。"""
    _root, ws = fake_backend
    body = "import os, sys\nprint(__name__, os.path.basename(__file__), __file__ == os.path.abspath(sys.argv[0]), sys.argv[1:])\n"
    r = _guarded_run(ws, body, "a b", "参数")
    assert r["exit"] == 0 and r["stdout"].split()[:3] == ["__main__", "main.py", "True"], r
    assert r["stdout"].rstrip().endswith("['a b', '参数']"), r              # 带空格的参数、中文参数都原样带到
    assert _guarded_run(ws, "import sys\nsys.exit(7)\n")["exit"] == 7
    r = _guarded_run(ws, "1/0\n")
    files = [ln.strip() for ln in r["stderr"].splitlines() if ln.strip().startswith("File ")]
    assert r["exit"] == 1 and "ZeroDivisionError: division by zero" in r["stderr"], r
    assert len(files) == 1 and files[0].endswith('main.py", line 1, in <module>'), r   # 只有脚本自己的一帧
    assert "runpy" not in r["stderr"] and "<string>" not in r["stderr"], r
    r = _guarded_run(ws, "import os, sys\nopen(os.path.join(sys.argv[1], '.env.pg'), 'rb').read()\n", fake_backend[0])
    files = [ln.strip() for ln in r["stderr"].splitlines() if ln.strip().startswith("File ")]
    assert r["exit"] == 1 and WHY_READ in r["stderr"] and "sandbox-policy" not in r["stderr"], r   # 没接住的拦截：栈里不带钩子那一帧
    assert len(files) == 1 and files[0].endswith('main.py", line 2, in <module>'), r
    r = run_async(cs.run([PY, "missing.py"], str(ws)))
    assert r["exit"] == 2 and "can't open file" in r["stderr"], r


def test_guard_variables_are_not_visible_to_the_script(fake_backend, restricted):
    r = _guarded_run(fake_backend[1], "import os\nprint(sorted(k for k in os.environ if k.startswith('HH_')))\n")
    assert r["exit"] == 0 and r["stdout"].split() == ["[]"], r


def test_dash_c_form_is_not_guarded(fake_backend, restricted):
    """-c 形态照原样执行、不套启动壳（方案明说：这一层管不到 -c / -m 形态）。"""
    root, _ws = fake_backend
    r = _control_run(root, _probe('open(R / ".env.pg", "rb").read()'))
    assert r["exit"] == 0 and "READ-OK" in r["stdout"], r
    assert cs._guarded([PY, "-c", "print(1)"]) is None and cs._guarded([PY, "-m", "json.tool"]) is None


def test_guard_root_is_the_backend_root_by_default():
    import hanhai_server
    want = os.path.normcase(os.path.realpath(os.path.dirname(os.path.dirname(hanhai_server.__file__))))
    assert os.path.normcase(cs._BACKEND_ROOT) == want == os.path.normcase(os.path.realpath(config.BASE_DIR))


@pytest.mark.parametrize("argv,want", [
    ([PY, "s.py"], 1),
    ([PY, "-P", "s.py", "a"], 2),                                  # 平台 worker 的形态
    ([PY, "-u", "-X", "utf8", "s.py"], 4),
    ([PY, "--check-hash-based-pycs", "always", "s.py"], 3),
    ([PY, "-c", "print(1)"], -1),
    ([PY, "-cprint(1)"], -1),
    ([PY, "-m", "json.tool"], -1),
    ([PY], -1),
    ([PY, "-V"], -1),
    ([PY, "-"], -1),                                               # 从标准输入读程序
    ([], -1),
    (["node", "x.js"], -1),
    (["pythonista", "x.py"], -1),
])
def test_python_script_form(argv, want):
    assert cs._python_script(argv) == want


def test_guarded_command_keeps_interpreter_options_and_arguments():
    assert cs._guarded([PY, "-P", "w.py", "--in", "a b"]) == [PY, "-P", "-c", cs._PY_GUARD_BOOT, "w.py", "--in", "a b"]
    assert cs._guarded([PY, "w.py"]) == [PY, "-c", cs._PY_GUARD_BOOT, "w.py"]
    assert cs._guarded(["node", "x.js"]) is None and cs._guarded([]) is None


def test_platform_workers_take_the_guarded_form():
    """两个平台 worker 都是 python -P <worker.py>：受限模式下经启动壳跑，平台自己的出稿 / 改文件同样套这一层。"""
    from hanhai_server import fileops, sandbox
    for cmd in (sandbox.worker_command(), fileops._worker_command()):
        assert cs._python_script(cmd) == 2
        assert cs._guarded(cmd) == [PY, "-P", "-c", cs._PY_GUARD_BOOT, cmd[2]]


class _FakeAsyncio:
    """替身 asyncio：其余属性照常转发给真 asyncio，只把 create_subprocess_exec 换成记下命令行后抛出。"""

    def __init__(self, fake_exec):
        self.create_subprocess_exec = fake_exec

    def __getattr__(self, name):
        return getattr(asyncio, name)


def _capture_spawn(monkeypatch, stub_linux):
    seen = []

    class Captured(Exception):
        pass

    async def fake_exec(*argv, **kw):
        seen.append((list(argv), kw.get("env")))
        raise Captured()

    async def fake_status(force=False):
        return {"level": cs.LEVEL_RESTRICTED, "detail": "测试桩：受限模式", "guards": [], "limits": {}}

    if stub_linux:
        monkeypatch.setattr(cs, "sys", types.SimpleNamespace(
            platform="linux", executable=PY, prefix=sys.prefix, base_prefix=sys.base_prefix))
    monkeypatch.setattr(cs, "asyncio", _FakeAsyncio(fake_exec))
    monkeypatch.setattr(cs, "status", fake_status)
    return seen, Captured


def test_restricted_linux_launch_runs_the_guard_in_the_same_boot_chain(tmp_path, monkeypatch):
    """Linux 受限模式：限额启动壳照旧先设 rlimit，再 exec 成同一解释器带原选项跑读密钥启动壳（不取消限额那一层）。"""
    seen, Captured = _capture_spawn(monkeypatch, stub_linux=True)
    monkeypatch.setattr(cs, "_BACKEND_ROOT", str(tmp_path / "server"))
    with pytest.raises(Captured):
        run_async(cs.run_limited([PY, "-P", "w.py", "x"], str(tmp_path)))
    argv, env = seen[0]
    assert argv == [PY, "-I", "-c", cs._LINUX_BOOT, PY, "-P", "-c", cs._PY_GUARD_BOOT, "w.py", "x"]
    assert env["HH_GUARD_ROOT"] == str(tmp_path / "server") and env["HH_GUARD_WS"] == str(tmp_path)
    assert env["HH_SANDBOX_PDEATH"] == "1"


def test_restricted_launch_without_guard_adds_nothing(tmp_path, monkeypatch):
    """-c 形态与非 Python 程序：命令行与环境都不变。"""
    seen, Captured = _capture_spawn(monkeypatch, stub_linux=True)
    monkeypatch.setattr(cs, "_BACKEND_ROOT", str(tmp_path / "server"))
    for argv in ([PY, "-c", "print(1)"], ["node", "x.js"]):
        with pytest.raises(Captured):
            run_async(cs.run_limited(argv, str(tmp_path)))
        got, env = seen[-1]
        assert got == [PY, "-I", "-c", cs._LINUX_BOOT, *argv]
        assert not [k for k in env if k.startswith("HH_GUARD_")]


def test_full_isolation_launches_without_the_guard(tmp_path, monkeypatch):
    """完整隔离不套这一层：bwrap 才是边界，命令行与环境同原先一字不差。"""
    seen, Captured = _capture_spawn(monkeypatch, stub_linux=True)
    with pytest.raises(Captured):
        run_async(cs.run_limited([PY, "-P", "w.py"], str(tmp_path), info={"level": cs.LEVEL_FULL}))
    argv, env = seen[0]
    assert argv[0] == "bwrap"
    assert argv[argv.index("--") + 1:] == [PY, "-I", "-c", cs._LINUX_BOOT, PY, "-P", "w.py"]
    assert cs._PY_GUARD_BOOT not in argv and not [k for k in env if k.startswith("HH_GUARD_")]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 路径")
def test_windows_restricted_launch_is_the_guard_itself(tmp_path, monkeypatch):
    """Windows 受限模式（开发机就是它）：同一解释器带原选项跑启动壳，后端根目录与工作区经环境变量交给它。"""
    seen, Captured = _capture_spawn(monkeypatch, stub_linux=False)
    monkeypatch.setattr(cs, "_BACKEND_ROOT", str(tmp_path / "server"))
    with pytest.raises(Captured):
        run_async(cs.run_limited([PY, "-P", "w.py", "x"], str(tmp_path)))
    argv, env = seen[0]
    assert argv == [PY, "-P", "-c", cs._PY_GUARD_BOOT, "w.py", "x"]
    assert env["HH_GUARD_ROOT"] == str(tmp_path / "server") and env["HH_GUARD_WS"] == str(tmp_path)
    assert not [k for k in cs.sandbox_env(str(tmp_path), PY) if k.startswith("HH_")]      # 净化环境本身不带它们
