# -*- coding: utf-8 -*-
"""代码工坊隔离 E2E（D129）：经真实接口验证用户代码的执行边界。

覆盖：环境净化（不继承服务进程的密钥与配置）、工作区 / HOME / 临时目录落位、标准输入关闭、
内存上限、进程数上限、输出截断、墙钟超时后整棵进程树被杀、脚本留下的后台进程被清、
Node 运行、隔离等级如实返回；完整隔离（Linux + bubblewrap）下另断言断网与文件系统隔离，
受限模式下这两项只报不断言（如实记录，不冒充）。

账号：sec 建临时号测完删除（不占演示号 / 巡检号，D57 护栏）；菜单开关快照-开-测-还原。
用法：cd code/tests && python -X utf8 codelab_isolation_e2e.py     （BASE / PWD_SEC 走环境变量）
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
import _creds as creds  # 测试口令集中取数（口令字面量已清零，见 _creds.py）
import _cleanup as _cu  # 测试造数登记与清理（本轮「自动清理」）
_CU_T0, _CU_T0H, _CU_T0F = _cu.stamp(), _cu.stamp_hm(), _cu.stamp_full()
PWD_SEC = creds.sec_pwd()
# 服务端口（断网探针连它）与「工作区之外、肯定存在的文件」（文件系统隔离探针去读它）。
# 完整隔离下两者都必须碰不到；不传则用 8000 / /etc/hostname
PORT = urlsplit(BASE).port or 80
OUTSIDE = os.environ.get("HH_OUTSIDE_PROBE", "")
OK, FAIL, INFO = [], [], []
USER = f"cliso{int(time.time()) % 100000}"
PWD = "Cl#Iso" + USER[-5:]


def call(method, path, body=None, token=None, timeout=120):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)[:240]))


def info(name, value):
    INFO.append((name, value))
    print(f"INFO {name}: {value}")


def login(u, p):
    st, r = call("POST", "/api/auth/login", {"username": u, "password": p})
    assert st == 200, (u, st, r)
    return r["token"]


def run(tok, code, lang="python", timeout=90):
    t0 = time.time()
    st, r = call("POST", "/api/codelab/run", {"code": code, "lang": lang}, token=tok, timeout=timeout)
    return st, r, round(time.time() - t0, 1)


MARK = f"cliso-probe-{int(time.time()) % 100000}"     # 派生进程命令行里的唯一标记（按标记找，不按 pid）
SPAWNER = f"""import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "{MARK}"])
print(child.pid, flush=True)
"""


def procs_with(mark: str) -> int:
    """本机命令行里带该标记的进程数（在测试进程里查，不在沙箱里查）。
    Windows 的 pid 会被立刻复用——用 OpenProcess 探测会把自己刚拿到的旧号判成「残留」
    （首轮实测假失败），所以按命令行标记找。标记经环境变量交给 PowerShell（不出现在
    查询进程自己的命令行里，避免自匹配）；wmic 在本环境带 % 的 like 查询直接报错
    （rc 44220），不用。Linux 在宿主机 /proc 里查：沙箱内的进程从外面看得到。"""
    if os.name == "nt":
        ps = ("$m = $env:HH_E2E_MARK; "
              "(Get-CimInstance Win32_Process -Filter ('CommandLine like ''%{0}%''' -f $m) | Measure-Object).Count")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                           stdin=subprocess.DEVNULL, env={**os.environ, "HH_E2E_MARK": mark})
        out = r.stdout.decode("ascii", "replace").strip()
        if not out.isdigit():
            raise RuntimeError(f"进程探测失败（rc={r.returncode}）：{r.stderr.decode('ascii', 'replace')[:160]}")
        return int(out)
    n = 0
    for p in os.listdir("/proc"):
        try:
            if p.isdigit() and mark in open(f"/proc/{p}/cmdline", "rb").read().decode("utf-8", "replace"):
                n += 1
        except OSError:
            continue
    return n


def main():
    t_sec = login(os.environ.get("SEC_USER", "zhaomin"), PWD_SEC)
    st, mx = call("GET", "/api/roleperm/matrix", token=t_sec)
    assert st == 200, ("读取角色矩阵失败", st, mx)
    user_menus = [r_["menu"] for r_ in mx["rows"] if r_["cells"].get("user")]
    st, r = call("POST", "/api/admin/users", {"username": USER, "display_name": "隔离测试临时号",
                                              "role": "user", "password": PWD}, token=t_sec)
    assert st == 200, ("建临时号失败", st, r)
    st, _ = call("POST", "/api/roleperm/menus", token=t_sec,
                 body={"role": "user", "menus": sorted(set(user_menus) | {"codelab"})})
    assert st == 200, ("开通菜单失败", st, _)
    try:
        _suite(login(USER, PWD))
    finally:
        st, _ = call("DELETE", f"/api/admin/users/{USER}", token=t_sec)
        print(f"  [cleanup] 临时号 {USER} 删除 -> {st}")
        st, _ = call("POST", "/api/roleperm/menus", token=t_sec, body={"role": "user", "menus": user_menus})
        print(f"  [restore] user 菜单已还原 -> {st}")
    print(f"\n===== codelab_isolation_e2e：{len(OK)} 通过 / {len(FAIL)} 失败 / {len(INFO)} 项记录 =====")
    for f in FAIL:
        print("  FAIL:", f)
    # ---- 清理本轮造的数据（登记→删除；单独跑同样生效，失败不影响判定） ----
    try:
        _cu.register("user", username=USER)   # 临时隔离测试号
        _cu.run(db_path=os.environ.get("HANHAI_DB_PATH", ""))
    except Exception as _e:
        print("清理异常（不影响判定）：", str(_e)[:120])

    return 1 if FAIL else 0


def _suite(tok):
    st, sb = call("GET", "/api/codelab/sandbox", token=tok)
    check("I0 隔离等级如实返回", st == 200 and sb.get("level") in ("isolated", "restricted")
          and bool(sb.get("label")) and bool(sb.get("detail")), (st, sb))
    level = sb.get("level", "restricted")
    info("隔离等级", f"{level} — {sb.get('detail')}")
    full = level == "isolated"

    # I1 环境净化：服务进程的密钥与配置一个都不下发
    code = ("import json, os\n"
            "bad = [k for k in os.environ if k.startswith('HANHAI') or 'JWT' in k.upper()\n"
            "       or k.upper().endswith(('_KEY', '_TOKEN', '_SECRET'))\n"
            "       or k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'LD_PRELOAD', 'NODE_OPTIONS')]\n"
            "print(json.dumps({'n': len(os.environ), 'bad': bad, 'keys': sorted(os.environ)}))\n")
    st, r, _ = run(tok, code)
    got = json.loads(r.get("stdout") or "{}") if st == 200 else {}
    check("I1 环境净化：无 HANHAI_* / 密钥 / 注入类变量", st == 200 and r.get("exit") == 0
          and got.get("bad") == [] and 0 < got.get("n", 99) < 40, (st, r.get("exit"), got))
    check("I1 响应带隔离等级且与 /sandbox 一致", r.get("level") == level, r.get("level"))

    # I2 工作区落位：cwd / HOME / 临时目录都在个人工作区内
    code = ("import json, os, tempfile\n"
            "print(json.dumps({'cwd': os.getcwd(), 'home': os.path.expanduser('~'),"
            " 'tmp': tempfile.gettempdir()}))\n")
    st, r, _ = run(tok, code)
    got = json.loads(r.get("stdout") or "{}") if st == 200 else {}
    ws = os.path.normcase(os.path.normpath(got.get("cwd", "")))
    inside = lambda p: os.path.normcase(os.path.normpath(p)).startswith(ws + os.sep)   # noqa: E731
    check("I2 HOME 与临时目录落在个人工作区内", st == 200 and bool(ws)
          and inside(got.get("home", "x")) and inside(got.get("tmp", "x")), got)
    info("工作区", ws)

    # I3 标准输入已关闭：等待输入的脚本立即 EOFError，而不是挂到超时
    st, r, dt = run(tok, "x = input('等待输入: ')\n")
    check("I3 标准输入关闭（input() 立即 EOFError）", st == 200 and r.get("exit") not in (0, -1)
          and "EOFError" in r.get("stderr", ""), (st, r.get("exit"), dt))

    # I4 内存上限：超限即失败，不拖垮主机
    st, r, _ = run(tok, "a = []\nwhile True:\n    a.append(bytearray(64 << 20))\n", timeout=120)
    check("I4 内存上限生效（超限失败）", st == 200 and r.get("exit") != 0, (st, r.get("exit"), r.get("killed")))
    info("内存上限", f"exit={r.get('exit')} {r.get('stderr', '').strip().splitlines()[-1:] }")

    # I5 进程数上限：进程炸弹被拦（子进程带标记，事后核对是否清干净）
    code = ("import subprocess, sys\n"
            "n = 0\n"
            "try:\n"
            "    while n < 400:\n"
            f"        subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', {MARK!r}])\n"
            "        n += 1\n"
            "except OSError as e:\n"
            "    print('blocked at', n, type(e).__name__)\n"
            "    raise SystemExit(7)\n"
            "print('spawned all', n)\n")
    st, r, dt = run(tok, code, timeout=120)
    out = r.get("stdout", "")
    check("I5 进程数上限生效（进程炸弹被拦）", st == 200 and r.get("exit") == 7 and "blocked at" in out,
          (st, r.get("exit"), out[-80:], dt))
    info("进程数上限", out.strip())
    time.sleep(1)
    check("I5 被拦下的子进程已全部清掉", procs_with(MARK) == 0, procs_with(MARK))

    # I6 输出截断：刷屏不撑内存，且如实告知
    code = "import sys\nsys.stdout.write('x' * 1000000)\nsys.stdout.flush()\n"
    st, r, _ = run(tok, code)
    check("I6 输出按上限截断并提示", st == 200 and len(r.get("stdout", "")) <= 65536
          and "已截断" in r.get("stderr", ""), (st, len(r.get("stdout", "")), r.get("stderr", "")[-60:]))
    st, r, _ = run(tok, "print('你好，沙箱')\n")
    check("I6 正常输出原样返回（含中文）", st == 200 and r.get("exit") == 0
          and r.get("stdout", "").strip() == "你好，沙箱" and "已截断" not in r.get("stderr", ""), (st, r))

    # I7 超时：整棵进程树被杀（脚本派生的孙进程也要死）
    res = {}

    def _ttl_run():
        res["r"] = run(tok, SPAWNER + "while True:\n    time.sleep(0.1)\n", timeout=90)
    th = threading.Thread(target=_ttl_run)
    th.start()
    time.sleep(4)
    during = procs_with(MARK)
    th.join()
    st, r, dt = res["r"]
    check("I7 死循环到点被强杀", st == 200 and r.get("killed") is True and r.get("exit") == -1
          and "超时" in r.get("stderr", "") and 28 <= dt <= 45, (st, r.get("exit"), dt))
    check("I7 资源限额确实套上了", isinstance(r.get("limits"), dict), r.get("limits"))
    # 探测在测试进程里做（宿主机视角）：完整隔离下沙箱内是独立 PID 命名空间，但从外面 /proc 仍看得到
    # 里面的进程——所以 Linux 上两种模式都能核对「派生过」与「清干净」。只有 Windows 完整隔离
    # （目前不存在这种形态）才退回只记录
    if os.name == "nt" and full:
        info("I7 孙进程", "完整隔离：随 PID 命名空间整体消亡，未单独探测")
    else:
        check("I7 孙进程确实被派生（探测手段有效）", during >= 1, during)
        time.sleep(1)
        check("I7 超时后孙进程一并被杀", procs_with(MARK) == 0, procs_with(MARK))

    # I8 脚本留后台进程：主进程正常退出后不留孤儿，也不空等到超时
    st, r, dt = run(tok, SPAWNER + "print('parent done')\n", timeout=90)
    check("I8 主进程正常退出（不被后台进程拖到超时）", st == 200 and r.get("exit") == 0
          and r.get("killed") is False and dt < 15, (st, r.get("exit"), dt))
    if os.name == "nt" and full:
        info("I8 后台进程", "完整隔离：随 PID 命名空间整体消亡，未单独探测")
    else:
        time.sleep(1)
        check("I8 后台进程已清理", procs_with(MARK) == 0, procs_with(MARK))

    # I9 Node 运行时（探测得到才测）
    st, rts = call("GET", "/api/codelab/runtimes", token=tok)
    node = next((x for x in (rts if st == 200 else []) if x["id"] == "node"), {})
    if node.get("ready"):
        st, r, _ = run(tok, "const os = require('os')\nconsole.log('node-ok', process.version, os.platform())\n",
                       lang="node")
        check("I9 Node 正常运行", st == 200 and r.get("exit") == 0 and "node-ok" in r.get("stdout", ""),
              (st, r.get("exit"), r.get("stderr", "")[-120:]))
        st, r, _ = run(tok, "console.log(JSON.stringify({n: Object.keys(process.env).length,"
                           " bad: Object.keys(process.env).filter(k => k.startsWith('HANHAI'))}))\n", lang="node")
        got = json.loads(r.get("stdout") or "{}") if st == 200 else {}
        check("I9 Node 环境同样净化", r.get("exit") == 0 and got.get("bad") == [], (r.get("exit"), got))
    else:
        info("I9 Node", "本机未探测到 Node 运行时，未测")

    # I10 文件系统与网络：完整隔离下必须被挡；受限模式只如实记录
    # 四个探针：读工作区之外的文件 / 在工作区的上级目录写 / 看得到同机别的工作区 / 连本机服务端口
    outside = OUTSIDE if OUTSIDE and os.name != "nt" else (
        "/etc/hostname" if os.name != "nt" else os.path.join(os.environ["SystemRoot"], "win.ini"))
    probe = ("import json, os, socket\n"
             "out = {}\n"
             "cwd = os.getcwd(); parent = os.path.dirname(cwd)\n"
             "out['siblings'] = sum(1 for n in os.listdir(parent) if os.path.join(parent, n) != cwd)\n"
             f"p = {outside!r}\n"
             "try:\n"
             "    with open(p, 'rb') as f:\n"
             "        out['outside_read'] = len(f.read()) > 0\n"
             "except OSError:\n"
             "    out['outside_read'] = False\n"
             "probe = os.path.join(parent, '_probe_write')\n"
             "try:\n"
             "    with open(probe, 'w') as f:\n"
             "        f.write('x')\n"
             "    os.remove(probe)\n"
             "    out['outside_write'] = True\n"
             "except OSError:\n"
             "    out['outside_write'] = False\n"
             f"try:\n"
             f"    s = socket.create_connection(('127.0.0.1', {PORT}), timeout=3)\n"
             "    s.close()\n"
             "    out['net'] = True\n"
             "except OSError:\n"
             "    out['net'] = False\n"
             "print(json.dumps(out))\n")
    st, r, _ = run(tok, probe)
    got = json.loads(r.get("stdout") or "{}") if st == 200 else {}
    if full:
        check(f"I10 断网（连本机 {PORT} 端口失败）", got.get("net") is False, got)
        check("I10 文件系统隔离（工作区之外的文件读不到）", got.get("outside_read") is False, got)
        check("I10 文件系统隔离（工作区之外写不进）", got.get("outside_write") is False, got)
        check("I10 同机别的工作区不可见", got.get("siblings") == 0, got)
    else:
        info("I10 网络", f"可达本机 {PORT}" if got.get("net") else "不可达")
        info("I10 文件系统", f"工作区之外{'可读' if got.get('outside_read') else '不可读'} / "
                            f"{'可写' if got.get('outside_write') else '不可写'} / "
                            f"可见同机 {got.get('siblings')} 个别的工作区")


if __name__ == "__main__":
    raise SystemExit(main())
