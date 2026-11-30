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
      <div v-for="t in list" :key="t.id" class="row" :class="{ on: open === t.id }" @click="toggle(t)">
        <span class="st" :class="t.status">{{ stLabel(t.status) }}</span>
        <span class="p" :title="t.goal">{{ t.goal }}</span>
        <span class="steps">{{ t.steps }} 步</span>
        <span class="time">{{ t.finished_at || t.created_at }}</span>
      </div>
    </div>

    <div v-if="detail" class="hh-card hh-card--shadow card">
      <div class="head">
        #{{ detail.id }} 执行过程
        <el-tag size="small" :type="tagType(detail.status)" class="dt">{{ stLabel(detail.status) }}</el-tag>
      </div>
      <div class="goal">{{ detail.goal }}</div>
      <div class="tl">
        <div v-for="(s, i) in detail.steps" :key="i" class="tl-row" :class="{ bad: !s.ok }">
          <span class="no">R{{ s.round }}</span>
          <span class="tool">{{ s.tool === 'artifact' ? '产物' : toolLabel(s.tool) }}</span>
          <span class="lbl">{{ s.label }}</span>
          <span class="brief" :title="s.brief">{{ s.brief }}</span>
          <el-button v-if="s.art" link type="primary" size="small" @click="dl(s)">下载</el-button>
        </div>
        <el-empty v-if="!detail.steps.length" description="（尚无步骤）" :image-size="40" />
      </div>
      <div v-if="detail.err" class="err">{{ detail.err }}</div>
      <div v-if="detail.answer" class="ans">
        <div class="ans-t">最终交付</div>
        <div class="ans-b">{{ detail.answer }}</div>
      </div>
    </div>
  </div>
</template>

<!-- D118 智能任务页：/api/agent/run 后台目标循环（D107 后端）的前端落点。
     列表 3s 轮询（有 running 时）、点行展开执行时间线、产物步骤可直接下载。
     与对话强档工具轮同构：全程以创建人身份执行（可见性/审计一致）。 -->
<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { agentRun, agentTasks, agentTask, downloadArtifact } from '../api'

const goal = ref('')
const busy = ref(false)
const loading = ref(false)
const list = ref([])
const open = ref(0)
const detail = ref(null)
let timer = null

function stLabel(s) {
  return { running: '执行中', done: '已完成', failed: '失败' }[s] || s
}
function tagType(s) {
  return { running: 'warning', done: 'success', failed: 'danger' }[s] || 'info'
}
function toolLabel(t) {
  return { kb_search: '检索', kb_list: '列库', doc_read: '读文', gen_doc: '出稿',
           gen_chart: '图表', query_data: '查表', calc: '计算', date_calc: '日期',
           file_edit: '编辑', file_convert: '转换', attach_edit: '编附件',
           attach_convert: '转附件' }[t] || t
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
  try { detail.value = await agentTask(id) } catch (e) { /* 已删除/权限 */ }
}

async function toggle(t) {
  if (open.value === t.id) { open.value = 0; detail.value = null; return }
  open.value = t.id
  await loadDetail(t.id)
}

async function submit() {
  busy.value = true
  try {
    const r = await agentRun(goal.value.trim())
    ElMessage.success(`任务 #${r.id} 已开始后台执行`)
    goal.value = ''
    await load()
  } catch (e) {
    ElMessage.error(String(e.message || e))
  } finally { busy.value = false }
}

async function dl(s) {
  try {
    await downloadArtifact(s.art, s.label || '产物')
    ElMessage.success('已开始下载（详见浏览器下载目录）')
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

onMounted(load)
onBeforeUnmount(() => { if (timer) clearTimeout(timer) })
</script>

<style scoped>
.at-page { max-width: 860px; margin: 0 auto; }
.card { margin-bottom: 14px; }
.card .head { font-weight: 600; margin-bottom: 10px; display: flex; align-items: center; gap: 8px; }
.ops { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.hint { font-size: 12px; color: var(--hh-text3); flex: 1; }
.row { display: flex; align-items: center; gap: 8px; padding: 6px 4px; font-size: 13px;
       cursor: pointer; border-radius: 6px; }
.row:hover { background: var(--hh-hover, rgba(0,0,0,.04)); }
.row.on { background: var(--hh-hover, rgba(0,0,0,.05)); }
.st { width: 48px; flex: none; }
.st.done { color: var(--hh-ok, #0f8a4c); }
.st.failed { color: var(--el-color-danger); }
.st.running { color: var(--el-color-warning); }
.p { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.steps { flex: none; color: var(--hh-text3); font-size: 12px; }
.time { flex: none; color: var(--hh-text3); font-size: 12px; width: 104px; text-align: right; }
.goal { font-size: 13px; color: var(--hh-text2, inherit); margin-bottom: 10px; }
.tl { border-left: 2px solid var(--hh-line, #dcdfe6); margin: 4px 0 0 6px; padding-left: 10px; }
.tl-row { display: flex; align-items: baseline; gap: 8px; padding: 3px 0; font-size: 13px; }
.tl-row.bad .lbl, .tl-row.bad .brief { color: var(--el-color-danger); }
.no { flex: none; color: var(--hh-text3); font-size: 12px; width: 26px; }
.tool { flex: none; width: 52px; font-weight: 600; }
.lbl { flex: none; max-width: 38%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.brief { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
         color: var(--hh-text3); font-size: 12px; }
.dt { margin-left: 4px; }
.err { margin-top: 10px; color: var(--el-color-danger); font-size: 13px; }
.ans { margin-top: 12px; border-top: 1px dashed var(--hh-line, #dcdfe6); padding-top: 10px; }
.ans-t { font-weight: 600; font-size: 13px; margin-bottom: 6px; }
.ans-b { white-space: pre-wrap; font-size: 13px; line-height: 1.7; }
</style>
