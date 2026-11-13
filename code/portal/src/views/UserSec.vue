<template>
  <div>
    <div class="tabs">
      <button :class="{ on: tab === 'users' }" @click="tab = 'users'">用户管理</button>
      <button :class="{ on: tab === 'apply' }" @click="tab = 'apply'">
        开户申请
        <span v-if="pendingReqs" class="badge">{{ pendingReqs }}</span>
      </button>
    </div>

    <!-- Tab 1：用户与密级 -->
    <div v-if="tab === 'users'">
      <h2 class="ph">用户管理
        <span class="sub">启停/角色/建删/重置立即生效并写审计 · 不能操作自己</span>
        <el-button type="primary" size="small" style="float:right" @click="dlg = 'create'; form = blank()">＋ 新建用户</el-button>
      </h2>
      <el-table :data="rows" v-loading="loading">
        <el-table-column prop="username" label="账号" width="100" />
        <el-table-column prop="display_name" label="姓名" width="100" />
        <el-table-column label="部门" width="110"><template #default="{ row }">{{ row.dept || '无部门' }}</template></el-table-column>
        <el-table-column prop="role_label" label="角色" min-width="170" />
        <el-table-column label="状态" width="80">
          <template #default="{ row }">
            <el-switch :model-value="row.status === 'active'" :disabled="row.username === me"
                       @change="v => toggle(row, v)" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button link size="small" type="primary" :disabled="row.username === me" @click="openReset(row)">重置密码</el-button>
            <el-button link size="small" type="danger" :disabled="row.username === me" @click="del(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- Tab 2：开户申请 -->
    <div v-else>
      <h2 class="ph">开户申请
        <span class="sub">登录页自助提交 · 审批开通即建号（仅业务岗位；sys/sec 请用「新建用户」直建）· 全程审计</span>
      </h2>
      <el-table :data="reqs" v-loading="reqLoading">
        <el-table-column prop="username" label="申请账号" width="110" />
        <el-table-column prop="display_name" label="姓名" width="100" />
        <el-table-column label="部门" width="120"><template #default="{ row }">{{ row.dept || '无部门' }}</template></el-table-column>
        <el-table-column prop="reason" label="申请说明" min-width="200" show-overflow-tooltip />
        <el-table-column prop="ts" label="提交时间" width="100" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.status === 'pending' ? 'warning' : row.status === 'approved' ? 'success' : 'danger'">
              {{ { pending: '待审批', approved: '已开通', rejected: '已驳回' }[row.status] }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="130" v-if="hasPending">
          <template #default="{ row }">
            <template v-if="row.status === 'pending'">
              <el-button link size="small" type="success" @click="openApprove(row)">通过</el-button>
              <el-button link size="small" type="danger" @click="rejectReq(row)">驳回</el-button>
            </template>
            <span v-else-if="row.handled_by" class="hby">{{ row.handled_by }}</span>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="!reqLoading && !reqs.length" class="empty">暂无开户申请</div>
    </div>

    <!-- 新建用户 -->
    <el-dialog v-model="showCreate" title="新建用户" width="440">
      <el-form label-width="76px">
        <el-form-item label="账号"><el-input v-model="form.username" placeholder="3-32 位字母/数字/下划线" /></el-form-item>
        <el-form-item label="姓名"><el-input v-model="form.display_name" maxlength="32" /></el-form-item>
        <el-form-item label="部门"><el-input v-model="form.dept" maxlength="32" /></el-form-item>
        <el-form-item label="角色">
          <el-select v-model="form.role" style="width:100%">
            <el-option-group label="业务角色">
              <el-option v-for="(l, k) in ROLES" :key="k" :value="k" :label="l" />
            </el-option-group>
            <el-option-group label="自定义角色" v-if="customRoles.length">
              <el-option v-for="r in customRoles" :key="r.key" :value="r.key" :label="r.label" />
            </el-option-group>
            <el-option-group label="管理角色（三员）">
              <el-option value="sec" label="安全保密管理员" />
              <el-option value="audit" label="审计员" />
              <el-option value="sys" label="系统管理员" />
            </el-option-group>
          </el-select>
        </el-form-item>
        <el-form-item label="初始密码"><el-input v-model="form.password" type="password" show-password placeholder="至少 8 位且含数字" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="createUser">创建</el-button>
      </template>
    </el-dialog>

    <!-- 开户审批（通过=建号） -->
    <el-dialog v-model="showApprove" :title="`通过申请 · ${apTarget?.display_name || ''}（${apTarget?.username || ''}）`" width="440">
      <el-form label-width="76px">
        <el-form-item label="角色">
          <el-select v-model="apForm.role" style="width:100%">
            <el-option value="user" label="业务账号 · 普通用户" />
            <el-option value="data" label="业务账号 · 数据管理员" />
            <el-option value="scene" label="业务账号 · 场景管理员" />
            <el-option v-for="r in customRoles" :key="r.key" :value="r.key" :label="r.label" />
          </el-select>
        </el-form-item>
        <el-form-item label="初始密码"><el-input v-model="apForm.password" type="password" show-password placeholder="至少 8 位且含数字" /></el-form-item>
      </el-form>
      <div class="fhint">通过即创建账号并写审计；请通过线下渠道将初始密码告知申请人。</div>
      <template #footer>
        <el-button @click="showApprove = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="approveReq">通过并开通</el-button>
      </template>
    </el-dialog>

    <!-- 重置密码 -->
    <el-dialog v-model="showReset" :title="`重置密码 · ${resetTarget?.display_name || ''}`" width="400">
      <el-form label-width="76px">
        <el-form-item label="新密码"><el-input v-model="resetPwd" type="password" show-password placeholder="至少 8 位且含数字" /></el-form-item>
      </el-form>
      <div class="fhint">重置后该用户全部旧会话即时失效（写审计）</div>
      <template #footer>
        <el-button @click="showReset = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="doReset">确认重置</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import store from '../store'

const ROLES = { user: '业务账号 · 普通用户', data: '业务账号 · 数据管理员', scene: '业务账号 · 场景管理员' }
const customRoles = ref([])
const tab = ref('users')
const rows = ref([]), loading = ref(false), saving = ref(false)
const reqs = ref([]), reqLoading = ref(false)
const dlg = ref(null), form = ref(blank()), resetTarget = ref(null), resetPwd = ref('')
const apTarget = ref(null), apForm = ref({ role: 'user', password: '' })
const me = computed(() => store.user?.username)
const showCreate = computed({ get: () => dlg.value === 'create', set: v => { if (!v) dlg.value = null } })
const showReset = computed({ get: () => !!resetTarget.value, set: v => { if (!v) resetTarget.value = null } })
const showApprove = computed({ get: () => !!apTarget.value, set: v => { if (!v) apTarget.value = null } })
const pendingReqs = computed(() => reqs.value.filter(r => r.status === 'pending').length)
const hasPending = computed(() => pendingReqs.value > 0)

function blank() { return { username: '', display_name: '', dept: '', role: 'user', password: '' } }

async function load() { loading.value = true; try { rows.value = await api('/api/admin/users') } finally { loading.value = false } }
async function loadReqs() { reqLoading.value = true; try { reqs.value = await api('/api/account-requests') } finally { reqLoading.value = false } }

async function toggle(row, v) {
  try {
    await api('/api/admin/users/patch', { method: 'POST', body: { username: row.username, active: v } })
    ElMessage.success(v ? '已启用' : '已停用（会话即吊销，写审计）')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function createUser() {
  const f = form.value
  if (!f.username || !f.display_name || !f.password) { ElMessage.warning('账号、姓名、初始密码必填'); return }
  saving.value = true
  try {
    await api('/api/admin/users', { method: 'POST', body: f })
    ElMessage.success(`已创建 ${f.username}（写审计）`)
    dlg.value = null
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

function openApprove(row) {
  apTarget.value = row
  apForm.value = { role: 'user', password: '' }
}

async function approveReq() {
  saving.value = true
  try {
    await api(`/api/account-requests/${apTarget.value.id}/verdict`, {
      method: 'POST',
      body: { approve: true, role: apForm.value.role, password: apForm.value.password }
    })
    ElMessage.success(`已开通 ${apTarget.value.username}（写审计）`)
    apTarget.value = null
    await loadReqs()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

async function rejectReq(row) {
  let note = ''
  try {
    const r = await ElMessageBox.prompt('驳回原因（留档，可留空）', '驳回申请', { confirmButtonText: '驳回', cancelButtonText: '取消' })
    note = r.value || ''
  } catch (e) { return }
  try {
    await api(`/api/account-requests/${row.id}/verdict`, { method: 'POST', body: { approve: false, note } })
    ElMessage.success('已驳回（写审计）')
    await loadReqs()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

function openReset(row) { resetTarget.value = row; resetPwd.value = '' }

async function doReset() {
  if (!resetPwd.value) { ElMessage.warning('请输入新密码'); return }
  saving.value = true
  try {
    const r = await api('/api/admin/users/reset_pwd', { method: 'POST', body: { username: resetTarget.value.username, new_password: resetPwd.value } })
    ElMessage.success(r.msg || '已重置')
    resetTarget.value = null
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

async function del(row) {
  try {
    await ElMessageBox.confirm(`确定删除账号「${row.display_name}（${row.username}）」？该操作不可恢复并写审计。`, '删除确认', { type: 'warning' })
  } catch (e) { return }
  try {
    await api(`/api/admin/users/${row.username}`, { method: 'DELETE' })
    ElMessage.success('已删除（写审计）')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

onMounted(() => {
  load(); loadReqs()
  // 自定义角色选项（保密管理员在「角色与权限」页维护）
  api('/api/roleperm/matrix').then(m => {
    customRoles.value = m.cols.filter(c => c.custom)
      .map(c => ({ key: c.key, label: c.label }))
  }).catch(() => { /* */ })
})
</script>
<style scoped>
.tabs { display: flex; gap: 22px; border-bottom: 1px solid var(--hh-border); margin-bottom: 16px; }
.tabs button { border: 0; background: none; padding: 8px 2px 10px; margin-bottom: -1px; font-size: 13.5px; font-weight: 500; color: var(--hh-text2); cursor: pointer; border-bottom: 2px solid transparent; }
.tabs button.on { color: var(--hh-primary); font-weight: 600; border-bottom-color: var(--hh-primary); }
.badge { display: inline-block; min-width: 16px; height: 16px; line-height: 16px; border-radius: 999px; background: #d92d20; color: #fff; font-size: 10px; padding: 0 4px; margin-left: 4px; }
.ph { font-size: 18px; font-weight: 600; margin-bottom: 16px; overflow: hidden; }
.sub { font-size: 12px; color: var(--hh-text3); font-weight: 400; margin-left: 10px; }
.fhint { font-size: 11.5px; color: var(--hh-text3); margin: 4px 0 0 76px; }
.empty { font-size: 12.5px; color: var(--hh-text3); text-align: center; padding: 30px 0; }
.hby { font-size: 11px; color: var(--hh-text3); }
</style>
