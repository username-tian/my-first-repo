<template>
  <div>
    <h2 class="ph">
      助手与技能
      <span class="sub">自建 → 好友共享（只读使用）→ 组织双审发布 · 与知识库同构</span>
      <el-button type="primary" size="small" style="float:right" @click="openCreate">＋ 新建{{ KIND_CN[tab] }}</el-button>
    </h2>

    <div class="tabs">
      <button :class="{ on: tab === 'assistant' }" @click="switchTab('assistant')">专家助手</button>
      <button :class="{ on: tab === 'skill' }" @click="switchTab('skill')">技能</button>
    </div>

    <!-- 内置 -->
    <h3 class="sec">内置 · 全员可用</h3>
    <div class="grid">
      <div v-if="tab === 'assistant'" v-for="(v, k) in SCENES" :key="k" class="card builtin">
        <div class="nm">{{ v.label }}<el-tag size="small" type="info" effect="plain">内置</el-tag></div>
        <div class="d">专业场景问答</div>
        <div class="ops"><el-button size="small" type="primary" plain @click="$router.push('/chat?assistant=' + k)">去对话</el-button></div>
      </div>
      <div v-else v-for="s in builtinSkills" :key="s.key" class="card builtin">
        <div class="nm">{{ s.name }}<el-tag size="small" type="info" effect="plain">内置</el-tag></div>
        <div class="d">{{ s.desc }}</div>
        <div class="ops"><el-button size="small" type="primary" plain @click="$router.push('/chat?skill=' + encodeURIComponent(s.key))">去对话</el-button></div>
      </div>
    </div>

    <!-- 自建 / 共享 / 已发布 -->
    <h3 class="sec">自建与共享</h3>
    <div class="grid">
      <div v-for="a in customs" :key="a.id" class="card">
        <div class="nm">
          {{ a.name }}
          <el-tag v-if="a.mine" size="small" type="primary">我的</el-tag>
          <el-tag v-else-if="a.shared_to_me" size="small" type="warning">共享</el-tag>
          <el-tag v-if="a.mine" size="small" :type="PUB_ST[a.pub_status]?.t || 'info'">{{ PUB_ST[a.pub_status]?.l || a.pub_status }}</el-tag>
        </div>
        <div class="d">{{ a.desc || '（无描述）' }}</div>
        <div v-if="a.chips?.length" class="chipsrow">
          <span v-for="c in a.chips" :key="c" class="chip">{{ c }}</span>
        </div>
        <div class="ops">
          <el-button size="small" type="primary" plain @click="useAgent(a)">使用</el-button>
          <template v-if="a.mine">
            <el-button link size="small" type="primary" @click="openShare(a)">共享</el-button>
            <el-button v-if="a.pub_status !== 'published'" link size="small" type="primary" @click="openPublish(a)">发布</el-button>
            <el-button link size="small" @click="openEdit(a)">编辑</el-button>
            <el-button link size="small" type="danger" @click="del(a)">删除</el-button>
          </template>
          <span v-else-if="a.shared_to_me" class="ronly">好友共享 · 只读使用</span>
          <span v-else class="ronly">组织发布</span>
        </div>
      </div>
      <div v-if="!customs.length" class="empty">还没有{{ KIND_CN[tab] }}——右上角「＋ 新建{{ KIND_CN[tab] }}」，或等好友共享给您</div>
    </div>

    <!-- 新建/编辑 -->
    <el-dialog v-model="dlg" :title="editing ? `编辑${KIND_CN[tab]}` : `新建${KIND_CN[tab]}`" width="560">
      <el-form label-width="86px">
        <el-form-item label="AI 起草">
          <div class="aidraft">
            <el-input v-model="draftNeed" placeholder="一句话说想要什么，如：把周报素材整理成周报" maxlength="200"
                      @keyup.enter="aiDraft" />
            <el-button :loading="drafting" :disabled="draftNeed.trim().length < 4" @click="aiDraft">AI 起草</el-button>
            <el-button :loading="importing" title="导入 SKILL.md 技能包（zip，含 YAML 头与正文提示词）" @click="zipEl?.click()">导入技能包</el-button>
            <input ref="zipEl" type="file" accept=".zip" style="display:none" @change="doImportSkill" />
          </div>
          <div v-if="draftErr" class="fhint derr">{{ draftErr }}</div>
        </el-form-item>
        <el-form-item label="名称"><el-input v-model="form.name" maxlength="32" placeholder="如：试验调度助手" /></el-form-item>
        <el-form-item label="描述"><el-input v-model="form.desc" maxlength="120" placeholder="一句话说明用途（选择器里可见）" /></el-form-item>
        <el-form-item label="提示词">
          <el-input v-model="form.prompt" type="textarea" :rows="6" maxlength="4000" show-word-limit
                    :placeholder="tab === 'assistant' ? '人格设定，如：你是试验调度助手，回答试验计划与进度问题…' : '技能指令，如：你是会议纪要助手，提取议定事项、责任人与时限…'" />
          <div class="fhint">10-4000 字；对话发送时作为系统提示词前置，仅对您和被共享/发布对象生效</div>
        </el-form-item>
        <el-form-item v-if="tab === 'assistant'" label="建议问题">
          <el-input v-model="form.chipsText" type="textarea" :rows="2" placeholder="每行一条，最多 5 条（对话页快捷提问）" />
        </el-form-item>
        <el-form-item v-if="tab === 'assistant'" label="绑定模型">
          <el-select v-model="form.model" style="width:100%">
            <el-option value="" label="不绑定（用户在对话页自选）" />
            <el-option v-for="m in chatModels" :key="m" :value="m" :label="m" />
          </el-select>
          <div class="fhint">绑定后用本助手提问即固定走该模型（DAP：应用参数已配好，点开直接用）</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dlg = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">{{ editing ? '保存' : '创建' }}</el-button>
      </template>
    </el-dialog>

    <!-- 共享 -->
    <el-dialog v-model="shareDlg" :title="`共享「${target?.name || ''}」`" width="480">
      <div v-if="!friends.length" class="fhint" style="margin-bottom:10px">
        还没有好友——先到 <router-link to="/friends">好友</router-link> 页添加。
      </div>
      <div class="fhint" style="margin-bottom:10px">只读共享：好友可在对话中使用，不能编辑或再共享。</div>
      <div class="shrlist">
        <div v-for="sh in shares" :key="sh.to_user" class="shr">
          <span>{{ sh.to_user }}</span><span class="t">{{ sh.ts }}</span>
          <el-button link size="small" type="danger" @click="unshare(sh)">撤销</el-button>
        </div>
        <div v-if="!shares.length" class="fhint">当前未共享给任何人</div>
      </div>
      <el-divider />
      <el-select v-model="shareTarget" filterable placeholder="选择好友" style="width:100%">
        <el-option v-for="f in friendOpts" :key="f.username" :value="f.username"
                   :label="`${f.display_name}（${f.username}）`" />
      </el-select>
      <template #footer>
        <el-button @click="shareDlg = false">关闭</el-button>
        <el-button type="primary" :disabled="!shareTarget" @click="doShare">共享给对方</el-button>
      </template>
    </el-dialog>

    <!-- 发布（双审） -->
    <el-dialog v-model="pubDlg" :title="`发布「${target?.name || ''}」`" width="480">
      <el-alert type="info" :closable="false" style="margin-bottom:12px"
        title="双审发布：组织内需 组长内容审 + 安全保密管理员保密审；全局公开仅保密审。" />
      <el-radio-group v-model="pubForm.target" style="margin-bottom:12px">
        <el-radio-button value="org">发布到组织</el-radio-button>
        <el-radio-button value="global">全局公开</el-radio-button>
      </el-radio-group>
      <el-select v-if="pubForm.target === 'org'" v-model="pubForm.org_id" placeholder="选择您所在的组织" style="width:100%">
        <el-option v-for="t in myTeams" :key="t.id" :value="t.id" :label="`${t.name}（组长 ${t.owner}）`" />
      </el-select>
      <div v-else class="fhint">发布后全员可在对话中使用。</div>
      <template #footer>
        <el-button @click="pubDlg = false">取消</el-button>
        <el-button type="primary" :disabled="pubForm.target === 'org' && !pubForm.org_id" @click="doPublish">提交双审</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRouter } from 'vue-router'
import { api, fetchT, getToken } from '../api'
import store from '../store'

const router = useRouter()
const KIND_CN = { assistant: '助手', skill: '技能' }
const PUB_ST = {
  private: { l: '私有', t: 'info' },
  pending_leader: { l: '待组长审', t: 'warning' },
  pending_sec: { l: '待保密审', t: 'warning' },
  published: { l: '已发布', t: 'success' },
  rejected: { l: '已驳回', t: 'danger' }
}
// 内置专家场景（与 Chat.vue 一致）
const SCENES = {
  qa: { label: '通用问答' }, gw: { label: '公文写作' }, data: { label: '数据问答' },
  expert_zhidu: { label: '制度检索助手' }, expert_gongwen: { label: '公文校核助手' }, expert_guzhang: { label: '故障诊断助手' }
}

const tab = ref('assistant')
const customs = ref([]), builtinSkills = ref([])
const dlg = ref(false), saving = ref(false), editing = ref(null)
const form = ref({ name: '', desc: '', prompt: '', chipsText: '', model: '' })
const draftNeed = ref(''), drafting = ref(false), draftErr = ref('')
const zipEl = ref(), importing = ref(false)

/** 导入 SKILL.md 技能包（D39，gap#8）：解析 zip 内 SKILL.md → 回填表单，用户确认后再创建（发布仍走双审） */
async function doImportSkill(e) {
  const f = e.target.files?.[0]
  e.target.value = ''
  if (!f) return
  importing.value = true; draftErr.value = ''
  try {
    const fd = new FormData()
    fd.append('file', f)
    const r = await fetchT('/api/agents/import', {
      method: 'POST', headers: { Authorization: 'Bearer ' + getToken() }, body: fd
    })
    const j = await r.json()
    if (!r.ok) throw new Error(j.detail || '导入失败')
    form.value.name = j.name
    form.value.desc = j.desc
    form.value.prompt = j.prompt
    ElMessage.success(`已导入 ${j.name}（${j.files} 个 md），请检查后创建`)
  } catch (err) { draftErr.value = String(err.message || err) }
  finally { importing.value = false }
}

/** AI 起草（D38）：一句话需求 → 自动回填名称/描述/提示词，用户改完再创建（发布仍走审批） */
async function aiDraft() {
  if (draftNeed.value.trim().length < 4 || drafting.value) return
  drafting.value = true; draftErr.value = ''
  try {
    const r = await api('/api/agents/draft', { method: 'POST', body: { desc: draftNeed.value.trim() } })
    if (!r.live) throw new Error(r.error || 'AI 暂不可用')
    if (r.name) form.value.name = r.name
    if (r.desc) form.value.desc = r.desc
    form.value.prompt = r.prompt
    ElMessage.success('草稿已生成，请检查并按需修改')
  } catch (e) { draftErr.value = String(e.message || e) }
  finally { drafting.value = false }
}
const chatModels = ref([])
const shareDlg = ref(false), target = ref(null), shares = ref([]), shareTarget = ref(''), friends = ref([])
const pubDlg = ref(false), pubForm = ref({ target: 'org', org_id: null }), teams = ref([])
const user = computed(() => store.user)
const friendOpts = computed(() => {
  const shared = new Set(shares.value.map(s => s.to_user))
  return friends.value.filter(f => !shared.has(f.username))
})
const myTeams = computed(() => teams.value.filter(t => t.members.includes(user.value?.username) || t.owner === user.value?.username))

function switchTab(k) { tab.value = k; load() }

async function load() {
  customs.value = await api('/api/agents?kind=' + tab.value)
}

async function loadBuiltin() {
  try {
    const all = await api('/api/skills')
    builtinSkills.value = all.filter(s => s.builtin)
  } catch (e) { /* */ }
}

function openCreate() {
  editing.value = null
  form.value = { name: '', desc: '', prompt: '', chipsText: '', model: '' }
  api('/api/llm/models').then(r => { chatModels.value = r.models || [] }).catch(() => {})
  dlg.value = true
}

function openEdit(a) {
  editing.value = a
  // 提示词不随列表下发（防拖库），编辑时需重新填写
  form.value = { name: a.name, desc: a.desc || '', prompt: '', chipsText: (a.chips || []).join('\n'), model: a.model || '' }
  api('/api/llm/models').then(r => { chatModels.value = r.models || [] }).catch(() => {})
  ElMessage.info('列表不回显提示词原文（防泄露）；编辑请重新填写提示词（10-4000 字）')
  dlg.value = true
}

function parseChips() {
  return form.value.chipsText.split('\n').map(s => s.trim()).filter(Boolean).slice(0, 5)
}

async function submit() {
  const f = form.value
  if (!f.name.trim() || f.prompt.trim().length < 10) { ElMessage.warning('名称必填，提示词至少 10 字'); return }
  saving.value = true
  try {
    if (editing.value) {
      const r = await api(`/api/agents/${editing.value.id}/update`, {
        method: 'POST',
        body: { name: f.name.trim(), desc: f.desc.trim(), prompt: f.prompt.trim(),
                chips: tab.value === 'assistant' ? parseChips() : [],
                model: tab.value === 'assistant' ? (f.model || '') : '' }
      })
      ElMessage.success(r.unpublished ? '已保存；因修改已发布内容，自动转为私有，重新发布需再走双审（写审计）' : '已保存（写审计）')
    } else {
      await api('/api/agents', {
        method: 'POST',
        body: { kind: tab.value, name: f.name.trim(), desc: f.desc.trim(),
                prompt: f.prompt.trim(), chips: tab.value === 'assistant' ? parseChips() : [],
                model: tab.value === 'assistant' ? (f.model || '') : '' }
      })
      ElMessage.success(`已创建「${f.name.trim()}」，可在对话中选择使用`)
    }
    dlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

function useAgent(a) {
  if (a.kind === 'assistant') router.push('/chat?assistant=' + encodeURIComponent('agent:' + a.id))
  else router.push('/chat?skill=' + encodeURIComponent('db:' + a.id))
}

async function openShare(a) {
  target.value = a; shareTarget.value = ''
  shares.value = await api(`/api/agents/${a.id}/shares`)
  try { friends.value = (await api('/api/friends')).friends } catch (e) { friends.value = [] }
  shareDlg.value = true
}

async function doShare() {
  try {
    await api(`/api/agents/${target.value.id}/share`, { method: 'POST', body: { username: shareTarget.value } })
    ElMessage.success(`已共享给 ${shareTarget.value}（只读使用）`)
    shares.value = await api(`/api/agents/${target.value.id}/shares`)
    shareTarget.value = ''
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function unshare(sh) {
  try {
    await api(`/api/agents/${target.value.id}/share/${sh.to_user}`, { method: 'DELETE' })
    ElMessage.success(`已撤销对 ${sh.to_user} 的共享`)
    shares.value = await api(`/api/agents/${target.value.id}/shares`)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function openPublish(a) {
  target.value = a
  pubForm.value = { target: 'org', org_id: null }
  try { teams.value = await api('/api/org/teams') } catch (e) { teams.value = [] }
  if (!myTeams.value.length) pubForm.value.target = 'global'
  pubDlg.value = true
}

async function doPublish() {
  try {
    const r = await api(`/api/agents/${target.value.id}/publish`, {
      method: 'POST', body: { target: pubForm.value.target, org_id: pubForm.value.org_id || 0 }
    })
    ElMessage.success(r.status === 'pending_sec' ? '已提交保密审' : '已提交双审：组长内容审 → 保密审')
    pubDlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function del(a) {
  try {
    await ElMessageBox.confirm(`删除「${a.name}」？共享授权同时撤销，不可恢复。`, '删除确认', { type: 'warning' })
  } catch (e) { return }
  try {
    await api('/api/agents/' + a.id, { method: 'DELETE' })
    ElMessage.success('已删除（写审计）')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

onMounted(() => { load(); loadBuiltin() })
</script>
<style scoped>
.ph { font-size: 18px; font-weight: 600; margin-bottom: 16px; overflow: hidden; }
.sub { font-size: 12px; color: var(--hh-text3); font-weight: 400; margin-left: 10px; }
.tabs { display: flex; gap: 22px; border-bottom: 1px solid var(--hh-border); margin-bottom: 14px; }
.tabs button { border: 0; background: none; padding: 8px 2px 10px; margin-bottom: -1px; font-size: 13.5px; font-weight: 500; color: var(--hh-text2); cursor: pointer; border-bottom: 2px solid transparent; }
.tabs button.on { color: var(--hh-primary); font-weight: 600; border-bottom-color: var(--hh-primary); }
.sec { font-size: 13px; font-weight: 600; color: var(--hh-text2); margin: 14px 0 10px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 12px; }
.card { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 13px 14px; }
.card.builtin { background: var(--hh-side); }
.nm { font-size: 13.5px; font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.d { font-size: 12px; color: var(--hh-text3); margin-top: 4px; min-height: 18px; }
.chipsrow { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
.chip { font-size: 11px; color: var(--hh-text2); background: var(--hh-raised); border-radius: 999px; padding: 2px 10px; }
.ops { margin-top: 10px; display: flex; align-items: center; gap: 2px; flex-wrap: wrap; }
.ronly { font-size: 11px; color: var(--hh-text3); }
.empty { font-size: 12.5px; color: var(--hh-text3); padding: 18px 0; grid-column: 1 / -1; text-align: center; }
.fhint { font-size: 11.5px; color: var(--hh-text3); margin-top: 4px; }
.aidraft { display: flex; gap: 8px; width: 100%; }
.aidraft .el-input { flex: 1; }
.derr { color: var(--el-color-danger, #d92d20); }
.shrlist { display: grid; gap: 4px; }
.shr { display: flex; align-items: center; gap: 10px; font-size: 13px; padding: 6px 10px; border: 1px solid var(--hh-border); border-radius: 8px; }
.shr .t { flex: 1; font-size: 11px; color: var(--hh-text3); }
</style>
