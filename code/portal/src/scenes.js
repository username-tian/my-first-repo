/** 基础场景与内置技能的入口说明（2026-11-24 工作台改版；D156 调整）。
 *  SCENES 的键＝后端 scene 参数取值，现在只剩 qa / gw / data 三个基础场景。
 *  内置专家（expert_*）的卡片文案不再写在这里：D156 起由后端 experts.py 统一维护，前端经 /api/experts 取
 *  （store.experts）——首页入口、专家页、提问气泡上的「专家 · ××」三处用的都是同一份，改文案只改后端一处。
 *  needKb＝要有知识库才有依据，选中时自动带上「全部知识库」；hidden＝不作为入口露出（data 场景
 *  依赖演示台账数据，正式环境未必存在）。 */
import { EditPen, Collection, List, Tickets, Histogram, DataBoard, Document, Files, Notebook, Calendar, Promotion,
  MagicStick, Reading, Monitor, Microphone, DataLine, DocumentChecked, TrendCharts, Stamp, Compass, Coin } from '@element-plus/icons-vue'

export const SCENES = {
  qa: { label: '通用问答', desc: '日常问题的问答与写作', example: '用一段话介绍你能帮我做什么' },
  gw: { label: '公文写作', desc: '按公文规范起草、润色通知、请示、报告', example: '起草一份关于做好年终安全检查工作的通知' },
  data: { label: '数据问答', desc: '查询平台已接入的台账数据并汇总成表', hidden: true }
}

/** 内置技能（/api/skills 里 builtin 的那批）的入口图标与示例；键＝技能 key，没列到的用技能自己的描述 */
export const SKILL_ICON = {
  gwdraft: EditPen, zdwenda: Collection, jyjiyao: List, biaoshu: Tickets, shuju: Histogram,
  pptmake: DataBoard, pdfchenggao: Document, sanfang: Files,
  zongjie: Notebook, fangan: Calendar, xinxigao: Promotion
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
  sanfang: '把这份材料分别导出 Word、PDF 和 PPT',
  zongjie: '根据这些素材写一份上半年工作总结',
  fangan: '写一份档案数字化工作的实施方案，列清任务分工和时间节点',
  xinxigao: '给这次培训写一篇 500 字的消息'
}

/** 内置专家的图标（键＝scene 取值）；没列到的用 MagicStick */
export const EXPERT_ICON = {
  expert_zhidu: Reading, expert_gongwen: EditPen, expert_guzhang: Monitor, expert_huiyi: Microphone,
  expert_ppt: DataBoard, expert_shuju: DataLine, expert_hetong: Stamp, expert_biaoshu: Tickets,
  expert_xuanchuan: Promotion, expert_zongjie: Notebook
}

/** 自建专家 / 技能绑定的知识库用途（与后端 routers/agents.py 的 KB_MODES 对应） */
export const KB_MODES = {
  ref: { label: '参考', tip: '对话时自动在这些库里找素材，用得上就引；没找到也照常完成。适合范文库、写作类专家' },
  basis: { label: '依据', tip: '回答必须出自这些库，库里没有就明说；起草要有库内依据。适合制度问答、合规查询' }
}

/** 「按模板填写」：与内置专家 / 技能同一副骨架（角色 → 适用 → 做法 → 输出 → 依据与边界 → 自检），
 *  与后端 AI 起草（/api/agents/draft）给出的结构一致，用户照着填或让 AI 填都行 */
export const PROMPT_TEMPLATES = {
  assistant: `【角色】你是（单位 / 领域）的（什么专家），熟悉（专长）。
【适用】做（具体的事）；不做（不适用的事）。
【工作方法】①先（第一步）；②（第二步）；③（第三步）；④（第四步）。
【输出】（交付物的结构，逐项列出）
【知识、依据与边界】涉及（制度 / 数字 / 人名）的只依据用户材料或知识库引用；没有的写「____」，不要编造。
【自检】内部完成，不写进回答：（交付前核对什么）`,
  skill: `你是（什么）助手。平台会把你的回答直接生成文件时，你只负责正文。
【做法】①（第一步）；②（第二步）；③（第三步）。
【输出】（格式 / 结构）
【依据】只依据用户材料或知识库引用的内容；没有的留「____」，不编造。
【自检】内部完成，不写进正文：（核对什么）`
}
