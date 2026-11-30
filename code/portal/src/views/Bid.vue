<template>
  <div class="bidpage">
    <div class="bid-hd">
      <h2>标书工作台</h2>
      <p class="sub">审查＝招标×投标逐条比对出偏离表 · 制作＝按招标要求大纲分章成稿（带目录）·
        全程留痕审计 · 产物带操作人水印</p>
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

    <el-tabs v-model="tab" class="bidtabs">
      <!-- ================= 审查 ================= -->
      <el-tab-pane label="标书审查" name="review">
        <div class="uprow">
          <FileSlot v-model="rv.tenders" title="上传招标文件" :exts="TENDER_EXTS"
                    hint="Word / PDF 等，可多选、可拖入，正文 / 图纸 / 澄清答疑可一起传（每份 ≤10MB）" />
          <el-icon class="x" :size="18"><Sort /></el-icon>
          <FileSlot v-model="rv.bids" title="上传投标文件" :exts="TENDER_EXTS"
                    hint="Word / PDF 等，可多选、可拖入，商务标 / 技术标可一起传（每份 ≤10MB）">
            <template #icon><el-icon :size="20"><Document /></el-icon></template>
          </FileSlot>
          <el-button type="primary" :loading="rv.running" :disabled="!canReview"
                     @click="startReview">开始审查</el-button>
        </div>

        <el-alert v-if="rv.task && rv.task.status === 'failed'" type="error" :closable="false"
                  :title="`审查失败：${rv.task.progress}`" class="gap" />
        <el-alert v-if="skippedOf(rv.task).length" type="warning" :closable="false" show-icon class="gap"
                  :title="`有 ${skippedOf(rv.task).length} 份文件读不出文字，没有纳入审查`"
                  :description="skippedOf(rv.task).map(s => `${s.name}：${s.reason}`).join('；')" />
        <el-alert v-if="rv.task?.result?.truncated" type="info" :closable="false" show-icon class="gap"
                  title="文件合计过长：超出上限的部分没有纳入审查（约 30 万字之后），建议拆分后分批审查" />
        <div v-if="rv.task && rv.task.status === 'running'" class="running gap">
          <el-icon class="is-loading"><Loading /></el-icon> {{ rv.task.progress || '排队中…' }}
        </div>

        <template v-if="rvDone">
          <div class="stat gap">
            <el-tag>共 {{ rows.length }} 条</el-tag>
            <el-tag v-for="(n, s) in rv.task.result.counts" :key="s" :type="tagType(s)" effect="dark">{{ s }} {{ n }}</el-tag>
            <el-tag type="info" effect="plain">{{ rv.task.result.model }}{{ rv.task.result.degraded ? ' · 已换用备用模型' : '' }}</el-tag>
            <span class="grow"></span>
            <el-select v-model="rv.filter" size="small" style="width: 130px">
              <el-option v-for="o in ['全部', '偏离', '未响应', '部分响应', '响应']" :key="o" :label="o" :value="o" />
            </el-select>
            <el-button size="small" type="primary" :loading="rv.exporting" @click="exportTable">导出偏离表 Word</el-button>
          </div>
          <el-table :data="shownRows" size="small" border stripe max-height="480">
            <el-table-column prop="no" label="序号" width="56" />
            <el-table-column prop="cat" label="类别" width="70" />
            <el-table-column label="招标要求" min-width="260">
              <template #default="{ row }"><span :class="{ must: row.must }">{{ row.must ? '★ ' : '' }}{{ row.text }}</span></template>
            </el-table-column>
            <el-table-column label="状态" width="92">
              <template #default="{ row }"><el-tag :type="tagType(row.status)" size="small" effect="dark">{{ row.status }}</el-tag></template>
            </el-table-column>
            <el-table-column prop="evidence" label="投标证据" min-width="200" show-overflow-tooltip />
            <el-table-column prop="note" label="说明" min-width="140" show-overflow-tooltip />
          </el-table>
          <p class="tip">AI 辅助审查（分块提要求 → 逐条取证比对），正式投标前须人工复核。</p>
        </template>
      </el-tab-pane>

      <!-- ================= 制作 ================= -->
      <el-tab-pane label="标书制作" name="draft">
        <div class="dform">
          <FileSlot v-model="df.tenders" title="上传招标文件" :exts="TENDER_EXTS"
                    hint="Word / PDF 等，可多选、可拖入（每份 ≤10MB）" />
          <div class="dfields">
            <el-input v-model="df.project" placeholder="项目名称（如：XX 单位综合管理系统）" style="width: 260px" />
            <el-input v-model="df.company" placeholder="投标人名称（可空）" style="width: 180px" />
            <el-select v-model="df.kbIds" multiple collapse-tags placeholder="引用知识库素材（可空）" style="width: 220px">
              <el-option v-for="k in kbOptions" :key="k.id" :label="k.name" :value="k.id" />
            </el-select>
            <el-button type="primary" :loading="df.running" :disabled="!canDraft"
                       @click="startDraft">生成投标文件</el-button>
          </div>
        </div>

        <el-alert v-if="df.task && df.task.status === 'failed'" type="error" :closable="false"
                  :title="`制作失败：${df.task.progress}`" class="gap" />
        <el-alert v-if="skippedOf(df.task).length" type="warning" :closable="false" show-icon class="gap"
                  :title="`有 ${skippedOf(df.task).length} 份招标文件读不出文字，没有纳入起草`"
                  :description="skippedOf(df.task).map(s => `${s.name}：${s.reason}`).join('；')" />
        <div v-if="df.task && df.task.status === 'running'" class="running gap">
          <el-icon class="is-loading"><Loading /></el-icon> {{ df.task.progress || '排队中…' }}
        </div>

        <template v-if="dfDone">
          <div class="stat gap">
            <el-tag>大纲 {{ df.task.result.outline.length }} 章</el-tag>
            <el-tag type="info" effect="plain">响应要求 {{ df.task.result.req_count }} 条</el-tag>
            <el-tag type="info" effect="plain">{{ df.task.result.model }}{{ df.task.result.degraded ? ' · 已降级' : '' }}</el-tag>
            <span class="grow"></span>
            <el-button size="small" type="primary" @click="dlDraft">下载投标文件 docx</el-button>
          </div>
          <div class="outline">
            <div v-for="(c, i) in df.task.result.outline" :key="i" class="chap">
              <b>{{ c.title }}</b>
              <span>响应要求 R{{ (c.req_nos || []).slice(0, 8).join('/R') }}{{ (c.req_nos || []).length > 8 ? '…' : '' }}</span>
              <em>{{ c.brief }}</em>
            </div>
          </div>
          <p class="tip">成稿为响应招标要求的草案（带目录域：Word 打开后全选按 F9 更新页码）；资质、业绩等事实须人工核实补全。</p>
        </template>
      </el-tab-pane>
    </el-tabs>

    <!-- 历史任务 -->
    <div class="hist" v-if="tasks.length">
      <h4>最近任务</h4>
      <button v-for="t in tasks" :key="t.id" class="hrow" :class="{ cur: t.id === rv.task?.id || t.id === df.task?.id }"
              @click="loadTask(t)">
        <el-tag size="small" :type="t.kind === 'review' ? 'primary' : 'success'" effect="plain">
          {{ t.kind === 'review' ? '审查' : '制作' }}</el-tag>
        <span class="hn">{{ t.input_name }}</span>
        <span class="hs">{{ t.status === 'done' ? t.progress : t.status === 'running' ? (t.progress || '运行中') : t.status === 'failed' ? t.progress : '排队' }}</span>
        <span class="ht">{{ t.created_at }}</span>
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Document, Loading, Sort } from '@element-plus/icons-vue'
import { api, bidDraft, bidExport, bidReview, bidTask, bidTasks, downloadArtifact } from '../api'
import FileSlot from '../components/FileSlot.vue'
import { TENDER_EXTS } from '../upload'

const tab = ref('review')
const kbOptions = ref([])
const models = ref([])
const modelSel = ref(localStorage.getItem('hh_bid_model') || '')
watch(modelSel, v => localStorage.setItem('hh_bid_model', v || ''))
const tasks = ref([])
// D132：每个上传框放多份原件（招标文件常拆成正文 / 图纸 / 澄清答疑，投标文件分商务标 / 技术标）。
// tenders / bids 是 FileSlot 的文件列表；任务只用其中「读得出文字」的那些，其余留在列表里标着。
const rv = reactive({ tenders: [], bids: [], running: false, task: null, filter: '全部', exporting: false })
const df = reactive({ tenders: [], project: '', company: '', kbIds: [], running: false, task: null })
let timer = null

const rows = computed(() => rv.task?.result?.rows || [])
const shownRows = computed(() => rv.filter === '全部' ? rows.value : rows.value.filter(r => r.status === rv.filter))
const rvDone = computed(() => rv.task?.status === 'done' && rv.task?.result?.kind === 'review')
const dfDone = computed(() => df.task?.status === 'done' && df.task?.result?.kind === 'draft')

/** 一侧里读得出文字的文件；还在上传的 / 读不出文字的 / 上传失败的不进任务 */
const readable = list => list.filter(f => f.state === 'ok' && f.text_chars > 0)
const uploading = list => list.some(f => f.state === 'uploading')
const canReview = computed(() => readable(rv.tenders).length && readable(rv.bids).length
  && !uploading(rv.tenders) && !uploading(rv.bids) && !rv.running)
const canDraft = computed(() => readable(df.tenders).length && !uploading(df.tenders)
  && df.project.trim().length >= 2 && !df.running)
/** 任务结果里被跳过的文件（后端提取时读不出文字的） */
const skippedOf = task => task?.result?.skipped || []

function warnUnreadable(files) {
  const bad = files.filter(f => f.state === 'failed' || (f.state === 'ok' && !f.text_chars))
  if (bad.length) ElMessage.warning({
    duration: 8000, showClose: true,
    message: `已跳过 ${bad.length} 份用不了的文件：${bad.map(f => f.filename).join('、')}（读不出文字或上传失败）` })
}

function tagType(s) {
  return { 响应: 'success', 部分响应: 'warning', 偏离: 'danger', 未响应: 'info' }[s] || 'info'
}

function poll(id, slot) {
  clearInterval(timer)
  timer = setInterval(async () => {
    try {
      const t = await bidTask(id)
      slot.task = t
      if (t.status === 'done' || t.status === 'failed') {
        clearInterval(timer); timer = null
        slot.running = false
        loadTasks()
        if (t.status === 'done') ElMessage.success(t.progress || '完成')
      }
    } catch (e) { clearInterval(timer); timer = null; slot.running = false }
  }, 2500)
}

async function startReview() {
  warnUnreadable([...rv.tenders, ...rv.bids])
  rv.running = true; rv.task = null
  try {
    const { id } = await bidReview(readable(rv.tenders).map(f => f.id), readable(rv.bids).map(f => f.id), modelSel.value)
    rv.task = { id, status: 'running', progress: '排队中…' }
    poll(id, rv); loadTasks()
  } catch (e) { rv.running = false; ElMessage.error(String(e.message || e)) }
}

async function startDraft() {
  warnUnreadable(df.tenders)
  df.running = true; df.task = null
  try {
    const { id } = await bidDraft({ tender_fids: readable(df.tenders).map(f => f.id), project: df.project.trim(),
                                    company: df.company.trim(), kb_ids: df.kbIds, model: modelSel.value })
    df.task = { id, status: 'running', progress: '排队中…' }
    poll(id, df); loadTasks()
  } catch (e) { df.running = false; ElMessage.error(String(e.message || e)) }
}

async function exportTable() {
  rv.exporting = true
  try {
    const r = await bidExport(rv.task.id)
    await downloadArtifact(r.job_id, `${r.name || '偏离表'}.docx`)
    ElMessage.success('已开始下载')
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { rv.exporting = false }
}

async function dlDraft() {
  const r = df.task.result
  try {
    await downloadArtifact(r.artifact_job_id, `${r.artifact_name || '投标文件草案'}.docx`)
    ElMessage.success('已开始下载')
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function loadTasks() {
  try { tasks.value = await bidTasks() } catch (e) { /* */ }
}

async function loadTask(t) {
  try {
    const full = await bidTask(t.id)
    if (full.result?.kind === 'review') { tab.value = 'review'; rv.task = full; rv.filter = '全部' }
    else if (full.result?.kind === 'draft') { tab.value = 'draft'; df.task = full }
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
.bidpage { max-width: 1100px; margin: 0 auto; padding: 18px 20px 40px; }
.bid-hd h2 { margin: 0 0 4px; font-size: 20px; }
.bid-hd .sub { margin: 0 0 14px; color: var(--el-text-color-secondary); font-size: 12.5px; }
.mrow { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
.mlab { font-size: 13px; font-weight: 500; }
.mhint { font-size: 11.5px; color: var(--el-text-color-secondary); }
.gap { margin-top: 14px; }
.uprow, .dform { display: flex; align-items: flex-start; gap: 14px; flex-wrap: wrap; }
.uprow .x { margin-top: 28px; }
.uprow > .el-button { margin-top: 18px; }
.dfields { flex: 1; min-width: 460px; display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.x { color: var(--el-text-color-secondary); }
.running { display: flex; align-items: center; gap: 8px; color: var(--el-color-primary); font-size: 13px; }
.stat { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.stat .grow { flex: 1; }
.must { font-weight: 600; }
.tip { color: var(--el-text-color-secondary); font-size: 12px; margin: 10px 0 0; }
.outline { border: 1px solid var(--el-border-color-lighter); border-radius: 9px; padding: 6px 14px; }
.chap { display: flex; gap: 12px; padding: 9px 0; border-bottom: 1px dashed var(--el-border-color-lighter); font-size: 13px; align-items: baseline; }
.chap:last-child { border-bottom: 0; }
.chap b { min-width: 190px; }
.chap span { color: var(--el-color-primary); font-size: 12px; }
.chap em { color: var(--el-text-color-secondary); font-size: 12px; font-style: normal; }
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
