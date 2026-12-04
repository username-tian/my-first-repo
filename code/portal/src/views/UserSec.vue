<template>
  <div>
    <div class="hh-tabs">
      <button :class="{ on: tab === 'users' }" @click="tab = 'users'">用户管理</button>
      <button :class="{ on: tab === 'apply' }" @click="tab = 'apply'">
        开户申请
        <span v-if="pendingReqs" class="badge">{{ pendingReqs }}</span>
      </button>
      <button :class="{ on: tab === 'policy' }" @click="tab = 'policy'; loadPolicy()">会话策略</button>
    </div>

    <!-- Tab 1：用户与账号 -->
    <div v-if="tab === 'users'">
      <h2 class="hh-page-head">用户管理
        <span class="hh-sub">启停/角色/建删/重置立即生效并写审计 · 不能操作自己 · 三员账号不由界面创建与变更（部署初始化设定）· 重置口令后对方下次登录须先设置新口令</span>
        <el-button type="primary" size="small" class="hh-ops" @click="dlg = 'create'; form = blank()">＋ 新建用户</el-button>
      </h2>
      <el-table :data="rows" v-loading="loading">
        <el-table-column prop="username" label="账号" width="100" />
        <el-table-column prop="display_name" label="姓名" width="100" />
        <el-table-column label="部门" width="110"><template #default="{ row }">{{ row.dept || '无部门' }}</template></el-table-column>
        <el-table-column prop="role_label" label="角色" min-width="170" />
        <el-table-column label="状态" width="130">
          <template #default="{ row }">
            <!-- reset / disabled_reset：重置过口令的账号，登录后须先设置新口令（启停不丢这个标记） -->
            <el-switch :model-value="row.status === 'active' || row.status === 'reset'"
                       :aria-label="`${row.username} 的启用状态`"
                       :disabled="row.username === me || isAdminRow(row)" @change="v => toggle(row, v)" />
            <span v-if="mustChange(row)" class="mc" title="口令被重置：该账号下次登录后须先设置新口令">待改密</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <!-- D93 三员互不侵犯：管理账号行操作禁用（后端同拦）——三员身份不由界面变更 -->
            <el-button link size="small" type="primary" :disabled="row.username === me || isAdminRow(row)"
                       :title="isAdminRow(row) ? '管理账号（三员）不由界面变更' : '重置后该账号下次登录须先设置新口令'" @click="openReset(row)">重置口令</el-button>
            <el-button link size="small" type="danger" :disabled="row.username === me || isAdminRow(row)"
                       :title="isAdminRow(row) ? '管理账号（三员）不由界面变更' : ''" @click="del(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- Tab 2：开户申请 -->
    <div v-else-if="tab === 'apply'">
      <h2 class="hh-page-head">开户申请
        <span class="hh-sub">登录页自助提交 · 审批开通即建号（仅业务岗位；sys/sec 请用「新建用户」直建）· 全程审计</span>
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
      <div v-if="!reqLoading && !reqs.length" class="hh-empty hh-empty--lg">暂无开户申请</div>
    </div>

    <!-- Tab 3：会话与账号策略（D47b） -->
    <div v-else-if="tab === 'policy'">
      <h2 class="hh-page-head">会话与账号策略
        <span class="hh-sub">保密管理员配置 · 变更写审计 · 立即生效</span>
      </h2>
      <div class="panel policy">
        <el-form label-width="150px">
          <el-form-item label="并发登录会话上限">
            <el-input-number v-model="policy.max_sessions" :min="1" :max="10" />
            <span class="phint">同一账号同时在线的登录会话数；超出时新登录挤掉最旧会话</span>
          </el-form-item>
          <el-form-item label="不活跃自动停用">
            <el-select v-model="policy.inactive_days" style="width:130px">
              <el-option :value="0" label="关闭" />
              <el-option :value="30" label="连续 30 天" />
              <el-option :value="60" label="连续 60 天" />
              <el-option :value="90" label="连续 90 天" />
              <el-option :value="180" label="连续 180 天" />
            </el-select>
            <span class="phint">按「最近使用」（登录或任意操作）计；停用后保密管理员在此页可恢复</span>
          </el-form-item>
        </el-form>
        <div class="pfoot">
          <span class="pstat">当前全站活跃会话 <b>{{ policy.active_sessions ?? '—' }}</b> 个</span>
          <el-button type="primary" :loading="policySaving" @click="savePolicy">保存策略</el-button>
        </div>
      </div>
    </div>

    <!-- 新建用户 -->
    <el-dialog v-model="showCreate" title="新建用户" width="440">
      <el-form label-width="76px">
        <el-form-item label="账号"><el-input v-model="form.username" placeholder="3-32 位字母/数字/下划线" /></el-form-item>
        <el-form-item label="姓名"><el-input v-model="form.display_name" maxlength="32" /></el-form-item>
        <el-form-item label="部门"><el-input v-model="form.dept" maxlength="32" /></el-form-item>
        <el-form-item label="角色">
          <!-- D93：管理角色（三员）不进建号下拉——三员账号由部署初始化设定，
               界面不可创建/提任（后端 /admin/users 同拦） -->
          <el-select v-model="form.role" style="width:100%">
            <el-option-group label="业务角色">
              <el-option v-for="(l, k) in ROLES" :key="k" :value="k" :label="l" />
            </el-option-group>
            <el-option-group label="自定义角色" v-if="customRoles.length">
              <el-option v-for="r in customRoles" :key="r.key" :value="r.key" :label="r.label" />
            </el-option-group>
          </el-select>
        </el-form-item>
        <el-form-item label="初始密码"><el-input v-model="form.password" type="password" show-password placeholder="至少 8 位且含数字" /></el-form-item>
      </el-form>
      <div class="hh-hint">初始口令只用于首次登录：对方下次登录须先设置新口令，改完才能使用平台。</div>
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
      <div class="hh-hint">通过即创建账号并写审计；请通过线下渠道将初始密码告知申请人。初始口令只用于首次登录：对方下次登录须先设置新口令，改完才能使用平台。</div>
      <template #footer>
        <el-button @click="showApprove = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="approveReq">通过并开通</el-button>
      </template>
    </el-dialog>

    <!-- 重置口令：重置后对方拿这里设的口令登录，只能先改成自己的口令，改完才能使用业务功能 -->
    <el-dialog v-model="showReset" :title="`重置口令 · ${resetTarget?.display_name || ''}`" width="420">
      <el-form label-width="76px">
        <el-form-item label="临时口令"><el-input v-model="resetPwd" type="password" show-password placeholder="至少 8 位且含数字" /></el-form-item>
      </el-form>
      <div class="hh-hint">重置后该用户全部旧会话即时失效；对方用这个口令登录后，必须先设置自己的新口令</div>
      <template #footer>
        <el-button @click="showReset = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="doReset">确认重置</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
/** 用户与安全（保密管理员）：用户启停/角色/重置口令/删除、开户申请审批（通过即建号）、
 *  会话与账号策略（D57 并发会话上限 + 不活跃停用）。操作立即生效并写审计，不能操作自己。
 *  重置过的账号在这里显示为「待改密」：对方下次登录只能先设置新口令（后端 status=reset）。 */
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { confirmDanger } from '../ui'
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
/** D93 三员互不侵犯：管理账号（sec/audit/sys）行操作禁用——三员身份不由界面变更 */
const isAdminRow = (row) => ['sec', 'audit', 'sys'].includes(row.role)
/** 待改密：口令被重置过（reset=在用 / disabled_reset=已停用），登录后须先设置新口令 */
const mustChange = (row) => row.status === 'reset' || row.status === 'disabled_reset'
const showCreate = computed({ get: () => dlg.value === 'create', set: v => { if (!v) dlg.value = null } })
const showReset = computed({ get: () => !!resetTarget.value, set: v => { if (!v) resetTarget.value = null } })
const showApprove = computed({ get: () => !!apTarget.value, set: v => { if (!v) apTarget.value = null } })
const pendingReqs = computed(() => reqs.value.filter(r => r.status === 'pending').length)
const hasPending = computed(() => pendingReqs.value > 0)

function blank() { return { username: '', display_name: '', dept: '', role: 'user', password: '' } }

/* 会话与账号策略（D47b）：并发上限 + 不活跃停用，保密管理员可调 */
const policy = ref({ max_sessions: 3, inactive_days: 0, active_sessions: null })
const policySaving = ref(false)
async function loadPolicy() {
  try { policy.value = await api('/api/session/policy') } catch (e) { ElMessage.error(String(e.message || e)) }
}
async function savePolicy() {
  policySaving.value = true
  try {
    const r = await api('/api/session/policy', { method: 'POST',
      body: { max_sessions: policy.value.max_sessions, inactive_days: policy.value.inactive_days } })
    ElMessage.success('会话策略已保存，立即生效')
    policy.value = { ...policy.value, max_sessions: r.max_sessions, inactive_days: r.inactive_days }
    await loadPolicy()
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { policySaving.value = false }
}

async function load() { loading.value = true; try { rows.value = await api('/api/admin/users') } finally { loading.value = false } }
async function loadReqs() { reqLoading.value = true; try { reqs.value = await api('/api/account-requests') } finally { reqLoading.value = false } }

async function toggle(row, v) {
  try {
    const r = await api('/api/admin/users/patch', { method: 'POST', body: { username: row.username, active: v } })
    // 启用一个「待改密」的账号，后端仍回 reset：如实告知它还不能正常使用
    ElMessage.success(r.status === 'reset' ? '已启用：该账号下次登录后须先设置新口令' : (v ? '已启用' : '已停用'))
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function createUser() {
  const f = form.value
  if (!f.username || !f.display_name || !f.password) { ElMessage.warning('账号、姓名、初始密码必填'); return }
  saving.value = true
  try {
    const r = await api('/api/admin/users', { method: 'POST', body: f })
    ElMessage.success(r.msg || `已创建 ${f.username}`)   // 后端 msg 写明「对方下次登录须先设置新口令」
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
    const r = await api(`/api/account-requests/${apTarget.value.id}/verdict`, {
      method: 'POST',
      body: { approve: true, role: apForm.value.role, password: apForm.value.password }
    })
    ElMessage.success(r.msg || `已开通 ${apTarget.value.username}`)   // 后端 msg 写明「下次登录须先设置新口令」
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
    ElMessage.success('已驳回')
    await loadReqs()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

function openReset(row) { resetTarget.value = row; resetPwd.value = '' }

async function doReset() {
  if (!resetPwd.value) { ElMessage.warning('请输入临时口令'); return }
  saving.value = true
  try {
    const r = await api('/api/admin/users/reset_pwd', { method: 'POST', body: { username: resetTarget.value.username, new_password: resetPwd.value } })
    ElMessage.success(r.msg || '已重置')
    resetPwd.value = ''
    resetTarget.value = null
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

async function del(row) {
  try {
    // 回收范围如实告知：后端删号会连带回收名下全部数据（admin.user_delete）
    if (!(await confirmDanger(`确定删除账号「${row.display_name}（${row.username}）」？其名下的知识库与文档、会话、定时任务、记忆、任务与生成产物、代码工坊文件将一并永久删除，不能恢复。`, '删除确认', '删除'))) return
  } catch (e) { return }
  try {
    await api(`/api/admin/users/${row.username}`, { method: 'DELETE' })
    ElMessage.success('已删除')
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
.badge { display: inline-block; min-width: 16px; height: 16px; line-height: 16px; border-radius: 999px; background: #d92d20; color: #fff; font-size: 10px; padding: 0 4px; margin-left: 4px; }
.hh-hint { margin-left: 76px; }   /* 弹窗内与 76px 标签宽对齐 */
.hby { font-size: 11px; color: var(--hh-text3); }
.mc { margin-left: 8px; padding: 1px 7px; border-radius: 999px; background: rgba(var(--hh-primary-rgb), .09); color: var(--hh-primary); font-size: 11px; white-space: nowrap; }
.panel.policy { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 9px; padding: 20px 22px 14px; max-width: 720px; }
.phint { font-size: 11.5px; color: var(--hh-text3); margin-left: 12px; }
.pfoot { display: flex; align-items: center; justify-content: space-between; border-top: 1px solid var(--hh-border); padding-top: 12px; margin-top: 4px; }
.pstat { font-size: 12px; color: var(--hh-text2); }
.pstat b { color: var(--hh-ink); }
</style>
