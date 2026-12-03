# -*- coding: utf-8 -*-
"""代码工坊隔离执行器（执行域；D129）。

用户代码在个人工作区里运行，权限必须止于工作区。四层措施：
- 环境净化：子进程只拿到白名单变量（运行时目录 / 系统目录 / 临时目录 / 编码），服务进程的
  JWT 密钥、PG 连接串、模型密钥一概不继承——此前整份 os.environ 直接下发给用户代码；
- 资源限额：墙钟 TTL、内存、进程数、单文件大小、输出字节；超时或结束后杀整棵进程树
  （此前只杀直接子进程，脚本再派生的进程留作孤儿）；
- Linux 完整隔离（isolated）：装有 bubblewrap 时，用户代码跑在独立的用户 / 挂载 / PID /
  网络命名空间里——断网、系统目录只读、只挂工作区与运行时目录（upgrade-roadmap P2 的
  既定选型：rlimit + bubblewrap，Windows 开发机降级）；
- 无 bubblewrap 的 Linux 与 Windows 为受限模式（restricted）：净化环境 + 限额 + 杀进程树，
  但文件系统与网络未隔离。等级随 /api/codelab/run 与 /api/codelab/sandbox 如实返回，
  前端如实标注——受限模式不冒充完整隔离。

准入由 require_isolation() 现算：要求完整隔离（HANHAI_CODELAB_REQUIRE_ISOLATION=1，或非开发模式的默认）而本机
达不到就拒绝执行（fail-closed）；只有开发机且未显式配置时才落到受限模式。
受限模式另有一层 Python 脚本的读密钥拦截（_PY_GUARD_BOOT）——纵深防御，不是安全边界，说明见其上方注释。
"""
import asyncio
import os
import re
import shutil
import sys
import time

from . import config

TTL = 30                 # 单次运行墙钟上限（秒）
OUT_CAP = 64 * 1024      # stdout / stderr 各自保留的字节上限；超出部分照常读走后丢弃，不占内存
_GRACE = 2.0             # 主进程退出后留给后台子进程收尾的时间，之后杀树（脚本留后台进程不至于空等满 TTL）
MAX_CONCURRENT = 4       # 全进程同时运行的用户代码份数（内存上限 × 份数 = 用户代码可占用的内存硬顶）
LIMITS = {"mem_mb": 1024, "procs": 128, "fsize_mb": 64}      # 每次运行：提交内存 / 进程数 / 单文件大小

LEVEL_FULL = "isolated"
LEVEL_RESTRICTED = "restricted"
_LABEL = {LEVEL_FULL: "隔离运行", LEVEL_RESTRICTED: "受限运行"}


def require_isolation() -> bool:
    """本机达不到完整隔离时是否拒绝执行代码。每次调用现算，不随 import 冻结（运行中改环境、单测切换都即时生效）：
    HANHAI_CODELAB_REQUIRE_ISOLATION 显式 "1" / "0" 优先；没设时开发机（config.DEV_MODE）不要求，其余默认要求。
    2026-12-03 起未设 = 非开发模式默认 fail-closed（此前未设 = 不要求，生产漏配就悄悄退到受限模式）。"""
    v = os.environ.get("HANHAI_CODELAB_REQUIRE_ISOLATION")
    if v == "1":
        return True
    if v == "0":
        return False
    return not config.DEV_MODE

_slots: asyncio.Semaphore | None = None
_status: dict | None = None
_status_at = 0.0
_STATUS_TTL = 300.0


class SandboxUnavailable(Exception):
    """按策略拒绝执行（要求完整隔离而本机达不到），参数是给用户看的原因。"""


# ---------- Linux 启动壳：先设资源限额再 exec 用户程序 ----------
# 不用 preexec_fn：服务进程是多线程的，fork 与 exec 之间跑 Python 代码有死锁风险
# （subprocess 文档明示）。这里另起一个干净的解释器做这件事。
_LINUX_BOOT = r'''
import ctypes, os, resource, sys
mem, procs, fsize = (int(x) for x in os.environ.pop("HH_SANDBOX_LIMITS").split(","))
_MB = 1048576
failed = []
for name, lim in (("RLIMIT_AS", (mem * 2 * _MB, -1)), ("RLIMIT_DATA", (mem * _MB, -1)),
                  ("RLIMIT_CPU", (60, 65)), ("RLIMIT_NPROC", (procs, procs)),
                  ("RLIMIT_FSIZE", (fsize * _MB, fsize * _MB))):
    res = getattr(resource, name, None)
    if res is None:
        failed.append(name + " 不支持")
        continue
    try:
        resource.setrlimit(res, lim)
    except (ValueError, OSError) as e:
        failed.append(name + " " + str(e))
if failed:                                     # 限额设不上就不运行：不能对用户报「已限额」
    sys.stderr.write("沙箱限额未能全部生效，本次拒绝运行：" + "；".join(failed) + "\n")
    sys.exit(125)
try:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl(38, 1, 0, 0, 0)                         # PR_SET_NO_NEW_PRIVS
    if os.environ.pop("HH_SANDBOX_PDEATH", ""):
        libc.prctl(1, 9, 0, 0, 0)                      # PR_SET_PDEATHSIG = SIGKILL
        if os.getppid() == 1:                           # 服务进程在信号设好之前就已退出
            sys.exit(125)
except Exception:
    pass
os.execvpe(sys.argv[1], sys.argv[1:], os.environ)
'''

# 沙箱内只读放行的 /etc 条目：动态库解析、证书、时区、账号解析需要的几项；
# /etc 整体不进沙箱——/etc/hanhai.env 这类平台配置（含 JWT 密钥）不能被用户代码读到。
# 证书只放 certs：/etc/ssl/private 是宿主机私钥目录
_ETC_RO = ("/etc/alternatives", "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
           "/etc/localtime", "/etc/timezone", "/etc/ssl/certs", "/etc/ca-certificates",
           "/etc/passwd", "/etc/group", "/etc/nsswitch.conf", "/etc/hosts", "/etc/fonts",
           "/etc/python3", "/etc/python", "/etc/matplotlibrc")


def sandbox_env(ws: str, exe: str) -> dict[str, str]:
    """用户代码能看到的环境：从零构造，只放运行必需项。HOME / TEMP 指向工作区内的隐藏目录
    （_lab_ 前缀，文件树不显示），库的缓存与临时文件不会写进服务账号的真实用户目录。"""
    home, tmp = os.path.join(ws, "_lab_home"), os.path.join(ws, "_lab_tmp")
    os.makedirs(home, exist_ok=True)
    os.makedirs(tmp, exist_ok=True)
    env = {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    # D150：BLAS / OpenMP 线程池一律按 1 线程起。numpy 的 OpenBLAS 在 import 时就按机器核数给每个线程预留缓冲
    # （24 线程开发机实测：仅 import numpy 提交内存就从 8MB 涨到 756MB，工作集只有 60MB）。沙箱里的渲染 / 转换 /
    # 小脚本用不上多线程 BLAS，却会把按「提交内存」计的限额一口吃满（Windows Job 的内存上限、Linux 的 RLIMIT_DATA
    # 都是提交量）——PDF / Excel 出稿在 256MB 上限下整批失败就是这个原因；线程数本身也是在跟同机推理引擎抢核。
    # 用户脚本确实要并行：在 import numpy 之前自己设这几个环境变量即可（库在读入时才看它们）。
    env.update({"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
                "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"})
    if os.name == "nt":
        root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        sys32 = os.path.join(root, "System32")
        env.update({
            "SYSTEMROOT": root, "WINDIR": root, "COMSPEC": os.path.join(sys32, "cmd.exe"),
            "PATH": os.pathsep.join(dict.fromkeys([
                os.path.dirname(os.path.abspath(exe)), sys32, root,
                os.path.join(sys32, "Wbem"), os.path.join(sys32, "WindowsPowerShell", "v1.0")])),
            "PATHEXT": ".COM;.EXE;.BAT;.CMD",
            "TEMP": tmp, "TMP": tmp,
            "USERPROFILE": home, "HOME": home, "USERNAME": "codelab",
            "APPDATA": os.path.join(home, "AppData", "Roaming"),
            "LOCALAPPDATA": os.path.join(home, "AppData", "Local"),
        })
        for k in ("NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER"):   # 个别科学计算库会读
            if k in os.environ:
                env[k] = os.environ[k]
    else:
        env.update({
            "PATH": os.pathsep.join(dict.fromkeys([
                os.path.dirname(os.path.abspath(exe)), "/usr/local/bin", "/usr/bin", "/bin"])),
            "HOME": home, "TMPDIR": tmp, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
            "USER": "codelab", "SHELL": "/bin/sh",
        })
    return env


# ---------- Linux：bubblewrap 命令 ----------
def _runtime_dirs() -> list[str]:
    """Python 运行环境所在路径（按真实路径去重）：解释器、虚拟环境根、基础解释器根。
    虚拟环境必须整个挂——依赖装在它的 lib/pythonX.Y/site-packages 下，只挂 bin 时解释器
    找不到 pyvenv.cfg，回落成系统 Python，用户代码 import 不到平台已装的库。"""
    dirs: list[str] = []
    for p in (sys.executable, os.path.join(sys.prefix, "bin"), sys.prefix, sys.base_prefix):
        rp = os.path.realpath(os.path.abspath(p))
        if os.path.exists(rp) and not _covered(rp, dirs):
            dirs.append(rp)
    return dirs


def _covered(path: str, by: list[str]) -> bool:
    return any(path == b or path.startswith(b.rstrip("/") + "/") for b in by)


# --disable-userns（bubblewrap 0.6+）：禁止沙箱内再建用户命名空间，收窄用户代码可触达的内核面。
# 探测时确定本机版本是否支持；None = 尚未探测
_disable_userns: bool | None = None


def bwrap_command(ws: str, tails: list[str], extra_ro: list[str] = ()) -> list[str]:
    """拼 bubblewrap 命令行：--unshare-all（用户 / 挂载 / PID / 网络 / IPC / UTS 全隔离），
    系统与运行时目录只读挂载，工作区可写，/tmp 为 tmpfs，父进程退出即整体消亡。
    extra_ro：用户程序自身所在、不在上述目录里的路径（如便携 Node 的目录）。"""
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL"]
    if _disable_userns:
        args.append("--disable-userns")
    bound: list[str] = []
    for d in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/libx32"):
        if os.path.islink(d) or not os.path.isdir(d):
            continue
        args += ["--ro-bind-try", d, d]
        bound.append(d)
    for d in ("/bin", "/sbin", "/lib", "/lib64", "/libx32"):       # 合并式 usr（/bin → usr/bin）
        if os.path.islink(d):
            args += ["--symlink", os.path.relpath(os.path.realpath(d), "/"), d]
    for d in [*_runtime_dirs(), *(os.path.realpath(os.path.abspath(x)) for x in extra_ro)]:
        if not _covered(d, bound):
            args += ["--ro-bind-try", d, d]
            bound.append(d)
    for f in _ETC_RO:
        args += ["--ro-bind-try", f, f]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    args += ["--bind", ws, ws, "--chdir", ws]
    return args + ["--"] + list(tails)


async def _bwrap_exec(cmd: list[str], ttl: float) -> tuple[int | None, bytes]:
    """跑一条 bwrap 命令，返回 (退出码, stderr)。超时或起不来返回 (None, 原因)。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    except OSError as e:
        return None, f"bubblewrap 无法启动（{e.strerror or e}）".encode()
    try:
        _out, err = await asyncio.wait_for(proc.communicate(), timeout=ttl)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return None, b"bubblewrap probe timeout"
    return proc.returncode, err


async def _probe_bwrap() -> str:
    """实测 bwrap 能否在本机建立完整沙箱；成功返回空串，失败返回首行原因。"""
    global _disable_userns
    probe = ["/usr/bin/env", "true"]
    _disable_userns = True                    # 先按「支持 --disable-userns」试；旧版本不认这个选项再退回
    rc, err = await _bwrap_exec(bwrap_command(os.getcwd(), probe), 20)
    if rc is None:
        _disable_userns = None
        return err.decode("utf-8", "replace")[:160]
    if rc == 0:
        return ""
    text = err.decode("utf-8", "replace")
    if "disable-userns" in text:              # 不认该选项（版本过旧）：去掉重试，并在本次进程内记住
        _disable_userns = False
        rc, err = await _bwrap_exec(bwrap_command(os.getcwd(), probe), 20)
        if rc == 0:
            return ""
        if rc is None:
            return err.decode("utf-8", "replace")[:160]
        text = err.decode("utf-8", "replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1][:160] if lines else f"bubblewrap 退出码 {rc}"


async def status(force: bool = False) -> dict:
    """本机当前的隔离能力（探测结果缓存 _STATUS_TTL 秒）。"""
    global _status, _status_at
    if _status is not None and not force and time.time() - _status_at < _STATUS_TTL:
        return _status
    if sys.platform == "linux" and shutil.which("bwrap"):
        why = await _probe_bwrap()
        level, detail = (LEVEL_FULL, "bubblewrap：断网 · 系统目录只读 · 独立 PID / 用户命名空间") if not why \
            else (LEVEL_RESTRICTED, f"已安装 bubblewrap 但本机无法建立完整沙箱：{why}")
    elif sys.platform == "linux":
        level, detail = LEVEL_RESTRICTED, "未安装 bubblewrap：文件系统与网络未隔离"
    else:
        level, detail = LEVEL_RESTRICTED, f"{sys.platform} 开发机：文件系统与网络未隔离（完整隔离需 Linux + bubblewrap）"
    _status = {"level": level, "label": _LABEL[level], "detail": detail,
               "guards": ["环境净化", "资源限额", "超时杀进程树"]
               + (["断网", "文件系统隔离"] if level == LEVEL_FULL else []),
               "limits": {"ttl_s": TTL, "mem_mb": LIMITS["mem_mb"], "procs": LIMITS["procs"],
                          "fsize_mb": LIMITS["fsize_mb"], "out_bytes": OUT_CAP,
                          "max_concurrent": MAX_CONCURRENT},
               "required": require_isolation()}
    _status_at = time.time()
    return _status


# ---------- Windows：Job Object（整棵进程树的内存 / 进程数限额 + 超时整树终止） ----------
if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BasicLimit(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _ExtLimit(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BasicLimit), ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _K32.CreateJobObjectW.restype = wintypes.HANDLE
    _K32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _K32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _K32.OpenProcess.restype = wintypes.HANDLE
    _K32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _K32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _K32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _K32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                               wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _K32.QueryInformationJobObject.restype = wintypes.BOOL
    _K32.CloseHandle.argtypes = [wintypes.HANDLE]
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _LIMIT_ACTIVE_PROCESS, _LIMIT_JOB_MEMORY, _LIMIT_KILL_ON_JOB_CLOSE = 0x0008, 0x0200, 0x2000
    _PROCESS_SET_QUOTA, _PROCESS_TERMINATE = 0x0100, 0x0001

    class _ProcessEntry32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    _K32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _K32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _K32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    _K32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    _TH32CS_SNAPPROCESS = 0x00000002
    _INVALID_HANDLE = wintypes.HANDLE(-1).value

    class _WinJob:
        """把一次运行派生的全部进程装进同一个 Job：整树共享内存上限、进程数上限；
        句柄关闭（含服务进程自身退出）时整树立即终止，不留孤儿。建不出 Job 时 ok=False。"""

        def __init__(self, mem_mb: int, procs: int):
            self.ok, self.error, self._h = False, "", None
            h = _K32.CreateJobObjectW(None, None)
            if not h:
                self.error = f"CreateJobObject 失败（{ctypes.get_last_error()}）"
                return
            info = _ExtLimit()
            info.BasicLimitInformation.LimitFlags = (_LIMIT_ACTIVE_PROCESS | _LIMIT_JOB_MEMORY
                                                     | _LIMIT_KILL_ON_JOB_CLOSE)
            info.BasicLimitInformation.ActiveProcessLimit = procs
            info.JobMemoryLimit = mem_mb * 1048576
            if not _K32.SetInformationJobObject(h, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                                ctypes.byref(info), ctypes.sizeof(info)):
                self.error = f"SetInformationJobObject 失败（{ctypes.get_last_error()}）"
                _K32.CloseHandle(h)
                return
            self._h, self.ok = h, True

        def assign(self, pid: int) -> bool:
            """把已启动的进程放进 Job。紧随进程创建调用：解释器启动要几十毫秒，用户代码
            来不及在此之前派生进程。"""
            if not self.ok:
                return False
            hp = _K32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
            if not hp:
                self.error = f"OpenProcess 失败（{ctypes.get_last_error()}）"
                return False
            try:
                if not _K32.AssignProcessToJobObject(self._h, hp):
                    self.error = f"AssignProcessToJobObject 失败（{ctypes.get_last_error()}）"
                    return False
            finally:
                _K32.CloseHandle(hp)
            return True

        def assign_tree(self, pid: int) -> int:
            """把 pid 的全部后代进程也装进 Job，返回装进去的个数。
            进程是「先启动、后装 Job」（asyncio 起子进程没有挂起创建的口子）：python 要几十毫秒才跑到用户代码，
            但 soffice.exe 这类启动器几毫秒就把真正干活的子进程拉起来了，会赶在装 Job 之前——12-02 实测转换超时
            强杀后 soffice.bin 还活着。所以主进程存活期间反复收编后代（run_limited 每 100ms 调一次），漏网的很快补收。"""
            if not self.ok or pid <= 0:
                return 0
            snap = _K32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
            if snap == _INVALID_HANDLE:
                return 0
            kids: dict[int, list[int]] = {}
            try:
                e = _ProcessEntry32W()
                e.dwSize = ctypes.sizeof(e)
                more = _K32.Process32FirstW(snap, ctypes.byref(e))
                while more:
                    kids.setdefault(int(e.th32ParentProcessID), []).append(int(e.th32ProcessID))
                    more = _K32.Process32NextW(snap, ctypes.byref(e))
            finally:
                _K32.CloseHandle(snap)
            n, stack, seen = 0, [pid], {pid}
            while stack:
                for c in kids.get(stack.pop(), ()):
                    if c in seen:
                        continue
                    seen.add(c)
                    stack.append(c)
                    hp = _K32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, c)
                    if not hp:
                        continue                    # 已经退出 / 无权打开：装不进就跳过，不算失败
                    try:
                        if _K32.AssignProcessToJobObject(self._h, hp):
                            n += 1
                    finally:
                        _K32.CloseHandle(hp)
            return n

        def terminate(self) -> None:
            if self.ok:
                _K32.TerminateJobObject(self._h, 1)

        def peak_mb(self) -> int | None:
            """整棵进程树的内存峰值（MB）：Job 的 PeakJobMemoryUsed；查询失败返回 None。"""
            if not self.ok:
                return None
            info, ret = _ExtLimit(), wintypes.DWORD(0)
            if not _K32.QueryInformationJobObject(self._h, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                                  ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(ret)):
                return None
            return int(info.PeakJobMemoryUsed // 1048576)

        def close(self) -> None:
            if self._h:
                _K32.CloseHandle(self._h)
                self._h = None


async def _drain(stream, cap: int) -> tuple[bytes, int]:
    """读到底：保留前 cap 字节，其余丢弃并计数。"""
    buf, dropped = bytearray(), 0
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            return bytes(buf), dropped
        take = min(len(chunk), max(cap - len(buf), 0))
        buf += chunk[:take]
        dropped += len(chunk) - take


async def _wait_exit(proc, ttl: float, job=None) -> bool:
    """等主进程退出，返回是否超时。
    Windows 下轮询 Popen 句柄：asyncio 的 wait() 要等输出管道全部关闭才返回，而脚本留下的
    后台进程会一直占着管道（实测被拖到满 TTL）。POSIX 下必须走 proc.wait()——子进程只能被
    回收一次，抢先 poll() 会让 asyncio 的子进程监视器拿不到退出事件、wait() 永远挂起。
    job（Windows 的 Job Object）给了的话，轮询间隙顺带把新派生的后代进程收编进去（见 _WinJob.assign_tree）。"""
    if sys.platform != "win32":
        try:
            await asyncio.wait_for(proc.wait(), ttl)
            return False
        except asyncio.TimeoutError:
            return True
    popen = proc._transport.get_extra_info("subprocess")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ttl
    while popen.poll() is None:
        if loop.time() >= deadline:
            return True
        if job is not None:
            job.assign_tree(proc.pid)
        await asyncio.sleep(0.1)
    return False


async def _kill_tree(proc, job) -> None:
    """终止整棵进程树：有 Job 用 Job，否则 Windows 退回 taskkill /T，POSIX 杀进程组。"""
    if job is not None and getattr(job, "ok", False):
        job.terminate()
    elif sys.platform == "win32":
        killer = await asyncio.create_subprocess_exec(
            "taskkill", "/PID", str(proc.pid), "/T", "/F",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        await killer.wait()
    else:
        try:
            os.killpg(proc.pid, 9)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    try:                                   # 收尸并拿到退出码；杀不掉（理论上有 Job 不会发生）也不卡住请求
        await asyncio.wait_for(proc.wait(), 5)
    except asyncio.TimeoutError:
        pass


async def _collect(*tasks) -> list:
    """等输出读取结束并取回结果。清树之后仍有残余进程占着管道时，5 秒后放弃等待。"""
    try:
        return list(await asyncio.wait_for(asyncio.gather(*tasks), 5))
    except asyncio.TimeoutError:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return [(b"", 0)] * len(tasks)


def _exe_dirs(exe: str, ws: str) -> list[str]:
    """用户程序自身所在、要只读带进沙箱的目录（系统目录 / Python 运行时目录里的不返回）——
    如便携 Node 的目录（取 bin 的上一级：全局模块在其 lib/node_modules 下）。
    相对路径的 argv[0] 一律不带：它相对哪个目录解析说不清，带错等于把服务端目录挂进沙箱。
    目录层级不足两级（/opt、/ 这类）也不带——把根或一级目录挂进去，等于把整台主机只读交给用户代码。"""
    if not os.path.isabs(exe):
        return []
    bin_dir = os.path.dirname(os.path.realpath(exe))
    root = os.path.dirname(bin_dir) if os.path.basename(bin_dir) == "bin" else bin_dir
    if len([p for p in os.path.splitdrive(root)[1].split(os.sep) if p]) < 2:
        root = bin_dir
    return [] if _covered(root, [os.path.realpath(ws)]) else [root]


def worker_ro(*paths: str) -> list[str]:
    """平台 worker（平台自己的代码、按文件路径启动）在完整隔离下要带进沙箱的只读路径——run_limited 的 extra_ro 用。

    为什么需要：bwrap_command 只挂工作区 / 系统目录 / Python 运行时目录，仓库目录不在其中。D153 起 worker 按路径执行
    （python -P <包目录>/sandbox_worker.py），完整隔离（Linux + bubblewrap）下沙箱里没有这个文件，出稿 / 改文件全部
    can't open file（2026-12-03 修；Windows 与未装 bubblewrap 的 Linux 走受限模式，本清单不起作用）。
    给什么挂什么：目录整目录只读，文件只挂这一个文件；不存在的路径跳过。这里不兜底「把仓库目录都带上」——
    调用方只给 worker 真正要读的：
    - 渲染 worker（sandbox.py 的 _run_job）：worker 所在的包目录（含按路径加载的 ppt_layouts.py 与之后的版式模块）
      + 自托管字体所在目录；
    - 文件 worker（fileops.py 的 _run_worker）：只用 worker 自己这一个文件——它会用 runpy 执行模型写的脚本，
      整包目录挂进去，模型写的脚本就读得到平台源码；
    - 两者都带 worker_env 放进 PYTHONPATH 的用户级 site-packages（它不在 sys.prefix 下，运行时目录覆盖不到）。
    挂载一律只读（bwrap_command 用 --ro-bind-try）：worker 往工作区写，这些目录写不进去。"""
    out: list[str] = []
    for p in paths:
        if not p or not p.strip():        # 空串经 abspath 会变成服务进程的当前目录——那正是密钥 / 数据库所在的目录，绝不能挂
            continue
        rp = os.path.realpath(os.path.abspath(p))
        if os.path.exists(rp) and rp not in out:
            out.append(rp)
    return out


# ---------- 受限模式：Python 脚本的读密钥拦截（纵深防御，不是安全边界） ----------
# 受限模式（Windows，或没装 bubblewrap 的 Linux）下子进程与服务进程是同一个系统用户，按绝对路径读得到服务目录下的
# .llm_keys / .env.pg / .jwt_secret / 数据库 / 备份。这一层把「Python 解释器 + 脚本文件」形态的启动改成：同一解释器
# 先跑下面的启动壳，装上审计钩子后在同一进程里跑脚本。同一条路径判断用在 open 与几个不经 open 的入口上
# （shutil 的复制与移动——Windows 上 copy2 / copytree / 跨盘的 move 直接走 CopyFile2，只有它自己的事件；
# os.rename / os.link / os.symlink / os.remove / os.rmdir / shutil.rmtree / os.truncate；sqlite3.connect）：
# 落在后端根目录之下、本次任务工作区之外的点开头文件、数据库及其伴生文件、backups/ 子目录、服务日志，一概碰不了。
# 工作区豁免按解析后的真实路径比较：工作区里的联接 / 软链接指到根目录的，解析后落在工作区之外，照样拦。
# 只在受限模式启用（完整隔离走 bwrap，服务目录根本不在挂载集里）；-c / -m 形态与非 Python 程序不受影响。
# 兜不住的（务必知道）：这层只挡 Python 层的文件访问——ctypes / 原生代码可绕过；带 dir_fd 的相对路径只能按
# 当前目录判（open 的事件参数里没有 dir_fd）；改权限 / 改时间、列目录与 stat 不拦（文件名和大小看得到）；
# 钩子不随进程继承，脚本自己再起的子进程（subprocess / multiprocessing）不带钩子；挡不了非 Python 解释器（如 node）。
# 真正的边界是完整隔离，非开发模式默认要求完整隔离（见 require_isolation）。
_BACKEND_ROOT = os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # 后端根目录 = 包目录的上一级
_PY_GUARD_BOOT = r'''
import os, runpy, sys

_root = os.environ.pop("HH_GUARD_ROOT", "")           # 后端根目录：服务进程传进来，读完即删，脚本看不到
_ws = os.environ.pop("HH_GUARD_WS", "")               # 本次任务的工作区：其下的点文件 / 数据库是用户自己的东西，不拦
if not _root or not os.path.isabs(_root):
    sys.stderr.write("沙箱启动壳没有拿到后端根目录，本次拒绝运行\n")
    sys.exit(125)
_ROOT = os.path.normcase(os.path.realpath(_root))
_WS = os.path.normcase(os.path.realpath(_ws)) if _ws and os.path.isabs(_ws) else ""
_BACKUPS = os.path.join(_ROOT, "backups")
_LOG = "uvicorn.out.log"
_WHY_READ = "受限模式下不能读取服务端密钥与数据文件"
_WHY_WRITE = "受限模式下不能改动、移动或删除服务端密钥与数据文件"
_DB = (".db", ".sqlite", ".sqlite3")
# 事件名 → 参数里是路径的位置。open 之外是几个不经 open 就能碰文件的入口：shutil 的复制与移动（Windows 上
# copy2 / copytree / 跨盘的 move 直接走 CopyFile2，只有它自己的事件）、改名的两个系统调用、硬链接与软链接、删除、
# 截断、sqlite3.connect（C 扩展自己开文件）。判断与 open 完全同一条。
_EVENTS = {"open": (0,), "shutil.copyfile": (0, 1), "_winapi.CopyFile2": (0, 1), "shutil.copytree": (0, 1),
           "shutil.move": (0, 1), "sqlite3.connect": (0,), "os.truncate": (0,), "os.remove": (0,), "os.rmdir": (0,),
           "os.rename": (0, 1), "os.link": (0, 1), "os.symlink": (0, 1), "shutil.rmtree": (0,)}
_COPY_IN = ("open", "shutil.copyfile", "_winapi.CopyFile2", "shutil.copytree", "shutil.move", "sqlite3.connect")


def _under(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _resolve(x):
    if isinstance(x, int) or x is None:               # 文件描述符
        return None
    try:
        return os.path.normcase(os.path.realpath(os.fsdecode(os.fspath(x))))
    except Exception:
        return None


def _hit(p):
    # 路径按真实路径（解析软链接 / 目录联接）比较：在后端根目录之下、工作区之外，且是点开头的文件、数据库及其
    # -wal / -shm / -journal 伴生文件（同样是数据库内容）、backups/ 子目录、服务日志之一。
    name = os.path.basename(p).lower()
    stem = name[:-8] if name.endswith("-journal") else (name[:-4] if name[-4:] in ("-wal", "-shm") else name)
    return _under(p, _ROOT) and not (_WS and _under(p, _WS)) and (
        name.startswith(".") or _under(p, _BACKUPS) or name == _LOG or os.path.splitext(stem)[1] in _DB)


def _hook(event, args):
    slots = _EVENTS.get(event)
    if slots is None:
        return
    for i in slots:
        x = args[i] if i < len(args) else None
        if event == "sqlite3.connect" and isinstance(x, str) and x.startswith("file:"):
            x = x[5:].partition("?")[0]                # URI 形态：file:<路径>?参数
            if x.startswith("//"):
                continue
        p = _resolve(x)
        if p and (_hit(p) or (event == "shutil.rmtree" and p == _ROOT)):
            writing = event not in _COPY_IN or (i > 0 and event != "sqlite3.connect")   # 第 0 个参数是「从哪读」
            if event == "open" and not writing:
                mode, flags = args[1], args[2]
                writing = (isinstance(mode, str) and set(mode) & set("wax+")) or (
                    isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC))
            raise PermissionError(13, _WHY_WRITE if writing else _WHY_READ, args[i])


_hook.__code__ = _hook.__code__.replace(co_filename="<hanhai-sandbox-policy>")   # 报错栈里自报家门，不显示成 <string>

_SCRIPT = os.path.abspath(sys.argv[1])
_SHELL_FILES = {"<string>", "<frozen runpy>", getattr(runpy, "__file__", "<frozen runpy>")}


def _tidy(exc):
    # 去掉启动壳自己的栈帧：外侧（启动壳与 runpy 的调用）和最里侧（钩子抛错那一帧），连带异常链
    for _ in range(50):
        if exc is None:
            return
        tb = exc.__traceback__
        while tb is not None and tb.tb_frame.f_code.co_filename in _SHELL_FILES:
            tb = tb.tb_next
        exc.__traceback__ = tb
        if tb is not None and tb.tb_next is not None and tb.tb_next.tb_next is None \
                and tb.tb_next.tb_frame.f_code.co_filename == "<hanhai-sandbox-policy>":
            tb.tb_next = None
        exc = exc.__cause__ or exc.__context__


def _report():
    # 脚本自己没接住的异常：照「直接运行脚本」的样子回显——去掉启动壳与 runpy 的栈帧，只留脚本自己的；退出码 1
    import traceback
    kind, exc = sys.exc_info()[:2]
    try:
        _tidy(exc)
        tb = exc.__traceback__
        if tb is None and isinstance(exc, OSError):     # 脚本本身打不开：与解释器同口径，退出码 2
            sys.stderr.write(sys.executable + ": can't open file " + repr(_SCRIPT) + ": " + str(exc) + "\n")
            raise SystemExit(2)
        sys.excepthook(kind, exc, tb)
    except SystemExit:
        raise
    except BaseException:
        traceback.print_exc()
    raise SystemExit(1)


sys.argv = [_SCRIPT, *sys.argv[2:]]
if not getattr(sys.flags, "safe_path", 0) and sys.path and sys.path[0] == "":
    sys.path[0] = os.path.dirname(_SCRIPT)             # 直接运行脚本时 import 路径首位是脚本所在目录（-c 形态才是当前目录）
sys.addaudithook(_hook)
try:
    _ns = runpy.run_path(_SCRIPT, run_name="__main__")   # 同一进程里跑，钩子才留得住
except SystemExit:
    raise
except BaseException:
    _report()
# runpy 跑完会把 __main__ 换回启动壳自己：把脚本的全局名并回去，之后才收尾的线程 / 退出钩子仍找得到脚本里定义的类与函数
sys.modules["__main__"].__dict__.update(_ns)
'''

_PY_NAME = re.compile(r"(python|py)w?(\d+(\.\d+)*)?(\.exe)?")   # 解释器的文件名（小写比对）：python / python3.12 / py.exe…
_PY_VALUE_OPTS = ("-X", "-W", "-Q", "--check-hash-based-pycs")  # 值在下一个参数里的解释器选项


def _python_script(argv: list[str]) -> int:
    """argv 是「Python 解释器 + 脚本文件 + 参数」时返回脚本在 argv 里的下标；其余形态返回 -1：argv[0] 不是
    Python（node / soffice…）、-c 代码、-m 模块、从标准输入读（-）、只有解释器选项没有脚本。解释器选项
    （-P、-u、-X utf8…）一律跳过——平台 worker 就是 python -P <worker.py>。"""
    if len(argv) < 2 or not _PY_NAME.fullmatch(os.path.basename(argv[0].replace("\\", "/")).lower()):
        return -1
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "-" or (a.startswith("-") and a[:2] in ("-c", "-m")):
            return -1
        if a.startswith("-"):
            i += 2 if a in _PY_VALUE_OPTS and i + 1 < len(argv) else 1
            continue
        return i
    return -1


def _guarded(argv: list[str]) -> list[str] | None:
    """受限模式下要套读密钥拦截的命令行：Python + 脚本文件形态改成「同一解释器带原选项跑启动壳再跑脚本」；
    其余形态返回 None（照原样启动）。"""
    i = _python_script(argv)
    if i < 0:
        return None
    return [argv[0], *argv[1:i], "-c", _PY_GUARD_BOOT, *argv[i:]]


async def run(argv: list[str], ws: str, ttl: float = TTL, out_cap: int = OUT_CAP) -> dict:
    """在工作区 ws 内运行 argv，等它结束。返回：
    exit / killed（是否被强制终止）/ stdout / stderr / dropped（被截断的输出字节数）/
    elapsed_ms / level（本次运行的隔离等级）/ limits（资源限额；None=本机未套上）。
    策略要求完整隔离而本机达不到时抛 SandboxUnavailable。"""
    global _slots
    info = await status()
    if require_isolation() and info["level"] != LEVEL_FULL:
        raise SandboxUnavailable(
            "本机未达到代码执行要求的完整隔离，代码运行已停用。请联系系统管理员：在 Linux 上安装 "
            f"bubblewrap 并确认其可用。当前：{info['detail']}")
    if _slots is None:
        _slots = asyncio.Semaphore(MAX_CONCURRENT)
    try:                                   # 已有 MAX_CONCURRENT 份在跑：最多等 ttl 秒，不无限排队
        await asyncio.wait_for(_slots.acquire(), ttl)
    except asyncio.TimeoutError:
        raise SandboxUnavailable(f"当前运行中的代码已达 {MAX_CONCURRENT} 份，请稍后再试") from None
    try:
        return await run_limited(argv, ws, ttl, out_cap, info=info)
    finally:
        _slots.release()


async def run_limited(argv: list[str], ws: str, ttl: float = TTL, out_cap: int = OUT_CAP, *,
                      limits: dict | None = None, extra_ro: list[str] | None = None,
                      env: dict | None = None, stdin: bytes | None = None,
                      info: dict | None = None) -> dict:
    """一次受限执行，不带槽位排队（D150 统一执行器 sbox 用：准入 / 排队由 sbox 管，这里只管隔离与限额）。
    limits 覆盖 {mem_mb, procs, fsize_mb}；extra_ro 追加只读挂载目录（LibreOffice 这类自带目录树的程序）；
    env 覆盖净化后的环境（渲染 worker 要带用户级 site-packages）；stdin 是喂给子进程的字节（None = 不接）。
    返回同 run()，另带 peak_mb（整棵进程树的内存峰值；本机取不到时为 None）。"""
    lim = {**LIMITS, **{k: v for k, v in (limits or {}).items() if v}}
    info = info or await status()
    job = proc = None
    out_task = err_task = None
    try:
        env = sandbox_env(ws, argv[0]) if env is None else dict(env)
        guarded = _guarded(argv) if info["level"] != LEVEL_FULL else None   # 受限模式下 Python 脚本套读密钥拦截
        if guarded is not None:
            env["HH_GUARD_ROOT"] = _BACKEND_ROOT              # 后端根目录照拦；本次任务的工作区豁免
            env["HH_GUARD_WS"] = ws
        if sys.platform == "win32":
            launch, kw = guarded or list(argv), {}
            job = _WinJob(lim["mem_mb"], lim["procs"])
        else:
            env["HH_SANDBOX_LIMITS"] = ",".join(str(lim[k]) for k in ("mem_mb", "procs", "fsize_mb"))
            launch = [sys.executable, "-I", "-c", _LINUX_BOOT, *(guarded or argv)]
            if info["level"] == LEVEL_FULL:
                launch = bwrap_command(ws, launch, extra_ro=[*_exe_dirs(argv[0], ws), *(extra_ro or ())])
            else:
                env["HH_SANDBOX_PDEATH"] = "1"      # 无 bwrap 时由启动壳自己设父进程退出信号
            kw = {"start_new_session": True}
        t0 = time.time()
        proc = await asyncio.create_subprocess_exec(
            *launch, cwd=ws, env=env,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **kw)
        if job is not None and not job.assign(proc.pid):
            job.ok = False             # 没能装进 Job：限额未生效，清树退回 taskkill，结果里如实报告
        if job is not None and job.ok:
            job.assign_tree(proc.pid)  # 启动器已经拉起的子进程先收编一批；之后每 100ms 再收
        if stdin is not None:          # 喂完就关：子进程读完 stdin 才会开始干活
            try:
                proc.stdin.write(stdin)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass                   # 子进程起不来或已退出：原因看 stderr
            finally:
                try:
                    proc.stdin.close()
                except (BrokenPipeError, ConnectionResetError, OSError, AttributeError):
                    pass
        out_task = asyncio.create_task(_drain(proc.stdout, out_cap))
        err_task = asyncio.create_task(_drain(proc.stderr, out_cap))
        killed = orphans = False
        if await _wait_exit(proc, ttl, job):                   # 主进程结束（或超时）
            killed = True
        else:
            _done, pending = await asyncio.wait({out_task, err_task}, timeout=_GRACE)
            orphans = bool(pending)                             # 留了后台进程占着输出管道
        peak = job.peak_mb() if (job is not None and job.ok and not killed) else None
        if killed or orphans:
            await _kill_tree(proc, job)
        (out, dropped_out), (err, dropped_err) = await _collect(out_task, err_task)
        if not (killed or orphans):
            await _kill_tree(proc, job)                        # 正常结束也清一次：脚本留下的后台进程不带到下一次
        code = proc._transport.get_extra_info("subprocess").returncode
        limited = job is None or job.ok
        return {"exit": -9 if killed else code,
                "killed": killed, "orphans_killed": orphans,
                "stdout": out.decode("utf-8", "replace"),
                "stderr": err.decode("utf-8", "replace"),
                "dropped": dropped_out + dropped_err, "elapsed_ms": int((time.time() - t0) * 1000),
                "level": info["level"],
                "limits": lim if limited else None,
                "limits_error": None if limited else (job.error or "资源限额未生效"),
                "peak_mb": peak}
    finally:
        if job is not None:
            job.close()                # KILL_ON_JOB_CLOSE：仍在 Job 里的残余进程随之终止
