<template>
  <div class="cl-page">
    <div class="ph">
      <h2>代码工坊</h2>
      <span class="d">本地项目导入 · 编程助手 · 代码运行（Python / JavaScript）</span>
      <!-- D129：运行环境的隔离等级如实标注——受限模式不冒充完整隔离，悬停看明细 -->
      <el-tag v-if="sandbox.level" class="sb" size="small" effect="plain"
              :type="sandbox.level === 'isolated' ? 'success' : 'warning'" :title="sandbox.detail">{{ sandbox.label }}</el-tag>
    </div>

    <div class="cl-grid">
      <!-- 左：编辑器 -->
      <div class="panel editor-panel">
        <div class="toolbar">
          <el-button type="primary" size="small" :loading="running"
                     :disabled="!!curFile && !isRunnable" :title="isRunnable || !curFile ? '' : '该文件语言运行时未接入（当前支持 Python / JavaScript）'"
                     @click="run">
            <el-icon><VideoPlay /></el-icon>运行<kbd>Ctrl + 回车</kbd>
          </el-button>
          <!-- 草稿语言（D54）：编辑器没落在可运行文件上时，选草稿用什么跑 -->
          <el-select v-if="draftLangs.length > 1 && !isRunnable" v-model="draftLang" size="small" style="width:130px">
            <el-option v-for="r in draftLangs" :key="r.id" :value="r.id" :label="r.label" />
          </el-select>
          <el-button size="small" @click="saveAs">保存为文件</el-button>
          <el-button size="small" :loading="importing" @click="pickZip">导入项目</el-button>
          <input ref="zipEl" type="file" accept=".zip" style="display:none" @change="doImport" />
          <span class="tpl">模板：</span>
          <button v-for="(t, i) in TPLS" :key="i" class="tplbtn" @click="code = t.code; curFile = ''">{{ t.name }}</button>
          <span style="flex:1"></span>
          <span v-if="curFile" class="wstip curinfo">{{ curFile }}<template v-if="curLang"> · {{ curLang }}</template></span>
        </div>
        <div class="editor">
          <pre class="gutter" aria-hidden="true">{{ gutter }}</pre>
          <textarea ref="taEl" v-model="code" class="ta" spellcheck="false"
                    @keydown="onKey" @scroll="syncScroll"></textarea>
        </div>
      </div>

      <!-- 右：输出 / 文件 / AI -->
      <div class="right-col">
        <div class="panel out-panel">
          <h3><i></i>运行结果
            <span v-if="last" class="out-meta">
              <el-tag v-if="last.exit === 0 && !last.killed" size="small" type="success">退出码 0</el-tag>
              <el-tag v-else size="small" type="danger">{{ last.killed ? '超时强杀' : '退出码 ' + last.exit }}</el-tag>
              <span class="ms">{{ last.elapsed_ms }} 毫秒</span>
            </span>
          </h3>
          <div class="outscroll">
            <pre v-if="last?.stdout" class="stdout">{{ last.stdout }}</pre>
            <pre v-if="last?.stderr" class="stderr">{{ last.stderr }}</pre>
            <div v-if="!last" class="empty">点「运行」执行左侧代码（Ctrl + 回车）</div>
          </div>
        </div>
        <div class="panel files-panel">
          <h3><i></i>工作区文件<span class="h3s" @click="loadFiles" role="button">刷新</span></h3>
          <div class="flist">
            <div v-for="r in treeRows" :key="r.path" class="frow"
                 :class="{ dir: r.dir, cur: !r.dir && r.path === curFile }"
                 :style="{ paddingLeft: (9 + r.depth * 14) + 'px' }"
                 :title="r.dir ? r.path : `${r.path} · ${r.size} 字节 · ${r.ts}${r.lang ? ' · ' + r.lang : ''}`"
                 @click="r.dir ? toggleDir(r.path) : loadFile(r.path)">
              <el-icon>
                <FolderOpened v-if="r.dir && expanded.includes(r.path)" />
                <Folder v-else-if="r.dir" />
                <Document v-else />
              </el-icon>
              <span class="fn">{{ r.name }}</span>
              <el-tag v-if="!r.dir && r.lang" size="small" effect="plain" class="ftag">{{ r.lang }}</el-tag>
              <span v-if="!r.dir" class="fs">{{ r.size }} 字节</span>
              <span v-if="!r.dir" class="dl" title="下载到本机" @click.stop="dlFile(r.path)">下载</span>
              <span v-if="!r.dir" class="dl rm" title="删除该文件" @click.stop="rmFile(r.path)">删除</span>
              <span v-else-if="r.depth === 0" class="dl rm" title="删除整个项目目录" @click.stop="rmProject(r.path)">删项目</span>
            </div>
            <div v-if="!files.length" class="empty">暂无文件——保存 / 运行生成 / 导入 zip 项目</div>
          </div>
        </div>
        <div class="panel ai-panel">
          <h3><i></i>编程助手
            <el-select v-model="aiModel" size="small" style="width:150px;margin-left:auto" title="助手使用的模型">
              <el-option v-for="m in aiModels" :key="m" :value="m" :label="m" />
            </el-select>
          </h3>
          <div class="airow">
            <el-button size="small" :disabled="!code.trim() || aiLoading" :loading="aiLoading && aiMode === 'explain'" @click="askAi('explain')">解释这段代码</el-button>
            <el-button size="small" type="danger" plain :disabled="!last?.stderr" :loading="aiLoading && aiMode === 'fix'" @click="askAi('fix')">报错了，帮我修</el-button>
          </div>
          <el-select v-if="files.length" v-model="aiCtx" multiple collapse-tags collapse-tags-tooltip clearable
                     size="small" class="ctxsel" placeholder="附加上下文文件（可选 ≤3，一并参考）"
                     title="把这些工作区文件一并作为参考">
            <el-option v-for="f in files" :key="f.name" :value="f.name" :label="f.name" />
          </el-select>
          <div v-if="aiOut" class="aiout" :class="{ off: !aiLive }">{{ aiOut }}<span v-if="aiUsed" class="aim">—— {{ aiUsed }}</span></div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
/** 代码工坊：Python/Node 隔离执行 + 个人持久工作区 + AI 编程助手（D16/D35/D54 形态）。
 *  D79 下线，D120 恢复——受控开关：菜单默认不配任何角色，保密管理员在「角色与权限」
 *  矩阵按角色开放（与标书工作台 D119 同款）；后端全端点菜单闸门。
 *  D129：执行走后端隔离执行器，页头按 /api/codelab/sandbox 如实标注隔离等级。 */
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { confirmDanger } from '../ui'
import { VideoPlay, Document, Folder, FolderOpened } from '@element-plus/icons-vue'
import { api, fetchT, getToken } from '../api'

const TPLS = [
  { name: '你好平台', code: `import sys, platform\nprint("瀚海明微 · 代码工坊")\nprint(sys.version.split()[0], platform.machine())` },
  { name: '写文件', code: `lines = ["第一行：巡检正常", "第二行：数据就绪"]\nwith open("note.txt", "w", encoding="utf-8") as f:\n    f.write("\\n".join(lines))\nprint("已写入工作区 note.txt")` },
  { name: '读文件', code: `try:\n    with open("note.txt", encoding="utf-8") as f:\n        print(f.read())\nexcept FileNotFoundError:\n    print("还没有 note.txt，先跑「写文件」模板")` },
  { name: '统计计算', code: `import statistics as st\nxs = [88, 92, 79, 95, 84]\nprint("均值", st.mean(xs), "方差", round(st.pvariance(xs), 2))\nprint("达标(>=85)：", [x for x in xs if x >= 85])` },
  { name: 'JS·你好', code: `// 代码工坊不止 Python：右下角语言选择器切 JavaScript 后点「运行」\nconst os = require('os')\nconsole.log('瀚海明微 · 代码工坊 (Node)')\nconsole.log(process.version, os.platform())` }
]

const code = ref(TPLS[0].code)
const running = ref(false), last = ref(null)
const files = ref([])
const aiLoading = ref(false), aiMode = ref(''), aiOut = ref(''), aiLive = ref(true)
const aiModels = ref([]), aiModel = ref(''), aiUsed = ref(''), curFile = ref(''), curLang = ref('')
const aiCtx = ref([])
const expanded = ref([])
const zipEl = ref(), importing = ref(false)
const taEl = ref()

const gutter = computed(() => {
  const n = Math.max(code.value.split('\n').length, 1)
  return Array.from({ length: n }, (_, i) => i + 1).join('\n')
})
const isPy = computed(() => (curFile.value || '').toLowerCase().endsWith('.py'))

// 多语言运行时（D54）：语言不锁死——后端探测到的语言才可选/可运行
const runtimes = ref([]), draftLang = ref('python')
const runnableExts = computed(() => runtimes.value.flatMap(r => r.ready ? r.exts : []))
const isRunnable = computed(() => {
  const f = (curFile.value || '').toLowerCase()
  return runnableExts.value.some(e => f.endsWith(e))
})
const draftLangs = computed(() => runtimes.value.filter(r => r.ready))
async function loadRuntimes() {
  try {
    runtimes.value = await api('/api/codelab/runtimes')
    if (!runtimes.value.some(r => r.id === draftLang.value && r.ready)) {
      draftLang.value = (runtimes.value.find(r => r.ready) || {}).id || 'python'
    }
  } catch (e) { /* 探测失败按仅 Python 兜底 */ }
}
// D129 隔离等级（隔离运行 / 受限运行）：取不到就不标注，不写死文案
const sandbox = ref({})
async function loadSandbox() {
  try { sandbox.value = await api('/api/codelab/sandbox', { silent: true }) } catch (e) { /* 不标注 */ }
}

// 工作区文件树：目录可折叠，文件按相对路径组织（D35）
const treeRows = computed(() => {
  const dirSet = new Set()
  for (const f of files.value) {
    const segs = f.name.split('/')
    for (let i = 1; i < segs.length; i++) dirSet.add(segs.slice(0, i).join('/'))
  }
  const rows = []
  const walk = (prefix, depth) => {
    const dirs = [...dirSet].filter(d => d.split('/').length === depth + 1
      && (prefix ? d.startsWith(prefix + '/') : true)).sort()
    for (const d of dirs) {
      if (prefix && !d.startsWith(prefix + '/')) continue
      rows.push({ path: d, name: d.split('/').pop(), depth, dir: true })
      if (expanded.value.includes(d)) walk(d, depth + 1)
    }
    const fs = files.value.filter(f => f.name.split('/').length === depth + 1
      && (prefix ? f.name.startsWith(prefix + '/') : true))
      .sort((a, b) => a.name.split('/').pop().localeCompare(b.name.split('/').pop()))
    for (const f of fs) rows.push({ ...f, path: f.name, name: f.name.split('/').pop(), depth, dir: false })
  }
  walk('', 0)
  return rows
})
function toggleDir(d) {
  const i = expanded.value.indexOf(d)
  i < 0 ? expanded.value.push(d) : expanded.value.splice(i, 1)
}

async function run() {
  if (running.value) return
  running.value = true
  try {
    last.value = await api('/api/codelab/run', {
      method: 'POST',
      body: { code: code.value,
              entry: isRunnable.value ? curFile.value : '',
              lang: isRunnable.value ? '' : draftLang.value }
    })
    if (last.value.exit === 0 && !last.value.killed) loadFiles()
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { running.value = false }
}
async function loadFiles() {
  try {
    files.value = await api('/api/codelab/files')
    for (const f of files.value) {          // 顶层目录默认展开
      const segs = f.name.split('/')
      if (segs.length > 1 && !expanded.value.includes(segs[0])) expanded.value.push(segs[0])
    }
  } catch (e) { /* */ }
}
async function loadFile(name) {
  try {
    const r = await api(`/api/codelab/file?name=${encodeURIComponent(name)}`)
    code.value = r.content
    curFile.value = name
    curLang.value = r.lang || files.value.find(f => f.name === name)?.lang || ''
    ElMessage.success(`已载入 ${name}（${r.content.length} 字${curLang.value ? ' · ' + curLang.value : ''}）`)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}
async function askAi(mode) {
  aiMode.value = mode
  aiLoading.value = true
  aiOut.value = ''
  try {
    const r = await api('/api/codelab/ai', {
      method: 'POST',
      body: {
        code: code.value,
        error: mode === 'fix' ? (last.value?.stderr || '') : '',
        model: aiModel.value || '',
        path: curFile.value || '',
        context: aiCtx.value.slice(0, 3)
      }
    })
    aiOut.value = r.answer
    aiLive.value = r.live
    if (r.model) aiUsed.value = r.lang ? `${r.model} · ${r.lang}` : r.model
  } catch (e) { aiOut.value = String(e.message || e); aiLive.value = false }
  finally { aiLoading.value = false }
}
async function saveAs() {
  try {
    const { value } = await ElMessageBox.prompt('保存到工作区（可用 / 分子目录，跨轮持久）', '保存为文件', {
      inputValue: curFile.value || 'mycode.py',
      inputPattern: /^[^\\:*?"<>|]+$/,
      inputErrorMessage: '不能包含 \\ : * ? " < > |（可用 / 分子目录）'
    })
    const r = await api('/api/codelab/save', { method: 'POST', body: { name: value.trim(), content: code.value } })
    curFile.value = r.name
    curLang.value = files.value.find(f => f.name === r.name)?.lang || ''
    loadFiles()
    ElMessage.success(`已保存 ${r.name}（${r.size} 字节）`)
  } catch (e) { /* 取消不提示 */ }
}
async function dlFile(name) {
  const r = await fetchT(`/api/codelab/file?name=${encodeURIComponent(name)}&download=1`,
    { headers: { Authorization: 'Bearer ' + getToken() } })
  if (!r.ok) return ElMessage.error('下载失败')
  const blob = await r.blob()
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob); a.download = name.split('/').pop(); a.click(); URL.revokeObjectURL(a.href)
}
function pickZip() { zipEl.value?.click() }
/** D123 真实使用补全：工作区文件/项目删除（原来导入导错只能越积越多） */
async function rmFile(name) {
  if (!(await confirmDanger(`删除文件 ${name}？不可恢复。`, '删除文件', '删除'))) return
  try {
    await api(`/api/codelab/file?name=${encodeURIComponent(name)}`, { method: 'DELETE' })
    if (curFile.value === name) { curFile.value = ''; code.value = '' }
    await loadFiles()
    ElMessage.success(`已删除 ${name}`)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}
async function rmProject(name) {
  if (!(await confirmDanger(`删除整个项目目录 ${name}/（含全部文件）？不可恢复。`, '删除项目', '删除'))) return
  try {
    const r = await api(`/api/codelab/project?name=${encodeURIComponent(name)}`, { method: 'DELETE' })
    if (curFile.value.startsWith(name + '/')) { curFile.value = ''; code.value = '' }
    await loadFiles()
    ElMessage.success(`已删除项目 ${name}（${r.files} 个文件）`)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}
async function doImport(e) {
  const f = e.target.files?.[0]
  e.target.value = ''
  if (!f) return
  importing.value = true
  try {
    const fd = new FormData()
    fd.append('file', f)
    const r = await fetchT('/api/codelab/import', {
      method: 'POST', headers: { Authorization: 'Bearer ' + getToken() }, body: fd
    })
    const j = await r.json()
    if (!r.ok) throw new Error(j.detail || '导入失败')
    ElMessage.success(`已导入 ${j.project}（${j.files} 个文件${j.skipped ? `，跳过 ${j.skipped} 个` : ''}）`)
    await loadFiles()
  } catch (err) { ElMessage.error(String(err.message || err)) }
  finally { importing.value = false }
}
function onKey(e) {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run() }
  if (e.key === 'Tab') {
    e.preventDefault()
    const ta = e.target, s = ta.selectionStart, en = ta.selectionEnd
    code.value = code.value.slice(0, s) + '    ' + code.value.slice(en)
    requestAnimationFrame(() => { ta.selectionStart = ta.selectionEnd = s + 4 })
  }
}
function syncScroll(e) {
  const g = e.target.parentElement.querySelector('.gutter')
  if (g) g.scrollTop = e.target.scrollTop
}
onMounted(async () => {
  loadFiles()
  loadRuntimes()
  loadSandbox()
  try {
    const r = await api('/api/llm/models?type=chat')
    aiModels.value = r.models || []
    if (r.default) aiModel.value = r.default
  } catch (e) { /* */ }
})
</script>

<style scoped>
.cl-page { height: calc(100vh - 40px); display: flex; flex-direction: column; }
.ph { display: flex; align-items: baseline; gap: 12px; margin-bottom: 12px; }
.ph h2 { font-family: var(--hh-serif); font-size: 19px; font-weight: 600; color: var(--hh-ink); }
.ph .d { font-size: 12.5px; color: var(--hh-text3); }
.ph .sb { align-self: center; }
.cl-grid { flex: 1; min-height: 0; display: grid; grid-template-columns: 1.35fr 1fr; gap: 14px; }
.panel { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 9px;
  box-shadow: var(--hh-shadow-sm); padding: 12px 14px; display: flex; flex-direction: column; min-height: 0; }
.editor-panel { overflow: hidden; }
.toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
.toolbar kbd { font-size: 10px; border: 1px solid rgba(255,255,255,.5); border-radius: 4px; padding: 0 4px; margin-left: 6px; opacity: .85; }
.tpl { font-size: 12px; color: var(--hh-text3); margin-left: 4px; }
.tplbtn { border: 1px solid var(--hh-border); background: var(--hh-surface); border-radius: 999px;
  font-size: 11.5px; color: var(--hh-text2); padding: 2px 10px; cursor: pointer; font-family: inherit; }
.tplbtn:hover { color: var(--hh-primary); border-color: var(--hh-primary); }
.wstip { font-size: 11px; color: var(--hh-text3); }
.editor { flex: 1; min-height: 0; display: flex; border: 1px solid var(--hh-border); border-radius: 9px; overflow: hidden;
  background: #10192a; }
.gutter { flex: none; width: 42px; padding: 10px 6px 10px 0; text-align: right; color: #4a5c78;
  font: 12.5px/1.65 'JetBrains Mono', 'Noto Sans SC', monospace; background: #0c1422; overflow: hidden; user-select: none; margin: 0; }
.ta { flex: 1; border: 0; outline: none; resize: none; padding: 10px 12px; color: #dbe7ff;
  caret-color: #7fd8ff; font: 12.5px/1.65 'JetBrains Mono', 'Noto Sans SC', monospace; background: transparent; white-space: pre; }
.right-col { display: flex; flex-direction: column; gap: 14px; min-height: 0; }
.out-panel { flex: 1.3; }
h3 { font-size: 13.5px; font-weight: 600; color: var(--hh-ink); display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
h3 i { width: 4px; height: 14px; background: linear-gradient(var(--hh-primary), var(--hh-primary-hover)); border-radius: 2px; }
.out-meta { display: flex; align-items: center; gap: 7px; margin-left: 6px; }
.ms { font-size: 11.5px; color: var(--hh-text3); font-variant-numeric: tabular-nums; }
.h3s { margin-left: auto; font-size: 11.5px; color: var(--hh-primary); cursor: pointer; }
.outscroll { flex: 1; min-height: 0; overflow: auto; }
.stdout, .stderr { font: 12px/1.7 'JetBrains Mono', 'Noto Sans SC', monospace; white-space: pre-wrap; word-break: break-word;
  background: var(--hh-raised); border-radius: 8px; padding: 9px 11px; margin: 0 0 8px; color: var(--hh-text); }
.stderr { color: var(--el-color-danger, #d92d20); background: rgba(217, 45, 32, .06); }
.files-panel { flex: 1; }
.flist { flex: 1; min-height: 0; overflow: auto; display: flex; flex-direction: column; gap: 4px; }
.frow { display: flex; align-items: center; gap: 8px; padding: 6px 9px; border: 1px solid var(--hh-border);
  border-radius: 8px; cursor: pointer; font-size: 12px; color: var(--hh-text2); }
.frow:hover { border-color: var(--hh-primary); color: var(--hh-text); }
.frow.dir { cursor: pointer; color: var(--hh-text2); background: var(--hh-raised); }
.frow.dir .fn { font-weight: 600; }
.frow.cur { border-color: var(--hh-primary); color: var(--hh-primary); }
.frow .fn { color: var(--hh-ink); font-family: 'JetBrains Mono', 'Noto Sans SC', monospace;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.frow .fs { margin-left: auto; font-size: 10.5px; color: var(--hh-text3); flex: none; }
.frow .ftag { flex: none; transform: scale(.9); }
.ai-panel { flex: none; max-height: 272px; }
.frow .dl { flex: none; font-size: 11px; color: var(--hh-primary); cursor: pointer; padding: 0 2px; }
.frow .dl.rm { color: var(--el-color-danger); }
.aim { display: block; margin-top: 6px; font-size: 11px; color: var(--hh-text3); text-align: right; }
.airow { display: flex; gap: 8px; margin-bottom: 8px; }
.ctxsel { width: 100%; margin-bottom: 8px; }
.curinfo { font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; max-width: 40%; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.aiout { flex: 1; overflow: auto; font-size: 12.5px; line-height: 1.7; white-space: pre-wrap; word-break: break-word;
  background: var(--hh-raised); border-radius: 8px; padding: 9px 11px; color: var(--hh-text); }
.aiout.off { color: var(--hh-text3); }
.empty { color: var(--hh-text3); font-size: 12px; text-align: center; padding: 18px 0; }
@media (max-width: 1000px) { .cl-grid { grid-template-columns: 1fr; } .cl-page { height: auto; } }
</style>
