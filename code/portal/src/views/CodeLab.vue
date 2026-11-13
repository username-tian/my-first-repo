<template>
  <div class="cl-page">
    <div class="ph">
      <h2>代码工坊</h2>
      <span class="d">Python 沙箱执行 · 工作区跨轮持久 · AI 助手解释 / 修复</span>
    </div>

    <div class="cl-grid">
      <!-- 左：编辑器 -->
      <div class="panel editor-panel">
        <div class="toolbar">
          <el-button type="primary" size="small" :loading="running" @click="run">
            <el-icon><VideoPlay /></el-icon>运行<kbd>Ctrl + 回车</kbd>
          </el-button>
          <span class="tpl">模板：</span>
          <button v-for="(t, i) in TPLS" :key="i" class="tplbtn" @click="code = t.code">{{ t.name }}</button>
          <span style="flex:1"></span>
          <span class="wstip">工作区文件可直接 open() 读写，跨轮保留</span>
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
            <div v-for="f in files" :key="f.name" class="frow" :title="`${f.name} · ${f.size} 字节 · ${f.ts}（点击载入编辑器）`" @click="loadFile(f.name)">
              <el-icon><Document /></el-icon>
              <span class="fn">{{ f.name }}</span>
              <span class="fs">{{ f.size }} 字节 · {{ f.ts }}</span>
            </div>
            <div v-if="!files.length" class="empty">暂无文件——在代码里 open('xx.txt','w') 写一个试试</div>
          </div>
        </div>
        <div class="panel ai-panel">
          <h3><i></i>AI 助手</h3>
          <div class="airow">
            <el-button size="small" :disabled="!code.trim() || aiLoading" :loading="aiLoading && aiMode === 'explain'" @click="askAi('explain')">解释这段代码</el-button>
            <el-button size="small" type="danger" plain :disabled="!last?.stderr" :loading="aiLoading && aiMode === 'fix'" @click="askAi('fix')">报错了，帮我修</el-button>
          </div>
          <div v-if="aiOut" class="aiout" :class="{ off: !aiLive }">{{ aiOut }}</div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { VideoPlay, Document } from '@element-plus/icons-vue'
import { api } from '../api'

const TPLS = [
  { name: '你好平台', code: `import sys, platform\nprint("瀚海明威 · 代码工坊")\nprint(sys.version.split()[0], platform.machine())` },
  { name: '写文件', code: `lines = ["第一行：巡检正常", "第二行：数据就绪"]\nwith open("note.txt", "w", encoding="utf-8") as f:\n    f.write("\\n".join(lines))\nprint("已写入工作区 note.txt")` },
  { name: '读文件', code: `try:\n    with open("note.txt", encoding="utf-8") as f:\n        print(f.read())\nexcept FileNotFoundError:\n    print("还没有 note.txt，先跑「写文件」模板")` },
  { name: '统计计算', code: `import statistics as st\nxs = [88, 92, 79, 95, 84]\nprint("均值", st.mean(xs), "方差", round(st.pvariance(xs), 2))\nprint("达标(>=85)：", [x for x in xs if x >= 85])` }
]

const code = ref(TPLS[0].code)
const running = ref(false), last = ref(null)
const files = ref([])
const aiLoading = ref(false), aiMode = ref(''), aiOut = ref(''), aiLive = ref(true)
const taEl = ref()

const gutter = computed(() => {
  const n = Math.max(code.value.split('\n').length, 1)
  return Array.from({ length: n }, (_, i) => i + 1).join('\n')
})

async function run() {
  if (running.value) return
  running.value = true
  try {
    last.value = await api('/api/codelab/run', { method: 'POST', body: { code: code.value } })
    if (last.value.exit === 0 && !last.value.killed) loadFiles()
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { running.value = false }
}
async function loadFiles() {
  try { files.value = await api('/api/codelab/files') } catch (e) { /* */ }
}
async function loadFile(name) {
  try {
    const r = await api(`/api/codelab/file?name=${encodeURIComponent(name)}`)
    code.value = r.content
    ElMessage.success(`已载入 ${name}（${r.content.length} 字）`)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}
async function askAi(mode) {
  aiMode.value = mode
  aiLoading.value = true
  aiOut.value = ''
  try {
    const r = await api('/api/codelab/ai', {
      method: 'POST',
      body: { code: code.value, error: mode === 'fix' ? (last.value?.stderr || '') : '' }
    })
    aiOut.value = r.answer
    aiLive.value = r.live
  } catch (e) { aiOut.value = String(e.message || e); aiLive.value = false }
  finally { aiLoading.value = false }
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
onMounted(loadFiles)
</script>

<style scoped>
.cl-page { height: calc(100vh - 40px); display: flex; flex-direction: column; }
.ph { display: flex; align-items: baseline; gap: 12px; margin-bottom: 12px; }
.ph h2 { font-family: var(--hh-serif); font-size: 19px; font-weight: 600; color: var(--hh-ink); }
.ph .d { font-size: 12.5px; color: var(--hh-text3); }
.cl-grid { flex: 1; min-height: 0; display: grid; grid-template-columns: 1.35fr 1fr; gap: 14px; }
.panel { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px;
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
.frow .fn { color: var(--hh-text); font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; }
.frow .fs { margin-left: auto; font-size: 10.5px; color: var(--hh-text3); flex: none; }
.ai-panel { flex: none; max-height: 240px; }
.airow { display: flex; gap: 8px; margin-bottom: 8px; }
.aiout { flex: 1; overflow: auto; font-size: 12.5px; line-height: 1.7; white-space: pre-wrap; word-break: break-word;
  background: var(--hh-raised); border-radius: 8px; padding: 9px 11px; color: var(--hh-text); }
.aiout.off { color: var(--hh-text3); }
.empty { color: var(--hh-text3); font-size: 12px; text-align: center; padding: 18px 0; }
@media (max-width: 1000px) { .cl-grid { grid-template-columns: 1fr; } .cl-page { height: auto; } }
</style>
