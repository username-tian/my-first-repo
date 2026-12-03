<template>
  <div class="login-wrap">
    <!-- 左：档案封皮式品牌栏 -->
    <aside class="brand-side">
      <LogoMark :size="52" class="seal" />
      <h1 class="brand">瀚海明微</h1>
      <div class="py">HANHAI&nbsp;MINGWEI</div>
      <div class="divline" aria-hidden="true"></div>
      <p class="tagline">大模型智能体一体机 · 模型 / 知识库 / 审计 全栈私有化</p>
      <div class="foot">
        <div class="fv">瀚海明微 AI 一体机 <span class="fver">v{{ appVersion }}</span></div>
        <div>内网专用 · 未接入任何外部网络</div>
        <div class="fc">© 2026 瀚海明微</div>
      </div>
    </aside>

    <!-- 右：登录表单 -->
    <section class="form-side">
      <div class="login-card">
        <h2 class="ft">登录</h2>
        <el-form @submit.prevent="doLogin">
          <el-input v-model="username" placeholder="账号" size="large" aria-label="账号"
                    autocomplete="username" name="username" class="fld" @keyup.enter="doLogin" />
          <el-input v-model="password" type="password" placeholder="密码" size="large" show-password
                    aria-label="密码" autocomplete="current-password" name="password" @keyup.enter="doLogin" />
          <el-button type="primary" size="large" class="go" :loading="loading" @click="doLogin">登 录</el-button>
        </el-form>
        <!-- 演示账号卡（D110）：独立组件承载演示口令；生产构建被 hh-demo-gate 解析为空桩，
             口令物理不进产物。dev 恒开；生产构建 HH_DEMO=1 可显式带回 -->
        <LoginDemo v-if="demoMode" :cur="username" @pick="u => username = u" />
        <div class="apply-row">没有账号？<el-button link type="primary" size="small" @click="applyDlg = true">申请开户</el-button></div>
      </div>
    </section>

    <!-- 申请开户（保密办审批后开通） -->
    <el-dialog v-model="applyDlg" title="申请开户" width="420">
      <el-form label-width="76px">
        <el-form-item label="用户名">
          <el-input v-model="ap.username" placeholder="3-32 位字母/数字/下划线" />
        </el-form-item>
        <el-form-item label="姓名"><el-input v-model="ap.display_name" maxlength="30" /></el-form-item>
        <el-form-item label="部门"><el-input v-model="ap.dept" maxlength="30" placeholder="如：综合处" /></el-form-item>
        <el-form-item label="申请说明">
          <el-input v-model="ap.reason" type="textarea" :rows="3" maxlength="200" show-word-limit
                    placeholder="岗位与用途，便于保密办审批" />
        </el-form-item>
      </el-form>
      <div class="apnote">提交后由安全保密管理员审批开通；审批结果请联系保密办确认。</div>
      <template #footer>
        <el-button @click="applyDlg = false">取消</el-button>
        <el-button type="primary" :loading="applying" @click="doApply">提交申请</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
/** 登录页：档案封皮品牌栏 + 登录表单 + 开户申请。
 *  D110 生产化：演示账号卡走编译期常量 __HH_DEMO_MODE__（vite.config 注入，
 *  false 时死代码消除把演示卡与口令从产物物理移除；dev 恒开，生产 HH_DEMO=1 可带回）；
 *  版本号由 vite define 注入（来源 package.json，与 CHANGELOG 对表）。 */
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, fetchT, setToken } from '../api'
import LogoMark from '../components/LogoMark.vue'
import LoginDemo from './LoginDemo.vue'
import store from '../store'
import { pwdGate } from '../pwdgate'

const appVersion = __APP_VERSION__
const demoMode = __HH_DEMO_MODE__
const username = ref('')
const password = ref('')
const loading = ref(false)
const applyDlg = ref(false), applying = ref(false)
const ap = ref({ username: '', display_name: '', dept: '', reason: '' })

// 强制改密对话框里口令已改好、但自动重新登录没成时回到这里（pwdgate）：提示一句，别让人以为没改成
if (sessionStorage.getItem('hh_pwd_set')) {
  sessionStorage.removeItem('hh_pwd_set')
  ElMessage.success('口令已设置，请用新口令登录')
}

async function doApply() {
  if (!ap.value.username.trim() || !ap.value.display_name.trim())
    return ElMessage.warning('用户名与姓名必填')
  applying.value = true
  try {
    const res = await fetchT('/api/account-requests', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(ap.value)
    })
    const r = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(r.detail || '提交失败')
    ElMessage.success(r.msg || '申请已提交，请等待保密办审批')
    applyDlg.value = false
    ap.value = { username: '', display_name: '', dept: '', reason: '' }
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { applying.value = false }
}

async function doLogin() {
  if (loading.value) return   // 回车连按 / 按钮连点：在途请求不重复发（失败会计入登录锁定计数）
  const u = username.value.trim()
  if (!u || !password.value) return ElMessage.warning('请输入账号和密码')
  loading.value = true
  try {
    const r = await api('/api/auth/login', { method: 'POST', body: { username: u, password: password.value } })
    setToken(r.token)
    store.user = r.user
    localStorage.setItem('hanhai_user', JSON.stringify(r.user))
    // 管理员重置了口令：此时拿到的是受限令牌，进应用只会处处 403——留在本页直接弹「请设置新口令」，
    // 改完由对话框自己登录进应用
    if (r.user?.pwd_must_change) { pwdGate.on = true; return }
    // 跳转后由 Layout 落地页显示（这里弹会被 location.href 立即打断，用户看不到）
    if (r.kicked > 0) sessionStorage.setItem('hh_login_kicked', String(r.kicked))
    location.href = '/'
  } catch (e) {
    ElMessage.error(String(e.message || e))
  } finally {
    loading.value = false
  }
}
</script>
<style scoped>
/* D89：文档级已锁死不滚（style.css），登录页自带内部滚动——小窗口下仍能看到完整登录卡 */
.login-wrap { height: 100%; overflow-y: auto; display: grid; grid-template-columns: minmax(360px, 5fr) 7fr; background: var(--hh-bg); }

/* 左栏：档案封皮 —— 纸面、衬线、台账条目 */
.brand-side { background: var(--hh-surface); border-right: 1px solid var(--hh-border); padding: 64px 56px 40px; display: flex; flex-direction: column; }
.seal { width: 52px; height: 52px; margin-bottom: 22px; }
.brand { font-family: var(--hh-serif); font-size: 30px; font-weight: 500; letter-spacing: .04em; color: var(--hh-ink); margin-top: 2px; }
.py { font-size: 11px; letter-spacing: .34em; color: var(--hh-text2); margin-top: 8px; }
.divline { width: 190px; height: 1px; margin: 14px 0 4px; background: linear-gradient(90deg, var(--hh-border), transparent); }
.tagline { font-size: 13px; color: var(--hh-text2); margin-top: 10px; line-height: 1.8; }
.foot { margin-top: auto; padding-top: 40px; font-size: 11.5px; color: var(--hh-text3); line-height: 1.9; }
.foot .fv { color: var(--hh-text2); font-weight: 500; }
.foot .fver { font-family: var(--hh-mono); font-size: 10.5px; color: var(--hh-text3); font-weight: 400; }
.foot .fc { margin-top: 2px; }

/* 右栏：表单 */
.form-side { display: flex; align-items: center; justify-content: center; padding: 40px; }
.login-card { width: 380px; }
.ft { font-family: var(--hh-serif); font-size: 22px; font-weight: 500; color: var(--hh-ink); margin-bottom: 22px; }
.fld { margin-bottom: 12px; }
.go { width: 100%; margin-top: 16px; }
.apply-row { margin-top: 12px; font-size: 12px; color: var(--hh-text3); text-align: center; }
.apnote { font-size: 11.5px; color: var(--hh-text3); margin: 4px 0 0 76px; }
@media (max-width: 880px) {
  .login-wrap { grid-template-columns: 1fr; }
  .brand-side { padding: 40px 32px 24px; }
}
</style>
