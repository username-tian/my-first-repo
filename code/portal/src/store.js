import { reactive } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from './api'
import { pwdGate } from './pwdgate'

// 本地缓存的用户信息解析失败（脏数据）时回退为未登录，而不是在模块加载期抛错白屏
function cachedUser() {
  try { return JSON.parse(localStorage.getItem('hanhai_user') || 'null') } catch (e) { return null }
}

const store = reactive({
  user: cachedUser(),
  // ---------- 任务（对话）列表：2026-11-24 工作台改版起由应用侧栏承载，Chat.vue 与 Layout.vue 共用 ----------
  convs: [],            // /api/chat/history 原始列表（新→旧）
  convId: null,         // 当前打开的任务；侧栏据此高亮、「新建任务」据此判断是否在首页
  newTick: 0,           // 侧栏「新建任务」信号：已在 /chat 时 Chat.vue 监听它回到新任务页
  // ---------- 内置专家卡片（D156）：文案在后端 experts.py 维护一份，这里缓存一次（首页入口 / 专家页 / 气泡回显共用）----------
  experts: [],
  async loadExperts() {
    if (this.experts.length) return this.experts
    try { this.experts = await api('/api/experts', { silent: true }) } catch (e) { /* 取不到就先不显示内置专家 */ }
    return this.experts
  },
  expertOf(key) { return this.experts.find(e => e.key === key) || null },
  async loadConvs() {
    try { this.convs = await api('/api/chat/history', { silent: true }) } catch (e) { /* 离线沿用旧列表 */ }
    return this.convs
  },
  /** 重命名任务（侧栏铅笔）：弹层改标题 → 服务端 PATCH。取消无事；失败如实提示（此前与取消一并吞掉） */
  async renameConv(c) {
    try {
      const { value } = await ElMessageBox.prompt('新标题（1-40 字）', '重命名', {
        inputValue: c.title || '', confirmButtonText: '保存', cancelButtonText: '取消',
        inputValidator: v => ((v || '').trim() && v.trim().length <= 40) || '标题须在 1-40 字之间'
      })
      const r = await api(`/api/chat/convs/${c.id}`, { method: 'PATCH', body: { title: value.trim() } })
      c.title = r.title
      ElMessage.success('已重命名')
    } catch (e) {
      if (e !== 'cancel' && e !== 'close') ElMessage.error(String(e.message || e))
    }
  },
  async loadMe() {
    this.user = await api('/api/me')
    localStorage.setItem('hanhai_user', JSON.stringify(this.user))
    // 管理员重置了口令（账号 reset 状态）：受限令牌只能改口令——直接弹「请设置新口令」
    if (this.user?.pwd_must_change) pwdGate.on = true
  },
  async logout() {
    // 登出先通知后端：吊销当前会话并入审计链。此前只清本地存储——令牌在到期前
    // （最长 60 分钟）仍然有效，登出动作也不入审计。通知失败（离线、后端未升级
    // 无此接口）不阻断本地登出；请求限 3 秒，不让界面干等
    pwdGate.on = false
    const t = localStorage.getItem('hanhai_token')
    if (t) {
      const ac = new AbortController()
      const timer = setTimeout(() => ac.abort(), 3000)
      try {
        await fetch('/api/auth/logout', { method: 'POST', keepalive: true,
          headers: { Authorization: 'Bearer ' + t }, signal: ac.signal })
      } catch (e) { /* 后端不可达：仍然完成本地登出 */ }
      clearTimeout(timer)
    }
    localStorage.removeItem('hanhai_user')
    localStorage.removeItem('hanhai_token')
    location.href = '/login'
  }
})
export default store
