# -*- coding: utf-8 -*-
"""pg_vectorize 常驻包装（D80）：崩溃恢复后续灌，日志落 vectorize.log。"""
import os
import subprocess
import sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))
while True:
    with open("vectorize.log", "ab") as log:
        p = subprocess.run([sys.executable, "-X", "utf8", "pg_vectorize.py"],
                           stdout=log, stderr=log)
    if p.returncode == 0:
        break            # 全量完成（脚本幂等，退出 0 = HNSW 就绪）
    # 中途异常（如 8082 抖动）——等 60s 重试（断点续跑）
    with open("vectorize.log", "ab") as log:
        log.write(f"[wrapper] exit={p.returncode}, retry in 60s\r\n".encode())
    import time
    time.sleep(60)
