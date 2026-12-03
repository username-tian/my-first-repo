/** caps 能力开关（D111 起纯状态，无 UI）：
 *  - Chat 内能力面板（CapBtn/CapPanel）已下线——文转图/视频制作独立成页（/gent2i、
 *    /genvid，D87），面板开关与弹窗生成入口成重复链路，一并移除
 *  - 六键语义不变，随对话流上送供后端消费（ctx 压缩 / i2t 图转文 / agent 智能体）；
 *    「导出 PPT」按钮显隐仍读 caps.ppt
 *  - 无 UI 读写路径 → 恒默认值（不再读 localStorage：历史开关会永久冻结且无法更改）；
 *    库级授权与全程审计不因授权豁免（制度硬边界，后端强制；密级体系已放弃，D129） */
import { ref } from 'vue'

export const CAP_DEF = {
  t2i: false,      // 文转图：独立页面承接，chat 流内不消费
  i2t: true,       // 图转文：附件 OCR，入库前自动执行
  vid: false,      // 视频制作：独立页面承接
  ctx: true,       // 已废弃（D127）：压缩改手动按钮（POST /chat/convs/{id}/ctx/compress，
                   // 摘要落库可撤销），后端不再消费此键；保留仅为旧客户端兼容
  ppt: true,       // PPT 制作：导出 PPT 按钮显隐
  agent: true      // 智能体：强档模型自主工具，本地档位不生效。对话页上送时覆盖为 'auto'
                   // （D155：先不挂工具、模型判断需要才挂——网页端已没有深度模式开关）
}

const caps = ref({ ...CAP_DEF })

export function useCaps() {
  return { caps }
}
