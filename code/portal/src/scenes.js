/** 内置专家场景与内置技能的入口说明（2026-11-24 工作台改版）。
 *  SCENES 的键＝后端 scene 参数取值：expert_* 是内置专家，qa/gw/data 是基础场景。
 *  label / desc / example 供首页场景入口（Chat.vue）、专家卡与「用这个专家」（Assistant.vue）共用——
 *  文案只在这里维护一份。example 只是帮你填进输入框的起点，不直接发送。
 *  needKb＝要有知识库才有依据，选中时自动带上「全部知识库」；hidden＝不作为入口露出（data 场景
 *  依赖演示台账数据，正式环境未必存在）。 */
import { EditPen, Collection, List, Tickets, Histogram, DataBoard, Document, Files } from '@element-plus/icons-vue'

export const SCENES = {
  qa: { label: '通用问答', desc: '日常问题的问答与写作', example: '用一段话介绍你能帮我做什么' },
  gw: { label: '公文写作', desc: '按公文规范起草、润色通知、请示、报告', example: '起草一份关于做好年终安全检查工作的通知' },
  data: { label: '数据问答', desc: '查询平台已接入的台账数据并汇总成表', hidden: true },
  expert_zhidu: { label: '制度检索助手', desc: '从制度库里找依据，逐条注明出处', needKb: true,
    example: '查一下差旅住宿标准是多少，并注明出处' },
  expert_gongwen: { label: '公文校核助手', desc: '按公文格式规范检查文稿，指出问题',
    example: '帮我检查这份通知稿的格式、用词和标点' },
  expert_guzhang: { label: '故障诊断助手', desc: '根据故障现象给出排查步骤与处置建议',
    example: '设备通电后指示灯不亮、风扇不转，帮我排查' }
}

/** 内置技能（/api/skills 里 builtin 的那批）的入口图标与示例；键＝技能 key，没列到的用技能自己的描述 */
export const SKILL_ICON = {
  gwdraft: EditPen, zdwenda: Collection, jyjiyao: List, biaoshu: Tickets, shuju: Histogram,
  pptmake: DataBoard, pdfchenggao: Document, sanfang: Files
}
export const SKILL_EXAMPLE = {
  gwdraft: '起草一份关于做好年终安全检查工作的通知',
  zdwenda: '差旅住宿标准是多少？',
  jyjiyao: '把附件里的会议记录整理成纪要，列出议定事项、责任人和时限',
  biaoshu: '对照招标文件检查这份投标文件，列出偏离项',
  shuju: '分析附件里的表格，按部门汇总并给出结论',
  // D153：「PPT 制作」改成了说出主题直接出文件——示例不再依赖「这份材料」（首页点进去并没有附件）
  pptmake: '做一份 10 页的人工智能发展趋势汇报 PPT',
  pdfchenggao: '把这份通知排成公文成稿',
  sanfang: '把这份材料分别导出 Word、PDF 和 PPT'
}
