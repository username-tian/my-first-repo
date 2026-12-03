<template>
  <div>
    <h2 class="hh-page-head">
      专家与技能
      <span class="hh-sub">专家帮你定好角色和工作方法 · 技能帮你按特定的方式做事</span>
      <span class="hh-ops">
        <el-button type="primary" size="small" @click="openCreate">＋ 新建{{ KIND_CN[tab] }}</el-button>
      </span>
    </h2>

    <div class="hh-tabs">
      <button :class="{ on: tab === 'assistant' }" @click="switchTab('assistant')">专家</button>
      <button :class="{ on: tab === 'skill' }" @click="switchTab('skill')">技能</button>
    </div>

    <!-- 内置：说明 + 示例；「用这个专家/技能」只把示例填进输入框，不直接发送。
         D156：内置专家的卡片来自后端（/api/experts，与首页入口同一份文案），共 10 个 -->
    <h3 class="sec">内置 · 全员可用</h3>
    <div class="grid">
      <template v-if="tab === 'assistant'">
        <div v-for="e in builtinExperts" :key="e.key" class="hh-card hh-card--snug card" :class="{ home: e.home }">
          <div class="nm">
            <el-icon :size="16" class="eicon"><component :is="EXPERT_ICON[e.key] || MagicStick" /></el-icon>
            {{ e.name }}<el-tag size="small" type="info" effect="plain">内置</el-tag>
            <el-tag v-if="e.home" size="small" type="success" effect="plain">首页入口</el-tag>
            <el-tag v-if="e.needKb" size="small" type="warning" effect="plain">需要知识库</el-tag>
          </div>
          <div class="d">{{ e.desc }}</div>
          <div v-if="e.chips?.length" class="chipsrow">
            <span v-for="c in e.chips" :key="c" class="chip">{{ c }}</span>
          </div>
          <div class="ops">
            <el-button size="small" type="primary" plain @click="useBuiltin('assistant', e.key, e.example)">用这个专家</el-button>
          </div>
        </div>
      </template>
      <template v-else>
        <div v-for="s in builtinSkills" :key="s.key" class="hh-card hh-card--snug card">
          <div class="nm">{{ s.name }}<el-tag size="small" type="info" effect="plain">内置</el-tag></div>
          <div class="d">{{ s.desc }}</div>
          <div v-if="SKILL_EXAMPLE[s.key]" class="ex">示例：{{ SKILL_EXAMPLE[s.key] }}</div>
          <div class="ops">
            <el-button size="small" type="primary" plain @click="useBuiltin('skill', s.key, SKILL_EXAMPLE[s.key])">用这个技能</el-button>
          </div>
        </div>
      </template>
    </div>

    <!-- 自建 / 共享给我 / 已发布 -->
    <h3 class="sec">我的 · 共享给我 · 已发布</h3>
    <div class="grid">
      <div v-for="a in customs" :key="a.id" class="hh-card hh-card--snug card">
        <div class="nm">
          {{ a.name }}
          <el-tag v-if="a.mine" size="small" type="primary">我的</el-tag>
          <el-tag v-else-if="a.shared_to_me" size="small" type="warning">共享给我</el-tag>
          <el-tag v-if="a.mine" size="small" :type="PUB_ST[a.pub_status]?.t || 'info'">{{ PUB_ST[a.pub_status]?.l || a.pub_status }}</el-tag>
        </div>
        <div class="d">{{ a.desc || '（没有填写说明）' }}</div>
        <!-- D156：绑定的知识库（只回显我看得见的库名）与用途 -->
        <div v-if="a.kb_names?.length" class="chipsrow" :title="KB_MODES[a.kb_mode]?.tip">
          <span class="chip kb">知识库 · {{ KB_MODES[a.kb_mode]?.label || '参考' }}</span>
          <span v-for="n in a.kb_names" :key="n" class="chip">{{ n }}</span>
        </div>
        <div v-if="a.chips?.length" class="chipsrow">
          <span v-for="c in a.chips" :key="c" class="chip">{{ c }}</span>
        </div>
        <div class="ops">
          <el-button size="small" type="primary" plain @click="useAgent(a)">{{ tab === 'assistant' ? '用这个专家' : '用这个技能' }}</el-button>
          <template v-if="a.mine">
            <el-button link size="small" @click="openShare(a)">共享</el-button>
            <el-button v-if="a.pub_status !== 'published'" link size="small" @click="openPublish(a)">发布</el-button>
            <el-button link size="small" @click="openEdit(a)">编辑</el-button>
            <el-button link size="small" title="导出为专家包（zip），可拷到别的环境导入" @click="exportAgent(a)">导出</el-button>
            <el-button link size="small" type="danger" :loading="delBusy === a.id" @click="del(a)">删除</el-button>
          </template>
          <span v-else-if="a.shared_to_me" class="ronly">来自好友共享</span>
          <span v-else class="ronly">已发布</span>
        </div>
      </div>
      <el-empty v-if="!customs.length" class="span" :image-size="56"
                :description="`还没有${KIND_CN[tab]}——右上角「＋ 新建${KIND_CN[tab]}」`">
        <el-button size="small" @click="openCreate">新建{{ KIND_CN[tab] }}</el-button>
      </el-empty>
    </div>

    <!-- 新建/编辑 -->
    <el-dialog v-model="dlg" :title="editing ? `编辑${KIND_CN[tab]}` : `新建${KIND_CN[tab]}`" width="560">
      <el-form label-width="86px">
        <el-form-item label="一句话描述">
          <div class="aidraft">
            <el-input v-model="draftNeed" placeholder="说说想要什么，如：把周报素材整理成周报" maxlength="200"
                      @keyup.enter="aiDraft" />
            <el-button :loading="drafting" :disabled="draftNeed.trim().length < 4" @click="aiDraft">帮我填写</el-button>
            <el-button :loading="importing" title="导入技能包（zip，含 SKILL.md）" @click="zipEl?.click()">导入技能包</el-button>
            <input ref="zipEl" type="file" accept=".zip" style="display:none" @change="doImportSkill" />
          </div>
          <div v-if="draftErr" class="hh-hint derr">{{ draftErr }}</div>
        </el-form-item>
        <el-form-item label="名称"><el-input v-model="form.name" maxlength="32" placeholder="如：会议纪要助手" /></el-form-item>
        <el-form-item label="说明"><el-input v-model="form.desc" maxlength="120" placeholder="一句话说明：做什么、什么时候用它（会显示给使用的人）" /></el-form-item>
        <el-form-item label="提示词">
          <div class="pwrap">
            <el-input v-model="form.prompt" type="textarea" :rows="10" maxlength="4000" show-word-limit
                      :placeholder="tab === 'assistant' ? '按【角色】【适用】【工作方法】【输出】【知识、依据与边界】【自检】六段写；不会写就点「按模板填写」或上面「帮我填写」' : '做事的要求，如：把讨论内容整理成纪要，列出议定事项、责任人与时限…'" />
            <div class="pops">
              <el-button link size="small" :disabled="!!form.prompt.trim()" :title="form.prompt.trim() ? '输入框里已有内容；清空后才能套模板' : ''"
                         @click="fillTemplate">按模板填写</el-button>
              <span class="hh-hint">10-4000 字；使用时会作为背后的要求，只对使用它的人生效</span>
            </div>
          </div>
        </el-form-item>
        <el-form-item v-if="tab === 'assistant'" label="建议问题">
          <el-input v-model="form.chipsText" type="textarea" :rows="2" placeholder="每行一条，最多 5 条（回答后会作为可点的追问）" />
        </el-form-item>
        <el-form-item v-if="tab === 'assistant'" label="绑定模型">
          <el-select v-model="form.model" style="width:100%">
            <el-option value="" label="不绑定（跟随对话里的选择）" />
            <el-option v-for="m in chatModels" :key="m" :value="m" :label="m" />
          </el-select>
          <div class="hh-hint">绑定后，用这个专家时固定使用该模型</div>
        </el-form-item>
        <!-- D156：绑定知识库——用这个专家 / 技能时，对话自动在这些库里找 -->
        <el-form-item label="绑定知识库">
          <div class="kbwrap">
            <el-select v-model="form.kb_ids" multiple filterable collapse-tags collapse-tags-tooltip :max-collapse-tags="3"
                       placeholder="不绑定（对话里自己选知识库）" style="width:100%" :loading="kbLoading">
              <el-option v-for="k in kbOptions" :key="k.id" :value="k.id" :label="k.tag ? `${k.name}（${k.tag}）` : k.name" />
            </el-select>
            <el-radio-group v-model="form.kb_mode" class="kbmode" :disabled="!form.kb_ids.length">
              <el-radio v-for="(m, k) in KB_MODES" :key="k" :value="k">{{ m.label }}</el-radio>
            </el-radio-group>
            <div class="hh-hint">{{ form.kb_ids.length ? (KB_MODES[form.kb_mode]?.tip || '') : '最多绑定 10 个你自己看得见的库；分享给别人时，对方看不到的库不生效' }}</div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dlg = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">{{ editing ? '保存' : '创建' }}</el-button>
      </template>
    </el-dialog>

    <!-- 共享 -->
    <el-dialog v-model="shareDlg" :title="`共享「${target?.name || ''}」`" width="480">
      <div v-if="!friends.length" class="hh-hint" style="margin-bottom:10px">
        还没有好友——先到 <router-link to="/friends">好友</router-link> 页添加，共享只对已确认的好友生效。
      </div>
      <div class="hh-hint" style="margin-bottom:10px">共享后好友可以使用（只读），不能修改或再共享，立即生效。</div>
      <div class="hh-shrlist">
        <div v-for="sh in shares" :key="sh.to_user" class="hh-shr">
          <span>{{ sh.to_user }}</span><span class="t">{{ sh.ts }}</span>
          <el-button link size="small" type="danger" :loading="unBusy === sh.to_user" @click="unshare(sh)">撤销</el-button>
        </div>
        <div v-if="!shares.length" class="hh-hint">还没有共享给任何人</div>
      </div>
      <el-divider />
      <el-select v-model="shareTarget" filterable placeholder="选择好友" style="width:100%">
        <el-option v-for="f in friendOpts" :key="f.username" :value="f.username"
                   :label="`${f.display_name}（${f.username}）`" />
      </el-select>
      <template #footer>
        <el-button @click="shareDlg = false">关闭</el-button>
        <el-button type="primary" :disabled="!shareTarget" :loading="sharing" @click="doShare">共享给对方</el-button>
      </template>
    </el-dialog>

    <!-- 发布（走审批） -->
    <el-dialog v-model="pubDlg" :title="`发布「${target?.name || ''}」`" width="480">
      <el-alert type="info" :closable="false" style="margin-bottom:12px"
        title="发布到组织：需经组长和安全保密管理员审批；全员公开：只需安全保密管理员审批。" />
      <el-radio-group v-model="pubForm.target" style="margin-bottom:12px">
        <el-radio-button value="org">发布到组织</el-radio-button>
        <el-radio-button value="global">全员公开</el-radio-button>
      </el-radio-group>
      <el-select v-if="pubForm.target === 'org'" v-model="pubForm.org_id" placeholder="选择你所在的组织" style="width:100%">
        <el-option v-for="t in myTeams" :key="t.id" :value="t.id" :label="`${t.name}（组长 ${t.owner}）`" />
      </el-select>
      <div v-else class="hh-hint">发布后全员都可以使用。</div>
      <template #footer>
        <el-button @click="pubDlg = false">取消</el-button>
        <el-button type="primary" :disabled="pubForm.target === 'org' && !pubForm.org_id" :loading="publishing" @click="doPublish">提交审批</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
/** 专家与技能（2026-11-24 工作台改版：原「助手与技能」，助手改称专家）：内置专家/技能（全员可用，
 *  卡片带说明与示例）+ 自建（专家/技能两个页签，侧栏两个入口用 ?tab=expert|skill 区分）。
 *  生命周期与知识库一致：自建 → 共享给好友（只读）→ 发布（组长内容审 → 保密审）。 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { MagicStick } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'
import { api, fetchT, getToken } from '../api'
import { confirmDanger } from '../ui'
import { SKILL_EXAMPLE, EXPERT_ICON, KB_MODES, PROMPT_TEMPLATES } from '../scenes'
import store from '../store'

const router = useRouter()
const route = useRoute()
const KIND_CN = { assistant: '专家', skill: '技能' }
const PUB_ST = {
  private: { l: '仅自己', t: 'info' },
  pending_leader: { l: '组长审批中', t: 'warning' },
  pending_sec: { l: '保密审批中', t: 'warning' },
  published: { l: '已发布', t: 'success' },
  rejected: { l: '未通过', t: 'danger' }
}
// 内置专家卡片：后端 /api/experts（experts.py 是唯一维护处），与首页入口同一份文案
const builtinExperts = computed(() => store.experts)

/** 页签跟路由走：侧栏「专家」「技能」两个入口共用本页（?tab=expert|skill），切换只改路由，这里同步加载 */
const tab = ref(route.query.tab === 'skill' ? 'skill' : 'assistant')
watch(() => route.query.tab, v => {
  const k = v === 'skill' ? 'skill' : 'assistant'
  if (k !== tab.value) { tab.value = k; load() }
})
function switchTab(k) { router.replace({ query: { ...route.query, tab: k === 'skill' ? 'skill' : 'expert' } }) }

const customs = ref([]), builtinSkills = ref([])
const dlg = ref(false), saving = ref(false), editing = ref(null)
function blankForm() {
  return { name: '', desc: '', prompt: '', chipsText: '', model: '', kb_ids: [], kb_mode: 'ref' }
}
const form = ref(blankForm())
const draftNeed = ref(''), drafting = ref(false), draftErr = ref('')
const zipEl = ref(), importing = ref(false)
// D156：可绑定的知识库（与对话页的知识库选择器同一口径：我的 / 共享 / 公开 / 部门 / 组织）
const kbOptions = ref([]), kbLoading = ref(false)
async function loadKbs() {
  kbLoading.value = true
  try {
    const kbs = await api('/api/kb/spaces', { silent: true })
    kbOptions.value = (Array.isArray(kbs) ? kbs : []).map(k => ({
      id: k.id, name: k.name,
      tag: k.mine ? '我的' : k.shared_to_me ? '共享' : (k.scope === 'global' ? '公开' : k.scope === 'dept' ? '部门' : '组织')
    }))
  } catch (e) { kbOptions.value = [] } finally { kbLoading.value = false }
}
function fillTemplate() {
  if (form.value.prompt.trim()) return
  form.value.prompt = PROMPT_TEMPLATES[tab.value]
  ElMessage.info('已套用模板，把括号里的内容换成你的即可')
}

/** 导入技能包（D39）：解析 zip 内 SKILL.md → 回填表单，确认后再创建（发布仍走审批） */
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
    if (j.chips?.length) form.value.chipsText = j.chips.join('\n')
    // D156：目录式专家包（manifest.json + SOUL.md）按「专家」建；页签在「技能」上时切过去
    if (j.packaged && tab.value !== 'assistant') {
      router.replace({ query: { ...route.query, tab: 'expert' } })
      ElMessage.info('这是专家包，已按「专家」填写')
    }
    ElMessage.success(`已导入 ${j.name}（${j.files} 个文件），请检查后创建`)
  } catch (err) { draftErr.value = String(err.message || err) }
  finally { importing.value = false }
}

/** 自动起草（D38；D156 按内置专家 / 技能的六段骨架写）：一句话需求 → 回填名称/说明/提示词，改完再创建 */
async function aiDraft() {
  if (draftNeed.value.trim().length < 4 || drafting.value) return
  drafting.value = true; draftErr.value = ''
  try {
    const r = await api('/api/agents/draft', { method: 'POST', body: { desc: draftNeed.value.trim(), kind: tab.value } })
    if (!r.live) throw new Error(r.error || '自动填写暂时用不了，请手动填写')
    if (r.name) form.value.name = r.name
    if (r.desc) form.value.desc = r.desc
    form.value.prompt = r.prompt
    ElMessage.success('已帮你填好，请检查并按需修改')
  } catch (e) { draftErr.value = String(e.message || e) }
  finally { drafting.value = false }
}
const chatModels = ref([])
const shareDlg = ref(false), target = ref(null), shares = ref([]), shareTarget = ref(''), friends = ref([])
const sharing = ref(false), unBusy = ref(''), publishing = ref(false), delBusy = ref(0)
const pubDlg = ref(false), pubForm = ref({ target: 'org', org_id: null }), teams = ref([])
const user = computed(() => store.user)
const friendOpts = computed(() => {
  const shared = new Set(shares.value.map(s => s.to_user))
  return friends.value.filter(f => !shared.has(f.username))
})
const myTeams = computed(() => teams.value.filter(t => t.members.includes(user.value?.username) || t.owner === user.value?.username))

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
  form.value = blankForm()
  api('/api/llm/models').then(r => { chatModels.value = r.models || [] }).catch(() => {})
  loadKbs()
  dlg.value = true
}

/** D156：编辑时从单条详情接口取回提示词与绑定（提示词此前不随列表下发——防拖库——导致改个名字都得重打一遍提示词） */
async function openEdit(a) {
  editing.value = a
  form.value = { name: a.name, desc: a.desc || '', prompt: '', chipsText: (a.chips || []).join('\n'),
    model: a.model || '', kb_ids: [...(a.kb_ids || [])], kb_mode: a.kb_mode || 'ref' }
  api('/api/llm/models').then(r => { chatModels.value = r.models || [] }).catch(() => {})
  loadKbs()
  dlg.value = true
  try {
    const d = await api(`/api/agents/${a.id}`, { silent: true })
    if (editing.value?.id !== a.id) return            // 用户已经关掉 / 切到别的表单
    if (d.prompt === undefined) throw new Error('仅创建者可编辑')
    form.value.prompt = d.prompt
    form.value.kb_ids = [...(d.kb_ids || [])]
    form.value.kb_mode = d.kb_mode || 'ref'
  } catch (e) {
    ElMessage.info('提示词没能取回：请在保存前重新填写（10-4000 字），否则保存会把原提示词覆盖掉')
  }
}

/** D156：导出专家包（zip）——拷到别的环境用「导入技能包」读回 */
async function exportAgent(a) {
  try {
    const r = await fetchT(`/api/agents/${a.id}/export`, { headers: { Authorization: 'Bearer ' + getToken() } })
    if (!r.ok) {
      let msg = '导出失败'
      try { msg = (await r.json()).detail || msg } catch (e) { /* 非 JSON 错误体 */ }
      throw new Error(msg)
    }
    const url = URL.createObjectURL(await r.blob())
    const el = document.createElement('a')
    el.href = url
    el.download = `${a.name}-专家包.zip`
    el.click()
    setTimeout(() => URL.revokeObjectURL(url), 5000)
    ElMessage.success(`已导出「${a.name}」的专家包；绑定的知识库不会随包走，导入后需重新绑定`)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

function parseChips() {
  return form.value.chipsText.split('\n').map(s => s.trim()).filter(Boolean).slice(0, 5)
}

async function submit() {
  const f = form.value
  if (!f.name.trim() || f.prompt.trim().length < 10) { ElMessage.warning('名称必填，提示词至少 10 字'); return }
  saving.value = true
  try {
    const kb = { kb_ids: (f.kb_ids || []).slice(0, 10), kb_mode: f.kb_ids.length ? (f.kb_mode || 'ref') : 'ref' }
    if (editing.value) {
      const r = await api(`/api/agents/${editing.value.id}/update`, {
        method: 'POST',
        body: { name: f.name.trim(), desc: f.desc.trim(), prompt: f.prompt.trim(),
                chips: tab.value === 'assistant' ? parseChips() : [],
                model: tab.value === 'assistant' ? (f.model || '') : '', ...kb }
      })
      ElMessage.success(r.unpublished ? '已保存；因为改的是已发布的内容，需要重新提交审批后才会再次发布' : '已保存')
    } else {
      await api('/api/agents', {
        method: 'POST',
        body: { kind: tab.value, name: f.name.trim(), desc: f.desc.trim(),
                prompt: f.prompt.trim(), chips: tab.value === 'assistant' ? parseChips() : [],
                model: tab.value === 'assistant' ? (f.model || '') : '', ...kb }
      })
      ElMessage.success(`已创建「${f.name.trim()}」，点「用这个${KIND_CN[tab.value]}」就能用`)
    }
    dlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

/** 「用这个专家/技能」：带着示例进对话页——只预填到输入框，不直接发送 */
function useBuiltin(kind, key, example) {
  const q = example ? { q: example } : {}
  router.push({ path: '/chat', query: kind === 'assistant' ? { assistant: key, ...q } : { skill: key, ...q } })
}
/** 自建专家 / 技能的「用这个」：同上，带第一条建议问题进对话页。
 *  D153：自建技能此前漏带示例（q 只拼在专家那支），与专家入口对齐 */
function useAgent(a) {
  const q = a.chips?.[0] ? { q: a.chips[0] } : {}
  router.push({ path: '/chat', query: tab.value === 'assistant' ? { assistant: 'agent:' + a.id, ...q } : { skill: 'db:' + a.id, ...q } })
}

async function openShare(a) {
  target.value = a; shareTarget.value = ''
  shares.value = await api(`/api/agents/${a.id}/shares`)
  try { friends.value = (await api('/api/friends')).friends } catch (e) { friends.value = [] }
  shareDlg.value = true
}

async function doShare() {
  if (sharing.value) return
  sharing.value = true
  try {
    await api(`/api/agents/${target.value.id}/share`, { method: 'POST', body: { username: shareTarget.value } })
    ElMessage.success(`已共享给 ${shareTarget.value}`)
    shares.value = await api(`/api/agents/${target.value.id}/shares`)
    shareTarget.value = ''
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { sharing.value = false }
}

async function unshare(sh) {
  unBusy.value = sh.to_user
  try {
    await api(`/api/agents/${target.value.id}/share/${sh.to_user}`, { method: 'DELETE' })
    ElMessage.success('已撤销共享')
    shares.value = await api(`/api/agents/${target.value.id}/shares`)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { unBusy.value = '' }
}

async function openPublish(a) {
  target.value = a
  pubForm.value = { target: 'org', org_id: null }
  try { teams.value = await api('/api/org/teams') } catch (e) { teams.value = [] }
  if (!myTeams.value.length) pubForm.value.target = 'global'
  pubDlg.value = true
}

async function doPublish() {
  if (publishing.value) return
  publishing.value = true
  try {
    const r = await api(`/api/agents/${target.value.id}/publish`, {
      method: 'POST', body: { target: pubForm.value.target, org_id: pubForm.value.org_id || 0 }
    })
    ElMessage.success(r.status === 'pending_sec' ? '已提交，等待安全保密管理员审批' : '已提交，等待组长和安全保密管理员审批')
    pubDlg.value = false
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { publishing.value = false }
}

async function del(a) {
  if (!(await confirmDanger(`删除「${a.name}」？已经共享给别人的会同时失效，删了不能恢复。`, '删除' + KIND_CN[tab.value], '删除'))) return
  delBusy.value = a.id
  try {
    await api('/api/agents/' + a.id, { method: 'DELETE' })
    ElMessage.success('已删除')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { delBusy.value = 0 }
}

onMounted(() => { store.loadExperts(); load(); loadBuiltin(); loadKbs() })
</script>
<style scoped>
.sec { font-size: 13px; font-weight: 600; color: var(--hh-text2); margin: 14px 0 10px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 12px; }
.card { display: flex; flex-direction: column; }
.hh-card.builtin { background: var(--hh-side); }
.nm { font-size: 13.5px; font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.d { font-size: 12.5px; color: var(--hh-text2); margin-top: 4px; }
.ex { margin-top: 8px; padding: 6px 9px; border: 1px dashed var(--hh-border-strong); border-radius: 8px;
  background: var(--hh-bubble); font-size: 12px; line-height: 1.6; color: var(--hh-text2); }
.chipsrow { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
.chip { font-size: 11px; color: var(--hh-text2); background: var(--hh-raised); border-radius: 999px; padding: 2px 10px; }
.ops { margin-top: auto; padding-top: 10px; display: flex; align-items: center; gap: 2px; flex-wrap: wrap; }
.ronly { font-size: 11px; color: var(--hh-text3); }
.span { grid-column: 1 / -1; }
.aidraft { display: flex; gap: 8px; width: 100%; }
.aidraft .el-input { flex: 1; }
.derr { color: var(--el-color-danger); }
/* D156：专家卡图标 / 提示词下的小操作 / 知识库绑定 */
.eicon { color: var(--el-color-primary); flex: none; }
.card.home { border-color: var(--el-color-success-light-5); }
.chip.kb { color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.pwrap, .kbwrap { width: 100%; display: flex; flex-direction: column; gap: 4px; }
.pops { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.kbmode { margin-top: 2px; }
</style>
