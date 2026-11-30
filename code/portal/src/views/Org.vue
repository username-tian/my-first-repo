<template>
  <div>
    <h2 class="hh-page-head">组织与团队
      <span class="hh-sub">{{ isSec ? '建组/换归属人/解散仅保密管理员 · 组长可自行增减本组成员 · 授权即监督' : '团队总览 · 建组请提交申请，由保密管理员审批后生效' }}</span>
      <el-button v-if="isSec" type="primary" size="small" class="hh-ops" @click="openCreate">＋ 新建团队</el-button>
      <el-button v-else type="primary" size="small" class="hh-ops" @click="openApply">申请建组</el-button>
    </h2>

    <div class="teams">
      <div v-for="t in teams" :key="t.id" class="hh-card team">
        <div class="hd">
          <b>{{ t.name }}</b>
          <el-tag size="small" type="primary">{{ t.owner }}（组长）</el-tag>
          <span v-if="isSec" class="ops">
            <el-button link size="small" type="primary" @click="openEdit(t)">编辑</el-button>
            <el-button link size="small" type="danger" @click="delTeam(t)">解散</el-button>
          </span>
        </div>
        <div v-if="t.note" class="mt">{{ t.note }}</div>

        <div class="sec-t">成员（{{ t.members.length }}）</div>
        <div class="mem">
          <el-tag v-for="m in t.members" :key="m" size="small" type="info" :closable="isSec" @close="delMember(t, m)">{{ m }}</el-tag>
          <el-button v-if="isSec" link size="small" type="primary" @click="openMembers(t)">＋ 添加</el-button>
        </div>

        <div class="sec-t">知识库授权</div>
        <div class="mem">
          <el-tag v-for="g in t.grants" :key="g.kb_id" size="small" closable
                  :type="g.can_edit ? 'success' : 'info'" @close="delGrant(t, g)">
            {{ g.kb_name }}{{ g.can_edit ? ' · 可维护' : ' · 仅使用' }}
          </el-tag>
          <el-button v-if="isSec" link size="small" type="primary" @click="openGrant(t)">＋ 授权知识库</el-button>
        </div>
      </div>
    </div>
    <div v-if="!teams.length" class="hh-empty hh-empty--lg">暂无团队，点右上角「新建团队」创建</div>

    <!-- 新建/编辑团队 -->
    <el-dialog v-model="dlg" :title="editing ? `编辑团队 · ${form.name}` : '新建团队'" width="440">
      <el-form label-width="72px">
        <el-form-item label="团队名称"><el-input v-model="form.name" maxlength="36" placeholder="2-36 字，如：第四组" /></el-form-item>
        <el-form-item label="归属人">
          <el-select v-model="form.owner" filterable style="width:100%">
            <el-option v-for="u in users" :key="u.username" :value="u.username"
                       :label="`${u.display_name}（${u.username}）`" :disabled="u.status !== 'active'" />
          </el-select>
          <div class="hh-hint">归属人即组长，可自行增减本组成员；换人只改此处，账号不动</div>
        </el-form-item>
        <el-form-item label="描述"><el-input v-model="form.note" maxlength="128" placeholder="本组负责什么（选填）" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dlg = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="save">保存</el-button>
      </template>
    </el-dialog>

    <!-- 成员管理 -->
    <el-dialog v-model="memDlg" :title="`添加成员 · ${memTeam?.name || ''}`" width="440">
      <el-select v-model="memPick" multiple filterable style="width:100%" placeholder="选择要加入的成员（可多选）">
        <el-option v-for="u in users.filter(u => u.status === 'active' && !memTeam?.members.includes(u.username))"
                   :key="u.username" :value="u.username" :label="`${u.display_name}（${u.username}）`" />
      </el-select>
      <template #footer>
        <el-button @click="memDlg = false">取消</el-button>
        <el-button type="primary" :disabled="!memPick.length" :loading="busy" @click="addMembers">加入</el-button>
      </template>
    </el-dialog>

    <!-- 知识库授权 -->
    <el-dialog v-model="grantDlg" :title="`授权知识库 · ${grantTeam?.name || ''}`" width="440">
      <el-form label-width="72px">
        <el-form-item label="知识库">
          <el-select v-model="grantForm.kb_id" filterable style="width:100%">
            <el-option v-for="k in kbs" :key="k.id" :value="k.id" :label="k.name" />
          </el-select>
        </el-form-item>
        <el-form-item label="授权维度">
          <el-radio-group v-model="grantForm.can_edit">
            <el-radio-button :value="false">使用（检索/引用）</el-radio-button>
            <el-radio-button :value="true">编辑（可维护内容）</el-radio-button>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <div class="hh-hint">已经授权过的知识库，可以在这里调整授权范围。</div>
      <template #footer>
        <el-button @click="grantDlg = false">取消</el-button>
        <el-button type="primary" :disabled="!grantForm.kb_id" :loading="busy" @click="addGrant">授权</el-button>
      </template>
    </el-dialog>

    <!-- F8（D97）申请建组（业务用户）：提交后走审批中心，sec 一键通过即建组 -->
    <el-dialog v-model="applyDlg" title="申请建组" width="440">
      <el-form label-width="84px">
        <el-form-item label="团队名称"><el-input v-model="applyForm.name" maxlength="36" placeholder="2-36 字，如：第四组" /></el-form-item>
        <el-form-item label="拟任组长">
          <el-input v-model="applyForm.leader" placeholder="组长用户名（须为在职账号）" />
          <div class="hh-hint">组长即归属人，可自行增减本组成员；建组由保密管理员审批</div>
        </el-form-item>
        <el-form-item label="事由"><el-input v-model="applyForm.note" maxlength="120" placeholder="本组负责什么（选填）" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="applyDlg = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitApply">提交申请</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
/** 组织与团队：保密管理员建组 / 换归属人（组长）/ 解散 / 授权知识库；
 *  组长日常增减成员在「好友」页完成（D53），本页只做组级治理。 */
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { confirmDanger } from '../ui'
import { api } from '../api'
import store from '../store'

/** F8（D97）：业务用户看只读总览 + 申请建组；治理操作（建组/解散/授权）仍 sec 专属 */
const isSec = computed(() => store.user?.role === 'sec')
const applyDlg = ref(false), applyForm = ref({ name: '', leader: '', note: '' })

function openApply() {
  applyForm.value = { name: '', leader: '', note: '' }
  applyDlg.value = true
}

async function submitApply() {
  const f = applyForm.value
  if (!f.name.trim() || !f.leader.trim()) return ElMessage.warning('团队名称与拟任组长必填')
  busy.value = true
  try {
    const r = await api('/api/org/team-apply', { method: 'POST',
      body: { name: f.name.trim(), leader: f.leader.trim(), note: f.note.trim() } })
    ElMessage.success(r.msg || '申请已提交')
    applyDlg.value = false
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { busy.value = false }
}

const teams = ref([]), users = ref([]), kbs = ref([]), busy = ref(false)
const dlg = ref(false), editing = ref(null), form = ref({ name: '', owner: '', note: '' })
const memDlg = ref(false), memTeam = ref(null), memPick = ref([])
const grantDlg = ref(false), grantTeam = ref(null), grantForm = ref({ kb_id: null, can_edit: false })

async function load() {
  teams.value = await api('/api/org/teams')
  if (isSec.value) users.value = await api('/api/admin/users')   // 业务视角不拉管理面用户表
}

function openCreate() {
  editing.value = null
  form.value = { name: '', owner: '', note: '' }
  dlg.value = true
}

function openEdit(t) {
  editing.value = t
  form.value = { name: t.name, owner: t.owner, note: t.note || '' }
  dlg.value = true
}

async function save() {
  const f = form.value
  if (!f.name.trim() || !f.owner) return ElMessage.warning('团队名称与归属人必填')
  busy.value = true
  try {
    if (editing.value) {
      await api(`/api/org/teams/${editing.value.id}`, { method: 'PUT', body: f })
      ElMessage.success('已保存')
    } else {
      await api('/api/org/teams', { method: 'POST', body: f })
      ElMessage.success(`团队「${f.name}」已创建`)
    }
    dlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { busy.value = false }
}

async function delTeam(t) {
  if (!(await confirmDanger(`解散团队「${t.name}」？成员与库授权一并回收；发布到该组的库转回私有。`, '解散确认', '解散'))) return
  try {
    await api(`/api/org/teams/${t.id}`, { method: 'DELETE' })
    ElMessage.success('已解散')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

function openMembers(t) { memTeam.value = t; memPick.value = []; memDlg.value = true }

async function addMembers() {
  busy.value = true
  try {
    const r = await api(`/api/org/teams/${memTeam.value.id}/members`, { method: 'POST', body: { usernames: memPick.value } })
    ElMessage.success(`已加入 ${r.added.length} 人`)
    memDlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { busy.value = false }
}

async function delMember(t, m) {
  try {
    await api(`/api/org/teams/${t.id}/members/${m}`, { method: 'DELETE' })
    ElMessage.success(`已移除 ${m}`)
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function openGrant(t) {
  grantTeam.value = t
  grantForm.value = { kb_id: null, can_edit: false }
  // sec 可见全部库；普通全局/部门库直接列（管理面用 sec 账号请求）
  kbs.value = await api('/api/kb/spaces')
  grantDlg.value = true
}

async function addGrant() {
  busy.value = true
  try {
    await api('/api/org/kb-grants', { method: 'POST', body: { kb_id: grantForm.value.kb_id, team_id: grantTeam.value.id, can_edit: grantForm.value.can_edit } })
    ElMessage.success('已授权')
    grantDlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { busy.value = false }
}

async function delGrant(t, g) {
  try {
    await api(`/api/org/kb-grants?kb_id=${g.kb_id}&team_id=${t.id}`, { method: 'DELETE' })
    ElMessage.success('已收回授权')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

onMounted(load)
</script>
<style scoped>
.teams { display: grid; grid-template-columns: repeat(auto-fit, minmax(330px, 1fr)); gap: 14px; }
.hd { display: flex; align-items: center; gap: 8px; font-size: 14px; }
.hd .ops { margin-left: auto; }
.mt { font-size: 12px; color: var(--hh-text3); margin: 4px 0 8px; }
.sec-t { font-size: 11.5px; color: var(--hh-text3); margin: 10px 0 6px; }
.mem { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
</style>
