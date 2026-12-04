# 瀚海后端镜像（阶段二 L2）：python:3.12-slim + uvicorn 直跑
# 容器 restart:always 即守护（取代 Windows 侧 run_server.py 守护循环）。
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
# LibreOffice + 思源黑体：对话里 Word / PPT / Excel / 老格式点开预览时在容器内转 PDF（preview.py）；
# D151 起同一套组件还负责主对话的保真格式转换（docx / xlsx / pptx / pdf / html / csv 互转，fileops.py）。
# 不装 Java/GTK 推荐包。镜像约增 600MB，换全部办公格式可预览（D141）
# bubblewrap（D148 / HH-01）：代码工坊完整隔离依赖——不装则本机探测不到，HANHAI_CODELAB_REQUIRE_ISOLATION=1
# 下代码运行按 fail-closed 停用。容器内真正建起沙箱还需非特权用户命名空间：见 docker-compose.isolation.yml。
# D151：模型写的 python-docx / openpyxl / python-pptx 脚本（run_file_script）同样只在这个完整隔离下开放
# D141 字体保真：容器里没有仿宋/黑体/楷体/微软雅黑/宋体（Windows/WPS 字体），转 PDF 预览时会全部回退成
# 同一款 Noto，四套版式看起来一模一样——装免费楷体（AR PL UKai）+ fontconfig 按名别名，让预览贴近 Word 里的版式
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
# D151：PDF → Word（近似版式）依赖 LibreOffice 的 PDF 导入过滤器。Debian 12 起随 libreoffice-draw 提供，老版本是
# 独立的 libreoffice-pdfimport；两个都装不上就不装——转换时如实报「转换组件不支持 pdf 转 docx」，不会悄悄退成重排
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libreoffice-draw \
    || DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libreoffice-pdfimport \
    || echo "WARN: PDF import filter unavailable"; rm -rf /var/lib/apt/lists/*
# D164：出稿子系统（docstudio）的 Word 引擎用 pandoc 把规范 Markdown 套模板转成 .docx——独立程序，在沙箱 worker 里
# 调用、不联网、不链接。apt 装在 /usr/bin，本来就在渲染 worker 的 PATH 白名单里，不必配 HANHAI_PANDOC。
# 单独一层、装不上不挡构建（pandoc 的许可能否随交付包分发待用户确认，见 docs/decisions.md D164）：缺了只是
# 按源出 Word 如实报「本机没有安装文档转换组件 pandoc」，其余格式不受影响。确定不带就删掉这一层
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends pandoc \
    || echo "WARN: pandoc unavailable - docstudio Word export will report it is not installed"; rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY hanhai_server ./hanhai_server
COPY static ./static
# D148（HH-06）：应用以非 root 运行，uid/gid 固定为 10001——宿主机按这个号 chown 挂载卷（install.sh / update.sh）。
# 不用 useradd -r 的动态系统 uid：每台构建机分到的号可能不同，卷权限对不上，容器起不来。
# 运行期写入：/app/uploads（挂载卷）、/app/backups（页面备份）、/app/mcp_work（MCP 子进程目录，按需创建）、
# 系统 /tmp——前三项都在 /app 下，所以整个 /app 归 10001（与两个 legacy Dockerfile 的 chown -R 同口径）。
# -r 不建家目录：应用不写 HOME（依赖里没有需要可写 HOME 的库），HOME 不可写不影响运行。
RUN groupadd -g 10001 hanhai \
 && useradd -u 10001 -g 10001 -r -s /usr/sbin/nologin hanhai \
 && mkdir -p /app/uploads \
 && chown -R 10001:10001 /app
# 涉密基线：不设 HANHAI_ALLOW_EXTERNAL（外联放行仅开发机）；JWT 密钥走环境变量
# D160（生产口径）：入口先跑版本化数据库迁移（python -m hanhai_server.migrate upgrade，与 lifespan 内
# 自动升级同一套实现、幂等）——失败即退出，绝不带病起服务；成功后 exec 以同一进程起 uvicorn。
# 升级口径：拉新镜像 → 入口自动迁移 → 同一数据卷，无需手工跑脚本
RUN printf '%s\n' \
      '#!/bin/sh' \
      '# 瀚海入口（D160 生产口径）：先版本化迁移，失败即退出不带病起服务；成功后 exec 主进程' \
      'set -e' \
      'echo "[hanhai-entrypoint] 数据库迁移…"' \
      'python -m hanhai_server.migrate upgrade' \
      'exec "$@"' \
      > /usr/local/bin/hanhai-entrypoint \
    && chmod 755 /usr/local/bin/hanhai-entrypoint
EXPOSE 8000
# D148（HH-04）/ D160：/openapi.json 未显式 HANHAI_DEV_DOCS=1 时关闭（关闭时该路径显式 404，
# 不再落 SPA 回退返回 index.html 200）。探活走 /healthz（匿名可用，带版本号）
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD curl -sf http://127.0.0.1:8000/healthz >/dev/null || exit 1
USER 10001
ENTRYPOINT ["/usr/local/bin/hanhai-entrypoint"]
CMD ["python", "-m", "uvicorn", "hanhai_server.main:app", "--host", "0.0.0.0", "--port", "8000"]
