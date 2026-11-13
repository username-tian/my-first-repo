<template>
  <div class="shell">
    <aside class="side" :class="{ collapsed }">
      <div class="brand">
        <LogoMark :size="28" style="flex:none" />
        <span v-if="!collapsed" class="bt">瀚海明微</span>
        <button class="fold" :title="collapsed ? '展开侧栏' : '收起侧栏'" @click="toggle">
          <el-icon><Fold v-if="!collapsed" /><Expand v-else /></el-icon>
        </button>
      </div>
      <nav>
        <div v-for="g in groups" :key="g.name" class="grp">
          <div v-if="!collapsed" class="grp-name">{{ g.name }}</div>
          <router-link v-for="it in g.items" :key="it.key" :to="it.path"
                       class="item" :class="{ on: route.name === it.key }"
                       :title="collapsed ? it.title : ''">
            <el-icon :size="collapsed ? 17 : 15" class="iicon"><component :is="it.icon" /></el-icon>
            <span v-if="!collapsed">{{ it.title }}</span>
          </router-link>
        </div>
      </nav>
      <div class="usercard" v-if="!collapsed">
        <div class="uc-top">
          <div class="av">{{ user?.display_name?.[0] }}</div>
          <div class="uinfo">
            <div class="nm">{{ user?.display_name }} · {{ user?.dept || '无部门' }}</div>
            <div class="rl">{{ user?.role_label }}</div>
          </div>
        </div>
        <div class="ucmd">
          <el-button link size="small" @click="pwdDlg = true">改密</el-button>
          <span class="sep">·</span>
          <el-button link size="small" @click="store.logout()">退出</el-button>
        </div>
      </div>
      <button v-else class="uc-mini" type="button"
              :title="`${user?.display_name} · 点击展开侧栏（改密/退出）`"
              :aria-label="`展开侧栏（${user?.display_name}）`" @click="collapsed = false">
        <div class="av">{{ user?.display_name?.[0] }}</div>
      </button>
      <el-dialog v-model="pwdDlg" title="修改密码" width="400">
        <el-form label-width="80px">
          <el-form-item label="原密码"><el-input v-model="pwd.old" type="password" show-password /></el-form-item>
          <el-form-item label="新密码"><el-input v-model="pwd.new" type="password" show-password placeholder="至少 8 位且含数字" /></el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="pwdDlg = false">取消</el-button>
          <el-button type="primary" @click="changePwd">确定</el-button>
        </template>
      </el-dialog>
    </aside>
    <div class="right">
      <main class="main"><router-view /></main>
    </div>
    <!-- 全局水印（D39，gap#3）：涉密防截屏溯源，账号+姓名平铺；pointer-events:none 不挡操作 -->
    <div v-if="wmOn" class="gwm" aria-hidden="true" :style="{ backgroundImage: wmImg }"></div>
  </div>
</template>
<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Fold, Expand, Odometer, ChatLineRound, User, Stamp, Collection, Brush, Timer, Platform,
         MagicStick, OfficeBuilding, Key, SetUp,
         DocumentChecked, Setting } from '@element-plus/icons-vue'
import store from '../store'
import LogoMark from '../components/LogoMark.vue'
import { api } from '../api'
import { PAGES } from '../router'
import { useTheme } from '../theme'

/** 菜单图标：收起为图标栏、展开为图标+文字 */
const ICONS = {
  dash: Odometer, chat: ChatLineRound,
  friends: User, approval: Stamp, kb: Collection, assistant: MagicStick,
  org: OfficeBuilding, usersec: Key, roleperm: SetUp,
  audit: DocumentChecked, sysset: Setting, appearance: Brush, sched: Timer, codelab: Platform
}

const route = useRoute()
const user = computed(() => store.user)
const pwdDlg = ref(false)
const pwd = ref({ old: '', new: '' })

/** 全局水印（D39）：SVG 平铺——账号+姓名+内部，低透明度斜排；黑夜模式换亮灰（暗底上深灰不可见） */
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
/** 侧栏收缩（图标 rail 态），状态本地记忆 */
const collapsed = ref(localStorage.getItem('hh_side_collapsed') === '1')
function toggle() {
  collapsed.value = !collapsed.value
  localStorage.setItem('hh_side_collapsed', collapsed.value ? '1' : '0')
}

async function changePwd() {
  try {
    const r = await api('/api/me/password', { method: 'POST',
      body: { old_password: pwd.value.old, new_password: pwd.value.new } })
    ElMessage.success(r.msg)
    pwdDlg.value = false; pwd.value = { old: '', new: '' }
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

const GROUPS = {
  dash: '工作区', chat: '工作区',
  friends: '工作区', kb: '知识与能力', assistant: '知识与能力',
  approval: '治理 · 管理账号', org: '治理 · 管理账号',
  usersec: '治理 · 管理账号', roleperm: '治理 · 管理账号', audit: '治理 · 管理账号',
  sched: '工作区', codelab: '工作区',
  sysset: '系统 · 管理账号', screen: '洞察', appearance: '偏好 · 个性化'
}
const groups = computed(() => {
  const menus = store.user?.menus || []
  const m = {}
  for (const [k, p] of Object.entries(PAGES)) {
    if (!menus.includes(k)) continue
    let g = GROUPS[k] || '其他'
    // 业务岗担任组长时处理内容审（审批中心），归入工作区避免误读为管理入口
    if (k === 'approval' && store.user?.role !== 'sec') g = '工作区'
    ;(m[g] = m[g] || []).push({ key: k, ...p, icon: ICONS[k] || Odometer })
  }
  return Object.entries(m).map(([name, items]) => ({ name, items }))
})
onMounted(async () => {
  // 每次进壳都刷新一次用户信息：后端菜单变更（如新增页面）即时同步，避免旧会话菜单缺项
  try { await store.loadMe() } catch (e) { /* 静默：离线时沿用缓存 */ }
  // 登录顶替提示（D57/D59）：登录页弹 toast 会被跳转打断——落到这里再显示
  const kicked = sessionStorage.getItem('hh_login_kicked')
  if (kicked) {
    sessionStorage.removeItem('hh_login_kicked')
    ElMessage.info(`已登录（同账号单点在线：已顶替 ${kicked} 个其他设备的登录）`)
  }
})
</script>
<style scoped>
.shell { display: grid; grid-template-columns: auto 1fr; height: 100vh; overflow: hidden; }
.side { width: 216px; background: var(--hh-side); border-right: 1px solid var(--hh-border); display: flex; flex-direction: column; padding: 14px 10px; min-height: 0; overflow: hidden; transition: width .18s ease; }
.side.collapsed { width: 60px; padding: 14px 8px; }
.brand { font-family: var(--hh-serif); font-size: 15px; font-weight: 500; letter-spacing: .02em; display: flex; gap: 9px; align-items: center; padding: 2px 4px 14px; flex: none; color: var(--hh-ink); }
.brand .bt { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; }
.fold { width: 26px; height: 26px; flex: none; border: 0; background: transparent; border-radius: 7px; color: var(--hh-text3); cursor: pointer; display: flex; align-items: center; justify-content: center; }
.fold:hover { background: var(--hh-hover); color: var(--hh-text); }
.mark { width: 28px; height: 28px; border-radius: 8px; background: var(--hh-primary); color: #fff; font-family: var(--hh-serif); display: flex; align-items: center; justify-content: center; font-size: 13px; flex: none; }
.side.collapsed .grp { margin-top: 8px; border-top: 1px dashed var(--hh-border); padding-top: 8px; }
.side.collapsed .grp:first-child { border-top: 0; margin-top: 0; padding-top: 0; }
.uc-mini { flex: none; display: flex; justify-content: center; padding: 10px 0 2px; border: 0; background: none; cursor: pointer; font-family: inherit; }
.uc-mini .av { transition: box-shadow .15s ease, transform .15s ease; }
.uc-mini:hover .av { box-shadow: 0 0 0 3px var(--hh-primary-tint); transform: scale(1.06); }
nav { flex: 1; overflow-y: auto; min-height: 0; }
nav::-webkit-scrollbar { width: 6px; }
nav::-webkit-scrollbar-thumb { background: var(--hh-scroll); border-radius: 999px; }
.grp-name { font-size: 11px; font-weight: 500; letter-spacing: .04em; color: var(--hh-text3); padding: 20px 10px 6px; }
.item { display: flex; align-items: center; gap: 9px; padding: 8px 10px; border-radius: 8px; font-size: 13px; font-weight: 500; color: var(--hh-text2); margin-bottom: 2px; }
.item .iicon { flex: none; }
.item:hover { background: var(--hh-hover); color: var(--hh-text); }
.item.on { background: var(--hh-primary-tint); color: var(--hh-primary); font-weight: 500; }
.side.collapsed .item { justify-content: center; padding: 10px 0; gap: 0; }
.usercard { border: 1px solid var(--hh-border); background: var(--hh-surface); border-radius: 10px; padding: 10px 11px 4px; flex: none; margin-top: 8px; }
.uc-top { display: flex; align-items: center; gap: 9px; }
.ucmd { display: flex; justify-content: flex-end; align-items: center; gap: 2px; border-top: 1px dashed var(--hh-border); margin-top: 6px; padding: 2px 0 4px; }
.ucmd .sep { color: var(--hh-text3); font-size: 11px; }
.av { width: 30px; height: 30px; border-radius: 999px; background: var(--hh-ink); color: var(--hh-bg); display: flex; align-items: center; justify-content: center; font-size: 12.5px; font-weight: 600; flex: none; }
.uinfo { flex: 1; min-width: 0; }
.nm { font-size: 12.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rl { font-size: 10.5px; color: var(--hh-text3); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.right { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.main { flex: 1; overflow-y: auto; padding: 20px 22px; }
.gwm { position: fixed; inset: 0; z-index: 2100; pointer-events: none;
  background-repeat: repeat; background-size: 240px 160px; }
</style>
