<template>
  <div>
    <h2 class="hh-page-head">
      审批中心
      <span class="hh-sub">{{ isSec ? '安全保密管理员 · 不得自审自批 · 全程审计' : '您作为组织组长处理内容审；保密审由安全保密管理员负责' }}</span>
    </h2>

    <!-- 审批范围口径（D52）：审批的是「发布/开户」；共享/导出/团队授权另有制度安排，不走这里 -->
    <div class="scope hh-card">
      <div class="sc-hd"><b>本系统审批什么</b></div>
      <div class="sc-row"><span class="sc-t">走审批</span>
        <span class="sc-x">个人知识库 / 技能 / 助手的<b>发布</b>（私有 → 组织或全员可见，组长内容审 → 保密审两票全过）；登录页<b>开户申请</b>（保密管理员审）</span>
      </div>
      <div class="sc-row"><span class="sc-t">不走审批</span>
        <span class="sc-x">好友共享知识库＝<b>即时只读授权</b>（点对点，授权人负责，全程留痕可审计）；批量导出＝<b>登记制</b>（直接下载 + 全量留痕）；知识库团队授权＝保密管理员直授（授权即监督）</span>
      </div>
    </div>

    <el-table :data="rows" v-loading="loading" v-show="rows.length">      <el-table-column label="类型" width="110">
        <template #default="{ row }">
          <el-tag size="small" :type="{ kbspace_pub: 'success', agent_pub: 'primary', team_create: 'warning' }[row.kind] || 'info'">
            {{ { kbspace_pub: '库发布', agent_pub: '助手发布', team_create: '建组' }[row.kind] || row.kind }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="阶段" width="90">
        <template #default="{ row }">
          <el-tag size="small" :type="row.stage === 2 ? 'danger' : 'warning'" effect="plain">{{ row.stage_label }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="obj" label="对象" min-width="200" />
      <el-table-column prop="applicant" label="发起人" width="90" />
      <el-table-column prop="ts" label="时间" width="90" />
      <el-table-column label="说明" min-width="120">
        <template #default="{ row }">
          {{ row.kind === 'kbspace_pub' ? '发布知识库：组长和安全保密管理员都通过后可见' : row.kind === 'team_create' ? '建组申请：通过即建组（' + row.note + '）' : row.note }}
        </template>
      </el-table-column>
      <el-table-column label="操作" width="140">
        <template #default="{ row }">
          <el-button size="small" type="success" :loading="vBusy === row.id" :disabled="vBusy !== null" @click="verdict(row, true)">同意</el-button>
          <el-button size="small" type="danger" :loading="vBusy === row.id" :disabled="vBusy !== null" @click="verdict(row, false)">驳回</el-button>
        </template>
      </el-table-column>
    </el-table>
    <div v-if="!loading && !rows.length" class="hh-empty hh-empty--lg">
      当前没有待您处理的审批单<br />
      <span class="sub2">有人发布知识库/技能/助手、或提交开户申请时，审批单会出现在这里</span>
    </div>
  </div>
</template>
<script setup>
/** 审批中心：sec 处理发布终审（保密审）与开户申请；组长同页处理内容审（视角随角色切换）。
 *  审批范围口径 D52：仅「发布/开户」走审批，共享/批量导出为登记制；同意/驳回均写审计链。 */
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import store from '../store'

const rows = ref([]), loading = ref(false)
const vBusy = ref(null)   // 审批进行中的那一行（防连点重复提交）
const isSec = computed(() => store.user?.role === 'sec')
async function load() { loading.value = true; try { rows.value = await api('/api/approvals') } finally { loading.value = false } }
async function verdict(row, ok) {
  let note = ''
  if (!ok) {
    try {
      const r = await ElMessageBox.prompt('驳回原因（将通知发起人，可留空）', '驳回', { confirmButtonText: '驳回', cancelButtonText: '取消', inputPlaceholder: '如：内容不适宜公开' })
      note = r.value || ''
    } catch (e) { return }
  }
  if (vBusy.value !== null) return
  vBusy.value = row.id
  try {
    await api('/api/approvals/verdict', { method: 'POST', body: { id: row.id, approve: ok, note } })
    ElMessage.success(ok ? '已同意' : '已驳回')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { vBusy.value = null }
}
onMounted(load)
</script>
<style scoped>
.sub2 { font-size: 11.5px; opacity: .85; }
.scope { padding: 12px 16px; margin-bottom: 14px; }
.sc-hd { font-size: 12.5px; font-weight: 600; color: var(--hh-ink); margin-bottom: 6px; }
.sc-row { display: flex; gap: 10px; font-size: 12px; color: var(--hh-text2); line-height: 1.9; align-items: baseline; }
.sc-x { flex: 1; min-width: 0; }   /* 文本单容器：flex 裸文本+b 各自成匿名 item 会被压成竖条 */
.sc-row b { color: var(--hh-ink); font-weight: 600; }
.sc-t { flex: none; font-size: 11px; padding: 1px 8px; border-radius: 5px; margin-top: 3px; }
.sc-row:first-of-type .sc-t { background: var(--hh-primary-tint); color: var(--hh-primary); }
.sc-row:last-of-type .sc-t { background: var(--hh-raised); color: var(--hh-text3); }
</style>
