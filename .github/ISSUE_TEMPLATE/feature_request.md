name: ✨ 功能建议
description: 提出新功能或改进建议
labels: ["enhancement"]
body:
  - type: textarea
    id: problem
    attributes:
      label: 要解决什么问题
      description: 先说问题/场景，再说方案
      placeholder: 作为（角色），我在（场景）下需要（目标），因为（原因）
    validations:
      required: true
  - type: textarea
    id: solution
    attributes:
      label: 期望的方案
      description: 想要的行为；有取舍的话写清楚你倾向哪个
  - type: dropdown
    id: touches-gov
    attributes:
      label: 是否涉及权限/审计/密级边界
      description: 涉及则需要决策记录（D 编号）与复核人
      options:
        - 否
        - 是（会在 PR 里附决策记录）
  - type: checkboxes
    id: redline
    attributes:
      label: 涉密确认
      options:
        - label: 本建议不含任何真实业务数据、密钥、内部地址
          required: true
