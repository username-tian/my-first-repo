<template>
  <div class="rspage">
    <div class="rs-hd">
      <h2>科研工作台</h2>
      <p class="sub">立项审查＝要件信息卡+五维意见 · 结题审查＝立项承诺逐条对照 · 申报成册＝多份材料汇编带目录 ·
        审查依据可选制度库 · 全程留痕审计 · 产物带操作人水印</p>
    </div>

    <!-- D125 模型可选：默认自动（强档优先），可指定注册表内对话模型；选择本地记忆 -->
    <div class="mrow">
      <span class="mlab">模型</span>
      <el-select v-model="modelSel" clearable placeholder="自动（推荐）" style="width: 220px"
                 title="留空即可，系统自动选择；指定后本次任务全程使用所选模型">
        <el-option v-for="m in models" :key="m" :value="m" :label="m" />
      </el-select>
      <span class="mhint">留空即可，系统会自动选择合适的模型</span>
    </div>

    <el-tabs v-model="tab" class="rstabs">
      <!-- ================= 立项审查 ================= -->
      <el-tab-pane label="立项审查" name="lixiang">
        <div class="uprow">
          <div class="upbox" :class="{ on: lx.main }" @click="pick('lxMain')" v-drop="{ exts: TENDER_EXTS, onDrop: fs => dropTo(fs, 'lxMain') }">
            <el-icon :size="20"><Upload /></el-icon>
            <b>{{ lx.main?.filename || '上传立项申请书' }}</b>
            <span v-if="lx.main" :class="{ warn: !lx.main.text_chars }">
              {{ lx.main.text_chars ? `文字层 ${lx.main.text_chars} 字` : `⚠ ${lx.main.reason || '无文字层（扫描件读不出，请转文字版）'}` }}</span>
            <span v-else>Word / PDF 等，可拖入（≤10MB）</span>
          </div>
          <el-select v-model="lx.kbIds" multiple collapse-tags placeholder="审查依据制度库（可空）" style="width: 240px">
            <el-option v-for="k in kbOptions" :key="k.id" :label="k.name" :value="k.id" />
          </el-select>
          <el-button type="primary" :loading="lx.running" :disabled="!lx.main" @click="startLx">开始审查</el-button>
        </div>

        <el-alert v-if="cur('lixiang') === 'failed'" type="error" :closable="false"
                  :title="`立项审查失败：${lx.task.progress}`" class="gap" />
        <div v-if="cur('lixiang') === 'running'" class="running gap">
          <el-icon class="is-loading"><Loading /></el-icon> {{ lx.task.progress || '排队中…' }}
        </div>

        <template v-if="lxDone">
          <div class="stat gap">
            <el-tag :type="conclType(lx.task.result.conclusion)" effect="dark">{{ lx.task.result.conclusion }}</el-tag>
            <el-tag v-for="(n, s) in lx.task.result.counts" :key="s" :type="dimTagType(s)" effect="plain">{{ s }} {{ n }}</el-tag>
            <el-tag type="info" effect="plain">{{ lx.task.result.model }}{{ lx.task.result.degraded ? ' · 已换用备用模型' : '' }}</el-tag>
            <span class="grow"></span>
            <el-button size="small" type="primary" :loading="exporting" @click="exportTask(lx.task)">导出意见表 Word</el-button>
          </div>
          <div v-if="infoKeys.length" class="infocard gap">
            <div v-for="k in infoKeys" :key="k" class="ic-row">
              <span class="ic-k">{{ k[1] }}</span><span class="ic-v">{{ lx.task.result.info[k[0]] || '—' }}</span>
            </div>
          </div>
          <el-table :data="lx.task.result.rows" size="small" border stripe max-height="420" class="gap">
            <el-table-column prop="dim" label="审查维度" width="110" />
            <el-table-column label="档位" width="96">
              <template #default="{ row }"><el-tag :type="dimTagType(row.status)" size="small" effect="dark">{{ row.status }}</el-tag></template>
            </el-table-column>
            <el-table-column label="问题点" min-width="240">
              <template #default="{ row }">{{ (row.findings || []).join('；') || '—' }}</template>
            </el-table-column>
            <el-table-column prop="advice" label="审查意见" min-width="220" show-overflow-tooltip />
          </el-table>
          <p class="tip">AI 辅助审查（信息卡提取 → 逐维取证），正式立项决策须专家委员会复核。</p>
        </template>
      </el-tab-pane>

      <!-- ================= 结题审查 ================= -->
      <el-tab-pane label="结题审查" name="jieti">
        <div class="uprow">
          <div class="upbox" :class="{ on: jt.final }" @click="pick('jtFinal')" v-drop="{ exts: TENDER_EXTS, onDrop: fs => dropTo(fs, 'jtFinal') }">
            <el-icon :size="20"><Document /></el-icon>
            <b>{{ jt.final?.filename || '上传结题报告' }}</b>
            <span v-if="jt.final" :class="{ warn: !jt.final.text_chars }">
              {{ jt.final.text_chars ? `文字层 ${jt.final.text_chars} 字` : `⚠ ${jt.final.reason || '无文字层（扫描件读不出）'}` }}</span>
            <span v-else>Word / PDF 等，可拖入（≤10MB）</span>
          </div>
          <el-icon class="x" :size="18"><Sort /></el-icon>
          <div class="upbox" :class="{ on: jt.plan }" @click="pick('jtPlan')" v-drop="{ exts: TENDER_EXTS, onDrop: fs => dropTo(fs, 'jtPlan') }">
            <el-icon :size="20"><Upload /></el-icon>
            <b>{{ jt.plan?.filename || '上传立项申请书（对照基准）' }}</b>
            <span v-if="jt.plan" :class="{ warn: !jt.plan.text_chars }">
              {{ jt.plan.text_chars ? `文字层 ${jt.plan.text_chars} 字` : `⚠ ${jt.plan.reason || '无文字层（扫描件读不出）'}` }}</span>
            <span v-else>据此提取目标与成果承诺</span>
          </div>
          <el-button type="primary" :loading="jt.running" :disabled="!jt.final || !jt.plan" @click="startJt">开始审查</el-button>
        </div>

        <el-alert v-if="cur('jieti') === 'failed'" type="error" :closable="false"
                  :title="`结题审查失败：${jt.task.progress}`" class="gap" />
        <div v-if="cur('jieti') === 'running'" class="running gap">
          <el-icon class="is-loading"><Loading /></el-icon> {{ jt.task.progress || '排队中…' }}
        </div>

        <template v-if="jtDone">
          <div class="stat gap">
            <el-tag :type="conclType(jt.task.result.conclusion)" effect="dark">{{ jt.task.result.conclusion }}</el-tag>
            <el-tag v-for="(n, s) in jt.task.result.counts" :key="s" :type="jtTagType(s)" effect="plain">{{ s }} {{ n }}</el-tag>
            <el-tag type="info" effect="plain">{{ jt.task.result.model }}{{ jt.task.result.degraded ? ' · 已降级' : '' }}</el-tag>
            <span class="grow"></span>
            <el-button size="small" type="primary" :loading="exporting" @click="exportTask(jt.task)">导出意见表 Word</el-button>
          </div>
          <el-table :data="jt.task.result.rows" size="small" border stripe max-height="380" class="gap">
            <el-table-column prop="no" label="序号" width="56" />
            <el-table-column prop="text" label="立项承诺" min-width="240" />
            <el-table-column label="完成情况" width="96">
              <template #default="{ row }"><el-tag :type="jtTagType(row.status)" size="small" effect="dark">{{ row.status }}</el-tag></template>
            </el-table-column>
            <el-table-column prop="evidence" label="结题证据" min-width="200" show-overflow-tooltip />
            <el-table-column prop="note" label="说明" min-width="130" show-overflow-tooltip />
          </el-table>
          <div class="dims">
            <div v-for="d in jt.task.result.dims" :key="d.dim" class="dimrow">
              <el-tag :type="dimTagType(d.status)" size="small" effect="dark">{{ d.status }}</el-tag>
              <b>{{ d.dim }}</b>
              <span>{{ (d.findings || []).join('；') || d.advice }}</span>
            </div>
          </div>
          <p class="tip">承诺清单由立项申请书自动提取，完成情况按结题报告取证判定；正式结题结论须专家委员会复核。</p>
        </template>
      </el-tab-pane>

      <!-- ================= 申报成册 ================= -->
      <el-tab-pane label="申报成册" name="chengce">
        <div class="uprow">
          <div class="upbox slim" @click="pick('ccFile')" v-drop="{ exts: TENDER_EXTS, onDrop: fs => dropTo(fs, 'ccFile') }">
            <el-icon :size="20"><Upload /></el-icon>
            <b>添加申报材料</b>
            <span>2-10 份 · 按添加顺序成册 · 可拖入</span>
          </div>
          <el-input v-model="cc.title" placeholder="成册标题（如：2026 年度重点项目申报材料）" style="width: 300px" />
          <el-button type="primary" :loading="cc.running" :disabled="cc.files.length < 2 || cc.title.trim().length < 2"
                     @click="startCc">汇编成册</el-button>
        </div>
        <div v-if="cc.files.length" class="cclist gap">
          <div v-for="(f, i) in cc.files" :key="f.id" class="ccrow">
            <span class="no">{{ i + 1 }}</span>
            <span class="nm">{{ f.filename }}</span>
            <span class="sz">{{ (f.size / 1024).toFixed(0) }}KB</span>
            <el-button link size="small" @click="cc.files.splice(i, 1)">移除</el-button>
          </div>
        </div>

        <el-alert v-if="cur('chengce') === 'failed'" type="error" :closable="false"
                  :title="`成册失败：${cc.task.progress}`" class="gap" />
        <div v-if="cur('chengce') === 'running'" class="running gap">
          <el-icon class="is-loading"><Loading /></el-icon> {{ cc.task.progress || '排队中…' }}
        </div>

        <template v-if="ccDone">
          <div class="stat gap">
            <el-tag>材料 {{ cc.task.result.files.length }} 份</el-tag>
            <el-tag type="info" effect="plain">{{ cc.task.result.model }}{{ cc.task.result.degraded ? ' · 已降级' : '' }}</el-tag>
            <span class="grow"></span>
            <el-button size="small" type="primary" @click="dlCc">下载汇编 docx（带目录）</el-button>
          </div>
          <div class="cclist">
            <div v-for="(f, i) in cc.task.result.files" :key="i" class="ccrow done">
              <span class="no">{{ i + 1 }}</span>
              <span class="nm">{{ f.name }}</span>
              <el-tag size="small" effect="plain">{{ f.type }}</el-tag>
              <span class="pts">{{ (f.points || []).join('；') }}</span>
              <span class="sz">约 {{ f.chars }} 字</span>
            </div>
          </div>
          <p class="tip">成册为申报材料汇编草案（Word 打开后全选按 F9 更新目录页码）；单份超 2 万字截断收录，以原件为准。</p>
        </template>
      </el-tab-pane>
    </el-tabs>

    <!-- 历史任务 -->
    <div class="hist" v-if="tasks.length">
      <h4>最近任务</h4>
      <button v-for="t in tasks" :key="t.id" class="hrow"
              :class="{ cur: t.id === lx.task?.id || t.id === jt.task?.id || t.id === cc.task?.id }"
              @click="loadTask(t)">
        <el-tag size="small" :type="kindTag(t.kind)" effect="plain">{{ kindName(t.kind) }}</el-tag>
        <span class="hn">{{ t.input_name }}</span>
        <span class="hs">{{ t.status === 'done' ? t.progress : t.status === 'running' ? (t.progress || '运行中') : t.status === 'failed' ? t.progress : '排队' }}</span>
        <span class="ht">{{ t.created_at }}</span>
      </button>
    </div>

    <input ref="fileEl" type="file" :accept="acceptOf(TENDER_EXTS)" :multiple="pickTarget === 'ccFile'" hidden @change="onFile" />
  </div>
</template>

<script setup>
/** 科研工作台（D123）：立项审查（信息卡+五维意见）/ 结题审查（承诺对照）/ 申报成册（多材料汇编）。
 *  受控开关模块（默认全关）；任务异步轮询 + 完成站内通知；产物导出走沙箱公文版式。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Document, Loading, Sort, Upload } from '@element-plus/icons-vue'
import { api, downloadArtifact, researchCompile, researchExport, researchReview,
         researchTask, researchTasks, uploadFile } from '../api'
import { TENDER_EXTS, acceptOf } from '../upload'

const tab = ref('lixiang')
const fileEl = ref(null)
const pickTarget = ref('')
const kbOptions = ref([])
const models = ref([])
const modelSel = ref(localStorage.getItem('hh_research_model') || '')
watch(modelSel, v => localStorage.setItem('hh_research_model', v || ''))
const tasks = ref([])
const exporting = ref(false)
const lx = reactive({ main: null, kbIds: [], running: false, task: null })
const jt = reactive({ final: null, plan: null, running: false, task: null })
const cc = reactive({ files: [], title: '', running: false, task: null })
let timer = null

const lxDone = computed(() => lx.task?.status === 'done' && lx.task?.result?.kind === 'lixiang')
const jtDone = computed(() => jt.task?.status === 'done' && jt.task?.result?.kind === 'jieti')
const ccDone = computed(() => cc.task?.status === 'done' && cc.task?.result?.kind === 'chengce')
const INFO_KEYS = [['title', '项目名称'], ['leader', '负责人'], ['cycle', '周期'], ['budget', '预算总额'],
                   ['route', '技术路线'], ['schedule', '进度安排'], ['team', '团队构成'], ['risks', '风险分析']]
const infoKeys = computed(() => {
  const info = lx.task?.result?.info || {}
  return INFO_KEYS.filter(([k]) => (info[k] || '').toString().trim())
})

function cur(kind) {                       // 当前 tab 的任务状态（未选任务返回空串不渲染）
  const m = { lixiang: lx, jieti: jt, chengce: cc }[kind]
  return m.task?.status || ''
}
function dimTagType(s) { return { 符合: 'success', 基本符合: 'primary', 需补充: 'warning', 不符合: 'danger' }[s] || 'info' }
function jtTagType(s) { return { 完成: 'success', 部分完成: 'warning', 未完成: 'danger' }[s] || 'info' }
function conclType(c) { return c?.startsWith('同意') ? 'success' : c?.startsWith('整改') ? 'warning' : 'danger' }
function kindName(k) { return { lixiang: '立项', jieti: '结题', chengce: '成册' }[k] || k }
function kindTag(k) { return { lixiang: 'primary', jieti: 'success', chengce: 'warning' }[k] || 'info' }

function pick(which) {
  pickTarget.value = which
  fileEl.value?.click()
}

/** 上传一份原件并挂到指定框：target 取 lxMain / jtFinal / jtPlan（点选与拖放共用） */
async function putFile(f, target) {
  const r = await uploadFile(f)
  const slot = { lxMain: lx, jtFinal: jt, jtPlan: jt }[target]
  const key = { lxMain: 'main', jtFinal: 'final', jtPlan: 'plan' }[target]
  slot[key] = { ...r, filename: f.name, size: f.size }
}

/** 申报成册：逐份上传，最多 10 份，按添加顺序成册 */
async function putFiles(list) {
  for (const f of list) {
    if (cc.files.length >= 10) { ElMessage.warning('最多 10 份材料'); break }
    const r = await uploadFile(f)
    cc.files.push({ ...r, filename: f.name, size: f.size })
  }
}

async function onFile(e) {
  const list = [...(e.target.files || [])]
  e.target.value = ''
  if (!list.length) return
  try {
    if (pickTarget.value === 'ccFile') await putFiles(list)
    else await putFile(list[0], pickTarget.value)
  } catch (err) { ElMessage.error(String(err.message || err)) }
}

/** 拖放到上传框：一个框一份文件，多拖了取第一个并说明；申报材料可一次拖多份 */
async function dropTo(files, target) {
  try {
    if (target === 'ccFile') return await putFiles(files)
    if (files.length > 1) ElMessage.info('一个上传框只放一份文件，已取第一个')
    await putFile(files[0], target)
  } catch (err) { ElMessage.error(String(err.message || err)) }
}

function poll(id, slot) {
  clearInterval(timer)
  timer = setInterval(async () => {
    try {
      const t = await researchTask(id)
      slot.task = t
      if (t.status === 'done' || t.status === 'failed') {
        clearInterval(timer); timer = null
        slot.running = false
        loadTasks()
        if (t.status === 'done') ElMessage.success(t.progress || '完成')
        else ElMessage.error(t.progress || '任务失败')
      }
    } catch (e) { clearInterval(timer); timer = null; slot.running = false }
  }, 2500)
}

async function startLx() {
  lx.running = true; lx.task = null
  try {
    const { id } = await researchReview({ kind: 'lixiang', main_fid: lx.main.id, kb_ids: lx.kbIds,
                                           model: modelSel.value })
    lx.task = { id, status: 'running', progress: '排队中…' }
    poll(id, lx); loadTasks()
  } catch (e) { lx.running = false; ElMessage.error(String(e.message || e)) }
}

async function startJt() {
  jt.running = true; jt.task = null
  try {
    const { id } = await researchReview({ kind: 'jieti', main_fid: jt.final.id, ref_fid: jt.plan.id,
                                           model: modelSel.value })
    jt.task = { id, status: 'running', progress: '排队中…' }
    poll(id, jt); loadTasks()
  } catch (e) { jt.running = false; ElMessage.error(String(e.message || e)) }
}

async function startCc() {
  cc.running = true; cc.task = null
  try {
    const { id } = await researchCompile({ title: cc.title.trim(), fids: cc.files.map(f => f.id),
                                            model: modelSel.value })
    cc.task = { id, status: 'running', progress: '排队中…' }
    poll(id, cc); loadTasks()
  } catch (e) { cc.running = false; ElMessage.error(String(e.message || e)) }
}

async function exportTask(task) {
  exporting.value = true
  try {
    const r = await researchExport(task.id)
    await downloadArtifact(r.job_id, `${r.name || '审查意见表'}.docx`)
    ElMessage.success('已开始下载')
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { exporting.value = false }
}

async function dlCc() {
  const r = cc.task.result
  try {
    await downloadArtifact(r.artifact_job_id, `${r.artifact_name || '申报材料汇编'}.docx`)
    ElMessage.success('已开始下载')
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function loadTasks() {
  try { tasks.value = await researchTasks() } catch (e) { /* */ }
}

async function loadTask(t) {
  try {
    const full = await researchTask(t.id)
    if (full.result?.kind === 'lixiang' || (t.kind === 'lixiang' && full.status === 'failed')) { tab.value = 'lixiang'; lx.task = full }
    else if (full.result?.kind === 'jieti' || (t.kind === 'jieti' && full.status === 'failed')) { tab.value = 'jieti'; jt.task = full }
    else if (full.result?.kind === 'chengce' || (t.kind === 'chengce' && full.status === 'failed')) { tab.value = 'chengce'; cc.task = full }
  } catch (e) { /* */ }
}

onMounted(async () => {
  loadTasks()
  try { kbOptions.value = await api('/api/kb/spaces') } catch (e) { /* 无库可用 */ }
  try { models.value = (await api('/api/llm/models')).models || [] } catch (e) { /* 推理服务未接入 */ }
})

onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.rspage { max-width: 1100px; margin: 0 auto; padding: 18px 20px 40px; }
.rs-hd h2 { margin: 0 0 4px; font-size: 20px; }
.rs-hd .sub { margin: 0 0 14px; color: var(--el-text-color-secondary); font-size: 12.5px; }
.mrow { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
.mlab { font-size: 13px; font-weight: 500; }
.mhint { font-size: 11.5px; color: var(--el-text-color-secondary); }
.upbox span.warn { color: var(--el-color-danger); }
.gap { margin-top: 14px; }
.uprow { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
.upbox { display: flex; flex-direction: column; align-items: center; gap: 2px; width: 200px;
  padding: 12px 10px; border: 1.5px dashed var(--el-border-color); border-radius: 9px;
  cursor: pointer; transition: all .22s var(--hh-ease); background: var(--el-bg-color-page); }
.upbox:hover { border-color: var(--el-color-primary); }
.upbox.on { border-style: solid; border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.upbox b { font-size: 12.5px; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.upbox span { font-size: 11px; color: var(--el-text-color-secondary); }
.upbox.slim { flex-direction: row; width: auto; padding: 8px 14px; gap: 8px; }
.x { color: var(--el-text-color-secondary); }
.running { display: flex; align-items: center; gap: 8px; color: var(--el-color-primary); font-size: 13px; }
.stat { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.stat .grow { flex: 1; }
.tip { color: var(--el-text-color-secondary); font-size: 12px; margin: 10px 0 0; }
.infocard { border: 1px solid var(--el-border-color-lighter); border-radius: 9px; padding: 4px 14px; }
.ic-row { display: flex; gap: 14px; padding: 7px 0; border-bottom: 1px dashed var(--el-border-color-lighter); font-size: 12.5px; }
.ic-row:last-child { border-bottom: 0; }
.ic-k { flex: none; width: 76px; color: var(--el-text-color-secondary); }
.ic-v { flex: 1; word-break: break-all; }
.dims { border: 1px solid var(--el-border-color-lighter); border-radius: 9px; padding: 6px 14px; margin-top: 12px; }
.dimrow { display: flex; align-items: baseline; gap: 10px; padding: 8px 0; border-bottom: 1px dashed var(--el-border-color-lighter); font-size: 12.5px; }
.dimrow:last-child { border-bottom: 0; }
.dimrow b { flex: none; }
.dimrow span { color: var(--el-text-color-secondary); }
.cclist { border: 1px solid var(--el-border-color-lighter); border-radius: 9px; padding: 6px 14px; }
.ccrow { display: flex; align-items: center; gap: 12px; padding: 8px 0; border-bottom: 1px dashed var(--el-border-color-lighter); font-size: 12.5px; }
.ccrow:last-child { border-bottom: 0; }
.ccrow .no { flex: none; width: 20px; text-align: center; color: var(--el-text-color-secondary); }
.ccrow .nm { flex: none; max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ccrow .pts { flex: 1; color: var(--el-text-color-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ccrow .sz { flex: none; color: var(--el-text-color-secondary); font-size: 11px; }
.hist { margin-top: 26px; }
.hist h4 { margin: 0 0 8px; font-size: 14px; }
.hrow { display: flex; align-items: center; gap: 10px; width: 100%; padding: 8px 10px; margin-bottom: 6px;
  background: none; border: 1px solid var(--el-border-color-lighter); border-radius: 8px;
  cursor: pointer; font-size: 12.5px; text-align: left; }
.hrow:hover, .hrow.cur { border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.hrow .hn { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.hrow .hs { color: var(--el-text-color-secondary); max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.hrow .ht { color: var(--el-text-color-secondary); font-size: 11px; }
</style>
