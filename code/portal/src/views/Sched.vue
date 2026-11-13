<template>
  <div class="sc-page">
    <div class="ph">
      <h2>定时任务</h2>
      <span class="d">到点自动跑知识库问答 · 结果留痕 · 授权运行时复核</span>
      <span style="flex:1"></span>
      <el-button type="primary" @click="openCreate"><el-icon><Plus /></el-icon>新建定时任务</el-button>
    </div>

    <div class="panel">
      <el-table :data="tasks" v-loading="loading" empty-text="暂无定时任务——点右上角「新建定时任务」安排第一条">
        <el-table-column label="任务 / 规则" min-width="200">
          <template #default="{ row }">
            <div class="tn"><b>{{ row.name }}</b></div>
            <div class="tr">{{ row.rule_text }}</div>
          </template>
        </el-table-column>
        <el-table-column prop="query" label="提问内容" min-width="220" show-overflow-tooltip />
        <el-table-column prop="kb_name" label="知识库" width="130" />
        <el-table-column label="上次运行" width="180">
          <template #default="{ row }">
            <template v-if="row.last_run">
              <el-tag v-if="row.last_status === 'ok'" size="small" type="success">成功</el-tag>
              <el-tag v-else size="small" type="danger">失败</el-tag>
              <span class="lt">{{ row.last_run }}</span>
            </template>
            <span v-else class="lt">未运行</span>
          </template>
        </el-table-column>
        <el-table-column label="下次运行" width="140">
          <template #default="{ row }">
            <span v-if="row.enabled && row.next_run" class="nx">{{ row.next_run }}</span>
            <span v-else class="lt">已停用</span>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="70">
          <template #default="{ row }">
            <el-switch :model-value="row.enabled" @change="v => toggle(row, v)" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="200" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="showRuns(row)">结果</el-button>
            <el-button link size="small" :loading="row._run" @click="runNow(row)">立即运行</el-button>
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
          <el-select v-model="form.kb_id" placeholder="选择知识库" style="width:100%">
            <el-option v-for="k in kbs" :key="k.id" :value="k.id" :label="k.name">
              <span style="float:left">{{ k.name }}</span>
              <span class="optag">{{ k.tag }}</span>
            </el-option>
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
      <template #footer>
        <el-button @click="dlg = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">创建</el-button>
      </template>
    </el-dialog>

    <!-- 运行记录 -->
    <el-drawer v-model="drawer" :title="cur ? `运行记录 · ${cur.name}` : '运行记录'" size="520px">
      <div v-loading="runsLoading" class="runs">
        <div v-if="!runs.length && !runsLoading" class="empty">还没有运行记录（可点「立即运行」试一次）</div>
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
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import { api } from '../api'

const WD = ['一', '二', '三', '四', '五', '六', '日']
const tasks = ref([]), kbs = ref([]), loading = ref(false)
const dlg = ref(false), saving = ref(false)
const drawer = ref(false), cur = ref(null), runs = ref([]), runsLoading = ref(false)
const form = reactive({ name: '', query: '', kb_id: null, kind: 'daily', time: '08:30', weekdays: [1], hours: 6, enabled: true })

async function load() {
  loading.value = true
  try { tasks.value = await api('/api/sched') } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { loading.value = false }
}
async function loadKbs() {
  try {
    const list = await api('/api/kb/spaces')
    kbs.value = list.map(k => ({ id: k.id, name: k.name, tag: k.mine ? '我的' : k.shared_to_me ? '共享' : '组织' }))
  } catch (e) { /* */ }
}
function openCreate() {
  Object.assign(form, { name: '', query: '', kb_id: null, kind: 'daily', time: '08:30', weekdays: [1], hours: 6, enabled: true })
  dlg.value = true
}
async function save() {
  if (!form.name.trim() || !form.query.trim()) return ElMessage.warning('名称与提问内容必填')
  if (!form.kb_id) return ElMessage.warning('请选择知识库')
  const rule = form.kind === 'daily' ? { kind: 'daily', time: form.time }
    : form.kind === 'weekly' ? { kind: 'weekly', time: form.time, weekdays: form.weekdays }
    : { kind: 'interval', hours: form.hours }
  saving.value = true
  try {
    await api('/api/sched', { method: 'POST', body: { name: form.name, query: form.query, kb_id: form.kb_id, rule, enabled: form.enabled } })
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
    if (r.ok) ElMessage.success('运行完成，点「结果」查看回答')
    else ElMessage.error(`运行失败：${r.err}`)
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { row._run = false }
}
async function del(row) {
  try {
    await ElMessageBox.confirm(`删除任务「${row.name}」及其全部运行记录？`, '删除确认', { type: 'warning' })
    await api(`/api/sched/${row.id}`, { method: 'DELETE' })
    ElMessage.success('已删除（写审计）')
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
onMounted(() => { load(); loadKbs() })
</script>

<style scoped>
.sc-page { max-width: 1080px; }
.ph { display: flex; align-items: baseline; gap: 12px; margin-bottom: 16px; }
.ph h2 { font-family: var(--hh-serif); font-size: 19px; font-weight: 600; color: var(--hh-ink); }
.ph .d { font-size: 12.5px; color: var(--hh-text3); }
.panel { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px;
  box-shadow: var(--hh-shadow-sm); padding: 6px 6px 2px; }
.tn b { font-size: 13px; color: var(--hh-ink); }
.tr { font-size: 11.5px; color: var(--hh-text3); margin-top: 2px; }
.lt { font-size: 12px; color: var(--hh-text3); }
.nx { font-size: 12.5px; font-variant-numeric: tabular-nums; color: var(--hh-text); }
.optag { float: right; font-size: 10.5px; color: var(--hh-text3); }
.runs { display: flex; flex-direction: column; gap: 14px; }
.run { border: 1px solid var(--hh-border); border-radius: 10px; padding: 10px 12px; background: var(--hh-surface); }
.run.fail { border-left: 3px solid var(--el-color-danger, #d92d20); }
.rh { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.ts { font-size: 11.5px; color: var(--hh-text3); font-variant-numeric: tabular-nums; }
.ans { font-family: inherit; font-size: 12.5px; line-height: 1.75; white-space: pre-wrap; word-break: break-word;
  color: var(--hh-text); background: var(--hh-raised); border-radius: 8px; padding: 9px 11px; }
.err { font-size: 12.5px; color: var(--el-color-danger, #d92d20); }
.cites { margin-top: 8px; display: grid; gap: 4px; }
.cite { font-size: 11.5px; color: var(--hh-text2); border-left: 2px solid var(--hh-primary);
  padding: 2px 8px; background: var(--hh-primary-tint); border-radius: 0 6px 6px 0; }
.empty { text-align: center; color: var(--hh-text3); font-size: 12.5px; padding: 30px 0; }
</style>
