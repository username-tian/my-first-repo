<template>
  <div class="chat-page">
    <!-- 会话栏（借鉴 AutoClaw：新建对话专门按钮 + 功能分行 + 历史分组；可收起 rail） -->
    <aside class="convs" :class="{ collapsed: convCollapsed }">
      <div class="side-hd">
        <span v-if="!convCollapsed">对话</span>
        <button class="cfold" :title="convCollapsed ? '展开会话栏' : '收起会话栏'" @click="toggleConv">
          <el-icon><Fold v-if="!convCollapsed" /><Expand v-else /></el-icon>
        </button>
      </div>
      <div v-if="!convCollapsed" class="railnew">
        <button class="newchat" type="button" :disabled="busy" title="开始一段新对话" @click="newChat">
          <el-icon><Plus /></el-icon>新建对话
        </button>
      </div>
      <template v-if="!convCollapsed">
        <div class="railgrp">功能</div>
        <button v-for="f in RAIL_FNS" :key="f.id" type="button" class="railfn"
                :class="{ on: !started && scene === f.id }" @click="railScene(f.id)">
          <el-icon><component :is="f.icon" /></el-icon>{{ f.label }}
        </button>
        <button type="button" class="railfn" @click="goPage('/assistant')">
          <el-icon><MagicStick /></el-icon>助手与技能
        </button>
        <button type="button" class="railfn" @click="goPage('/kb')">
          <el-icon><Collection /></el-icon>知识库
        </button>
        <div class="railgrp">历史会话</div>
        <div class="searchbox">
          <el-input v-model="histKw" placeholder="搜索对话内容" clearable :prefix-icon="Search" />
        </div>
      </template>
      <div class="list">
        <div v-for="c in histView" :key="c.id" class="conv" :class="{ on: c.id === curId }"
             :title="c.title" @click="openConv(c.id)">
          <span v-if="convCollapsed" class="ic">{{ (c.title || '未')[0] }}</span>
          <template v-else>
            <div class="t">{{ c.title || '未命名' }}</div>
            <div v-if="c.snippet" class="s">…{{ c.snippet }}…</div>
            <div class="m">{{ c.created_at }}</div>
          </template>
        </div>
        <div v-if="!convCollapsed && !histView.length" class="empty">
          {{ histKw ? (searching ? '搜索中…' : '没有匹配的对话') : '暂无历史会话' }}
        </div>
      </div>
    </aside>

    <!-- 主区：命令中心空态 / 对话态 -->
    <section class="main-area">
      <div v-if="!started" class="hero-wrap">
        <h1>瀚海明微</h1>
        <div class="sub">内网智能问答与公文起草 · 回答附出处 · 按授权与密级过滤</div>
        <div class="chips" v-if="chipsList.length">
          <span class="clabel">常用提问</span>
          <button v-for="c in chipsList" :key="c" @click="q = c">{{ c }}</button>
        </div>
        <div class="ask">
          <input ref="heroInput" v-model="q" :placeholder="inputPh" @keydown.enter="onEnter" />
          <div class="askrow">
            <el-select v-model="assistantVal" placeholder="助手" clearable filterable style="width:140px" @change="onAsstPick">
              <el-option v-for="o in assistantOptions" :key="o.value" :value="o.value" :label="o.label" />
              <el-option value="__goto" label="助手与技能中心 ↗" class="gotopt" />
            </el-select>
            <el-select v-model="kbSel" placeholder="知识库" clearable style="width:148px" @change="onKbPick">
              <el-option v-for="k in kbOptions" :key="k.id" :value="k.id" :label="k.name">
                <span style="float:left">{{ k.name }}</span>
                <span class="optag">{{ k.tag }}</span>
              </el-option>
              <el-option value="__goto" label="进入知识库管理 ↗" class="gotopt" />
            </el-select>
            <el-select v-model="skillSel" placeholder="技能" clearable style="width:132px">
              <el-option v-for="s in skills" :key="s.key" :value="s.key" :label="s.name">
                <span style="float:left">{{ s.name }}</span>
                <span class="optag">{{ s.desc.slice(0, 8) }}</span>
              </el-option>
            </el-select>
            <el-select v-model="modelSel" :disabled="!modelsLive" style="width:118px"
                       :title="modelsLive ? '本次回答使用的模型' : '未配置推理端点，当前为内置模拟回答'">
              <el-option v-for="m in models" :key="m" :value="m" :label="m" />
            </el-select>
            <span class="vdiv"></span>
            <label class="attach" title="上传 PDF / Word / TXT / MD 作为本会话上下文（每轮随问提供）">
              <input type="file" accept=".pdf,.docx,.txt,.md" hidden @change="onAttach" />
              <span class="attachchip" :class="{ on: attachId }">{{ attachName || '＋ 附件' }}<i v-if="attachId" class="arm" title="移除附件" @click.stop.prevent="clearAttach">✕</i></span>
            </label>
            <CapBtn />
            <span style="flex:1"></span>
            <el-button type="primary" style="min-width:92px" @click="send" :disabled="busy">发送</el-button>
          </div>
          <CapPanel />
        </div>
        <div class="gallery">
          <div class="gcard" @click="q = '差旅住宿标准是多少'; send()"><b>制度问答</b><span>就制度条款提问，回答逐条附出处</span></div>
          <div class="gcard" @click="q = '外聘专家住宿怎么报销'; send()"><b>外聘专家</b><span>接待与报销的政策依据检索</span></div>
          <div class="gcard" @click="useDoc"><b>公文起草</b><span>起草通知与报告，可导出 Word</span></div>
        </div>
        <div class="foot">回答仅供参考，请以正式文件为准 · 检索范围：您被授权的知识库</div>
      </div>

      <div v-else class="chatbox">
        <div class="hd">
          <b>{{ currentTitle }}</b>
          <span v-if="assistantName" class="schip">{{ assistantName }}</span>
          </div>
        <div class="log" ref="logEl">
          <div v-for="(m, i) in msgs" :key="i" class="msg" :class="m.role">
            <div class="bubble">
              <div v-if="m.file" class="ufile" :title="m.file"><el-icon :size="12"><Paperclip /></el-icon>{{ m.file }}</div>
              <!-- 思考过程（推理模型）：生成中恒展开实时跟随（D49——glm 思考与正文流式交错，
                   「正文首字即折叠」会让思考全程不可见）；完成后自动收起为可展开块；
                   _thinkOpen 三态：null=随自动（生成中开/完成收），true/false=用户手动覆盖 -->
              <div v-if="m.role === 'assistant' && m.think" class="think"
                   :class="{ open: m._thinkOpen === true || (busy && i === msgs.length - 1 && m._thinkOpen !== false) }">
                <button class="think-h" type="button" @click="toggleThink(m, i)">
                  <i class="tdot"></i>{{ busy && i === msgs.length - 1 ? '思考中 · 实时' : '思考过程' }}
                  <span class="tn">{{ busy && i === msgs.length - 1 ? m.think.length + ' 字' : (m._thinkOpen === true ? '收起' : '展开') }}</span>
                </button>
                <div v-if="m._thinkOpen === true || (busy && i === msgs.length - 1 && m._thinkOpen !== false)" class="think-b">{{ m.think.slice(-600) }}</div>
              </div>
              <div v-if="m.role === 'assistant' && busy && i === msgs.length - 1 && !m.text && !m.think" class="waitdots"><span></span><span></span><span></span></div>
              <div v-if="m.role === 'assistant'" class="md" :class="{ typing: busy && i === msgs.length - 1 }"
                   v-html="md(m.text) || (busy && i === msgs.length - 1 ? '' : '…')"></div>
              <span v-else v-html="esc(m.text) || '…'" />
              <div v-if="m.citations?.length || m.filtered_out" class="cites">
                <div v-for="(c, j) in m.citations" :key="j" class="cite" :class="{ open: openCite === c.id }"
                     @click="openCite = openCite === c.id ? null : c.id">
                  <div class="cline">
                    <b>[{{ j + 1 }}]</b> {{ c.doc_title }} · P{{ c.page_no }}<span v-if="c.score"> · {{ c.score }}</span>
                    <span class="exp">{{ openCite === c.id ? '收起' : '查看原文' }}</span>
                  </div>
                  <div v-if="openCite === c.id" class="raw">{{ c.content }}</div>
                </div>
                <div v-if="m.filtered_out" class="cite fgate">已滤除 {{ m.filtered_out }} 条低相关引用（与问题无关，不参与回答）</div>
              </div>
              <!-- 沙箱产物卡片（对话转文档） -->
              <div v-if="m.artifact" class="artcard">
                <el-icon class="aicon" :size="18"><Document /></el-icon>
                <div class="ainfo">
                  <b>{{ m.artifact.name }}.{{ m.artifact.ext || 'docx' }}</b>
                  <span>沙箱生成 · 操作人水印 · 导出已审计</span>
                </div>
                <el-button size="small" type="primary" :loading="m._dl" @click="dlArt(m)">下载</el-button>
              </div>
              <!-- 回答操作条：复制 / 导出 Word·PDF（一键生成即下载） / 修订文档（批注原件） / 重新生成 -->
              <div v-if="m.role === 'assistant' && !busy" class="ops">
                <button class="op" @click="copyMsg(m)">{{ copied === m ? '已复制 ✓' : '复制' }}</button>
                <button class="op" :disabled="m._doc" @click="toDocMsg(m, 'docx')">{{ m._doc ? '生成中…' : '导出 Word' }}</button>
                <button class="op" :disabled="m._doc" @click="toDocMsg(m, 'pdf')">{{ m._doc ? '生成中…' : '导出 PDF' }}</button>
                <button class="op" :disabled="m._doc" @click="annoPick(m)">修订文档</button>
                <button class="op" @click="openSkillify(m)">存为技能</button>
                <button v-if="i >= msgs.length - 2" class="op" @click="regen">重新生成</button>
              </div>
            </div>
          </div>
          <div v-if="busy" class="stoprow"><button class="stopbtn" @click="stopGen">■ 停止生成</button></div>
        </div>
        <!-- 控制行：助手/知识库/技能/模型 + 附件（切模式 = 开新对话） -->
        <div class="ctrlrow">
          <el-select v-model="assistantVal" placeholder="助手" clearable filterable style="width:140px"
                     :disabled="busy" @change="onAsstPick">
            <el-option v-for="o in assistantOptions" :key="o.value" :value="o.value" :label="o.label" />
            <el-option value="__goto" label="助手与技能中心 ↗" class="gotopt" />
          </el-select>
          <el-select v-model="kbSel" placeholder="知识库" clearable style="width:148px" @change="onKbPick">
            <el-option v-for="k in kbOptions" :key="k.id" :value="k.id" :label="k.name">
              <span style="float:left">{{ k.name }}</span>
              <span class="optag">{{ k.tag }}</span>
            </el-option>
            <el-option value="__goto" label="进入知识库管理 ↗" class="gotopt" />
          </el-select>
          <el-select v-model="skillSel" placeholder="技能" clearable style="width:132px">
            <el-option v-for="s in skills" :key="s.key" :value="s.key"
                       :label="s.name + (s.builtin ? '' : ' · 自建')" />
          </el-select>
          <el-select v-model="modelSel" :disabled="!modelsLive" style="width:118px"
                     :title="modelsLive ? '本次回答使用的模型' : '未配置推理端点，当前为内置模拟回答'">
            <el-option v-for="m in models" :key="m" :value="m" :label="m" />
          </el-select>
          <el-switch v-model="thinkOn" size="small" active-text="深度思考" @change="saveThink" />
          <label class="attach" title="上传 PDF / Word / TXT / MD 作为本会话上下文（每轮随问提供）">
            <input type="file" accept=".pdf,.docx,.txt,.md" hidden @change="onAttach" />
            <span class="attachchip" :class="{ on: attachId }">{{ attachName || '＋ 附件' }}<i v-if="attachId" class="arm" title="移除附件" @click.stop.prevent="clearAttach">✕</i></span>
          </label>
          <CapBtn />
          <span style="flex:1"></span>
          <span class="crltip">{{ asDocTip }}</span>
        </div>
        <CapPanel />
        <div class="inputrow">
          <el-input ref="chatInput" v-model="q" placeholder="继续提问（回车发送）" @keydown.enter="onEnter" :disabled="busy" />
          <el-button v-if="busy" type="danger" plain @click="stopGen">停止</el-button>
          <el-button v-else type="primary" @click="send">发送</el-button>
        </div>
        <input ref="annoInput" type="file" accept=".docx" hidden @change="onAnnoFile" />
        <!-- 存为技能（D26）：把本条回答为止的对话总结成自建技能 -->
        <el-dialog v-model="skillDlg" title="存为技能" width="520">
          <el-input v-model="sk.name" placeholder="技能名（≤32 字）" maxlength="32" style="margin-bottom:10px" />
          <el-input v-model="sk.desc" placeholder="一句话描述（选填）" maxlength="120" style="margin-bottom:10px" />
          <el-input v-model="sk.prompt" type="textarea" :rows="7"
                    :placeholder="sk.loading ? '正在由模型总结本次对话经验…' : '技能提示词（≥10 字）：做什么、怎么做、口径与注意事项'"
                    :readonly="sk.loading" />
          <template #footer>
            <el-button @click="skillDlg = false">取消</el-button>
            <el-button type="primary" :loading="sk.saving" @click="saveSkill">保存</el-button>
          </template>
        </el-dialog>
      </div>
    </section>
  </div>
</template>
<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Search, Fold, Expand, Paperclip, Document, Plus, EditPen, DataLine, MagicStick, Collection, ChatLineRound } from '@element-plus/icons-vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { api, chatStream, uploadFile, downloadArtifact, toDoc } from '../api'
import store from '../store'
import CapBtn from '../components/CapBtn.vue'
import CapPanel from '../components/CapPanel.vue'

marked.setOptions({ breaks: true })

const SCENES = {
  qa: { label: '通用问答', chips: ['差旅住宿标准是多少', '会议费定额是多少', '外聘专家住宿怎么报销'] },
  gw: { label: '公文写作', chips: ['起草安全生产通知的依据', '公文格式要求有哪些'] },
  data: { label: '数据问答', chips: ['各型号试验完成率', '进行中的试验'], ph: '白名单实查试验台账：各型号完成率 / 进行中 / A·B·C 型明细…' },
  expert_zhidu: { label: '制度检索助手', chips: ['差旅住宿标准是多少', '会议费定额是多少'], ph: '向制度检索助手提问…' },
  expert_gongwen: { label: '公文校核助手', chips: ['公文格式要求有哪些'], ph: '向公文校核助手提问…' },
  expert_guzhang: { label: '故障诊断助手', chips: ['试验现场常见故障如何处置'], ph: '描述故障现象…' }
}
const q = ref(''), scene = ref('qa'), busy = ref(false), started = ref(false)
const msgs = ref([]), history = ref([]), logEl = ref(), curId = ref(null)
const openCite = ref(null), copied = ref(null), aborter = ref(null)
const route = useRoute()
const router = useRouter()
const user = computed(() => store.user)
// 输入卡：助手 / 知识库 / 技能 / 模型 / 附件
const PILL_MODES = ['qa', 'gw', 'data']        // 顶部模式精简为 3 个；专家进「助手」选择器
/** 会话栏功能入口（借鉴 AutoClaw：每个功能独立成行；场景行 = 切场景并开新对话） */
const RAIL_FNS = [
  { id: 'qa', icon: ChatLineRound },
  { id: 'gw', icon: EditPen },
  { id: 'data', icon: DataLine }
].map(f => ({ ...f, label: SCENES[f.id].label }))   // 名称单一来源：与 chips/助手选择器一致
const sceneName = computed(() => SCENES[scene.value]?.label || '')
const kbSel = ref(null), skillSel = ref(null), skills = ref([]), kbOptions = ref([])
const customAssistants = ref([])
const attachId = ref(null), attachName = ref('')
const heroInput = ref(null), chatInput = ref(null)

/** 回车发送（IME 安全）：拼音组合中/选字回车不触发——此前组合态回车会把半截拼音直接发出 */
function onEnter(e) {
  if (e.isComposing || e.keyCode === 229) return
  send()
}

/** 思考面板开合（D49 三态 null/true/false）：按「当前是否展开」取反——
 *  生成中面板处于自动展开态（null），原实现 null→true 首击无效（面板仍开着，
 *  用户要连点两次才能收起），改为对可见开合状态取反 */
function toggleThink(m, i) {
  const open = m._thinkOpen === true
    || (busy.value && i === msgs.value.length - 1 && m._thinkOpen !== false)
  m._thinkOpen = !open
}

/** 移除附件：不再随问提供（会话内其余轮次不受影响）。
 * silent=新建对话/切换会话时的系统清空——没挂附件就不弹提示（点了「新建对话」
 * 却冒出「已移除附件」是无意义打扰，用户实测踩中） */
function clearAttach(silent = false) {
  const had = !!attachId.value
  attachId.value = null; attachName.value = ''
  if (had && !silent) ElMessage.info('已移除附件')
}
const models = ref([]), modelSel = ref(''), modelsLive = ref(false)
const thinkOn = ref(localStorage.getItem('hh_think') !== '0')
function saveThink(v) { localStorage.setItem('hh_think', v ? '1' : '0') }
const annoInput = ref(null), annoTarget = ref(null)
const customAssistant = computed(() =>
  scene.value.startsWith('agent:')
    ? customAssistants.value.find(a => 'agent:' + a.id === scene.value)
    : null)
/** 助手选择器 = 专家内置 + 自建/共享/发布（与顶部 3 模式互斥，选助手即切场景） */
const assistantOptions = computed(() => [
  ...Object.entries(SCENES)
    .filter(([k]) => k.startsWith('expert_'))
    .map(([k, v]) => ({ value: k, label: v.label })),
  ...customAssistants.value.map(a => ({
    value: 'agent:' + a.id,
    label: a.name + (a.mine ? '（自建）' : a.shared_to_me ? '（共享）' : '（发布）')
  }))
])
const assistantVal = computed({
  get: () => PILL_MODES.includes(scene.value) || !scene.value ? '' : scene.value,
  set: v => { scene.value = v || 'qa' }
})
const chipsList = computed(() => {
  const base = SCENES[scene.value]?.chips || customAssistant.value?.chips || []
  // D40：选了知识库追加归纳/生成快捷入口（后端按任务自动切宽检索与生成指令）
  return kbSel.value && scene.value === 'qa'
    ? [...base, '总结这个知识库的主要内容', '根据知识库起草一份制度摘要文档'] : base
})
const inputPh = computed(() => SCENES[scene.value]?.ph
  || (customAssistant.value ? `向${customAssistant.value.name}提问…` : '请输入问题或任务'))
const assistantName = computed(() => scene.value.startsWith('expert_')
  ? SCENES[scene.value].label
  : customAssistant.value ? customAssistant.value.name : '')
const asDocTip = computed(() => attachId.value
  ? `附件《${attachName.value}》随本会话每轮提供（✕ 移除）`
  : '回答仅供参考，请以正式文件为准')
const currentTitle = computed(() => history.value.find(h => h.id === curId.value)?.title || '新对话')
/** 历史会话面板收缩（rail 态，本地记忆） */
const convCollapsed = ref(localStorage.getItem('hh_conv_collapsed') === '1')
function toggleConv() {
  convCollapsed.value = !convCollapsed.value
  localStorage.setItem('hh_conv_collapsed', convCollapsed.value ? '1' : '0')
}
/** 历史列表：关键词 ≥1 字触发服务端内容搜索（标题+正文，D39），否则按标题去重展示 */
const histKw = ref('')
const hits = ref([]), searching = ref(false)
let _searchTimer = null
watch(histKw, kw => {
  clearTimeout(_searchTimer)
  const q = kw.trim()
  if (!q) { hits.value = []; searching.value = false; return }
  searching.value = true
  _searchTimer = setTimeout(async () => {
    try { hits.value = await api(`/api/chat/search?q=${encodeURIComponent(q)}`) }
    catch (e) { hits.value = [] }
    finally { searching.value = false }
  }, 300)
})
const histView = computed(() => {
  if (histKw.value.trim()) return hits.value
  const seen = new Map()
  for (const c of history.value) {
    if (!seen.has(c.title)) seen.set(c.title, c)
  }
  return [...seen.values()]
})

function esc(s) {
  return (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/\n/g, '<br>')
}
/** Markdown 渲染（AI 回答）：先转义再 marked，最后 DOMPurify 消毒（挡 javascript: 链接等注入） */
function md(s) {
  const safe = esc(s || '').replace(/<br>/g, '\n')
  return DOMPurify.sanitize(marked.parse(safe))
}

async function loadHistory() {
  try { history.value = await api('/api/chat/history') } catch (e) { /* */ }
}

async function loadSelectors() {
  try { skills.value = await api('/api/skills') } catch (e) { /* */ }
  try { customAssistants.value = await api('/api/agents?kind=assistant') } catch (e) { /* */ }
  try {
    const kbs = await api('/api/kb/spaces')
    kbOptions.value = kbs.map(k => ({
      id: k.id, name: k.name,
      tag: k.mine ? '我的' : k.shared_to_me ? '共享' : (k.scope === 'global' ? '公开' : k.scope === 'dept' ? '部门' : '组织')
    }))
  } catch (e) { /* */ }
  try {
    const m = await api('/api/llm/models')
    models.value = m.models
    modelSel.value = m.default
    modelsLive.value = !!m.live
  } catch (e) { /* */ }
}

async function openConv(id) {
  if (busy.value) return ElMessage.warning('回答生成中，请等待完成或先停止')
  let d
  try {
    d = await api('/api/chat/history/' + id)
  } catch (e) {
    // ?conv= 直达已被删除/无权的会话：不让它变成未处理 rejection 白屏干等
    return ElMessage.error('打开会话失败：它可能已被删除或不在你的名下')
  }
  curId.value = id
  started.value = true
  clearAttach(true)      // 切换会话：上个会话的附件不带入（静默）
  msgs.value = d.messages.map(m => ({
    id: m.id, role: m.role, text: m.content,
    artifact: m.meta?.artifact_job_id
      ? { id: m.meta.artifact_job_id, name: m.meta.artifact_name || '产物',
          ext: m.meta.artifact_ext || 'docx' } : null
  }))
  await nextTick()
  logEl.value?.scrollTo({ top: 1e9 })
}

function newChat() {
  if (busy.value) return ElMessage.warning('回答生成中，请先停止生成或等待完成')
  started.value = false; msgs.value = []; curId.value = null; q.value = ''; openCite.value = null
  clearAttach(true)   // 新会话静默清空挂载附件（没附件就不提示）
}
/** 会话栏场景行：切场景（必要时开新对话），回命令中心 */
function railScene(id) {
  if (busy.value) return ElMessage.warning('回答生成中，请先停止生成或等待完成')
  scene.value = id
  if (started.value) { started.value = false; msgs.value = []; curId.value = null }
}
function goPage(path) { router.push(path) }

/** 选择器内的「进入管理」哨兵项（D51）：选择器是选作用域的，但用户心智是「点了就进模块」——
 *  下拉尾部给一条跳转项，两种意图各得其所 */
function onKbPick(v) {
  if (v === '__goto') { kbSel.value = null; router.push('/kb') }
}
function onAsstPick(v) {
  if (v === '__goto') { scene.value = 'qa'; router.push('/assistant'); return }
  onSceneSwitch()
}

/** 对话态切换助手/模式 = 直接开新对话（模式即入口，无需单独"新建"按钮） */
function onSceneSwitch() {
  if (!started.value || busy.value) return
  newChat()
  ElMessage.info('已切换助手，开始新对话')
}

function useDoc() {
  skillSel.value = 'gwdraft'
  q.value = '起草一份关于加强四季度安全生产工作的通知'
  ElMessage.info('已选「公文起草」技能，回答后可在气泡下点「转文档」出稿')
}

/** 上传附件（pdf/docx/txt/md）：作为本会话上下文，每轮随问提供（✕ 可移除） */
async function onAttach(e) {
  const f = e.target.files?.[0]
  if (!f) return
  try {
    const r = await uploadFile(f)
    attachId.value = r.id; attachName.value = r.filename
    if (r.text_chars === 0 && /\.(pdf|docx)$/i.test(r.filename)) {
      ElMessage.warning(`《${r.filename}》没有文字层（疑似扫描件），模型读不到内容：请先 OCR 或改传文字版`)
    } else {
      ElMessage.success(`附件《${r.filename}》已上传，将随本会话每轮提供`)
    }
  } catch (err) { ElMessage.error(String(err.message || err)) }
  e.target.value = ''                                  // 允许重选同名文件
  await nextTick()
  // 焦点从隐藏的 file input 归还聊天输入框——此前焦点滞留 file input，后续按键（含中文）全部丢失
  if (!started.value) heroInput.value?.focus?.()
  else chatInput.value?.focus?.()
}

/** 导出 Word / PDF（新档）：一键生成即下载（沙箱渲染 · 带操作人水印），卡片留作再次下载 */
async function toDocMsg(m, fmt = 'docx') {
  if (!m.id) return ElMessage.warning('该回答尚未保存完成')
  m._doc = true
  try {
    const r = await toDoc(m.id, null, fmt)
    m.artifact = { id: r.id, name: r.name, ext: r.ext || fmt }
  } catch (err) { ElMessage.error(String(err.message || err)); return }
  finally { m._doc = false }
  await dlArt(m)   // 生成完直接触发下载，不再让用户二次点击
}

/** 修订文档：选一份 docx 原件，AI 建议追加到其副本 */
function annoPick(m) {
  annoTarget.value = m
  annoInput.value?.click()
}

async function onAnnoFile(e) {
  const f = e.target.files?.[0]
  const m = annoTarget.value
  e.target.value = ''
  if (!f || !m) return
  try {
    const up = await uploadFile(f)
    m._doc = true
    const r = await toDoc(m.id, up.id, 'docx')
    m.artifact = { id: r.id, name: r.name, ext: r.ext || 'docx' }
    ElMessage.success(`已生成《${r.name}》修订副本（原文档未改动）`)
  } catch (err) { ElMessage.error(String(err.message || err)) }
  finally { m._doc = false; annoTarget.value = null }
}

async function send() {
  if (!q.value.trim() || busy.value) return
  const question = q.value.trim()
  q.value = ''
  started.value = true
  await nextTick()
  msgs.value.push({ role: 'user', text: question, file: attachName.value || null })
  await stream(question)
}

async function stream(question, opts = {}) {
  // reactive：SSE 回调持续写 a.text，必须是响应式代理才能驱动打字机渲染
  const a = reactive({ role: 'assistant', id: null, text: '', citations: null, filtered_out: 0, artifact: null, think: '', _thinkOpen: null })
  msgs.value.push(a)
  busy.value = true
  aborter.value = new AbortController()
  const usedFile = attachId.value
  try {
    await chatStream(question, ev => {
      if (ev.type === 'meta') { curId.value = ev.conv_id }
      else if (ev.type === 'citations') { a.citations = ev.records; a.filtered_out = ev.filtered_out }
      else if (ev.type === 'delta') { a.text += ev.text }
      else if (ev.type === 'think') {
        a.think += ev.text
        // 思考框跟随滚动（D49 实时思考）：贴底显示最新内容
        nextTick(() => { const el = document.querySelector('.think.open .think-b'); if (el) el.scrollTop = el.scrollHeight })
      }
      else if (ev.type === 'saved') a.id = ev.msg_id
      else if (ev.type === 'artifact') a.artifact = { id: ev.job_id, name: ev.name, ext: ev.ext || 'docx' }
      nextTick(() => logEl.value?.scrollTo({ top: 1e9 }))
    }, {
      convId: curId.value, signal: aborter.value.signal,
      kbIds: kbSel.value ? [kbSel.value] : [],   // 不选知识库 = 自由对话（不做库检索）
      skill: skillSel.value || '', scene: scene.value,
      // 重新生成复用原提问：不携带当前挂起的附件，附件仍留给下一次新提问
      fileId: opts.regen ? null : usedFile,
      model: modelsLive.value ? (modelSel.value || '') : '',
      docTitle: question.slice(0, 16),
      regen: !!opts.regen,
      think: thinkOn.value
    })
    await loadHistory()
    // 附件不再「一次性」：保持挂载直到用户点 ✕ 或开新会话——多轮追问同一文件（D41）
  } catch (e) {
    if (e.name !== 'AbortError') a.text += `\n\n[出错] ${e.message || e}`
    else loadHistory()   // 停止生成：会话与半截回答服务端已落库，侧栏历史及时可见
  } finally {
    busy.value = false; aborter.value = null
  }
}

function stopGen() { aborter.value?.abort() }

// —— 存为技能（D26）：模型总结本次对话 → 自建技能，输入卡「技能」下拉即选即用 ——
const skillDlg = ref(false)
const sk = reactive({ name: '', desc: '', prompt: '', loading: false, saving: false })
async function openSkillify(m) {
  const lastQ = [...msgs.value].reverse().find(x => x.role === 'user' && x.text)
  sk.name = (lastQ ? lastQ.text : '对话经验').slice(0, 16)
  sk.desc = '从对话总结的技能'
  sk.prompt = ''
  sk.loading = true; skillDlg.value = true
  try {
    const r = await api('/api/chat/skillify', { method: 'POST', body: { conv_id: curId.value, msg_id: m.id } })
    sk.prompt = r.draft || ''
  } catch (e) {
    ElMessage.error('总结失败，可手动填写提示词')
  } finally { sk.loading = false }
}
async function saveSkill() {
  if (!sk.name.trim()) return ElMessage.warning('请填技能名')
  if (sk.prompt.trim().length < 10) return ElMessage.warning('提示词至少 10 字')
  sk.saving = true
  try {
    await api('/api/agents', { method: 'POST', body: { kind: 'skill', name: sk.name.trim(), desc: sk.desc.trim(), prompt: sk.prompt.trim() } })
    ElMessage.success('已存为技能，输入卡「技能」下拉即可选用')
    skillDlg.value = false
    skills.value = await api('/api/skills')
  } catch (e) {
    ElMessage.error((e && e.detail) || '保存失败')
  } finally { sk.saving = false }
}

async function regen() {
  const lastUser = [...msgs.value].reverse().find(m => m.role === 'user')
  if (!lastUser || busy.value) return
  const lastIdx = msgs.value.map(m => m.role).lastIndexOf('assistant')
  if (lastIdx >= 0) msgs.value.splice(lastIdx, 1)
  // regen：后端复用最后一条提问并删除其后旧答案，不重复插入提问
  await stream(lastUser.text, { regen: true })
}

async function copyMsg(m) {
  try { await navigator.clipboard.writeText(m.text); copied.value = m; setTimeout(() => copied.value = null, 1500) } catch (e) { /* */ }
}

async function dlArt(m) {
  m._dl = true
  try {
    await downloadArtifact(m.artifact.id, `${m.artifact.name}.${m.artifact.ext || 'docx'}`)
    ElMessage.success('已下载（导出已写审计）')
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { m._dl = false }
}

onMounted(async () => {
  await loadHistory()
  await loadSelectors()
  const qk = Number(route.query.kb)
  if (qk > 0 && kbOptions.value.some(k => k.id === qk)) kbSel.value = qk
  const a = route.query.assistant
  if (a && (SCENES[a] || String(a).startsWith('agent:'))) scene.value = a
  if (route.query.skill) skillSel.value = String(route.query.skill)
  // 工作台「最近对话」直达（D50）：带 conv 打开该会话本身，而不是新开对话
  const cv = Number(route.query.conv)
  if (cv > 0) { await openConv(cv); return }
  // 库卡「总结本库」等入口：带 kb+q 直达即问（只带 q 则仅预填，不自动发送）
  const rq = String(route.query.q || '')
  if (rq) { q.value = rq; if (qk > 0) send() }
})
</script>
<style scoped>
.chat-page { display: grid; grid-template-columns: auto 1fr; gap: 14px; height: calc(100vh - 40px); }
.convs { width: 216px; background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 9px; display: flex; flex-direction: column; min-height: 0; overflow: hidden; box-shadow: var(--hh-shadow-sm); transition: width .18s ease; }
.convs.collapsed { width: 52px; }
.side-hd { flex: none; padding: 13px 12px 7px; font-size: 11px; font-weight: 600; letter-spacing: .06em; color: var(--hh-text3); display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.convs.collapsed .side-hd { justify-content: center; padding: 13px 0 7px; }
.cfold { width: 24px; height: 24px; flex: none; border: 0; background: transparent; border-radius: 6px; color: var(--hh-text3); cursor: pointer; display: flex; align-items: center; justify-content: center; }
.cfold:hover { background: var(--hh-hover); color: var(--hh-text); }
.searchbox { flex: none; padding: 0 10px 8px; }
.list { flex: 1; overflow-y: auto; min-height: 0; padding: 2px 8px 8px; }
.list::-webkit-scrollbar { width: 5px; }
.list::-webkit-scrollbar-thumb { background: var(--hh-scroll); border-radius: 999px; }
.list::-webkit-scrollbar-thumb:hover { background: var(--hh-scroll-strong); }
.conv { padding: 8px 10px; border-radius: 8px; cursor: pointer; }
.convs.collapsed .conv { display: flex; justify-content: center; padding: 9px 0; }
.conv .ic { width: 26px; height: 26px; border-radius: 8px; background: var(--hh-raised); color: var(--hh-text2); font-size: 12px; font-weight: 600; display: flex; align-items: center; justify-content: center; }
.conv.on .ic { background: var(--hh-primary); color: #fff; }
.conv:hover { background: var(--hh-hover); }
.conv.on { background: var(--hh-primary-tint); box-shadow: inset 2px 0 0 var(--hh-primary); }
.conv .t { font-size: 12.5px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: var(--hh-text); }
.conv.on .t { color: var(--hh-primary); }
.conv .m { font-size: 10.5px; color: var(--hh-text3); margin-top: 2px; }
.conv .s { font-size: 10.5px; color: var(--hh-primary); margin-top: 2px; opacity: .8;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.empty { font-size: 12px; color: var(--hh-text3); text-align: center; padding: 20px 0; }
.main-area { min-width: 0; min-height: 0; overflow-y: auto; }
.hero-wrap { max-width: 780px; margin: 22px auto 0; text-align: center; padding: 0 8px; }
h1 { font-family: var(--hh-serif); font-size: 22px; font-weight: 600; letter-spacing: .06em; color: var(--hh-ink); }
.sub { font-size: 12px; color: var(--hh-text3); margin: 6px 0 18px; }
.segrow { display: flex; justify-content: center; margin-bottom: 14px; }
.seg { display: inline-flex; gap: 2px; background: var(--hh-raised); border-radius: 10px; padding: 3px; flex-wrap: wrap; justify-content: center; max-width: 100%; }
.seg button { height: 30px; border: 0; background: transparent; border-radius: 8px; padding: 0 14px; font-size: 12.5px; color: var(--hh-text2); cursor: pointer; transition: color .12s ease, border-color .12s ease, background-color .12s ease; white-space: nowrap; }
.seg button:hover { color: var(--hh-text); }
.seg button.on { background: var(--hh-surface); color: var(--hh-ink); font-weight: 600; box-shadow: 0 1px 2px rgba(16,24,40,.10), 0 0 0 1px rgba(16,24,40,.04); }
.chips { display: flex; align-items: center; justify-content: center; gap: 8px; flex-wrap: wrap; margin-bottom: 20px; min-height: 30px; }
.clabel { font-size: 11.5px; color: var(--hh-text3); margin-right: 2px; }
.chips button { height: 30px; border: 1px solid var(--hh-border); background: var(--hh-surface); border-radius: 8px; padding: 0 13px; font-size: 12px; color: var(--hh-text2); cursor: pointer; transition: color .12s ease, border-color .12s ease, background-color .12s ease; }
.chips button:hover { color: var(--hh-primary); border-color: var(--hh-primary); }
.ask { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 10px; box-shadow: 0 1px 2px rgba(16,24,40,.04), 0 6px 20px rgba(16,24,40,.06); padding: 14px 16px 12px; text-align: left; transition: border-color .15s ease, box-shadow .15s ease; }
.ask:focus-within { border-color: rgba(var(--hh-primary-rgb),.45); box-shadow: 0 0 0 3px rgba(var(--hh-primary-rgb),.08), 0 6px 20px rgba(16,24,40,.06); }
.ask input { width: 100%; border: 0; outline: none; font: inherit; font-size: 14px; padding: 10px 2px 8px; }
.askrow { display: flex; align-items: center; gap: 8px; margin-top: 8px; border-top: 1px solid var(--hh-border); padding-top: 10px; flex-wrap: wrap; }
.optag { float: right; font-size: 10.5px; color: var(--hh-text3); }
.gotopt { color: var(--hh-primary); font-weight: 500; }   /* 选择器尾部「进入管理」跳转项（D51） */
.vdiv { width: 1px; height: 20px; background: var(--hh-border-strong); flex: none; margin: 0 2px; }
.docbtn { height: 30px; border: 1px solid var(--hh-border); border-radius: 8px; background: var(--hh-surface); color: var(--hh-text2); font-size: 12px; cursor: pointer; padding: 0 12px; flex: none; transition: color .12s ease, border-color .12s ease, background-color .12s ease; }
.docbtn:hover { border-color: var(--hh-border-strong); color: var(--hh-text); }
.docbtn.on { border-color: var(--hh-primary); color: var(--hh-primary); background: rgba(var(--hh-primary-rgb),.07); font-weight: 600; }
.upl { flex: none; }
.upchip { display: inline-flex; align-items: center; height: 30px; border: 1px dashed var(--hh-border); border-radius: 8px; padding: 0 12px; font-size: 12px; color: var(--hh-text2); cursor: pointer; max-width: 150px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.upchip:hover { border-color: var(--hh-primary); color: var(--hh-primary); }
.clstag { display: inline-flex; align-items: center; gap: 6px; height: 30px; padding: 0 11px; border: 1px solid var(--hh-border); border-radius: 8px; font-size: 11.5px; color: var(--hh-text2); flex: none; background: var(--hh-surface); }
.clstag i { width: 6px; height: 6px; border-radius: 999px; background: var(--hh-primary); opacity: .75; }
.gallery { display: grid; grid-template-columns: repeat(auto-fit, minmax(168px, 1fr)); gap: 12px; margin-top: 20px; }
.gcard { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 9px; padding: 13px 14px; text-align: left; cursor: pointer; transition: color .12s ease, border-color .12s ease, background-color .12s ease; }
.gcard:hover { border-color: var(--hh-primary); }
.gcard b { display: block; font-family: var(--hh-serif); font-size: 13.5px; font-weight: 500; color: var(--hh-ink); margin-bottom: 4px; }
.gcard span { font-size: 11.5px; color: var(--hh-text2); line-height: 1.5; display: block; }
.foot { font-size: 11px; color: var(--hh-text3); margin-top: 24px; }
.chatbox { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 9px; display: flex; flex-direction: column; height: 100%; min-height: 0; }
.hd { flex: none; display: flex; align-items: center; gap: 10px; padding: 10px 14px; border-bottom: 1px solid var(--hh-border); min-height: 48px; }
.hd b { font-size: 13.5px; color: var(--hh-ink); }
.schip { height: 22px; line-height: 20px; padding: 0 9px; border-radius: 999px; background: var(--hh-primary-tint); color: var(--hh-primary); font-size: 11px; font-weight: 600; flex: none; }
.hst { font-size: 11.5px; color: var(--hh-text3); }
.log { flex: 1; overflow-y: auto; min-height: 0; padding: 16px; display: flex; flex-direction: column; gap: 14px; }
.msg { display: flex; }
.msg.user { justify-content: flex-end; }
.bubble { max-width: 82%; padding: 10px 14px; border-radius: 9px; font-size: 13.5px; }
.msg.user .bubble { background: var(--hh-primary); color: #fff; border-bottom-right-radius: 4px; }
.msg.assistant .bubble { background: var(--hh-bubble); border: 1px solid var(--hh-border); border-bottom-left-radius: 4px; }
.cites { margin-top: 10px; display: grid; gap: 6px; }
.cite { font-size: 12px; border: 1px solid var(--hh-border); border-left: 3px solid var(--hh-primary); background: var(--hh-surface); border-radius: 8px; padding: 6px 10px; cursor: pointer; }
.cite.fgate { border-left-color: var(--hh-border); color: var(--hh-text3); cursor: default; }
.cite:hover { border-color: var(--hh-primary); }
.cline { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.exp { margin-left: auto; color: var(--hh-primary); font-size: 11.5px; white-space: nowrap; }
.raw { margin-top: 8px; padding: 8px 10px; background: var(--hh-bubble); border-radius: 6px; font-size: 12px; color: var(--hh-text2); line-height: 1.7; white-space: pre-wrap; }
.filter { font-size: 11.5px; color: var(--hh-text3); }
.artcard { margin-top: 10px; display: flex; align-items: center; gap: 10px; background: var(--hh-surface); border: 1px solid var(--hh-border); border-left: 3px solid #12a670; border-radius: 8px; padding: 8px 12px; }
.aicon { color: #2f7d4a; flex: none; }
.ainfo { flex: 1; min-width: 0; }
.ainfo b { display: block; font-size: 12.5px; }
.ainfo span { font-size: 11px; color: var(--hh-text3); }
.ops { margin-top: 8px; display: flex; gap: 6px; }
.op { border: 0; background: transparent; color: var(--hh-text3); font-size: 11.5px; cursor: pointer; padding: 2px 6px; border-radius: 5px; }
.op:hover { background: var(--hh-hover); color: var(--hh-primary); }
.op:disabled { opacity: .55; cursor: default; }
.ufile { font-size: 11px; background: rgba(255,255,255,.18); border-radius: 6px; padding: 2px 8px; margin-bottom: 6px; display: inline-flex; align-items: center; gap: 4px; max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.attachchip { display: inline-flex; align-items: center; height: 30px; border: 1px dashed var(--hh-border); border-radius: 8px; padding: 0 12px; font-size: 12px; color: var(--hh-text2); cursor: pointer; max-width: 170px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; background: var(--hh-surface); transition: color .12s ease, border-color .12s ease, background-color .12s ease; }
.attachchip:hover { border-color: var(--hh-primary); color: var(--hh-primary); }
.attachchip.on { border-style: solid; border-color: var(--hh-primary); color: var(--hh-primary); background: var(--hh-primary-tint); font-weight: 500; }
.attachchip .arm { margin-left: 7px; font-style: normal; font-size: 11px; opacity: .65; cursor: pointer; }
.attachchip .arm:hover { opacity: 1; color: var(--el-color-danger); }
.stoprow { display: flex; justify-content: center; }
.stopbtn { border: 1px solid var(--hh-border); background: var(--hh-surface); color: var(--hh-text2); font-size: 12px; border-radius: 999px; padding: 5px 14px; cursor: pointer; }
.stopbtn:hover { border-color: #d92d20; color: #d92d20; }
.ctrlrow { flex: none; display: flex; align-items: center; gap: 8px; padding: 10px 14px 0; border-top: 1px solid var(--hh-border); flex-wrap: wrap; margin-top: 8px; }
.crltip { font-size: 11px; color: var(--hh-text3); }
.inputrow { flex: none; display: flex; gap: 8px; padding: 10px 14px 14px; }
/* —— 会话栏：新建按钮 + 功能入口（借鉴 AutoClaw 任务栏）—— */
.railnew { flex: none; padding: 0 10px 4px; }
.newchat { display: flex; align-items: center; justify-content: center; gap: 7px; width: 100%; height: 36px;
  border: 1px solid transparent; border-radius: 9px; background: var(--hh-primary); color: #fff;
  font: 600 13px/1 inherit; font-family: inherit; cursor: pointer; transition: background-color .15s ease; }
.newchat:hover { background: var(--hh-primary-hover); }
.newchat:disabled { opacity: .55; cursor: default; }
.railgrp { flex: none; font-size: 10.5px; font-weight: 600; letter-spacing: .06em; color: var(--hh-text3); padding: 11px 12px 5px; }
.railfn { display: flex; align-items: center; gap: 9px; width: calc(100% - 12px); margin: 0 6px; padding: 8px 10px;
  border: 0; background: none; border-radius: 8px; color: var(--hh-text2); font-size: 12.5px; font-weight: 500;
  font-family: inherit; cursor: pointer; text-align: left; transition: background-color .15s ease, color .15s ease; }
.railfn:hover { background: var(--hh-raised); color: var(--hh-text); }
.railfn.on { background: var(--hh-primary-tint); color: var(--hh-primary); font-weight: 600; }
/* Markdown 渲染样式 */
.md :deep(p) { margin: 0 0 8px; line-height: 1.75; }
.md :deep(p:last-child) { margin-bottom: 0; }
.md :deep(ol), .md :deep(ul) { margin: 4px 0 8px; padding-left: 20px; }
.md :deep(li) { margin: 3px 0; line-height: 1.7; }
.md :deep(strong) { color: var(--hh-text); }
.md :deep(h1), .md :deep(h2), .md :deep(h3), .md :deep(h4) { margin: 12px 0 6px; font-size: 14.5px; }
.md :deep(code) { background: var(--hh-codebg); border-radius: 4px; padding: 1px 5px; font-size: 12px; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; }
.md :deep(pre) { background: #1e293b; color: #e2e8f0; border-radius: 8px; padding: 12px 14px; overflow-x: auto; margin: 8px 0; }
.md :deep(pre code) { background: transparent; padding: 0; color: inherit; font-size: 12px; line-height: 1.6; }
.md :deep(table) { border-collapse: collapse; margin: 8px 0; font-size: 12.5px; width: 100%; }
.md :deep(th), .md :deep(td) { border: 1px solid var(--hh-border); padding: 6px 10px; text-align: left; }
.md :deep(th) { background: var(--hh-thbg); font-weight: 600; }
.md :deep(blockquote) { margin: 8px 0; padding: 6px 12px; border-left: 3px solid var(--hh-primary); background: rgba(var(--hh-primary-rgb),.05); border-radius: 0 6px 6px 0; color: var(--hh-text2); }

/* 生成动效（D25）：等待三点 / 思考面板 / 打字光标 —— 小幅低速，沿项目口径不挂 reduced-motion 守卫 */
.waitdots { display: inline-flex; gap: 5px; padding: 8px 2px 6px; }
.waitdots span { width: 7px; height: 7px; border-radius: 50%; background: var(--hh-primary); opacity: .3; animation: wdot 1.2s ease-in-out infinite; }
.waitdots span:nth-child(2) { animation-delay: .18s; }
.waitdots span:nth-child(3) { animation-delay: .36s; }
@keyframes wdot { 0%, 60%, 100% { transform: translateY(0); opacity: .3; } 30% { transform: translateY(-5px); opacity: .9; } }
.think { margin: 0 0 8px; border-left: 3px solid var(--hh-border-strong); border-radius: 4px; background: var(--hh-primary-tint); }
.think-h { display: flex; align-items: center; gap: 7px; width: 100%; padding: 6px 10px; background: none; border: 0; cursor: pointer; font-size: 12px; color: var(--hh-text2); }
.think-h .tn { margin-left: auto; opacity: .75; }
.tdot { width: 7px; height: 7px; border-radius: 50%; background: var(--hh-primary); flex: none; }
.think.open .tdot { animation: wdot 1.2s ease-in-out infinite; }
.think-b { padding: 0 10px 8px; font-size: 12px; line-height: 1.7; color: var(--hh-text2); white-space: pre-wrap; max-height: 132px; overflow-y: auto; }
.md.typing::after { content: ▍; margin-left: 1px; color: var(--hh-primary); animation: blink 1s steps(1) infinite; }
@keyframes blink { 50% { opacity: 0; } }
</style>
