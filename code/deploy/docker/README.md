# 瀚海明微 · Docker 部署（单容器 SQLite 拓扑）

与 `install.sh`（systemd 直装）等价的容器化部署。适合用 Docker 统一管理
启停/升级/回滚的场景。生产多副本拓扑（PG+Redis+MinIO）另见规划稿
`../docker-compose.yml`（`../docker-compose.yml.prod` 化进行中）。

## 前提

- Linux x86_64 + Docker Engine（≥24）+ compose v2 插件
- 离线包 `hanhai-offline-<日期>.tar.gz`（解压出 `app/` + `wheels/`）
- 基础镜像：二选一
  - 有外网/镜像加速：`python:3.12-slim`（默认 `Dockerfile`）
  - 完全离线：官方 rootfs 导入（`Dockerfile.offline`，见下节）

## 离线基础镜像（Docker Hub 拉不到时）

```bash
# rootfs 来源：https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release/
# 开发机已有：E:\hanhai\tools\linux-images\ubuntu-base-24.04.5-base-amd64.tar.gz
docker import ubuntu-base-24.04.5-base-amd64.tar.gz hanhai-base:24.04
# .env 里加：DOCKERFILE_NAME=Dockerfile.offline
```

`Dockerfile.offline` 用 `hanhai-base:24.04` 作底，Python 走系统 apt
（Ubuntu 源），依赖全部走包内 wheels——除 apt 源外零外网依赖。

## wheels 里为什么必须显式带 uvloop

`uvicorn[standard]` 对 uvloop 的依赖带 `sys_platform != "win32"` 标记。
打包机（Windows）上 `pip download --platform manylinux…` 求值环境标记时
按**宿主平台**算，uvloop 会被静默跳过——Linux 上一装就断（2026-11-10
首次部署实测踩坑）。`pack-offline.ps1` 已把 uvloop 加进显式下载清单；
补包应急：`vm\extra\uvloop-*.whl` 拷进 `wheels/` 即可。

## 三步部署

```bash
# 1) 解压离线包，把本目录文件（Dockerfile* / docker-compose.yml）放进去
#    注意：包内无外层目录，解到独立目录
mkdir hanhai-docker && tar xzf hanhai-offline-<日期>.tar.gz -C hanhai-docker
cd hanhai-docker

# 2) 生成随机 JWT 密钥写入 .env（离线基础镜像再加 DOCKERFILE_NAME 行，见上节）
echo "HANHAI_JWT_SECRET=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')" > .env
chmod 600 .env

# 3) 首次启动前：数据目录给容器内 hanhai 用户写权限，否则 SQLite 建库报 unable to open database file（实测踩坑）。
#    D148 起镜像内应用用户固定为 uid/gid 10001（此前 useradd -r 分到的系统 uid 多为 999）——
#    用旧镜像建过的安装升级后要重新 chown 一次，否则新镜像里的用户写不了旧目录
mkdir -p data uploads && sudo chown 10001:10001 data uploads

docker compose up -d --build
docker compose ps          # healthy 即成功
```

访问 `http://<主机>:8000`。D160 生产口径：默认**不带**演示账号（镜像与种子数据是生产镜像口径）——
空库先建管理账号：`printf '%s\n' '<口令>' | docker compose exec -T hanhai python -m hanhai_server.bootstrap --role sys --username <账号> --password-stdin`；
本机演示要演示账号（`zhang / hanhai123`）时：`.env` 显式写 `HANHAI_SEED=1` 后 `docker compose up -d` 重建。

## 数据落在哪（容器删了也不丢）

| 宿主机路径 | 容器路径 | 内容 |
|---|---|---|
| `./data/` | `/opt/hanhai/data` | hanhai.db（含 WAL 伴生文件）|
| `./uploads/` | `/opt/hanhai/app/uploads` | 上传与产物文件 |

## 常用管理命令

```bash
docker compose ps                     # 状态（healthy=正常）
docker compose logs -f --tail 100     # 跟日志
docker compose restart                # 重启
docker compose down                   # 停止并删容器（数据保留）
docker compose up -d --build          # 改代码后升级（重建镜像+容器）

# 备份（停写窗口内执行更稳）
tar czf hanhai-backup-$(date +%F).tgz data uploads .env

# 进容器排查
docker compose exec hanhai bash
```

## 与 systemd 部署的差异

| | install.sh（systemd） | Docker |
|---|---|---|
| 进程守护 | systemd（Restart=always） | restart: unless-stopped |
| 运行用户 | 系统 hanhai 用户 | 容器内 hanhai（非 root）|
| 数据位置 | /opt/hanhai/app/ | 宿主机 ./data ./uploads |
| 密钥 | /etc/hanhai.env（600） | .env（注意 chmod 600）|
| 依赖 | venv + wheels 离线装 | 镜像内 wheels 离线装 |
| 升级 | 覆盖 app/ + restart | 重新 build + up -d |

## 注意

- `.env` 含密钥，`chmod 600`，不进版本库
- 上线四件事与 systemd 版相同：改演示密码 / 配 LLM 端点 / 防火墙 / nginx+TLS
- D160 起 `HANHAI_SEED` 默认 0（不播演示数据）；要演示账号才在 `.env` 显式写 `HANHAI_SEED=1` 重建
- 本拓扑保留 `HANHAI_ALLOW_DEV=1`（SQLite 回落需要它放行启动闸）＝演示/练手用途；
  正式生产用 `../docker-compose.yml`（PG 全量拓扑，不设任何开发开关）；接口文档三件套
  与该开关解耦：未显式 `HANHAI_DEV_DOCS=1` 时 `/docs` `/redoc` `/openapi.json` 一律 404
- 升级：换镜像/重建后入口脚本自动 `python -m hanhai_server.migrate upgrade`（失败不起服务），数据在 `./data` 卷（见 `../README.md`「升级」节）
- D164 起镜像带 pandoc（apt 装在 `/usr/bin`；装不上只在构建日志留一行 WARN）：出稿子系统按源出 Word 用，**不用配置**。
  要用自带的一份：解进容器里看得见的目录，在本服务 `volumes` 加一行只读挂载，并在 `.env` 写
  `HANHAI_PANDOC=<可执行文件完整路径>`（compose 已透传；`HANHAI_PANDOC_DIRS` 可给目录清单）。详见 `../README.md`「出稿子系统的 pandoc」
- 同机 8000 端口只能给一个实例（systemd 版与容器版勿同时起）
