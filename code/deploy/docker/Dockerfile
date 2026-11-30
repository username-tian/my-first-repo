# 瀚海明微 · 容器镜像（单进程 SQLite 拓扑）
# 构建上下文 = 离线包解压目录（app/ + wheels/）——依赖全部离线装，构建不碰外网
# 用法：cd hanhai-offline-<日期>/ && docker compose up -d --build
# （本文件与 docker-compose.yml、.env 来自 code/deploy/docker/）
FROM python:3.12-slim

RUN useradd -r -s /usr/sbin/nologin hanhai
WORKDIR /opt/hanhai/app

# 先装依赖再拷代码——代码改动可命中层缓存，不用重装 wheels
COPY app/requirements.txt /tmp/requirements.txt
COPY wheels/ /tmp/wheels/
RUN pip install --no-index --find-links /tmp/wheels \
      -r /tmp/requirements.txt python-docx lxml \
 && rm -rf /tmp/wheels /tmp/requirements.txt

COPY app/ /opt/hanhai/app/
RUN mkdir -p /opt/hanhai/data /opt/hanhai/app/uploads \
 && chown -R hanhai:hanhai /opt/hanhai

# 非 root 运行（与 install.sh 的 systemd 部署一致）
USER hanhai
ENV HANHAI_DB_PATH=/opt/hanhai/data/hanhai.db \
    PYTHONUNBUFFERED=1
EXPOSE 8000

# slim 镜像没有 curl，用 Python 做健康探测
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"

# 单 worker：SQLite 单写者 + 审计哈希链进程内锁（与 systemd 部署同约束）
CMD ["python", "-m", "uvicorn", "hanhai_server.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
