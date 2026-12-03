<template>
  <div>
    <h2 class="hh-page-head">审计中心 <span class="hh-sub">只读 · 哈希链＋签名防篡改 · 导出与查询均留痕</span></h2>
    <div class="hh-toolbar">
      <el-input v-model="f.user" placeholder="账号过滤，如 zhang" clearable style="width: 150px" @keyup.enter="loadLogs" />
      <el-input v-model="f.action" placeholder="动作过滤，如 export" clearable style="width: 150px" @keyup.enter="loadLogs" />
      <el-select v-model="f.days" style="width: 118px">
        <el-option :value="0" label="全部时间" />
        <el-option :value="1" label="最近 1 天" />
        <el-option :value="7" label="最近 7 天" />
        <el-option :value="30" label="最近 30 天" />
      </el-select>
      <el-button type="primary" @click="loadLogs">查询</el-button>
      <el-button :loading="verifying" @click="verify">校验审计链</el-button>
      <el-button :loading="exporting" @click="exportCsv">导出 CSV</el-button>
      <!-- 校验结果：通过时给已校验条数与签名起点；不通过时指到第一条坏记录并说明原因 -->
      <el-tag v-if="verifyResult" :type="verifyResult.ok ? 'success' : 'danger'" size="large">
        {{ verifyResult.ok ? '校验通过' : '链已断裂' }} · 已校验 {{ verifyResult.checked }} 条<template v-if="!verifyResult.ok"> · {{ verifyResult.broken }} 条校验不过</template>
      </el-tag>
      <span v-if="verifyResult && !verifyResult.ok" class="bad" title="从这条记录起校验不过；它之前的记录是完好的">
        首条坏记录：{{ badHead() }}{{ verifyResult.first_bad_reason || '原因未说明' }}
      </span>
      <span v-else-if="verifyResult && verifyResult.signed_from" class="sig">签名起点 #{{ verifyResult.signed_from }}，起点之前的记录按无密钥哈希校验</span>
    </div>
    <div class="hh-card hh-card--roomy">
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
        <el-table-column label="详情" min-width="170">
          <template #default="{ row }">
            <span v-if="row.detail?.ip" class="ip"
                  title="登录来源（IP · 浏览器标识 · 顶替旧会话数）">
              {{ row.detail.ip }}<template v-if="row.detail.kicked"> · 顶替 {{ row.detail.kicked }}</template>
            </span>
            <span v-else-if="row.detail && Object.keys(row.detail).length" class="dt">{{ detailText(row.detail) }}</span>
            <span v-else class="dim">—</span>
          </template>
        </el-table-column>
        <el-table-column prop="hash" label="哈希" width="130" />
      </el-table>
    </div>
  </div>
</template>
<script setup>
/** 审计中心：只读查询 / 审计链校验（哈希链 + 签名）/ CSV 导出，三个动作本身均写入审计链
 *  （audit_query / audit_verify / audit_export）。校验不通过时后端给 first_bad_id / first_bad_reason。 */
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, fetchT, getToken } from '../api'

const logs = ref([])
const verifyResult = ref(null), verifying = ref(false)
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
async function verify() {
  if (verifying.value) return
  verifying.value = true
  try { verifyResult.value = await api('/api/audit/verify') }
  catch (e) { ElMessage.error(`校验没有完成：${e.message || e}`) }
  finally { verifying.value = false }
}

/** 「首条坏记录」的编号前缀：链上某一条不合格时后端给的原因自带「#id 」；坏的是起点标记、或起点记录不在链上时
 *  原因里没有编号，按 first_bad_id 补上；连编号也没有（缺起点标记）就不加。 */
function badHead() {
  const r = verifyResult.value
  return r && r.first_bad_id != null && !/^\s*#/.test(r.first_bad_reason || '') ? `#${r.first_bad_id} ` : ''
}

/** 详情摘要（D57）：登录行显示来源 IP；其他动作显示 detail 关键字段 */
function detailText(d) {
  return Object.entries(d).filter(([, v]) => v !== null && v !== '')
    .map(([k, v]) => `${k}=${String(v).slice(0, 24)}`).join(' · ').slice(0, 60)
}

/** 导出 CSV */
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
    ElMessage.success('已导出 CSV')
  } finally { exporting.value = false }
}
onMounted(loadLogs)
</script>
<style scoped>
.ip { font-size: 12px; color: var(--hh-primary); font-weight: 500; }
.dt { font-size: 11.5px; color: var(--hh-text3); }
.dim { color: var(--hh-text3); }
.bad { font-size: 12px; color: var(--el-color-danger); max-width: 560px; }
.sig { font-size: 12px; color: var(--hh-text3); }
</style>
