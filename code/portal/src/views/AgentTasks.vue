<template>
  <div class="at-page">
    <div class="hh-page-head hh-page-head--flex">
      <h2>智能任务</h2>
      <span class="d">丢一个目标，智能体后台自主跑（检索 / 计算 / 出文档全程留痕）· 完成有站内通知</span>
    </div>

    <div class="hh-card hh-card--shadow card">
      <div class="head">发起任务</div>
      <el-input v-model="goal" type="textarea" :rows="3" maxlength="2000" show-word-limit
                placeholder="描述目标（如：统计知识库里近期的会议纪要，整理成一页通报文档）" />
      <!-- D158：限定知识库（多选；不选 = 在全部可见库内检索）与模型（不选 = 账号默认） -->
      <div class="sels">
        <el-select v-model="kbIds" multiple collapse-tags collapse-tags-tooltip :max-collapse-tags="2"
                   filterable clearable :loading="kbsLoading" class="sel"
                   placeholder="知识库：不限（在全部可见库内检索）">
          <el-option v-for="k in kbs" :key="k.id" :value="k.id" :label="k.name">
            <span style="float:left">{{ k.name }}</span>
            <span class="optag">{{ k.tag }}</span>
          </el-option>
        </el-select>
        <el-select v-model="model" :loading="modelsLoading" class="sel sel-m" placeholder="模型：账号默认">
          <el-option :value="DEFAULT" :label="`账号默认${modelsDefault ? `（${modelsDefault}）` : ''}`" />
          <el-option v-for="m in models" :key="m" :value="m" :label="m" />
        </el-select>
      </div>
      <div class="ops">
        <el-button type="primary" size="small" :disabled="!goal.trim() || busy" @click="submit">
          {{ busy ? '提交中…' : '发起任务' }}
        </el-button>
        <span class="hint">任务在后台执行（最长 15 分钟 / 10 轮工具），可离开本页，完成后侧栏通知提醒</span>
      </div>
    </div>

    <div class="hh-card hh-card--shadow card">
      <div class="head">我的任务（最近 {{ list.length || 20 }} 条）</div>
      <el-empty v-if="!list.length && !loading" description="暂无任务，先在上方发起第一条" :image-size="56" />
      <template v-for="t in list" :key="t.id">
        <div class="row" :class="{ on: open === t.id }" @click="toggle(t)">
          <span class="st" :class="t.status">{{ stLabel(t.status) }}</span>
          <span class="p" :title="t.goal">{{ t.goal }}</span>
          <el-tag v-if="t.kb_ids && t.kb_ids.length" size="small" type="info" effect="plain" class="mtag">库 {{ t.kb_ids.length }}</el-tag>
          <el-tag v-if="t.model" size="small" effect="plain" class="mtag mtag-m" :title="`模型：${t.model}`">{{ t.model }}</el-tag>
          <el-button v-if="t.arts && t.arts.length" link type="primary" size="small" :disabled="dlBusy"
                     :title="artLabel(t.arts[0])" @click.stop="dl(t.arts[0])">
            下载{{ t.arts.length > 1 ? `（${t.arts.length}）` : '' }}
          </el-button>
          <span class="steps">{{ t.steps }} 步</span>
          <span class="time">{{ t.finished_at || t.created_at }}</span>
        </div>
        <!-- 执行详情就地展开（D158：原先固定渲染在整个列表最下方，任务一多点了行看不到） -->
        <div v-if="open === t.id && detail && detail.id === t.id" class="detail" @click.stop>
          <div class="d-head">
            <el-tag size="small" :type="tagType(detail.status)">{{ stLabel(detail.status) }}</el-tag>
            <span class="d-meta">#{{ detail.id }} · {{ detail.created_at }} · {{ detail.steps.length }} 步</span>
            <span class="d-meta">知识库：{{ detail.kb_names && detail.kb_names.length ? detail.kb_names.join('、') : '不限' }}</span>            <span class="d-meta">模型：{{ detail.model || defaultLabel }}</span>
          </div>
          <div class="goal">{{ detail.goal }}</div>

          <!-- 产出物（D158）：文件名 + 类型 + 下载 / 预览；没出文件时把情况说清楚 -->
          <div class="arts" :class="{ none: !detail.artifacts.length }">
            <div class="arts-t">产出物<span v-if="detail.artifacts.length" class="arts-n">{{ detail.artifacts.length }} 个</span></div>
            <div v-for="(a, i) in detail.artifacts" :key="i" class="art">
              <span class="fkind" :class="'k-' + kindOf(a.ext)">{{ typeLabel(a.ext) }}</span>
              <span class="fn" :title="artLabel(a)">{{ artLabel(a) }}</span>
              <el-button size="small" type="primary" :disabled="dlBusy" @click="dl(a)">下载</el-button>
              <el-button v-if="canPreview(a)" size="small" @click="preview(a)">预览</el-button>
            </div>
            <div v-if="!detail.artifacts.length" class="arts-hint">
              {{ detail.status === 'running' ? '执行中——生成文件后会出现在这里' : (detail.status === 'failed' ? '任务未完成，没有产出文件' : '本任务没有生成文件，交付内容见下方「最终交付」') }}
            </div>
          </div>

          <div class="tl">
            <div v-for="(s, i) in detail.steps" :key="i" class="tl-row" :class="{ bad: !s.ok }">
              <span class="no">R{{ s.round }}</span>
              <span class="tool">{{ s.tool === 'artifact' ? '产物' : toolLabel(s.tool) }}</span>
              <span class="lbl" :title="s.label">{{ s.label }}</span>
              <span class="brief" :title="s.brief">{{ s.brief }}</span>
              <el-button v-if="s.art" link type="primary" size="small" @click="dl(stepArt(s))">下载</el-button>
            </div>
            <el-empty v-if="!detail.steps.length" description="（尚无步骤）" :image-size="40" />
          </div>
          <div v-if="detail.err" class="err">{{ detail.err }}</div>
          <div v-if="detail.answer" class="ans">
            <div class="ans-t">最终交付</div>
            <div class="ans-b">{{ detail.answer }}</div>
          </div>
        </div>
      </template>
    </div>

    <!-- 产出物预览（D158）：PDF / 图片内嵌，文本读成文字；与对话产物区同一套预览接口 -->
    <el-dialog v-model="pv.open" :title="pv.name" width="72%" destroy-on-close @closed="dropPreview">
      <div v-if="pv.kind === 'loading'" class="pv-hint">正在取文件…</div>
      <div v-else-if="pv.kind === 'err'" class="pv-err">{{ pv.err }}</div>
      <iframe v-else-if="pv.kind === 'pdf'" :src="pv.url" class="pv-frame" title="预览" />
      <img v-else-if="pv.kind === 'img'" :src="pv.url" class="pv-img" alt="预览">
      <pre v-else-if="pv.kind === 'text'" class="pv-text">{{ pv.text }}</pre>
    </el-dialog>
  </div>
</template>

<!-- D118 智能任务页：/api/agent/run 后台目标循环（D107 后端）的前端落点。
     列表 3s 轮询（有 running 时）、点行就地展开执行时间线、产出物可下载 / 预览。
     与对话强档工具轮同构：全程以创建人身份执行（可见性/审计一致）。
     D158：发起时可多选知识库、选模型；产出物独立成区（按来源走 /api/jobs 或 /api/files，文件名带扩展名）。 -->
<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { agentRun, agentTasks, agentTask, api, downloadArtifact, downloadFile, previewBlob, previewUrl } from '../api'

const goal = ref('')
const DEFAULT = '_default'       // 「账号默认」选项的占位值（空串在下拉里会当成没选）
const kbIds = ref([])
const model = ref(DEFAULT)
const kbs = ref([]), kbsLoading = ref(false)
const models = ref([]), modelsDefault = ref(''), modelsLoading = ref(false)
const busy = ref(false)
const loading = ref(false)
const list = ref([])
const open = ref(0)
const detail = ref(null)
const dlBusy = ref(false)    // 同一时刻只下载一个（防连点）
const pv = reactive({ open: false, kind: 'none', name: '', url: '', text: '', err: '' })
let timer = null

const defaultLabel = computed(() => (modelsDefault.value ? `账号默认（${modelsDefault.value}）` : '账号默认'))

function stLabel(s) {
  return { running: '执行中', done: '已完成', failed: '失败' }[s] || s
}
function tagType(s) {
  return { running: 'warning', done: 'success', failed: 'danger' }[s] || 'info'
}
function toolLabel(t) {
  return { kb_search: '检索', list_kbs: '列库', doc_read: '读文', gen_doc: '出稿',
           gen_chart: '图表', query_data: '查表', calc: '计算', date_calc: '日期', doc_outline: '目录',
           apply_edits: '改文件', apply_style: '套版式', run_file_script: '脚本', file_edit: '编库文',
           file_convert: '转库文', attach_edit: '编附件', attach_convert: '转附件' }[t] || t
}
/** 产出物文件名：文件型产物（/api/files）的名字本身带扩展名；出稿任务的名字不带，补上 */
const artLabel = a => (a.src === 'file' ? a.name : `${a.name}.${a.ext || 'docx'}`)
const PREVIEW_EXTS = new Set(['pdf', 'doc', 'docx', 'ppt', 'pptx', 'xls', 'xlsx', 'xlsm', 'odt', 'ods', 'odp', 'rtf', 'htm', 'html',
  'txt', 'md', 'csv', 'tsv', 'json', 'xml', 'log', 'png', 'jpg', 'jpeg', 'bmp', 'webp'])
const extOf = n => (String(n || '').includes('.') ? String(n).split('.').pop().toLowerCase() : '')
/** 能否在线预览（与对话产物区同一份类型表）：出稿看扩展名字段，文件型产物看文件名后缀 */
const canPreview = a => PREVIEW_EXTS.has((a?.src === 'file' ? extOf(a.name) : (a?.ext || '')).toLowerCase())
function kindOf(ext) {
  return { docx: 'w', doc: 'w', pdf: 'p', xlsx: 's', xls: 's', csv: 's', pptx: 't', ppt: 't' }[(ext || '').toLowerCase()] || 'o'
}
function typeLabel(ext) {
  return { docx: 'Word', doc: 'Word', pdf: 'PDF', xlsx: 'Excel', xls: 'Excel', csv: 'CSV', pptx: 'PPT', ppt: 'PPT',
           txt: '文本', md: '文本', html: '网页', png: '图片', jpg: '图片', jpeg: '图片' }[(ext || '').toLowerCase()] || (ext || '文件').toUpperCase()
}
const stepArt = s => ({ id: s.art, src: s.src || 'job', name: s.label || '产物', ext: s.brief || '' })

async function loadKbs() {
  kbsLoading.value = true
  try {
    const l = await api('/api/kb/spaces', { silent: true })
    kbs.value = l.map(k => ({ id: k.id, name: k.name, tag: k.mine ? '我的' : k.shared_to_me ? '共享' : '组织' }))
  } catch (e) { /* 没有知识库菜单：选不了库 = 只能不限定，页面照常可用 */ } finally { kbsLoading.value = false }
}
async function loadModels() {
  modelsLoading.value = true
  try {
    const m = await api('/api/llm/models', { silent: true })
    models.value = m.models || []
    modelsDefault.value = m.default || ''
  } catch (e) { /* 拿不到名单：只能走账号默认 */ } finally { modelsLoading.value = false }
}

async function load() {
  loading.value = true
  try {
    list.value = (await agentTasks(20)) || []
    if (timer) clearTimeout(timer)
    if (list.value.some(t => t.status === 'running')) {
      timer = setTimeout(load, 3000)
      if (open.value) loadDetail(open.value)      // 展开态同步刷步骤
    }
  } catch (e) { /* 列表失败不打断页面 */ } finally { loading.value = false }
}

async function loadDetail(id) {
  try { const d = await agentTask(id); if (open.value === id) detail.value = d } catch (e) { /* 已删除/权限 */ }
}

async function toggle(t) {
  if (open.value === t.id) { open.value = 0; detail.value = null; return }
  open.value = t.id
  detail.value = null            // 先清掉上一条的详情，避免新行下面闪出旧内容
  await loadDetail(t.id)
}

async function submit() {
  busy.value = true
  try {
    const r = await agentRun(goal.value.trim(),
      { model: model.value === DEFAULT ? '' : model.value, kbIds: kbIds.value })
    ElMessage.success(`任务 #${r.id} 已开始后台执行`)
    goal.value = ''
    await load()
    const row = list.value.find(t => t.id === r.id)
    if (row) { open.value = r.id; await loadDetail(r.id) }    // 新任务直接展开，进度与产出物一眼可见
  } catch (e) {
    ElMessage.error(String(e.message || e))
  } finally { busy.value = false }
}

/** 下载产出物：按来源走对应接口。出稿文件名带时刻后缀（D84 口径），多次导出在下载目录可区分 */
async function dl(a) {
  if (!a || dlBusy.value) return
  dlBusy.value = true
  try {
    const ts = new Date().toTimeString().slice(0, 8).replace(/:/g, '')
    if (a.src === 'file') await downloadFile(a.id, a.name)
    else await downloadArtifact(a.id, `${a.name}-${ts}.${a.ext || 'docx'}`)
    ElMessage.success('已开始下载（详见浏览器下载目录）')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { dlBusy.value = false }
}

async function preview(a) {
  Object.assign(pv, { open: true, kind: 'loading', name: artLabel(a), url: '', text: '', err: '' })
  try {
    const r = await previewBlob(previewUrl(a.src, a.id))
    if (r.kind === 'text') { pv.text = (await r.blob.text()).slice(0, 200000); pv.kind = 'text' }
    else { pv.url = URL.createObjectURL(r.blob); pv.kind = r.kind === 'img' ? 'img' : 'pdf' }
  } catch (e) {
    pv.err = String(e.message || e); pv.kind = 'err'
  }
}
function dropPreview() {
  if (pv.url) { URL.revokeObjectURL(pv.url); pv.url = '' }
}

onMounted(() => { load(); loadKbs(); loadModels() })
onBeforeUnmount(() => { if (timer) clearTimeout(timer); dropPreview() })
</script>

<style scoped>
.at-page { max-width: 860px; margin: 0 auto; }
.card { margin-bottom: 14px; }
.card .head { font-weight: 600; margin-bottom: 10px; display: flex; align-items: center; gap: 8px; }
.sels { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.sel { flex: 1; min-width: 240px; }
.sel-m { flex: none; width: 260px; }
.optag { float: right; color: var(--hh-text3); font-size: 12px; }
.ops { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.hint { font-size: 12px; color: var(--hh-text3); flex: 1; }
.row { display: flex; align-items: center; gap: 8px; padding: 6px 4px; font-size: 13px;
       cursor: pointer; border-radius: 6px; }
.row:hover { background: var(--hh-hover, rgba(0,0,0,.04)); }
.row.on { background: var(--hh-hover, rgba(0,0,0,.05)); border-radius: 6px 6px 0 0; }
.st { width: 48px; flex: none; }
.st.done { color: var(--hh-ok, #0f8a4c); }
.st.failed { color: var(--el-color-danger); }
.st.running { color: var(--el-color-warning); }
.p { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mtag { flex: none; max-width: 150px; }
.mtag-m :deep(.el-tag__content) { display: inline-block; max-width: 128px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.steps { flex: none; color: var(--hh-text3); font-size: 12px; }
.time { flex: none; color: var(--hh-text3); font-size: 12px; width: 128px; text-align: right; white-space: nowrap; }
.detail { margin: 0 4px 10px 4px; padding: 12px 14px; border: 1px solid var(--hh-line, #dcdfe6);
         border-top: none; border-radius: 0 0 6px 6px; background: var(--hh-panel, #fff); }
.d-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; margin-bottom: 8px; }
.d-meta { font-size: 12px; color: var(--hh-text3); }
.goal { font-size: 13px; color: var(--hh-text2, inherit); margin-bottom: 10px; }
.arts { border: 1px solid var(--hh-line, #dcdfe6); border-radius: 6px; padding: 8px 12px; margin-bottom: 10px;
        background: var(--hh-hover, rgba(0,0,0,.02)); }
.arts-t { font-weight: 600; font-size: 13px; display: flex; align-items: center; gap: 6px; }
.arts-n { font-weight: 400; font-size: 12px; color: var(--hh-text3); }
.art { display: flex; align-items: center; gap: 10px; padding: 7px 0; min-width: 0; }
.art + .art { border-top: 1px dashed var(--hh-line, #dcdfe6); }
.fkind { flex: none; width: 44px; height: 26px; line-height: 26px; text-align: center; border-radius: 4px;
         font-size: 12px; font-weight: 600; color: #fff; background: #2b579a; }
.fkind.k-p { background: #c0392b; }
.fkind.k-s { background: #217346; }
.fkind.k-t { background: #d35400; }
.fkind.k-o { background: #6b7280; }
.fn { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; }
.arts-hint { font-size: 12px; color: var(--hh-text3); padding-top: 6px; }
.tl { border-left: 2px solid var(--hh-line, #dcdfe6); margin: 4px 0 0 6px; padding-left: 10px; }
.tl-row { display: flex; align-items: baseline; gap: 8px; padding: 3px 0; font-size: 13px; min-width: 0; }
.tl-row.bad .lbl, .tl-row.bad .brief { color: var(--el-color-danger); }
.no { flex: none; color: var(--hh-text3); font-size: 12px; width: 26px; }
.tool { flex: none; width: 52px; font-weight: 600; }
.lbl { flex: none; max-width: 38%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.brief { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
         color: var(--hh-text3); font-size: 12px; }
.err { margin-top: 10px; color: var(--el-color-danger); font-size: 13px; }
.ans { margin-top: 12px; border-top: 1px dashed var(--hh-line, #dcdfe6); padding-top: 10px; }
.ans-t { font-weight: 600; font-size: 13px; margin-bottom: 6px; }
.ans-b { white-space: pre-wrap; font-size: 13px; line-height: 1.7; overflow-wrap: anywhere; }
.pv-hint, .pv-err { padding: 30px 0; text-align: center; color: var(--hh-text3); font-size: 13px; }
.pv-err { color: var(--el-color-danger); }
.pv-frame { width: 100%; height: 68vh; border: none; }
.pv-img { max-width: 100%; max-height: 68vh; display: block; margin: 0 auto; }
.pv-text { max-height: 62vh; overflow: auto; white-space: pre-wrap; font-size: 12px; line-height: 1.6; }
</style>
