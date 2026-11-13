<template>
  <div class="login-wrap">
    <!-- 左：档案封皮式品牌栏 -->
    <aside class="brand-side">
      <LogoMark :size="52" class="seal" />
      <h1 class="brand">瀚海明微</h1>
      <div class="py">HANHAI&nbsp;MINGWEI</div>
      <div class="divline" aria-hidden="true"></div>
      <p class="tagline">大模型智能体一体机 · 私有化AI专家</p>
      <ul class="ledger">
        <li><span class="k">团队授权</span><span class="v">库授权给团队 · 使用/编辑两维</span></li>
        <li><span class="k">三员分立</span><span class="v">系统 · 保密 · 审计 · 敏感操作双人经手</span></li>
        <li><span class="k">全程审计</span><span class="v">哈希链留痕 · 不可篡改</span></li>
      </ul>
      <div class="foot">内网专用 · 未接入任何外部网络</div>
    </aside>

    <!-- 右：登录表单 -->
    <section class="form-side">
      <div class="login-card">
        <h2 class="ft">登入</h2>
        <el-form @submit.prevent="doLogin">
          <el-input v-model="username" placeholder="账号" size="large" style="margin-bottom:12px" />
          <el-input v-model="password" type="password" placeholder="密码" size="large" show-password @keyup.enter="doLogin" />
          <el-button type="primary" size="large" style="width:100%;margin-top:16px" :loading="loading" @click="doLogin">登 入</el-button>
        </el-form>
        <div class="hint">
          <div class="hint-t">演示账号 · 密码均为 hanhai123</div>
          <div class="accts">
            <button v-for="a in ACCTS" :key="a.u" class="acct" type="button"
                    :class="{ cur: username === a.u }" @click="username = a.u">
              <b>{{ a.u }}</b><span>{{ a.r }}</span>
            </button>
          </div>
          <div class="apply-row">没有账号？<el-button link type="primary" size="small" @click="applyDlg = true">申请开户</el-button></div>
        </div>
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
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, fetchT, setToken } from '../api'
import LogoMark from '../components/LogoMark.vue'
import store from '../store'

const username = ref('zhang')
const password = ref('hanhai123')
const loading = ref(false)
const applyDlg = ref(false), applying = ref(false)
const ap = ref({ username: '', display_name: '', dept: '', reason: '' })
const ACCTS = [
  { u: 'zhang', r: '普通用户' }, { u: 'wang', r: '场景管理员 · 组长' },
  { u: 'zhaomin', r: '安全保密管理员' }, { u: 'qianjin', r: '审计员' }, { u: 'sunlei', r: '系统管理员' }
]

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
  loading.value = true
  try {
    const r = await api('/api/auth/login', { method: 'POST', body: { username: username.value, password: password.value } })
    setToken(r.token)
    // 跳转后由 Layout 落地页显示（这里弹会被 location.href 立即打断，用户看不到）
    if (r.kicked > 0) sessionStorage.setItem('hh_login_kicked', String(r.kicked))
    store.user = r.user
    localStorage.setItem('hanhai_user', JSON.stringify(r.user))
    location.href = '/'
  } catch (e) {
    ElMessage.error(String(e.message || e))
  } finally {
    loading.value = false
  }
}
</script>
<style scoped>
.login-wrap { min-height: 100vh; display: grid; grid-template-columns: minmax(360px, 5fr) 7fr; background: var(--hh-bg); }

/* 左栏：档案封皮 —— 纸面、衬线、台账条目 */
.brand-side { background: var(--hh-surface); border-right: 1px solid var(--hh-border); padding: 64px 56px 40px; display: flex; flex-direction: column; }
.seal { width: 52px; height: 52px; margin-bottom: 22px; }
.brand { font-family: var(--hh-serif); font-size: 30px; font-weight: 500; letter-spacing: .04em; color: var(--hh-ink); margin-top: 2px; }
.py { font-size: 11px; letter-spacing: .34em; color: var(--hh-text2); margin-top: 8px; }
.divline { width: 190px; height: 1px; margin: 14px 0 4px; background: linear-gradient(90deg, var(--hh-border), transparent); }
.tagline { font-size: 13px; color: var(--hh-text2); margin-top: 10px; line-height: 1.8; }
.ledger { list-style: none; margin: 48px 0 0; padding: 0; }
.ledger li { display: grid; grid-template-columns: 76px 1fr; gap: 14px; padding: 13px 0; border-top: 1px solid var(--hh-border); font-size: 12.5px; }
.ledger .k { color: var(--hh-ink); font-weight: 500; }
.ledger .v { color: var(--hh-text2); }
.foot { margin-top: auto; padding-top: 40px; font-size: 11.5px; color: var(--hh-text3); }

/* 右栏：表单 */
.form-side { display: flex; align-items: center; justify-content: center; padding: 40px; }
.login-card { width: 380px; }
.ft { font-family: var(--hh-serif); font-size: 22px; font-weight: 500; color: var(--hh-ink); margin-bottom: 22px; }
.hint { margin-top: 22px; }
.hint-t { font-size: 11.5px; color: var(--hh-text3); margin-bottom: 8px; }
.accts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.acct { border: 1px solid var(--hh-border); background: var(--hh-surface); border-radius: 8px; padding: 7px 9px; text-align: left; cursor: pointer; display: grid; gap: 1px; min-width: 0; transition: border-color .12s ease; }
.acct:hover { border-color: var(--hh-border-strong); }
.acct.cur { border-color: var(--hh-primary); }
.acct b { font-size: 12px; color: var(--hh-text); font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.acct span { font-size: 10.5px; color: var(--hh-text3); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.apply-row { margin-top: 12px; font-size: 12px; color: var(--hh-text3); text-align: center; }
.apnote { font-size: 11.5px; color: var(--hh-text3); margin: 4px 0 0 76px; }
@media (max-width: 880px) {
  .login-wrap { grid-template-columns: 1fr; }
  .brand-side { padding: 40px 32px 24px; }
  .ledger { margin-top: 24px; }
}
</style>
