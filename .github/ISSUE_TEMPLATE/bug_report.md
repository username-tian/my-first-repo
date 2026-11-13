name: 🐛 缺陷报告
description: 报告一个功能缺陷或异常行为
labels: ["bug"]
body:
  - type: textarea
    id: what-happened
    attributes:
      label: 发生了什么
      description: 描述现象与预期行为的差异
      placeholder: |
        操作步骤：…
        预期：…
        实际：…
    validations:
      required: true
  - type: dropdown
    id: area
    attributes:
      label: 所属模块
      options:
        - 对话 / 助手
        - 知识库 / 检索
        - 数据问答
        - 定时任务
        - 代码工坊
        - 数据大屏
        - 皮肤 / 外观
        - 权限 / 审批（三员）
        - 部署 / 运维
        - 其他
  - type: input
    id: account-role
    attributes:
      label: 账号角色
      description: 出问题用的是哪类账号（业务/安全保密管理员/审计员/系统管理员）
      placeholder: 如：普通用户 zhang
  - type: textarea
    id: logs
    attributes:
      label: 控制台/后端日志（可选）
      description: 脱敏后粘贴；不得包含任何真实业务内容
      render: shell
  - type: checkboxes
    id: redline
    attributes:
      label: 涉密确认
      options:
        - label: 本报告不含任何真实业务数据、密钥、内部地址
          required: true
