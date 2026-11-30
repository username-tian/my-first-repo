/** 上传入口共用件（2026-11-25 上传改造）：格式白名单镜像 + 文件分流 + 拖放指令 v-drop。
 *  白名单的单一来源在后端 textproc.py（KB_EXTS / ATTACH_EXTS / TENDER_EXTS），这里逐项镜像，
 *  tests/upload_formats_e2e.py 校验两端一致——改后端必须同步这里。 */
import { ElMessage } from 'element-plus'

export const KB_EXTS = ['.pdf', '.doc', '.docx', '.xls', '.xlsx', '.xlsm', '.ppt', '.pptx', '.odt', '.ods', '.odp',
  '.rtf', '.htm', '.html', '.txt', '.md', '.csv', '.tsv', '.json', '.xml', '.log',
  '.jpg', '.jpeg', '.png', '.bmp', '.webp', '.tif', '.tiff', '.eml', '.dxf', '.zip']
export const ATTACH_EXTS = KB_EXTS.filter(e => e !== '.zip')            // 对话附件不收压缩包
export const TENDER_EXTS = ['.pdf', '.doc', '.docx', '.odt', '.xls', '.xlsx', '.ods', '.ppt', '.pptx', '.odp',
  '.rtf', '.txt', '.md']
export const KIND_LABEL = 'PDF / Word / Excel / PPT / 图片 / 网页 / 纯文本'

// 常见不支持类型的提示：键不超出后端 textproc.UNSUPPORTED_HINTS（新套件校验）
const HINTS = {
  '.wps': '请用 WPS「另存为」.doc 或 .docx',
  '.et': '请用 WPS「另存为」.xlsx 或 .xls',
  '.dps': '请用 WPS「另存为」.pptx 或 .ppt',
  '.rar': '压缩包只支持 .zip',
  '.7z': '压缩包只支持 .zip',
  '.ofd': 'OFD 版式文件请转成 PDF',
}

export const acceptOf = exts => exts.join(',')
/** 取扩展名（小写，带点，如「.docx」）；没有扩展名返回空串 */
export const extOf = name => (name.match(/(\.[^.\\/]+)$/) || [, ''])[1].toLowerCase()

/** 按白名单把一批文件分成「能传的」和「传不了的」 */
export function splitFiles(files, exts) {
  const ok = [], bad = []
  for (const f of files || []) (exts.includes(extOf(f.name)) ? ok : bad).push(f)
  return { ok, bad }
}

/** 把新拖入的一批文件追加到已选列表（同名同大小视为同一个，后拖的覆盖先拖的），保持先后次序 */
export function mergeFiles(prev, next) {
  const map = new Map((prev || []).map(f => [f.name + '/' + f.size, f]))
  for (const f of next || []) map.set(f.name + '/' + f.size, f)
  return [...map.values()]
}

/** 不合规文件的提示：逐个点名，常见类型说明怎么办 */
export function rejectText(bad, kindLabel = KIND_LABEL) {
  const parts = bad.slice(0, 3).map(f => {
    const hint = HINTS[extOf(f.name)]
    return f.name + (hint ? `（${hint}）` : '')
  })
  const more = bad.length > 3 ? ` 等 ${bad.length} 个文件` : ''
  return `不支持：${parts.join('、')}${more}。可上传：${kindLabel}`
}

const hasFiles = e => Array.from(e.dataTransfer?.types || []).includes('Files')

function onEnter(e) {
  if (!hasFiles(e)) return
  e.preventDefault(); e.stopPropagation()
  this.__dc = (this.__dc || 0) + 1                 // 子元素间进出会成对触发 enter/leave，计数防闪烁
  this.classList.add('is-dragover')
}
function onOver(e) {
  if (!hasFiles(e)) return
  e.preventDefault(); e.stopPropagation()          // 阻止冒泡：外层 droppable 区不重复接
  e.dataTransfer.dropEffect = 'copy'
}
function onLeave(e) {
  if (!hasFiles(e)) return
  this.__dc = Math.max(0, (this.__dc || 0) - 1)
  if (!this.__dc) this.classList.remove('is-dragover')
}
function onDrop(e) {
  if (!hasFiles(e)) return
  e.preventDefault(); e.stopPropagation()
  this.__dc = 0
  this.classList.remove('is-dragover')
  const opt = this.__drop
  if (!opt) return
  const { ok, bad } = splitFiles(Array.from(e.dataTransfer.files || []), opt.exts || ATTACH_EXTS)
  if (bad.length) ElMessage.warning(rejectText(bad, opt.label))
  if (ok.length) opt.onDrop(ok, e)
}

/** 拖放指令：v-drop="{ exts, onDrop(okFiles, event), label }"——把文件拖到该元素上即上传。
 *  exts 省略按对话附件白名单；onDrop 只收到白名单内的文件，不合规的已就近弹提示。 */
export const dropDirective = {
  mounted(el, binding) {
    el.__drop = binding.value
    el.addEventListener('dragenter', onEnter)
    el.addEventListener('dragover', onOver)
    el.addEventListener('dragleave', onLeave)
    el.addEventListener('drop', onDrop)
  },
  updated(el, binding) { el.__drop = binding.value },
  unmounted(el) {
    el.__drop = null
    el.removeEventListener('dragenter', onEnter)
    el.removeEventListener('dragover', onOver)
    el.removeEventListener('dragleave', onLeave)
    el.removeEventListener('drop', onDrop)
  },
}

let guardOn = false

/** 应用启动时调用一次：注册 v-drop，并装全站兜底——文件拖到页面任何位置都不让浏览器
 *  「打开文件」离开应用（此前拖偏一点整页就被文件替换）；没被任何 droppable 区接住的，
 *  提示该拖到哪。 */
export function installDrop(app) {
  app.directive('drop', dropDirective)
  if (guardOn) return
  guardOn = true
  window.addEventListener('dragover', e => { if (hasFiles(e)) e.preventDefault() })
  window.addEventListener('drop', e => {
    if (!hasFiles(e)) return
    const handled = e.defaultPrevented        // 得先看再拦：droppable 区都处理在冒泡途中并阻止了冒泡
    e.preventDefault()
    if (!handled) ElMessage.info('把文件拖到上传框里即可上传')
  })
}
