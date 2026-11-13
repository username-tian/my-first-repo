# -*- coding: utf-8 -*-
"""文档二：汉海平台部署指南。"""
from framework import (BL, CODE, H, NOTE, P, STATS, TB, PageBreak, Paragraph,
                       S, toc_block)

TITLE = "汉海知识平台部署指南"
SUBJECT = "汉海内网涉密 AI 知识与文档平台 · 离线部署与运维指南 V1.0"


def build(story):
    story.append(Paragraph("<b>目录</b>", S["toc_t"]))
    story.append(toc_block())
    story.append(PageBreak())

    # ---------- 1 架构与要求 ----------
    H(story, 1, "1 部署架构与要求")
    H(story, 2, "1.1 部署形态")
    P(story, "平台为单机单进程架构：后端 FastAPI 托管前端构建产物，单进程内完成 API、审计链写入与沙箱任务调度，"
             "数据落 SQLite（WAL 模式）。完全离线部署：服务器不需要访问互联网，全部依赖以 wheel 形式随包交付。")
    STATS(story, [("单机", "FastAPI + SQLite 单进程"),
                  ("20-200", "设计并发用户数"),
                  ("0 外联", "运行期不需要互联网"),
                  ("2 套", "wheels 覆盖 Python 3.11/3.12")])
    H(story, 2, "1.2 环境要求")
    TB(story,
       ["项目", "要求", "说明"],
       [["操作系统", "Linux x86_64（64 位）", "主流发行版均可，支持 systemd 更佳"],
        ["Python", "3.11 或 3.12", "安装脚本自动探测并创建独立 venv"],
        ["CPU / 内存", "4 核 / 8GB 起", "对话并发高或文档多时按需上调"],
        ["磁盘", "20GB 起", "数据库、上传与产物目录随使用增长"],
        ["网络", "仅开放一个服务端口", "默认 8000，可通过配置修改"],
        ["大模型", "内网 OpenAI 兼容端点（可选）", "vLLM / Ollama / 推理网关均可；未配置时走内置模拟回答"]],
       ratios=[0.2, 0.36, 0.44],
       caption="表 1-1 服务器环境要求")
    NOTE(story, "单 worker 是刻意设计：审计哈希链要求写入串行化，多 worker 会造成跨进程分叉。"
                "性能扩容请参考后续 PG + pgvector 方案，不要直接加 worker 数。", "warn")

    # ---------- 2 交付包 ----------
    H(story, 1, "2 交付包说明")
    P(story, "离线交付包为一个 tar.gz 压缩文件，随附 SHA256 校验文件。包内结构：")
    CODE(story, [
        "hanhai-offline-<日期>.tar.gz",
        "├── app/                  # 后端源码 + 前端构建产物（static/）",
        "│   ├── hanhai_server/    # FastAPI 后端",
        "│   ├── static/           # 前端 SPA（由后端单进程托管）",
        "│   ├── requirements.txt",
        "│   └── uploads/          # 上传与沙箱产物目录（运行时生成）",
        "├── wheels/               # Linux x86_64 全量依赖（py3.11/3.12）",
        "└── install.sh            # 一键安装脚本",
    ], label="图 2-1 离线包结构")
    P(story, "部署前先校验完整性（示例，以实际交付校验值为准）：")
    CODE(story, "sha256sum -c hanhai-offline-20261110.tar.gz.sha256")

    # ---------- 3 安装 ----------
    H(story, 1, "3 安装步骤")
    H(story, 2, "3.1 解压与执行")
    P(story, "将压缩包拷贝至目标服务器后执行（需要 root 权限）：")
    CODE(story, [
        "tar xzf hanhai-offline-20261110.tar.gz",
        "sudo bash install.sh",
    ])
    P(story, "安装脚本自动完成以下动作：", indent=False)
    BL(story, ["探测 Python 3.12 / 3.11，创建独立虚拟环境 /opt/hanhai/venv；",
               "以 --no-index --find-links wheels 离线安装全部依赖；",
               "创建 hanhai 运行用户并授权安装目录；",
               "生成 /etc/hanhai.env（自动写入 64 位随机 JWT 密钥，权限 600）；",
               "注册并启动 systemd 服务 hanhai，以 /healthz 做健康检查。"])
    H(story, 2, "3.2 安装脚本可选项")
    TB(story,
       ["环境变量", "默认值", "说明"],
       [["HANHAI_HOME", "/opt/hanhai", "安装目录"],
        ["HANHAI_PORT", "8000", "服务端口"]],
       ratios=[0.3, 0.24, 0.46],
       caption="表 3-1 install.sh 支持的环境变量")
    CODE(story, "sudo HANHAI_HOME=/data/hanhai HANHAI_PORT=9000 bash install.sh",
         label="自定义目录与端口示例")
    H(story, 2, "3.3 无 systemd 环境")
    P(story, "脚本检测不到 systemd 时自动退化为 nohup 方式启动：日志写入 /opt/hanhai/hanhai.log，"
             "进程号记录于 /opt/hanhai/hanhai.pid。")

    # ---------- 4 配置与上线 ----------
    H(story, 1, "4 初始配置与正式上线")
    H(story, 2, "4.1 配置文件 /etc/hanhai.env")
    TB(story,
       ["配置项", "必填", "说明"],
       [["HANHAI_JWT_SECRET", "是", "64 位十六进制 JWT 签名密钥，安装时自动生成，缺失或为默认值时服务拒绝启动"],
        ["HANHAI_PORT", "否", "服务端口，默认 8000"],
        ["HANHAI_SEED", "否", "1=启动时写入演示数据（默认）；正式环境必须改 0"],
        ["HANHAI_LLM_BASE_URL", "否", "OpenAI 兼容推理端点，如 http://vllm-a:8000/v1；留空走模拟回答"],
        ["HANHAI_LLM_MODEL", "否", "模型名，如 qwen2.5-32b-instruct"],
        ["HANHAI_LLM_API_KEY", "否", "推理端点密钥，经环境变量注入，不落库不回显"],
        ["HANHAI_CORS_ORIGINS", "否", "跨域白名单，生产同源部署无需设置"]],
       ratios=[0.28, 0.1, 0.62], center_cols={1},
       caption="表 4-1 配置项一览（/etc/hanhai.env，权限 600）")
    H(story, 2, "4.2 部署验证")
    BL(story, ["systemctl status hanhai 确认服务 active (running)；",
               "curl http://127.0.0.1:8000/healthz 返回 {\"status\":\"ok\"}；",
               "浏览器访问 http://服务器IP:8000 出现登录页；",
               "用演示账号登录（zhang / hanhai123 等 6 个账号），完成一次对话验证链路。"])
    H(story, 2, "4.3 正式上线三步")
    BL(story, ["第一步：编辑 /etc/hanhai.env，将 HANHAI_SEED 改为 0；",
               "第二步：systemctl restart hanhai 重启服务；",
               "第三步：为三员（保密、审计、系统）建立独立管理账号并令其立即改密，"
               "演示账号在正式环境停用或改密。"])
    NOTE(story, "<b>密钥管理：</b>HANHAI_JWT_SECRET 泄露等于全部会话可伪造。该文件权限必须保持 600，"
                "仅 root 与运行用户可读；轮换密钥会使全部在线会话失效，属正常现象。", "warn")

    # ---------- 5 大模型接入 ----------
    H(story, 1, "5 大模型接入")
    P(story, "平台通过 OpenAI 兼容协议访问内网推理服务，两种方式任选：")
    BL(story, ["环境变量：在 /etc/hanhai.env 中配置 HANHAI_LLM_BASE_URL / HANHAI_LLM_MODEL / HANHAI_LLM_API_KEY，重启生效；",
               "页面配置：系统管理员登录后在「系统设置 · 模型配置」填写端点与模型名保存（持久化到数据库，重启不丢），"
               "点击「测试连通」即时验证时延。"])
    P(story, "推荐 vLLM、Ollama 或内网推理网关，端点形如 http://推理机IP:8000/v1。"
             "未配置端点时平台走内置模拟回答，可用于先行部署验证流程。密钥只经环境变量注入，页面不回显、不落库。")

    # ---------- 6 备份恢复升级 ----------
    H(story, 1, "6 备份、恢复与升级")
    H(story, 2, "6.1 在线备份")
    P(story, "系统管理员在「系统设置 · 服务运维」点击「立即备份」，采用 SQLite backup API 在线生成一致性备份"
             "（含 WAL 数据），备份文件形如 hanhai-YYYYMMDD-HHMMSS.db，列于备份列表并可随时发起恢复。备份动作写审计。")
    H(story, 2, "6.2 恢复流程")
    BL(story, ["在备份列表点「恢复」，确认后系统将备份暂存为 .pending-restore 副本，不直接覆盖运行库。",
               "执行 systemctl restart hanhai。",
               "服务启动时在建立首个数据库连接前原子完成替换，日志出现「已应用暂存的数据库恢复副本」即成功。"])
    H(story, 2, "6.3 手动备份与升级")
    CODE(story, [
        "# 手动备份（停服或低峰执行）",
        "systemctl stop hanhai",
        "cp /opt/hanhai/app/hanhai.db  /备份目录/hanhai-$(date +%F).db",
        "cp -r /opt/hanhai/app/uploads /备份目录/",
        "systemctl start hanhai",
    ])
    P(story, "升级新版本：先按上节备份 hanhai.db 与 uploads/，解压新离线包覆盖 app/ 目录"
             "（JWT 密钥与配置不动），随后 systemctl restart hanhai。数据库结构变更由平台启动时自动补齐。")

    # ---------- 7 安全加固 ----------
    H(story, 1, "7 安全加固清单")
    TB(story,
       ["项", "措施"],
       [["网络", "防火墙仅放行服务端口；平台不得连接互联网；管理入口与业务入口同源收口"],
        ["密钥", "JWT 密钥 600 权限保存，纳入保密登记；禁止出现在邮件、聊天工具中"],
        ["账号", "一人一号；三员一人一员；首次登录强制改密；禁用演示账号"],
        ["审计", "定期（建议每周）由审计员执行链完整性校验并留档；备份文件按密级管理"],
        ["运维", "仅系统管理员执行备份/恢复；恢复与升级前必须先备份；操作均留审计"],
        ["沙箱", "保持默认策略：子进程隔离、120 秒超时、产物白名单；不得放宽"]],
       ratios=[0.14, 0.86],
       caption="表 7-1 上线安全加固清单")

    # ---------- 8 常见问题 ----------
    H(story, 1, "8 常见问题")
    TB(story,
       ["现象", "排查与处理"],
       [["healthz 不通", "systemctl status hanhai 看日志；确认端口未被占用：ss -lntp | grep 8000"],
        ["启动报 JWT 密钥错误", "检查 /etc/hanhai.env 是否存在且为 64 位十六进制；开发机调试可临时 HANHAI_ALLOW_DEV=1"],
        ["页面空白/静态资源 404", "确认包内 app/static 完整；升级后需覆盖整个 app 目录"],
        ["对话不走真模型", "未配置端点或端点不通；在系统设置页「测试连通」验证，注意推理机防火墙"],
        ["恢复后数据未变", "恢复为暂存机制，须重启服务后才生效"],
        ["登录提示锁定", "密码连错 5 次锁 10 分钟，等待或由保密管理员重置密码"],
        ["安装时 pip 失败", "确认目标机 Python 为 3.11/3.12；wheels 目录完整；安装必须 --no-index 离线"]],
       ratios=[0.26, 0.74],
       caption="表 8-1 常见问题排查")
    NOTE(story, "本指南对应交付包 hanhai-offline-20261110（SHA256 见随附 .sha256 文件）。"
                "安装脚本已在开发机完成逻辑验证，首次于目标服务器部署时建议在测试机先行演练。", "info")
    return story
