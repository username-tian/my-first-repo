/** 对话页「权限与能力」面板（借鉴 AutoClaw 完全访问权限）：
 *  - 8 项能力开关，单例状态 + localStorage 按账号持久化
 *  - 完全访问 = 一键开启当前账号可用的全部能力；密级过滤与全程审计不因授权豁免
 *  - AI 运维仅系统管理员（sys）可开启；文转图 / 视频制作需「模型服务」注册对应端点后生效（后端接入为 P1） */
import { computed, ref } from 'vue'
import store from './store'
import {
  DataBoard, EditPen, Fold, Guide, Monitor, Picture, Reading, VideoCamera
} from '@element-plus/icons-vue'

export const CAPS = [
  { id: 't2i', icon: Picture, name: '文转图', desc: '提示词生成示意图 / 海报；产物自动附密级标与水印', color: '#7c5ce0', def: false },
  { id: 'i2t', icon: Reading, name: '图转文', desc: '扫描件 / 图片 OCR 转可检索文本，入库前自动执行', color: '#0f8a4c', def: true },
  { id: 'vid', icon: VideoCamera, name: '视频制作', desc: '脚本 / 分镜生成与离线渲染合成；产物入产物库留痕', color: '#b54708', def: false },
  { id: 'nav', icon: Guide, name: '导航视窗', desc: '内网站点、共享目录与文件的可视化导航与直达', color: '#0e7490', def: false },
  { id: 'ops', icon: Monitor, name: 'AI 运维', desc: '巡检 / 告警 / 自愈剧本；仅系统管理员可启用', color: '#d92d20', def: false, admin: true },
  { id: 'ctx', icon: Fold, name: '上下文压缩管理', desc: '长对话自动分段摘要压缩，节省 token 配额', color: '#364fc7', def: true },
  { id: 'ppt', icon: DataBoard, name: 'PPT 制作', desc: '大纲一键成稿 PPT，套用单位模板与水印', color: '#7c5ce0', def: true },
  { id: 'anno', icon: EditPen, name: '标注制作与审查', desc: '批注稿生成＋双人复核，结论走审批中心', color: '#0f8a4c', def: true }
]

const KEY = () => 'hh_caps_' + (store.user?.username || 'me')
const DEF = {}
CAPS.forEach(c => { DEF[c.id] = c.def })

function load() {
  const v = { ...DEF }
  try {
    const s = (JSON.parse(localStorage.getItem(KEY()) || '{}') || {}).caps
    if (s) CAPS.forEach(c => { if (typeof s[c.id] === 'boolean') v[c.id] = s[c.id] })
  } catch { /* 坏数据回退默认 */ }
  return v
}

const caps = ref(load())
const capsOpen = ref(false)
const isSys = computed(() => store.user?.role === 'sys')
const avail = computed(() => CAPS.filter(c => !c.admin || isSys.value))
const capsOn = computed(() => CAPS.filter(c => caps.value[c.id]).length)
const fullAcc = computed(() => avail.value.every(c => caps.value[c.id]))
const shieldLabel = computed(() => fullAcc.value ? '完全访问' : `受限 · ${capsOn.value}/${CAPS.length}`)

function persist() { localStorage.setItem(KEY(), JSON.stringify({ caps: caps.value })) }
function setMode(full) {
  CAPS.forEach(c => { caps.value[c.id] = full ? (!c.admin || isSys.value) : c.def })
  persist()
}
function toggleCap(id) { caps.value[id] = !caps.value[id]; persist() }

export function useCaps() {
  return { CAPS, caps, capsOpen, isSys, capsOn, fullAcc, shieldLabel, setMode, toggleCap }
}
