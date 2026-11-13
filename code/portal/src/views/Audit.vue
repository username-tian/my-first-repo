<template>
  <div>
    <h2 class="ph">审计中心 <span class="sub">只读 · 哈希链防篡改 · 导出与查询均留痕</span></h2>
    <div class="toolbar">
      <el-input v-model="f.user" placeholder="账号过滤，如 zhang" clearable style="width: 150px" @keyup.enter="loadLogs" />
      <el-input v-model="f.action" placeholder="动作过滤，如 export" clearable style="width: 150px" @keyup.enter="loadLogs" />
      <el-select v-model="f.days" style="width: 118px">
        <el-option :value="0" label="全部时间" />
        <el-option :value="1" label="最近 1 天" />
        <el-option :value="7" label="最近 7 天" />
        <el-option :value="30" label="最近 30 天" />
      </el-select>
      <el-button type="primary" @click="loadLogs">查询</el-button>
      <el-button @click="verify">校验哈希链</el-button>
      <el-button :loading="exporting" @click="exportCsv">导出 CSV</el-button>
      <el-tag v-if="verifyResult" :type="verifyResult.ok ? 'success' : 'danger'" size="large">
        {{ verifyResult.ok ? '校验通过' : '链已断裂' }} · {{ verifyResult.total }} 条 · 断点 {{ verifyResult.broken }}
      </el-tag>
    </div>
    <div class="panel">
      <el-table :data="logs">
        <el-table-column prop="id" label="#" width="60" />
        <el-table-column prop="ts" label="时间" width="100" />
        <el-table-column prop="user" label="用户" width="100" />
        <el-table-column prop="action" label="动作" width="130">
          <template #default="{ row }">
            <el-tag size="small" :type="{ retrieval: 'primary', audit_query: 'warning', audit_verify: 'warning', audit_export: 'warning' }[row.action] || 'info'">{{ row.action }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="object" label="对象" min-width="180" />
        <el-table-column prop="hash" label="哈希" width="130" />
      </el-table>
    </div>
  </div>
</template>
<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, fetchT, getToken } from '../api'

const logs = ref([])
const verifyResult = ref(null)
const exporting = ref(false)
const f = reactive({ user: '', action: '', days: 0 })

function qs() {
  const p = new URLSearchParams()
  if (f.user.trim()) p.set('username', f.user.trim())
  if (f.action.trim()) p.set('action', f.action.trim())
  if (f.days) p.set('days', String(f.days))
  const s = p.toString()
  return s ? '?' + s : ''
}

async function loadLogs() { logs.value = await api('/api/audit/logs' + qs()) }
async function verify() { verifyResult.value = await api('/api/audit/verify') }

/** 导出 CSV（当前筛选条件；导出动作本身写入审计链） */
async function exportCsv() {
  exporting.value = true
  try {
    const res = await fetchT('/api/audit/export' + qs(), {
      headers: { Authorization: 'Bearer ' + getToken() }
    })
    if (!res.ok) return ElMessage.error('导出失败：' + res.status)
    const blob = await res.blob()
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = 'audit-logs.csv'
    a.click()
    URL.revokeObjectURL(a.href)
    ElMessage.success('已导出 CSV（导出行为已入审计链）')
  } finally { exporting.value = false }
}
onMounted(loadLogs)
</script>
<style scoped>
.ph { font-size: 18px; font-weight: 600; margin-bottom: 16px; }
.sub { font-size: 12px; color: var(--hh-text3); font-weight: 400; margin-left: 10px; }
.toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }
.panel { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 16px 18px; }
</style>
