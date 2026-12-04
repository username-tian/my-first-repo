# 瀚海明微 · 容器镜像（单进程 SQLite 拓扑）
# 构建上下文 = 离线包解压目录（app/ + wheels/）——依赖全部离线装，构建不碰外网
# 用法：cd hanhai-offline-<日期>/ && docker compose up -d --build
# （本文件与 docker-compose.yml、.env 来自 code/deploy/docker/）
FROM python:3.12-slim

# D141：对话页 Word/PPT/Excel 在线预览 = 容器内 LibreOffice 转 PDF（preview.py）；不装则预览退化为文本概览。
# 同时装免费楷体 + fontconfig 别名：容器里没有仿宋/黑体/楷体/微软雅黑/宋体，不别名会全部回退成同一款 Noto，
# 四套版式预览看起来一模一样（与 Dockerfile.app 同一套配置；镜像约增 600MB）
# bubblewrap（D148 / HH-01）：代码工坊完整隔离依赖，与 Dockerfile.app 保持一致
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    libgomp1 curl bubblewrap libreoffice-writer libreoffice-calc libreoffice-impress fonts-noto-cjk fontconfig \
    fonts-arphic-ukai fonts-liberation fonts-crosextra-carlito \
    && printf '%s\n' \
      '<?xml version="1.0"?>' \
      '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">' \
      '<fontconfig>' \
      '  <!-- D141：Windows/WPS 中文字体名 -> 容器内免费字体（docx/pptx/xlsx 预览转 PDF 按名回退） -->' \
      '  <alias binding="same"><family>宋体</family><prefer><family>Noto Serif CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>SimSun</family><prefer><family>Noto Serif CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>新宋体</family><prefer><family>Noto Serif CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>仿宋</family><prefer><family>Noto Serif CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>FangSong</family><prefer><family>Noto Serif CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>楷体</family><prefer><family>AR PL UKai CN</family></prefer></alias>' \
      '  <alias binding="same"><family>KaiTi</family><prefer><family>AR PL UKai CN</family></prefer></alias>' \
      '  <alias binding="same"><family>黑体</family><prefer><family>Noto Sans CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>SimHei</family><prefer><family>Noto Sans CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>微软雅黑</family><prefer><family>Noto Sans CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>Microsoft YaHei</family><prefer><family>Noto Sans CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>等线</family><prefer><family>Noto Sans CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>DengXian</family><prefer><family>Noto Sans CJK SC</family></prefer></alias>' \
      '  <alias binding="same"><family>Calibri</family><prefer><family>Carlito</family></prefer></alias>' \
      '  <alias binding="same"><family>Arial</family><prefer><family>Liberation Sans</family></prefer></alias>' \
      '  <alias binding="same"><family>Times New Roman</family><prefer><family>Liberation Serif</family></prefer></alias>' \
      '</fontconfig>' \
      > /etc/fonts/conf.d/99-hanhai-cjk.conf \
    && fc-cache -f && rm -rf /var/lib/apt/lists/*

# D164：pandoc（出稿子系统的 Word 引擎用，说明见 Dockerfile.app 的同名层）。单独一层、装不上不挡构建
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends pandoc \
    || echo "WARN: pandoc unavailable - docstudio Word export will report it is not installed"; rm -rf /var/lib/apt/lists/*

# D148：uid/gid 固定 10001（与 Dockerfile.app 一致）——宿主机按这个号 chown 挂载目录 data/ uploads/。
# 此前 useradd -r 取动态系统 uid（构建机不同可能不同），换镜像后宿主目录属主对不上，SQLite 建库会报
# unable to open database file
RUN groupadd -g 10001 hanhai && useradd -u 10001 -g 10001 -r -s /usr/sbin/nologin hanhai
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

# D160（生产口径）：入口先跑版本化数据库迁移（失败即退出不带病起服务），成功后 exec 起 uvicorn；
# 升级 = 换镜像 → 入口自动迁移 → 同一 ./data 卷。与 Dockerfile.app 同一套入口脚本
# （此 RUN 在 USER 之前以 root 执行，只是装脚本；运行时仍是非 root 的 hanhai）
RUN printf '%s\n' \
      '#!/bin/sh' \
      '# 瀚海入口（D160 生产口径）：先版本化迁移，失败即退出不带病起服务；成功后 exec 主进程' \
      'set -e' \
      'echo "[hanhai-entrypoint] 数据库迁移…"' \
      'python -m hanhai_server.migrate upgrade' \
      'exec "$@"' \
      > /usr/local/bin/hanhai-entrypoint \
    && chmod 755 /usr/local/bin/hanhai-entrypoint

# 非 root 运行（与 install.sh 的 systemd 部署一致）
USER hanhai
ENV HANHAI_DB_PATH=/opt/hanhai/data/hanhai.db \
    PYTHONUNBUFFERED=1
ENTRYPOINT ["/usr/local/bin/hanhai-entrypoint"]
EXPOSE 8000

# slim 镜像没有 curl，用 Python 做健康探测
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"

# 单 worker：SQLite 单写者 + 审计哈希链进程内锁（与 systemd 部署同约束）
CMD ["python", "-m", "uvicorn", "hanhai_server.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
