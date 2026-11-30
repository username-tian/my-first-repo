# 瀚海后端镜像（阶段二 L2）：python:3.12-slim + uvicorn 直跑
# 容器 restart:always 即守护（取代 Windows 侧 run_server.py 守护循环）。
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 curl && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY hanhai_server ./hanhai_server
COPY static ./static
# 涉密基线：不设 HANHAI_ALLOW_EXTERNAL（外联放行仅开发机）；JWT 密钥走环境变量
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD curl -sf http://127.0.0.1:8000/openapi.json >/dev/null || exit 1
CMD ["python", "-m", "uvicorn", "hanhai_server.main:app", "--host", "0.0.0.0", "--port", "8000"]
