# -*- coding: utf-8 -*-
"""后端守护循环（D80 重建）：uvicorn 挂了 3 秒自动拉起，日志续写 uvicorn.out.log。
等效于原 bash while 循环；用 python 跑是为了能被 powershell 以隐藏窗口常驻启动。

D147：① 单实例——同一份代码只允许一个守护（进程级文件锁）。此前被中断的轮次会留下游离守护，
多个守护各自拉起 uvicorn 互相抢 8000，输家每 3 秒崩一次：历史日志里 10563 次启动有 10440 次
是这种绑定失败。② 子进程起来不到 10 秒就退（端口被别的程序占了 / 导入错误）→ 退避重试 3→60 秒，
不再每 3 秒刷一屏。
"""
import hashlib
import os
import subprocess
import sys
import tempfile
import time

os.chdir(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# JWT 密钥：优先 .jwt_secret 文件（gitignored；start.bat 时代的随机串延续使用）
_js = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".jwt_secret")
if os.path.isfile(_js):
    with open(_js, encoding="utf-8") as f:
        os.environ.setdefault("HANHAI_JWT_SECRET", f.read().strip())

# 外联模型放行（D39 离线基线的开发机白名单开关）：本机=开发机（有外网），
# glm 强档三条靠它可见——漏配会让强档整体隐藏、强档域套件全 SKIP/降级
# （D80 巡检实锤）。涉密部署机严禁设置此变量。
os.environ.setdefault("HANHAI_ALLOW_EXTERNAL", "1")

# 开发机口径（生产启动闸的显式放行，见 hanhai_server/config.py）——本脚本是开发机守护：
#   HANHAI_ALLOW_DEV=1 → 未配置 PG 时允许回落 SQLite（非开发模式缺连接直接拒绝启动）
#   HANHAI_SEED=1      → 空库写入演示账号与演示数据（代码默认已改为关；生产不得带出固定口令）
os.environ.setdefault("HANHAI_ALLOW_DEV", "1")
os.environ.setdefault("HANHAI_SEED", "1")
# D160：接口文档三件套（/docs /redoc /openapi.json）的门控改为独立的 HANHAI_DEV_DOCS
# （不再跟 ALLOW_DEV 走；生产镜像与交付脚本一律不设）。开发机守护显式打开，维持开发体验。
os.environ.setdefault("HANHAI_DEV_DOCS", "1")

# UTF-8 模式向下传递（2026-11-23）：uvicorn 子进程不继承解释器启动参数（-X utf8 只管
# 本进程）；WMI 派生的守护拿不到 Agent Shell 的 PYTHONUTF8=1，子进程会回落 GBK——
# 日志变 GBK、沙箱内 node 的 UTF-8 输出按 GBK 解码成乱码。守护统一给子进程定型。
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

# 单次 uvicorn 最长运行秒数，到点主动重启（兜底慢泄漏）；0 = 不限时。
# 72h 长稳验收必须设 0，否则进程永远活不过 24h、长稳数据没有意义。
MAX_UP_S = float(os.environ.get("HANHAI_DAEMON_MAX_UP_S", "86400") or 0)


def _acquire_single_instance():
    """拿住本代码目录的进程级文件锁（放在系统临时目录，不进仓库）；拿不到返回 None。
    锁随进程存活、进程退出由操作系统释放——不用 PID 文件（Windows 上 PID 会被立刻复用，误判）。"""
    tag = hashlib.sha256(os.path.abspath(__file__).encode("utf-8")).hexdigest()[:12]
    path = os.path.join(tempfile.gettempdir(), f"hanhai_run_server_{tag}.lock")
    f = open(path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


_LOCK = _acquire_single_instance()      # 持有到进程结束
if _LOCK is None:
    print("[run_server] 已有一个 run_server 守护在运行，本进程退出（不再抢 8000）", flush=True)
    sys.exit(0)

_backoff = 3
while True:
    _t0 = time.monotonic()
    _timed_out = False
    with open("uvicorn.out.log", "ab") as log:
        try:
            subprocess.run([PY, "-m", "uvicorn", "hanhai_server.main:app",
                            "--host", "0.0.0.0", "--port", "8000"],
                           stdout=log, stderr=log, timeout=MAX_UP_S or None)
        except subprocess.TimeoutExpired:
            _timed_out = True
    # 正常退出或跑满时限 → 3 秒拉起；起来不到 10 秒就退 → 指数退避（封顶 60 秒）
    _ran = time.monotonic() - _t0
    _backoff = min(_backoff * 2, 60) if (not _timed_out and _ran < 10) else 3
    time.sleep(_backoff)
