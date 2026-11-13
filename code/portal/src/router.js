import { createRouter, createWebHistory } from 'vue-router'
import { getToken } from './api'
import store from './store'
import Login from './views/Login.vue'
import Layout from './views/Layout.vue'

const PAGES = {
  dash:      { title: '工作台',   path: '/dash',      c: () => import('./views/Dash.vue') },
  chat:      { title: '对话',     path: '/chat',      c: () => import('./views/Chat.vue') },
  kb:        { title: '知识库',   path: '/kb',        c: () => import('./views/Kb.vue') },
  friends:   { title: '好友',     path: '/friends',   c: () => import('./views/Friends.vue') },
  assistant: { title: '助手与技能', path: '/assistant', c: () => import('./views/Assistant.vue') },
  approval:  { title: '审批中心', path: '/approval',  c: () => import('./views/Approval.vue') },
  org:       { title: '组织与团队', path: '/org',     c: () => import('./views/Org.vue') },
  usersec:   { title: '用户管理', path: '/usersec', c: () => import('./views/UserSec.vue') },
  roleperm:  { title: '角色与权限', path: '/roleperm', c: () => import('./views/RolePerm.vue') },
  audit:     { title: '审计中心', path: '/audit',     c: () => import('./views/Audit.vue') },
  sysset:    { title: '系统设置', path: '/sysset',    c: () => import('./views/SysSet.vue') },
  screen:    { title: '数据大屏', path: '/screen',    c: () => import('./views/Screen.vue') },
  appearance:{ title: '皮肤与外观', path: '/appearance', c: () => import('./views/Appearance.vue') },
  sched:    { title: '定时任务', path: '/sched',    c: () => import('./views/Sched.vue') },
  codelab:  { title: '代码工坊', path: '/codelab',  c: () => import('./views/CodeLab.vue') }
}

const routes = [
  { path: '/login', component: Login },
  // 数据大屏：顶层路由（不套应用壳，整屏展示）
  { path: '/screen', name: 'screen', component: PAGES.screen.c },
  {
    path: '/',
    component: Layout,
    // 动态首页：取该角色菜单里的第一个页面（三员无工作台，登录直落职能页）
    redirect: () => {
      const first = (store.user?.menus || []).find(m => PAGES[m])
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
  if (to.name && !['appearance', 'sched', 'codelab'].includes(to.name) && store.user && !store.user.menus.includes(to.name)) {
    const fallback = store.user.menus.find(m => PAGES[m])
    return fallback ? { path: PAGES[fallback].path } : '/login'
  }
})

export default router
export { PAGES }
