<template>
  <div class="mem-page">
    <div class="hh-page-head">
      <div>
        <h2>我的记忆</h2>
        <p class="hh-sub">助手会参考这些记忆让回答更贴合你的习惯；记忆仅本人可见，可随时修改或删除。</p>
      </div>
      <div class="hh-ops">
        <el-switch v-model="auto" :loading="autoBusy" @change="toggleAuto"
                   active-text="自动蒸馏" title="开启后，系统会从对话中自动提炼值得记住的偏好与事实（默认开，可关）" />
        <el-button type="primary" size="small" @click="openAdd">＋ 添加记忆</el-button>
      </div>
    </div>

    <div class="cards">
      <div v-for="k in kinds" :key="k.id" class="hh-card hh-card--snug card">
        <div class="lb">{{ k.label }}</div>
        <div class="v">{{ count(k.id) }}</div>
        <div class="z">{{ k.hint }}</div>
      </div>
    </div>

    <div class="hh-card hh-card--roomy panel">
      <div class="phd"><h3>记忆清单</h3><span class="hh-sub">{{ rows.length }} 条</span></div>
      <div v-for="m in rows" :key="m.id" class="mrow">
        <el-tag size="small" :type="tagType(m.kind)">{{ label(m.kind) }}</el-tag>
        <div class="hh-info"><b class="ct" @click="openEdit(m)">{{ m.content }}</b>
          <span>{{ m.ts }} · {{ m.source }}{{ m.hits ? ` · 参考过 ${m.hits} 次` : '' }}</span></div>
        <el-button link size="small" type="primary" @click="openEdit(m)">编辑</el-button>
        <el-button link size="small" type="danger" @click="del(m)">删除</el-button>
      </div>
      <div v-if="!rows.length" class="hh-empty">暂无记忆——对话中会自动积累，也可手动添加</div>
    </div>

    <el-dialog v-model="dlg" :title="editId ? '编辑记忆' : '添加记忆'" width="460">
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="内容 *">
          <el-input v-model="form.content" type="textarea" :rows="3" maxlength="400" show-word-limit
                    placeholder="如：称呼我为李工；起草通知时 prefer 简体公文口径" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="form.kind" style="width:100%">
            <el-option v-for="k in kinds" :key="k.id" :value="k.id" :label="`${k.label}（${k.hint}）`" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dlg = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">{{ editId ? '保存' : '添加' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
/** 我的记忆（F-B，D98）：查看/添加/编辑/删除 + 自动蒸馏开关。红线：记忆随账号走（后端
 *  SQL 过滤），本页只经 /api/memory 取本人数据；增删改与开关均写审计（内容不进审计）。 */
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { confirmDanger } from '../ui'
import { memList, memAdd, memPatch, memDel, memAuto } from '../api'

const kinds = [
  { id: 'pref', label: '偏好', hint: '称呼、格式、习惯' },
  { id: 'fact', label: '事实', hint: '职务、项目、口径' },
  { id: 'exp', label: '经验', hint: '你提过的修正意见' },
  { id: 'event', label: '事件', hint: '决定与节点' }
]
const rows = ref([])
const auto = ref(true)
const autoBusy = ref(false)
const dlg = ref(false)
const saving = ref(false)
const editId = ref(0)
const form = ref({ content: '', kind: 'pref' })

const label = k => kinds.find(x => x.id === k)?.label || k
const tagType = k => ({ pref: 'success', fact: 'primary', exp: 'warning', event: 'info' }[k] || 'info')
const count = k => rows.value.filter(m => m.kind === k).length

async function load() {
  try {
    const r = await memList()
    rows.value = r.memories || []
    auto.value = r.auto !== false
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

function openAdd() {
  editId.value = 0
  form.value = { content: '', kind: 'pref' }
  dlg.value = true
}

function openEdit(m) {
  editId.value = m.id
  form.value = { content: m.content, kind: m.kind }
  dlg.value = true
}

async function save() {
  const f = form.value
  if (!f.content.trim() || f.content.trim().length < 2) return ElMessage.warning('内容至少 2 个字')
  saving.value = true
  try {
    if (editId.value) {
      await memPatch(editId.value, { content: f.content.trim(), kind: f.kind })
      ElMessage.success('已修改')
    } else {
      await memAdd(f.content.trim(), f.kind)
      ElMessage.success('已添加')
    }
    dlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

async function del(m) {
  if (!(await confirmDanger(`删除这条「${label(m.kind)}」记忆？`, '删除确认', '删除'))) return
  try {
    await memDel(m.id)
    ElMessage.success('已删除')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function toggleAuto(on) {
  autoBusy.value = true
  try {
    await memAuto(on)
    ElMessage.success(on ? '自动蒸馏已开启' : '自动蒸馏已关闭（只保留手动记忆）')
  } catch (e) {
    auto.value = !on
    ElMessage.error(String(e.message || e))
  } finally { autoBusy.value = false }
}

onMounted(load)
</script>

<style scoped>
.mem-page { display: flex; flex-direction: column; gap: 14px; }
.hh-ops { display: flex; align-items: center; gap: 14px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
.card .lb { color: var(--hh-text3); font-size: 12.5px; }
.card .v { font-size: 24px; font-weight: 650; font-family: var(--hh-mono); color: var(--hh-ink); }
.card .z { color: var(--hh-text3); font-size: 12px; }
.mrow { display: flex; align-items: center; gap: 10px; padding: 9px 2px; border-bottom: 1px solid var(--hh-border); }
.mrow .el-tag { flex: none; }
.mrow .hh-info { flex: 1; min-width: 0; }
.mrow .ct { display: block; cursor: pointer; font-weight: 500; }
.mrow .ct:hover { color: var(--el-color-primary); }
.phd { display: flex; align-items: baseline; gap: 10px; margin-bottom: 4px; }
</style>
