import { createRouter, createWebHistory } from 'vue-router'
import { getToken } from './api'
import store from './store'
import Login from './views/Login.vue'
import Layout from './views/Layout.vue'

const PAGES = {
  dash:      { title: '工作台',   path: '/dash',      c: () => import('./views/Dash.vue') },
  chat:      { title: '对话',     path: '/chat',      c: () => import('./views/Chat.vue') },
  kb:        { title: '知识库',   path: '/kb',        c: () => import('./views/Kb.vue') },
  bid:       { title: '标书工作台', path: '/bid',    c: () => import('./views/Bid.vue') },
  friends:   { title: '好友',     path: '/friends',   c: () => import('./views/Friends.vue') },
  assistant: { title: '专家与技能', path: '/assistant', c: () => import('./views/Assistant.vue') },  // 2026-11-24：助手改称专家，与侧栏两个入口对应
  approval:  { title: '审批中心', path: '/approval',  c: () => import('./views/Approval.vue') },
  org:       { title: '组织与团队', path: '/org',     c: () => import('./views/Org.vue') },
  usersec:   { title: '用户管理', path: '/usersec', c: () => import('./views/UserSec.vue') },
  roleperm:  { title: '角色与权限', path: '/roleperm', c: () => import('./views/RolePerm.vue') },
  audit:     { title: '审计中心', path: '/audit',     c: () => import('./views/Audit.vue') },
  sysset:    { title: '系统设置', path: '/sysset',    c: () => import('./views/SysSet.vue') },
  screen:    { title: '数据大屏', path: '/screen',    c: () => import('./views/Screen.vue') },
  appearance:{ title: '皮肤与外观', path: '/appearance', c: () => import('./views/Appearance.vue') },
  sched:     { title: '自动化',   path: '/sched',     c: () => import('./views/Sched.vue') },      // 2026-11-24：定时任务并入「自动化」
  gent2i:    { title: '文转图',   path: '/gent2i',   c: () => import('./views/Gen.vue') },
  genvid:    { title: '视频制作', path: '/genvid',   c: () => import('./views/Gen.vue') },
  memory:    { title: '我的记忆', path: '/memory',   c: () => import('./views/Memory.vue') },  // F-B（D98）
  agenttasks: { title: '智能任务', path: '/agenttasks', c: () => import('./views/AgentTasks.vue') },  // D118（D107 后台任务的前端落点）
  codelab:   { title: '代码工坊', path: '/codelab',   c: () => import('./views/CodeLab.vue') },  // D120 恢复（受控开关：默认不配角色，sec 在角色与权限开放）
  research:  { title: '科研工作台', path: '/research',  c: () => import('./views/Research.vue') },   // D123 科研工作台
  // 帮助与反馈（2026-11-24）：放行所有登录账号（与外观页同），不配菜单——入口在侧栏账户菜单
  help:      { title: '帮助与反馈', path: '/help',    c: () => import('./views/Help.vue') }
}

const routes = [
  { path: '/login', component: Login },
  // 数据大屏：顶层路由（不套应用壳，整屏展示）
  { path: '/screen', name: 'screen', component: PAGES.screen.c },
  {
    path: '/',
    component: Layout,
    // 动态首页：有对话菜单的账号直落「新建任务」（2026-11-24 工作台改版，原为菜单首项）；
    // 三员无对话菜单，仍直落职能页
    redirect: () => {
      const ms = store.user?.menus || []
      const first = ms.includes('chat') ? 'chat' : ms.find(m => PAGES[m])
      return first ? PAGES[first].path : '/login'
    },
    children: Object.entries(PAGES).filter(([k]) => k !== 'screen').map(([k, p]) => ({
      path: p.path.slice(1), name: k, component: p.c,
      meta: { key: k, title: p.title }
    }))
  },
  { path: '/:x(.*)', redirect: '/' }
]

const router = createRouter({ history: createWebHistory(), routes })

router.beforeEach(to => {
  if (to.path !== '/login' && !getToken()) return '/login'
  // 个人偏好与工具页放行所有登录账号；数据大屏走菜单校验（仅管理账号，D17）
  if (to.name && !['appearance', 'sched', 'help'].includes(to.name) && store.user && !store.user.menus.includes(to.name)) {
    const fallback = store.user.menus.find(m => PAGES[m])
    return fallback ? { path: PAGES[fallback].path } : '/login'
  }
})

export default router
export { PAGES }
