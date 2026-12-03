<template>
  <div class="sc-page">
    <div class="hh-page-head hh-page-head--flex">
      <h2>自动化</h2>
      <span class="d">到点自动在你的知识库里检索并回答</span>
      <span style="flex:1"></span>
      <el-button type="primary" @click="openCreate"><el-icon><Plus /></el-icon>新建定时任务</el-button>
    </div>

    <!-- 概览统计（D56）：一眼看清规模与健康度 -->
    <div class="stats" v-if="tasks.length">
      <div class="stat"><b>{{ tasks.length }}</b><span>任务</span></div>
      <div class="stat"><b>{{ runEnabled }}</b><span>运行中</span></div>
      <div class="stat"><b>{{ totalRuns }}</b><span>累计运行</span></div>
      <div class="stat" :class="{ bad: failRuns > 0 }"><b>{{ failRuns }}</b><span>失败</span></div>
    </div>

    <!-- 工具条：状态筛选 + 搜索（参考 AutoClaw：Tab + 搜索组合，任务量增长后仍可检索） -->
    <div class="tools" v-if="tasks.length">
      <div class="tabs">
        <button v-for="t in TABS" :key="t.k" :class="{ on: tab === t.k }" @click="tab = t.k">
          {{ t.label }}<i v-if="t.n">{{ t.n }}</i>
        </button>
      </div>
      <el-input v-model="kw" placeholder="搜索任务名或提问内容" clearable :prefix-icon="Search" style="width:220px" />
    </div>

    <div class="hh-card hh-card--shadow panel">
      <!-- 空状态：说明用途 + 直接给行动出口（不再是一行干瘪的 empty-text） -->
      <div v-if="!loading && !tasks.length" class="hero-empty">
        <el-icon :size="44"><AlarmClock /></el-icon>
        <h3>安排你的第一条定时任务</h3>
        <p>选一个或多个知识库、写一个问题，平台到点自动以你的身份检索作答——<br />
          每日晨报、每周制度摘要、按小时轮巡，结果留痕可随时回看。</p>
        <el-button type="primary" @click="openCreate"><el-icon><Plus /></el-icon>新建定时任务</el-button>
      </div>
      <el-table v-else :data="view" v-loading="loading">
        <el-table-column label="任务" min-width="230">
          <template #default="{ row }">
            <div class="tn">
              <i class="dot" :class="row.enabled ? 'on' : ''"></i>
              <b>{{ row.name }}</b>
              <el-tag size="small" effect="plain" class="rtag">{{ ruleBadge(row.rule) }}</el-tag>
            </div>
            <div class="tr">{{ row.rule_text }} · {{ kbLine(row) }}<template v-if="row.model"> · {{ row.model }}</template></div>
          </template>
        </el-table-column>
        <el-table-column prop="query" label="提问内容" min-width="180" show-overflow-tooltip />
        <el-table-column label="最近回答" min-width="200">
          <template #default="{ row }">
            <span v-if="row.last_answer" class="la" @click="showRuns(row)">{{ row.last_answer }}…</span>
            <span v-else class="lt">—</span>
          </template>
        </el-table-column>
        <el-table-column label="运行" width="105" align="center">
          <template #default="{ row }">
            <span class="rc">{{ row.runs_count || 0 }} 次</span>
            <span class="rcs" v-if="row.runs_count">{{ row.ok_count }}/{{ row.runs_count }} 成</span>
          </template>
        </el-table-column>
        <el-table-column label="上次" width="150">
          <template #default="{ row }">
            <template v-if="row.last_run">
              <el-tag v-if="row.last_status === 'ok'" size="small" type="success">成功</el-tag>
              <el-tag v-else size="small" type="danger">失败</el-tag>
              <span class="lt ml4">{{ row.last_run.slice(5) }}</span>
            </template>
            <span v-else class="lt">未运行</span>
          </template>
        </el-table-column>
        <el-table-column label="下次" width="150">
          <template #default="{ row }">
            <span v-if="row.enabled && row.next_run" class="nx">{{ relNext(row.next_run) }}</span>
            <span v-else class="lt">已停用</span>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="64">
          <template #default="{ row }">
            <el-switch :model-value="row.enabled" @change="v => toggle(row, v)" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="190" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="showRuns(row)">记录</el-button>
            <el-button link size="small" :disabled="!row.enabled" :title="row.enabled ? '' : '任务已停用，启用后可手动运行'"
                       :loading="row._run" @click="runNow(row)">立即运行</el-button>
            <el-button link type="danger" size="small" @click="del(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 新建 -->
    <el-dialog v-model="dlg" title="新建定时任务" width="560">
      <el-form label-width="84px">
        <el-form-item label="任务名称"><el-input v-model="form.name" maxlength="64" placeholder="如：每日差旅制度晨报" /></el-form-item>
        <el-form-item label="提问内容">
          <el-input v-model="form.query" type="textarea" :rows="3" maxlength="500" show-word-limit
                    placeholder="到点后会以你的身份在该知识库中检索并回答的问题" />
        </el-form-item>
        <el-form-item label="知识库">
          <el-select v-model="form.kb_ids" multiple collapse-tags collapse-tags-tooltip :max-collapse-tags="2"
                     filterable placeholder="选择知识库（可多选）" style="width:100%">
            <el-option v-for="k in kbs" :key="k.id" :value="k.id" :label="k.name">
              <span style="float:left">{{ k.name }}</span>
              <span class="optag">{{ k.tag }}</span>
            </el-option>
          </el-select>
        </el-form-item>
        <!-- D158：到点回答用的模型（不选 = 账号默认） -->
        <el-form-item label="回答模型">
          <el-select v-model="form.model" placeholder="账号默认" style="width:100%">
            <el-option :value="DEFAULT" :label="`账号默认${modelsDefault ? `（${modelsDefault}）` : ''}`" />
            <el-option v-for="m in models" :key="m" :value="m" :label="m" />
          </el-select>
        </el-form-item>
        <el-form-item label="重复规则">
          <el-radio-group v-model="form.kind">
            <el-radio-button value="daily">每天</el-radio-button>
            <el-radio-button value="weekly">每周</el-radio-button>
            <el-radio-button value="interval">间隔</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.kind !== 'interval'" label="运行时间">
          <el-time-select v-model="form.time" start="00:00" step="00:30" end="23:30" placeholder="选择时间" style="width:160px" />
        </el-form-item>
        <el-form-item v-if="form.kind === 'weekly'" label="星期">
          <el-checkbox-group v-model="form.weekdays">
            <el-checkbox v-for="(w, i) in WD" :key="i" :value="i + 1">{{ w }}</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item v-if="form.kind === 'interval'" label="间隔小时">
          <el-input-number v-model="form.hours" :min="1" :max="168" /> 小时运行一次
        </el-form-item>
        <el-form-item label="建后启用"><el-switch v-model="form.enabled" /></el-form-item>
      </el-form>
      <!-- 规则实时预览：选什么立刻看到「会怎么跑」，不用猜（D56） -->
      <div class="rulepreview"><el-icon><AlarmClock /></el-icon>{{ rulePreview }}</div>
      <template #footer>
        <el-button @click="dlg = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">创建</el-button>
      </template>
    </el-dialog>

    <!-- 运行记录 -->
    <el-drawer v-model="drawer" :title="cur ? `运行记录 · ${cur.name}` : '运行记录'" size="520px">
      <div v-loading="runsLoading" class="runs">
        <div v-if="!runs.length && !runsLoading" class="hh-empty hh-empty--lg">还没有运行记录（可点「立即运行」试一次）</div>
        <div v-for="r in runs" :key="r.id" class="run" :class="{ fail: !r.ok }">
          <div class="rh">
            <el-tag v-if="r.ok" size="small" type="success">成功</el-tag>
            <el-tag v-else size="small" type="danger">失败</el-tag>
            <span class="ts">{{ r.ts }}</span>
          </div>
          <pre v-if="r.ok" class="ans">{{ r.answer }}</pre>
          <div v-else class="err">{{ r.err }}</div>
          <div v-if="r.ok && r.records?.length" class="cites">
            <div v-for="(c, i) in r.records" :key="i" class="cite">
              [{{ i + 1 }}] {{ c.doc_title }} · 第{{ c.page_no }}页 · 相关度 {{ c.score }}
            </div>
          </div>
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<script setup>
/** 定时任务：到点自动跑知识库问答（D56），运行结果留痕、失败高亮；
 *  概览统计 + 状态筛选；授权在运行时复核（权限变化不会放过越权内容）。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { confirmDanger } from '../ui'
import { AlarmClock, Plus, Search } from '@element-plus/icons-vue'
import { api } from '../api'

const WD = ['一', '二', '三', '四', '五', '六', '日']
const tasks = ref([]), kbs = ref([]), loading = ref(false)
const dlg = ref(false), saving = ref(false)
const drawer = ref(false), cur = ref(null), runs = ref([]), runsLoading = ref(false)
const tab = ref('all'), kw = ref('')
const DEFAULT = '_default'     // 模型下拉里「账号默认」的占位值（D158；空串在下拉里会当成没选）
const models = ref([]), modelsDefault = ref('')
// D158：知识库多选（kb_ids）；model 为 DEFAULT 时按账号默认提交
const form = reactive({ name: '', query: '', kb_ids: [], model: DEFAULT, kind: 'daily', time: '08:30', weekdays: [1], hours: 6, enabled: true })

/** 任务行里的库名：多库任务列出全部（D158），旧任务只有 kb_name 一个 */
function kbLine(row) {
  const names = (row.kb_ids && row.kb_ids.length) ? row.kb_names : [row.kb_name]
  return (names || []).filter(Boolean).join('、') || '未选知识库'
}

/* —— 概览与筛选（D56）—— */
const runEnabled = computed(() => tasks.value.filter(t => t.enabled).length)
const totalRuns = computed(() => tasks.value.reduce((a, t) => a + (t.runs_count || 0), 0))
const failRuns = computed(() => tasks.value.reduce((a, t) => a + ((t.runs_count || 0) - (t.ok_count || 0)), 0))
const TABS = computed(() => [
  { k: 'all', label: '全部', n: tasks.value.length },
  { k: 'on', label: '运行中', n: runEnabled.value },
  { k: 'off', label: '已停用', n: tasks.value.length - runEnabled.value },
  { k: 'fail', label: '最近失败', n: tasks.value.filter(t => t.last_status && t.last_status !== 'ok').length },
])
const view = computed(() => {
  const q = kw.value.trim().toLowerCase()
  return tasks.value.filter(t =>
    (tab.value === 'all' || (tab.value === 'on' && t.enabled) || (tab.value === 'off' && !t.enabled)
      || (tab.value === 'fail' && t.last_status && t.last_status !== 'ok'))
    && (!q || (t.name || '').toLowerCase().includes(q) || (t.query || '').toLowerCase().includes(q)))
})

function ruleBadge(rule) {
  if (!rule) return ''
  if (rule.kind === 'daily') return '每天'
  if (rule.kind === 'weekly') return '每周' + (rule.weekdays || []).map(d => WD[d - 1]).join('')
  return `每 ${rule.hours} 小时`
}
function relNext(next) {
  if (!next) return ''
  const t = new Date(next.replace(' ', 'T'))
  const ms = t - new Date()
  if (Number.isNaN(ms)) return next
  if (ms < 0) return next.slice(5) + '（即将）'
  const h = Math.floor(ms / 3600_000), m = Math.floor(ms % 3600_000 / 60_000)
  const day = next.slice(5, 10)
  if (h >= 24) return `${day} ${next.slice(11)}（约 ${Math.round(h / 24)} 天后）`
  if (h >= 1) return `${day} ${next.slice(11)}（${h} 小时后）`
  return `${day} ${next.slice(11)}（${m} 分钟后）`
}
const rulePreview = computed(() => {
  const names = form.kb_ids.map(id => (kbs.value.find(k => k.id === id) || {}).name || `#${id}`)
  const when = form.kind === 'daily' ? `每天 ${form.time}`
    : form.kind === 'weekly'
      ? `每周${form.weekdays.map(d => WD[d - 1]).join('')} ${form.time}`
      : `每隔 ${form.hours} 小时`
  return `将${when}在「${names.length ? names.join('、') : '未选知识库'}」自动检索并回答${form.query.trim() ? `：「${form.query.trim().slice(0, 24)}${form.query.trim().length > 24 ? '…' : ''}」` : ''}，结果与引用留痕，站内通知你。`
})

async function load() {
  loading.value = true
  try { tasks.value = await api('/api/sched') } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { loading.value = false }
}
async function loadKbs() {
  try {
    const list = await api('/api/kb/spaces', { silent: true })
    kbs.value = list.map(k => ({ id: k.id, name: k.name, tag: k.mine ? '我的' : k.shared_to_me ? '共享' : '组织' }))
  } catch (e) { /* */ }
}
async function loadModels() {
  try {
    const m = await api('/api/llm/models', { silent: true })
    models.value = m.models || []
    modelsDefault.value = m.default || ''
  } catch (e) { /* 拿不到名单：只能走账号默认 */ }
}
function openCreate() {
  Object.assign(form, { name: '', query: '', kb_ids: [], model: DEFAULT, kind: 'daily', time: '08:30', weekdays: [1], hours: 6, enabled: true })
  dlg.value = true
}
async function save() {
  if (!form.name.trim() || !form.query.trim()) return ElMessage.warning('名称与提问内容必填')
  if (!form.kb_ids.length) return ElMessage.warning('请选择知识库')
  const rule = form.kind === 'daily' ? { kind: 'daily', time: form.time }
    : form.kind === 'weekly' ? { kind: 'weekly', time: form.time, weekdays: form.weekdays }
    : { kind: 'interval', hours: form.hours }
  saving.value = true
  try {
    await api('/api/sched', { method: 'POST', body: { name: form.name, query: form.query, kb_ids: form.kb_ids,
      model: form.model === DEFAULT ? '' : form.model, rule, enabled: form.enabled } })
    ElMessage.success('定时任务已创建' + (form.enabled ? '，将按规则自动运行' : '（已停用）'))
    dlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { saving.value = false }
}
async function toggle(row, v) {
  try {
    const r = await api(`/api/sched/${row.id}/toggle`, { method: 'POST', body: { enabled: v } })
    row.enabled = v
    row.next_run = r.next_run
    ElMessage.success(v ? `已启用，下次运行 ${r.next_run}` : '已停用')
  } catch (e) { ElMessage.error(String(e.message || e)) }
}
async function runNow(row) {
  row._run = true
  try {
    const r = await api(`/api/sched/${row.id}/run`, { method: 'POST' })
    if (r.ok) ElMessage.success('运行完成，点「记录」查看回答')
    else ElMessage.error(`运行失败：${r.err}`)
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { row._run = false }
}
async function del(row) {
  try { if (!(await confirmDanger(`删除任务「${row.name}」及其全部运行记录？`, '删除确认', '删除'))) return
    await api(`/api/sched/${row.id}`, { method: 'DELETE' })
    ElMessage.success('已删除')
    await load()
  } catch (e) { if (e !== 'cancel') ElMessage.error(String(e.message || e)) }
}
async function showRuns(row) {
  cur.value = row
  drawer.value = true
  runsLoading.value = true
  try { runs.value = await api(`/api/sched/${row.id}/runs`) }
  catch (e) { ElMessage.error(String(e.message || e)) }
  finally { runsLoading.value = false }
}
onMounted(() => { load(); loadKbs(); loadModels() })
</script>

<style scoped>
.sc-page { max-width: 1080px; }
/* 概览统计（D56） */
.stats { display: grid; grid-template-columns: repeat(4, minmax(120px, 1fr)); gap: 12px; margin-bottom: 12px; }
.stat { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 10px;
  padding: 10px 16px; display: flex; align-items: baseline; gap: 8px; }
.stat b { font-size: 20px; color: var(--hh-ink); }
.stat span { font-size: 11.5px; color: var(--hh-text3); }
.stat.bad b { color: #d92d20; }
/* 筛选 + 搜索 */
.tools { display: flex; align-items: center; gap: 14px; margin-bottom: 10px; }
.tabs { display: flex; gap: 4px; }
.tabs button { border: 0; background: none; padding: 5px 12px; font-size: 12.5px; color: var(--hh-text2);
  cursor: pointer; border-radius: 999px; display: inline-flex; align-items: center; gap: 5px; }
.tabs button i { font-style: normal; font-size: 10.5px; color: var(--hh-text3); }
.tabs button.on { background: var(--hh-primary-tint); color: var(--hh-primary); font-weight: 600; }
.tabs button.on i { color: var(--hh-primary); }
/* 空状态（D56）：说明 + 行动出口 */
.hero-empty { text-align: center; padding: 46px 0 40px; color: var(--hh-text3); }  /* D78 回居中（用户反馈） */
.hero-empty .el-icon { color: var(--hh-primary); opacity: .8; }
.hero-empty h3 { font-family: var(--hh-serif); font-size: 15.5px; font-weight: 600; color: var(--hh-ink); margin: 10px 0 6px; }
.hero-empty p { font-size: 12.5px; line-height: 1.9; margin-bottom: 14px; }
.panel { padding: 6px 6px 2px; }
.tn { display: flex; align-items: center; gap: 7px; }
.tn b { font-size: 13px; color: var(--hh-ink); }
.dot { width: 7px; height: 7px; border-radius: 999px; background: var(--hh-text3); flex: none; opacity: .5; }
.dot.on { background: #12b76a; opacity: 1; }
.rtag { flex: none; }
.tr { font-size: 11.5px; color: var(--hh-text3); margin-top: 2px; }
.lt { font-size: 12px; color: var(--hh-text3); }
.ml4 { margin-left: 4px; }
.nx { font-size: 12.5px; color: var(--hh-text); }
.la { font-size: 12px; color: var(--hh-text2); cursor: pointer; display: -webkit-box;
  -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.la:hover { color: var(--hh-primary); }
.rc { font-size: 12.5px; color: var(--hh-text); }
.rcs { font-size: 10.5px; color: var(--hh-text3); margin-left: 4px; }
.optag { float: right; font-size: 10.5px; color: var(--hh-text3); }
/* 规则实时预览 */
.rulepreview { margin-top: 6px; border: 1px dashed var(--hh-border-strong); border-radius: 9px;
  background: var(--hh-raised); padding: 9px 12px; font-size: 12px; line-height: 1.7; color: var(--hh-text2);
  display: flex; gap: 8px; align-items: flex-start; }
.rulepreview .el-icon { color: var(--hh-primary); flex: none; margin-top: 2px; }
.runs { display: flex; flex-direction: column; gap: 14px; }
.run { border: 1px solid var(--hh-border); border-radius: 10px; padding: 10px 12px; background: var(--hh-surface); }
.run.fail { border-left: 3px solid var(--el-color-danger, #d92d20); }
.rh { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.ts { font-size: 11.5px; color: var(--hh-text3); }
.ans { font-family: inherit; font-size: 12.5px; line-height: 1.75; white-space: pre-wrap; word-break: break-word;
  color: var(--hh-text); background: var(--hh-raised); border-radius: 8px; padding: 9px 11px; }
.err { font-size: 12.5px; color: var(--el-color-danger, #d92d20); }
.cites { margin-top: 8px; display: grid; gap: 4px; }
.cite { font-size: 11.5px; color: var(--hh-text2); border-left: 2px solid var(--hh-primary);
  padding: 2px 8px; background: var(--hh-primary-tint); border-radius: 0 6px 6px 0; }
</style>
