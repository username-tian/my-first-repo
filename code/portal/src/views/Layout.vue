<template>
  <div class="shell">
    <aside class="side" :class="{ collapsed }">
      <div class="brand">
        <LogoMark :size="28" style="flex:none;cursor:pointer" @click="collapsed ? (collapsed = false) : goHome()" />
        <span v-if="!collapsed" class="bt" @click="goHome">瀚海明微</span>
        <button v-if="!collapsed" class="fold" title="收起侧栏" @click="toggle"><el-icon><Fold /></el-icon></button>
      </div>

      <nav class="hh-scroll-slim" :class="{ bench }">
        <!-- 工作台形态（有「对话」菜单的账号）：常用功能在明处，其余收进「更多」 -->
        <template v-if="bench">
          <button class="nitem new" :class="{ on: route.name === 'chat' && !store.convId }" type="button"
                  :title="collapsed ? '新建任务' : ''" @click="newTask">
            <el-icon><Plus /></el-icon><span v-if="!collapsed">新建任务</span>
          </button>
          <router-link v-if="has('assistant')" class="nitem" :class="{ on: route.name === 'assistant' && tab !== 'skill' }"
                       to="/assistant?tab=expert" :title="collapsed ? '专家' : ''">
            <el-icon><component :is="ICONS.assistant" /></el-icon><span v-if="!collapsed">专家</span>
          </router-link>
          <router-link v-if="has('assistant')" class="nitem" :class="{ on: route.name === 'assistant' && tab === 'skill' }"
                       to="/assistant?tab=skill" :title="collapsed ? '技能' : ''">
            <el-icon><Grid /></el-icon><span v-if="!collapsed">技能</span>
          </router-link>
          <router-link v-if="has('sched')" class="nitem" :class="{ on: route.name === 'sched' }" to="/sched" :title="collapsed ? '自动化' : ''">
            <el-icon><component :is="ICONS.sched" /></el-icon><span v-if="!collapsed">自动化</span>
          </router-link>
          <router-link v-if="has('kb')" class="nitem" :class="{ on: route.name === 'kb' }" to="/kb" :title="collapsed ? '知识库' : ''">
            <el-icon><component :is="ICONS.kb" /></el-icon><span v-if="!collapsed">知识库</span>
          </router-link>
          <el-popover v-if="moreGroups.length" v-model:visible="moreOpen" placement="right-start" :width="276" trigger="click"
                      popper-class="hh-navpop" :show-arrow="false" :offset="6">
            <template #reference>
              <button class="nitem" :class="{ on: moreActive }" type="button" :title="collapsed ? '更多' : ''" @keydown.esc="moreOpen = false">
                <el-icon><Menu /></el-icon><span v-if="!collapsed">更多</span><el-icon v-if="!collapsed" class="car" :size="12"><ArrowRight /></el-icon>
              </button>
            </template>
            <div @keydown.esc="moreOpen = false">
              <template v-for="g in moreGroups" :key="g.name">
                <div class="np-h">{{ g.name }}</div>
                <router-link v-for="it in g.items" :key="it.key" class="np-i" :class="{ on: route.name === it.key }" :to="it.path"
                             @click="moreOpen = false">
                  <el-icon :size="15"><component :is="it.icon" /></el-icon>{{ it.title }}
                </router-link>
              </template>
            </div>
          </el-popover>
        </template>

        <!-- 管理岗（无「对话」菜单）：沿用分组导航，登录直落职能页 -->
        <template v-else>
          <div v-for="g in groups" :key="g.name" class="grp">
            <div v-if="!collapsed" class="grp-name">{{ g.name }}</div>
            <router-link v-for="it in g.items" :key="it.key" :to="it.path" class="item" :class="{ on: route.name === it.key }"
                         :title="collapsed ? it.title : ''">
              <el-icon :size="collapsed ? 17 : 15" class="iicon"><component :is="it.icon" /></el-icon>
              <span v-if="!collapsed">{{ it.title }}</span>
            </router-link>
          </div>
        </template>
      </nav>

      <!-- 任务列表（原对话页自带的会话栏并入这里）：搜索 = 标题/正文内容检索；悬停出重命名铅笔 -->
      <div v-if="!collapsed && bench" class="tasks">
        <div class="thd">
          <span>任务 <small>({{ store.convs.length }})</small></span>
          <button class="mini" :class="{ on: searchOn }" type="button" title="搜索任务" @click="toggleSearch"><el-icon :size="14"><Search /></el-icon></button>
        </div>
        <div v-if="searchOn" class="srch">
          <el-input ref="srchEl" v-model="kw" placeholder="搜索标题或对话内容" clearable size="small" />
        </div>
        <div class="list" ref="listEl">
          <div v-for="(c, i) in shown" :key="c.id" class="trow" :class="{ on: c.id === store.convId }" role="button" :tabindex="i === stopIdx ? 0 : -1"
               :title="c.title || '未命名任务'" @click="openConv(c.id)" @keydown="rowKey($event, c, i)">
            <span class="tt">{{ c.title || '未命名任务' }}</span>
            <time>{{ c.created_at }}</time>
            <button class="ren" tabindex="-1" title="重命名（也可选中该行后按 F2）" @click.stop="renameConv(c)"><el-icon :size="12"><EditPen /></el-icon></button>
          </div>
          <div v-if="!shown.length" class="hh-empty hh-empty--bare">{{ kw ? (searching ? '搜索中…' : '没有匹配的任务') : '还没有任务' }}</div>
        </div>
      </div>

      <!-- 底部：通知 + 账户菜单（改密 / 外观 / 帮助与反馈 / 退出） -->
      <div v-if="!collapsed" class="foot">
        <el-popover v-model:visible="notifOpen" placement="top-end" :width="320" trigger="click" @show="loadNotif">
          <template #reference>
            <button class="nbtn" type="button" aria-label="站内通知" title="通知" @keydown.esc="notifOpen = false">
              <el-badge :value="unread" :max="99" :hidden="!unread"><el-icon :size="16"><Bell /></el-icon></el-badge>
            </button>
          </template>
          <div class="npop" @keydown.esc="notifOpen = false">
            <div class="nhead">
              <span>通知</span>
              <el-button v-if="unread" link size="small" @click="readAll">全部已读</el-button>
            </div>
            <el-empty v-if="!notifs.length" description="暂无通知" :image-size="44" />
            <div v-for="n in notifs" :key="n.id" class="nrow" :class="{ unread: !n.read }" @click="readOne(n)">
              <div class="nt">{{ n.title }}<small v-if="n.body"> · {{ n.body }}</small></div>
              <div class="nts">{{ n.ts }}</div>
            </div>
          </div>
        </el-popover>
        <el-popover v-model:visible="meOpen" placement="top-start" :width="216" trigger="click" popper-class="hh-navpop" :show-arrow="false">
          <template #reference>
            <button class="ucard" type="button" title="账户菜单" @keydown.esc="meOpen = false">
              <span class="av">{{ user?.display_name?.[0] }}</span>
              <span class="uinfo"><b>{{ user?.display_name }}</b><small>{{ user?.role_label }}</small></span>
            </button>
          </template>
          <div @click="meOpen = false" @keydown.esc="meOpen = false">
            <button class="np-i" type="button" @click="pwdDlg = true"><el-icon><Key /></el-icon>修改密码</button>
            <router-link class="np-i" to="/appearance"><el-icon><Brush /></el-icon>皮肤与外观</router-link>
            <router-link class="np-i" to="/help"><el-icon><HelpFilled /></el-icon>帮助与反馈</router-link>
            <div class="np-div" />
            <button class="np-i danger" type="button" @click="store.logout()"><el-icon><SwitchButton /></el-icon>退出登录</button>
          </div>
        </el-popover>
      </div>
      <button v-else class="uc-mini" type="button" :aria-label="`展开侧栏（${user?.display_name}）`" title="点击展开侧栏" @click="collapsed = false">
        <span class="av">{{ user?.display_name?.[0] }}</span>
      </button>

      <el-dialog v-model="pwdDlg" title="修改密码" width="400" @closed="pwd = { old: '', new: '' }">
        <el-form label-width="80px" @submit.prevent>
          <el-form-item label="原密码"><el-input v-model="pwd.old" type="password" show-password autocomplete="current-password" /></el-form-item>
          <el-form-item label="新密码"><el-input v-model="pwd.new" type="password" show-password autocomplete="new-password" placeholder="至少 8 位，且含数字" /></el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="pwdDlg = false">取消</el-button>
          <el-button type="primary" :loading="pwdBusy" @click="changePwd">确定</el-button>
        </template>
      </el-dialog>
    </aside>

    <div class="right">
      <main class="main" :class="{ bare: route.name === 'chat' }"><router-view /></main>
      <!-- 全局请求进度条：任何接口在途时出现（快于 140ms 的不闪） -->
      <div class="hh-progress" :class="{ on: prog.on, run: prog.run }" aria-hidden="true"><div class="bar" :style="{ width: prog.w + '%' }"></div></div>
    </div>
    <!-- 全局水印（D39）：涉密防截屏溯源，账号+姓名平铺；pointer-events:none 不挡操作 -->
    <div v-if="wmOn" class="gwm" aria-hidden="true" :style="{ backgroundImage: wmImg }"></div>
  </div>
</template>
<script setup>
/** 应用壳（2026-11-24 工作台改版，对标 WorkBuddy 类智能体工作台）：单侧栏 = 常用功能入口
 *  （新建任务 / 专家 / 技能 / 自动化 / 知识库 / 更多）+ 任务列表 + 通知与账户菜单。
 *  有「对话」菜单的账号走工作台形态——原对话页自带的会话栏并入这里，不再两条侧栏并排（小窗格下
 *  曾占掉近一半宽度）；管理岗（无对话菜单）沿用分组导航。另：全局水印（D39）、改密、
 *  登录顶替提示（D57/D59）、全局请求进度条（pending.js）、站内通知（D118，30s 轮询）。 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Fold, Odometer, ChatLineRound, User, Stamp, Collection, Brush, Timer, MagicStick, OfficeBuilding,
         Key, SetUp, Notebook, List, Tickets, Monitor, Reading, DocumentChecked, Setting, Picture, VideoCamera, Bell,
         Plus, Grid, Menu, ArrowRight, Search, EditPen, HelpFilled, SwitchButton } from '@element-plus/icons-vue'
import store from '../store'
import LogoMark from '../components/LogoMark.vue'
import { api, changePwd as changePwdApi, notifList, notifRead } from '../api'
import { pending } from '../pending'
import { PAGES } from '../router'
import { useTheme } from '../theme'

/** 菜单图标（收起态图标栏 / 展开态图标+文字） */
const ICONS = {
  dash: Odometer, chat: ChatLineRound,
  friends: User, approval: Stamp, kb: Collection, assistant: MagicStick,
  gent2i: Picture, genvid: VideoCamera, memory: Notebook,
  agenttasks: List, bid: Tickets, codelab: Monitor, research: Reading,
  org: OfficeBuilding, usersec: Key, roleperm: SetUp,
  audit: DocumentChecked, sysset: Setting, appearance: Brush, sched: Timer,
  help: HelpFilled
}

const route = useRoute()
const router = useRouter()
const user = computed(() => store.user)
const pwdDlg = ref(false), pwdBusy = ref(false)
const pwd = ref({ old: '', new: '' })

/** 全局水印（D39）：SVG 平铺——账号+姓名+内部，低透明度斜排；黑夜模式换亮灰 */
const wmOn = computed(() => store.user?.wm !== false)
const { state: themeState } = useTheme()
const wmImg = computed(() => {
  const t = `${user.value?.display_name || ''}（${user.value?.username || ''}）· 内部`
  const fill = themeState.mode === 'dark' ? 'rgba(205,210,220,0.08)' : 'rgba(128,134,150,0.10)'
  const svg = `<svg xmlns='http://www.w3.org/2000/svg' width='240' height='160'>` +
    `<text x='20' y='80' font-size='13' fill='${fill}' ` +
    `transform='rotate(-22 20 80)' font-family='sans-serif'>${t}</text></svg>`
  return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`
})
/** 侧栏收缩（图标 rail 态），状态本地记忆；收起态点徽标或底部头像展开 */
const collapsed = ref(localStorage.getItem('hh_side_collapsed') === '1')
// 收起/展开一律记忆：此前只有折叠按钮记忆，收起态点底部头像或徽标展开后，整页刷新又会收回去
watch(collapsed, v => localStorage.setItem('hh_side_collapsed', v ? '1' : '0'))
function toggle() { collapsed.value = !collapsed.value }
function goHome() { router.push('/') }

async function changePwd() {
  if (pwdBusy.value) return
  if (!pwd.value.old || !pwd.value.new) return ElMessage.warning('请填写原密码和新密码')
  if (!/^(?=.*\d).{8,}$/.test(pwd.value.new)) return ElMessage.warning('新密码至少 8 位，且要含数字')
  pwdBusy.value = true
  try {
    await changePwdApi({ old_password: pwd.value.old, new_password: pwd.value.new })
    pwdDlg.value = false; pwd.value = { old: '', new: '' }
    // 改密后旧会话即失效（auth.py 按 pwd_changed_at 吊销）——与其让下一次请求莫名跳登录，不如明确告知并回登录页
    ElMessage.success('密码已修改，请用新密码重新登录')
    setTimeout(() => { store.logout() }, 700)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { pwdBusy.value = false }
}

// ---------- 导航 ----------
const menus = computed(() => user.value?.menus || [])
const has = k => menus.value.includes(k)
/** 工作台形态＝有「对话」菜单的账号 */
const bench = computed(() => has('chat'))
const tab = computed(() => route.query.tab === 'skill' ? 'skill' : 'expert')   // 专家/技能两个入口共用一页
/** 「更多」里的分组（只列该账号有权限的页面） */
const MORE = [
  { name: '工作区', keys: ['dash', 'friends', 'approval', 'agenttasks', 'bid', 'research', 'codelab', 'gent2i', 'genvid'] },
  { name: '管理', keys: ['org', 'usersec', 'roleperm', 'audit', 'sysset', 'screen'] },
  { name: '个人', keys: ['memory'] }
]
const moreGroups = computed(() => {
  const out = []
  for (const g of MORE) {
    const items = g.keys.filter(k => menus.value.includes(k)).map(k => ({ key: k, ...PAGES[k], icon: ICONS[k] || Odometer }))
    if (items.length) out.push({ name: g.name, items })
  }
  return out
})
const moreActive = computed(() => moreGroups.value.some(g => g.items.some(it => it.key === route.name)))
const moreOpen = ref(false), meOpen = ref(false), notifOpen = ref(false)

/** 管理岗分组导航（无对话菜单的账号） */
const GROUPS = {
  dash: '工作区', chat: '工作区',
  friends: '工作区', kb: '知识与能力', assistant: '知识与能力',
  agenttasks: '工作区', bid: '工作区', codelab: '工作区', research: '工作区',
  gent2i: '知识与能力', genvid: '知识与能力',
  approval: '治理 · 管理账号', org: '治理 · 管理账号',
  usersec: '治理 · 管理账号', roleperm: '治理 · 管理账号', audit: '治理 · 管理账号',
  sched: '工作区', sysset: '系统 · 管理账号', screen: '洞察', appearance: '偏好 · 个性化',
  memory: '偏好 · 个性化', help: '偏好 · 个性化'
}
const groups = computed(() => {
  const m = {}
  // 外观与帮助放行所有登录账号；三员的内置菜单本身就含外观——去重，否则侧栏出现两个「皮肤与外观」
  const keys = [...new Set([...menus.value, 'appearance', 'help'])]
  for (const k of keys) {
    const p = PAGES[k]
    if (!p) continue
    let g = GROUPS[k] || '其他'
    // 业务岗担任组长时处理内容审（审批中心），归入工作区避免误读为管理入口
    if (k === 'approval' && user.value?.role !== 'sec') g = '工作区'
    ;(m[g] = m[g] || []).push({ key: k, ...p, icon: ICONS[k] || Odometer })
  }
  return Object.entries(m).map(([name, items]) => ({ name, items }))
})

/** 侧栏「新建任务」：已在对话页＝明确要一个干净的新任务（发信号让 Chat.vue 清空上下文）；
 *  从别的页面过来＝只做跳转——新挂载的对话页会恢复没发出去的草稿（D125：打了半句去别的页再回来不丢） */
function newTask() {
  if (route.name === 'chat') {
    if (route.query.conv) router.replace('/chat')
    store.newTick++
    return
  }
  router.push('/chat')
}
function openConv(id) { router.push({ path: '/chat', query: { conv: id } }) }
const renameConv = c => store.renameConv(c)

/** 任务列表键盘漫游（roving tabindex）：整个列表只占一个 Tab 停靠点，↑↓ 在行间移动、Enter/空格打开、
 *  F2 重命名（铅笔 tabindex=-1，不再参与 Tab——此前 77 行 + 78 支铅笔要按 177 次 Tab 才能到输入框） */
const listEl = ref()
const stopId = ref(null)
const stopIdx = computed(() => {
  const i = shown.value.findIndex(c => c.id === (stopId.value ?? store.convId))
  return i < 0 ? 0 : i
})
function rowKey(e, c, i) {
  if (e.target !== e.currentTarget) return   // 焦点在行内铅笔上：交给按钮自己处理
  const n = shown.value.length
  if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
    e.preventDefault()
    const j = e.key === 'Home' ? 0 : e.key === 'End' ? n - 1 : (i + (e.key === 'ArrowDown' ? 1 : n - 1)) % n
    stopId.value = shown.value[j].id
    nextTick(() => listEl.value?.querySelectorAll('.trow')[j]?.focus())
  } else if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault(); openConv(c.id)
  } else if (e.key === 'F2') {
    e.preventDefault(); renameConv(c)
  }
}

// ---------- 任务列表（搜索 = 服务端标题+正文内容检索，300ms 防抖）----------
const kw = ref(''), searchOn = ref(false), hits = ref([]), searching = ref(false)
const srchEl = ref()
let _searchTimer = null, _searchSeq = 0
watch(kw, v => {
  clearTimeout(_searchTimer)
  const s = v.trim(), seq = ++_searchSeq
  if (!s) { hits.value = []; searching.value = false; return }
  searching.value = true
  _searchTimer = setTimeout(async () => {
    // 只认最新一次关键词的结果：先发后到的旧结果不许盖掉新结果
    try { const r = await api(`/api/chat/search?q=${encodeURIComponent(s)}`, { silent: true }); if (seq === _searchSeq) hits.value = r }
    catch (e) { if (seq === _searchSeq) hits.value = [] } finally { if (seq === _searchSeq) searching.value = false }
  }, 300)
})
/** 无关键词时按时间倒序列出全部最近任务。同名任务也是各自独立的任务——按标题去重会把它们
 *  藏起来（实测重度账号最近 100 个任务里有 70 个因此不在列表里），标题栏的数字也对不上 */
const shown = computed(() => kw.value.trim() ? hits.value : store.convs)
async function toggleSearch() {
  searchOn.value = !searchOn.value
  if (!searchOn.value) kw.value = ''
  else nextTick(() => srchEl.value?.focus?.())
}

onMounted(async () => {
  // 每次进壳都刷新一次用户信息：后端菜单变更（如新增页面）即时同步，避免旧会话菜单缺项
  // （store.loadMe 发现账号处于「管理员已重置口令」状态时会打开强制改密对话框——带着受限令牌
  //   刷新页面 / 直接输网址进来的情形）
  try { await store.loadMe() } catch (e) { /* 静默：离线时沿用缓存 */ }
  // 登录顶替提示（D57/D59）：登录页弹 toast 会被跳转打断——落到这里再显示
  const kicked = sessionStorage.getItem('hh_login_kicked')
  if (kicked) {
    sessionStorage.removeItem('hh_login_kicked')
    ElMessage.info(`已登录（同账号单点在线：已顶替 ${kicked} 个其他设备的登录）`)
  }
  if (bench.value) store.loadConvs()
  // 站内通知：进壳即拉一次 + 30s 轮询未读数（失败静默——通知不可用不挡应用）
  loadNotif()
  notifTimer = setInterval(loadNotif, 30000)
})
onBeforeUnmount(() => { if (notifTimer) clearInterval(notifTimer) })

// ---------- 全局请求进度条 ----------
const prog = reactive({ on: false, run: false, w: 0 })
let progDelay = null, progHide = null
watch(() => pending.n, n => {
  clearTimeout(progHide)
  if (n > 0) {
    if (prog.on) return
    // 并发请求一先一后结束时 n 会从 2→1 再进本分支：上一枚延迟定时器还挂着，不清就会在
    // 全部请求结束之后才到点，把进度条点亮成 72%，而再没有请求来触发隐藏（卡死）
    clearTimeout(progDelay)
    // 定时器到点时再确认一次确实还有请求在途（双保险：迟到的定时器点不亮）
    progDelay = setTimeout(() => { if (pending.n > 0) { prog.on = true; prog.run = true; prog.w = 72 } }, 140)   // 快请求不闪
  } else {
    clearTimeout(progDelay)
    if (!prog.on) return
    prog.run = false; prog.w = 100
    progHide = setTimeout(() => { prog.on = false; prog.w = 0 }, 280)
  }
})

// ---------- 站内通知（智能任务/生成任务完成的统一落点）----------
const unread = ref(0)
const notifs = ref([])
let notifTimer = null
async function loadNotif() {
  try {
    const r = await notifList()
    unread.value = r.unread || 0
    notifs.value = r.items || []
  } catch (e) { /* 静默 */ }
}
async function readAll() {
  try { await notifRead(); await loadNotif() } catch (e) { /* 静默 */ }
}
async function readOne(n) {
  if (n.read) return
  try {
    await notifRead([n.id])
    n.read = 1
    unread.value = Math.max(0, unread.value - 1)
  } catch (e) { /* 静默 */ }
}
</script>
<style scoped>
.shell { display: grid; grid-template-columns: auto 1fr; height: 100vh; overflow: hidden; }
.side { width: 236px; background: var(--hh-side); border-right: 1px solid var(--hh-border); display: flex; flex-direction: column;
  padding: 14px 10px 12px; min-height: 0; overflow: hidden; transition: width var(--hh-t) var(--hh-ease); }
.side.collapsed { width: 60px; padding: 14px 8px; }
.brand { flex: none; display: flex; align-items: center; gap: 9px; padding: 2px 4px 12px; color: var(--hh-ink); }
.side.collapsed .brand { justify-content: center; padding-left: 0; padding-right: 0; }
.brand .bt { flex: 1; min-width: 0; font-family: var(--hh-serif); font-size: 15px; font-weight: 500; letter-spacing: .03em;
  white-space: nowrap; overflow: hidden; cursor: pointer; }
.fold { width: 26px; height: 26px; flex: none; border: 0; border-radius: 7px; background: transparent; color: var(--hh-text3);
  cursor: pointer; display: flex; align-items: center; justify-content: center; }
.fold:hover { background: var(--hh-hover); color: var(--hh-text); }

/* 导航 */
nav { flex: 1; min-height: 0; overflow-y: auto; }
nav.bench { flex: none; max-height: 48%; overflow-y: auto; }
.nitem { display: flex; align-items: center; gap: 10px; height: 38px; margin-bottom: 3px; padding: 0 10px; border: 1px solid transparent; background: transparent;
  border-radius: 10px; color: var(--hh-text); font-size: 13.5px; font-weight: 500; text-decoration: none; }
.nitem:hover { background: var(--hh-hover); color: var(--hh-ink); }
.nitem.on { background: var(--hh-primary-tint); color: var(--hh-primary); }
.nitem .el-icon { flex: none; color: var(--hh-text2); }
.nitem.on .el-icon { color: var(--hh-primary); }
.nitem.new { background: var(--hh-surface); border-color: var(--hh-border); box-shadow: var(--hh-shadow-sm); font-weight: 600; }
.nitem.new .el-icon { color: var(--hh-primary); }
.nitem.new.on { border-color: rgba(var(--hh-primary-rgb), .35); }
.nitem .car { margin-left: auto; color: var(--hh-text3); }
.side.collapsed .nitem { justify-content: center; padding: 0; }
.side.collapsed nav.bench { max-height: 60%; }

/* 管理岗分组导航 */
.side.collapsed .grp { margin-top: 8px; padding-top: 8px; border-top: 1px dashed var(--hh-border); }
.side.collapsed .grp:first-child { margin-top: 0; padding-top: 0; border-top: 0; }
.grp-name { padding: 20px 10px 6px; font-size: 11px; font-weight: 500; letter-spacing: .04em; color: var(--hh-text3); }
.item { display: flex; align-items: center; gap: 9px; margin-bottom: 2px; padding: 8px 10px; border-radius: 8px;
  color: var(--hh-text2); font-size: 13px; font-weight: 500; text-decoration: none; }
.item .iicon { flex: none; }
.item:hover { background: var(--hh-hover); color: var(--hh-text); }
.item.on { background: var(--hh-primary-tint); color: var(--hh-primary); }
.side.collapsed .item { justify-content: center; padding: 10px 0; gap: 0; }

/* 任务列表 */
.tasks { flex: 1; min-height: 0; display: flex; flex-direction: column; padding-top: 10px; }
.thd { flex: none; display: flex; align-items: center; justify-content: space-between; padding: 0 4px 0 10px;
  font-size: 12.5px; font-weight: 600; color: var(--hh-text2); }
.thd small { font-weight: 400; color: var(--hh-text3); }
.mini { width: 26px; height: 26px; border: 0; border-radius: 7px; background: none; color: var(--hh-text3); cursor: pointer;
  display: flex; align-items: center; justify-content: center; }
.mini:hover, .mini.on { background: var(--hh-hover); color: var(--hh-ink); }
.srch { flex: none; padding: 6px 4px 2px; }
.list { flex: 1; min-height: 0; overflow-y: auto; padding: 4px 0; }
.trow { position: relative; display: flex; align-items: center; gap: 8px; height: 34px; padding: 0 8px 0 10px; border-radius: 8px; cursor: pointer; }
.trow:hover, .trow.on { background: var(--hh-hover); }
.trow.on { box-shadow: inset 2px 0 0 var(--hh-primary); }
.trow .tt { flex: 1; min-width: 0; font-size: 13px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.trow.on .tt { color: var(--hh-primary); }
.trow time { flex: none; font-size: 11px; color: var(--hh-text3); }
.trow .ren { position: absolute; right: 6px; display: flex; align-items: center; justify-content: center; width: 24px; height: 24px;
  border: 0; border-radius: 6px; background: var(--hh-hover); color: var(--hh-text3); cursor: pointer; opacity: 0;
  transition: opacity var(--hh-t) var(--hh-ease); }
.trow:hover .ren, .trow.on .ren, .trow:focus-within .ren { opacity: 1; }
.trow .ren:hover { color: var(--hh-primary); }
.tasks .hh-empty { padding: 14px 0; }

/* 底部：通知 + 账户 */
.foot { flex: none; display: flex; align-items: center; gap: 6px; margin-top: 8px; padding-top: 10px; border-top: 1px solid var(--hh-border); }
.nbtn { flex: none; position: relative; width: 36px; height: 36px; border: 1px solid var(--hh-border); border-radius: 10px; background: var(--hh-surface);
  color: var(--hh-text2); cursor: pointer; display: flex; align-items: center; justify-content: center; }
.nbtn:hover { background: var(--hh-hover); color: var(--hh-ink); }
/* 未读角标锚定到 36px 按钮而非 16px 图标，并缩小尺寸，避免盖住铃铛、压到右侧头像 */
.nbtn :deep(.el-badge) { position: static; }
.nbtn :deep(.el-badge__content.is-fixed) { top: -8px; right: -4px; transform: none; height: 16px; line-height: 16px; padding: 0 5px; font-size: 10.5px; }
.ucard { flex: 1; min-width: 0; display: flex; align-items: center; gap: 9px; height: 40px; padding: 0 8px 0 4px; border: 0; border-radius: 10px;
  background: none; cursor: pointer; text-align: left; }
.ucard:hover { background: var(--hh-hover); }
.av { width: 30px; height: 30px; border-radius: 50%; background: var(--hh-ink); color: var(--hh-bg); display: flex; align-items: center;
  justify-content: center; font-size: 12.5px; font-weight: 600; flex: none; }
.uinfo { flex: 1; min-width: 0; }
.uinfo b { display: block; font-size: 12.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.uinfo small { display: block; font-size: 11px; color: var(--hh-text3); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.uc-mini { flex: none; display: flex; justify-content: center; padding: 10px 0 2px; border: 0; background: none; cursor: pointer; }
.uc-mini .av { transition: box-shadow var(--hh-t) var(--hh-ease), transform var(--hh-t) var(--hh-ease); }
.uc-mini:hover .av { box-shadow: 0 0 0 3px var(--hh-primary-tint); transform: scale(1.06); }

/* 主区 */
.right { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; }
/* D158：主区滚动条槽位常驻——内容在一屏上下切换（展开/收起详情）时纵向滚动条出现又消失，
   可视宽度跟着变，居中的页面内容就左右挪 8px。槽位预留后宽度恒定；不支持该属性的旧内核退回常显滚动条 */
.main { flex: 1; overflow-y: auto; padding: 20px 22px; scrollbar-gutter: stable; }
@supports not (scrollbar-gutter: stable) { .main { overflow-y: scroll; } }
.main.bare { padding: 0; overflow: hidden; scrollbar-gutter: auto; }   /* 对话（任务工作台）页自己铺满（不留滚动条槽） */
.gwm { position: fixed; inset: 0; z-index: 2100; pointer-events: none; background-repeat: repeat; background-size: 240px 160px; }

/* 通知弹层 */
.npop { max-height: 320px; overflow-y: auto; margin: -4px -8px; }
.nhead { display: flex; align-items: center; justify-content: space-between; padding: 0 4px 6px; border-bottom: 1px solid var(--hh-border);
  font-size: 13px; font-weight: 600; }
.nrow { padding: 8px 6px; border-radius: 6px; cursor: pointer; }
.nrow:hover { background: var(--hh-hover); }
.nrow.unread .nt { font-weight: 600; }
.nt { font-size: 12.5px; line-height: 1.5; word-break: break-all; }
.nt small { font-weight: 400; color: var(--hh-text3); }
.nts { margin-top: 2px; font-size: 11px; color: var(--hh-text3); }
</style>
