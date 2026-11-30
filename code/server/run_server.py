# -*- coding: utf-8 -*-
"""后端守护循环（D80 重建）：uvicorn 挂了 3 秒自动拉起，日志续写 uvicorn.out.log。
等效于原 bash while 循环；用 python 跑是为了能被 powershell 以隐藏窗口常驻启动。
"""
import os
import subprocess
import sys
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

# UTF-8 模式向下传递（2026-11-23）：uvicorn 子进程不继承解释器启动参数（-X utf8 只管
# 本进程）；WMI 派生的守护拿不到 Agent Shell 的 PYTHONUTF8=1，子进程会回落 GBK——
# 日志变 GBK、沙箱内 node 的 UTF-8 输出按 GBK 解码成乱码。守护统一给子进程定型。
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

while True:
    with open("uvicorn.out.log", "ab") as log:
        try:
            subprocess.run([PY, "-m", "uvicorn", "hanhai_server.main:app",
                            "--host", "0.0.0.0", "--port", "8000"],
                           stdout=log, stderr=log, timeout=86400)
        except subprocess.TimeoutExpired:
            pass
    time.sleep(3)
