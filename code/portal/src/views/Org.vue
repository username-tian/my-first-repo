<template>
  <div>
    <h2 class="ph">组织与团队
      <span class="sub">建组/换归属人/解散仅保密管理员 · 组长可自行增减本组成员 · 授权即监督</span>
      <el-button type="primary" size="small" style="float:right" @click="openCreate">＋ 新建团队</el-button>
    </h2>

    <div class="teams">
      <div v-for="t in teams" :key="t.id" class="team">
        <div class="hd">
          <b>{{ t.name }}</b>
          <el-tag size="small" type="primary">{{ t.owner }}（组长）</el-tag>
          <span class="ops">
            <el-button link size="small" type="primary" @click="openEdit(t)">编辑</el-button>
            <el-button link size="small" type="danger" @click="delTeam(t)">解散</el-button>
          </span>
        </div>
        <div v-if="t.note" class="mt">{{ t.note }}</div>

        <div class="sec-t">成员（{{ t.members.length }}）</div>
        <div class="mem">
          <el-tag v-for="m in t.members" :key="m" size="small" type="info" closable @close="delMember(t, m)">{{ m }}</el-tag>
          <el-button link size="small" type="primary" @click="openMembers(t)">＋ 添加</el-button>
        </div>

        <div class="sec-t">知识库授权</div>
        <div class="mem">
          <el-tag v-for="g in t.grants" :key="g.kb_id" size="small" closable
                  :type="g.can_edit ? 'success' : 'info'" @close="delGrant(t, g)">
            {{ g.kb_name }}{{ g.can_edit ? ' · 可维护' : ' · 仅使用' }}
          </el-tag>
          <el-button link size="small" type="primary" @click="openGrant(t)">＋ 授权知识库</el-button>
        </div>
      </div>
    </div>
    <div v-if="!teams.length" class="empty">暂无团队，点右上角「新建团队」创建</div>

    <!-- 新建/编辑团队 -->
    <el-dialog v-model="dlg" :title="editing ? `编辑团队 · ${form.name}` : '新建团队'" width="440">
      <el-form label-width="72px">
        <el-form-item label="团队名称"><el-input v-model="form.name" maxlength="36" placeholder="2-36 字，如：第四组" /></el-form-item>
        <el-form-item label="归属人">
          <el-select v-model="form.owner" filterable style="width:100%">
            <el-option v-for="u in users" :key="u.username" :value="u.username"
                       :label="`${u.display_name}（${u.username}）`" :disabled="u.status !== 'active'" />
          </el-select>
          <div class="fhint">归属人即组长，可自行增减本组成员；换人只改此处，账号不动</div>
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
      <div class="fhint">授权即监督：保密管理员操作，写审计；已授权的库再授权等于调整维度。</div>
      <template #footer>
        <el-button @click="grantDlg = false">取消</el-button>
        <el-button type="primary" :disabled="!grantForm.kb_id" :loading="busy" @click="addGrant">授权</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'

const teams = ref([]), users = ref([]), kbs = ref([]), busy = ref(false)
const dlg = ref(false), editing = ref(null), form = ref({ name: '', owner: '', note: '' })
const memDlg = ref(false), memTeam = ref(null), memPick = ref([])
const grantDlg = ref(false), grantTeam = ref(null), grantForm = ref({ kb_id: null, can_edit: false })

async function load() {
  teams.value = await api('/api/org/teams')
  users.value = await api('/api/admin/users')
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
      ElMessage.success('已保存（写审计）')
    } else {
      await api('/api/org/teams', { method: 'POST', body: f })
      ElMessage.success(`团队「${f.name}」已创建（写审计）`)
    }
    dlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { busy.value = false }
}

async function delTeam(t) {
  try {
    await ElMessageBox.confirm(`解散团队「${t.name}」？成员与库授权一并回收；发布到该组的库转回私有。`, '解散确认', { type: 'warning' })
  } catch (e) { return }
  try {
    await api(`/api/org/teams/${t.id}`, { method: 'DELETE' })
    ElMessage.success('已解散（写审计）')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

function openMembers(t) { memTeam.value = t; memPick.value = []; memDlg.value = true }

async function addMembers() {
  busy.value = true
  try {
    const r = await api(`/api/org/teams/${memTeam.value.id}/members`, { method: 'POST', body: { usernames: memPick.value } })
    ElMessage.success(`已加入 ${r.added.length} 人（写审计）`)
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
    ElMessage.success('已授权（写审计）')
    grantDlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { busy.value = false }
}

async function delGrant(t, g) {
  try {
    await api(`/api/org/kb-grants?kb_id=${g.kb_id}&team_id=${t.id}`, { method: 'DELETE' })
    ElMessage.success('已收回授权（写审计）')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

onMounted(load)
</script>
<style scoped>
.ph { font-size: 18px; font-weight: 600; margin-bottom: 16px; overflow: hidden; }
.sub { font-size: 12px; color: var(--hh-text3); font-weight: 400; margin-left: 10px; }
.teams { display: grid; grid-template-columns: repeat(auto-fit, minmax(330px, 1fr)); gap: 14px; }
.team { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 14px 16px; }
.hd { display: flex; align-items: center; gap: 8px; font-size: 14px; }
.hd .ops { margin-left: auto; }
.mt { font-size: 12px; color: var(--hh-text3); margin: 4px 0 8px; }
.sec-t { font-size: 11.5px; color: var(--hh-text3); margin: 10px 0 6px; }
.mem { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.empty { font-size: 12.5px; color: var(--hh-text3); text-align: center; padding: 30px 0; }
.fhint { font-size: 11.5px; color: var(--hh-text3); margin-top: 4px; }
</style>
