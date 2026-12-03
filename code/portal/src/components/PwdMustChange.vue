<template>
  <!-- 不可关闭：没有关闭钮、点遮罩与 Esc 都不关（关掉也用不了任何功能，只会让人以为卡死）。
       「退出登录」是离开而不是继续使用——想换个时间再设的人有路可走。 -->
  <el-dialog :model-value="pwdGate.on" title="请设置新口令" width="420" :show-close="false"
             :close-on-click-modal="false" :close-on-press-escape="false" :align-center="true"
             class="pwg">
    <p class="pwg-lead">管理员已重置您的口令，请设置新口令后继续使用。新口令只有您本人知道。</p>
    <div class="pwg-who">账号 <b>{{ who }}</b></div>
    <el-form label-width="88px" @submit.prevent="submit">
      <el-form-item label="当前口令">
        <el-input v-model="f.old" type="password" show-password autocomplete="current-password"
                  aria-label="当前口令（管理员重置时告知的口令）" />
      </el-form-item>
      <el-form-item label="新口令">
        <el-input v-model="f.new1" type="password" show-password autocomplete="new-password"
                  placeholder="至少 8 位，且含数字；不能与当前口令相同" aria-label="新口令" />
      </el-form-item>
      <el-form-item label="确认新口令">
        <el-input v-model="f.new2" type="password" show-password autocomplete="new-password"
                  aria-label="确认新口令" @keyup.enter="submit" />
      </el-form-item>
    </el-form>
    <div class="hh-hint">设置后自动重新进入；其它设备上的登录会一并失效。</div>
    <template #footer>
      <el-button :disabled="busy" @click="leave">退出登录</el-button>
      <el-button type="primary" :loading="busy" @click="submit">设置并继续</el-button>
    </template>
  </el-dialog>
</template>
<script setup>
/** 管理员重置口令后的强制改密（全局，挂在 App 上；何时打开见 pwdgate.js）。
 *  改口令成功后旧令牌即失效（服务端按 pwd_changed_at 吊销）——「继续」= 用刚设的新口令重新登录一次，
 *  再按正常登录的落地规则进应用；重新登录没成（极少见）就回登录页，此时口令已经改好，不会再被拦。 */
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, changePwd, setToken } from '../api'
import { pwdGate } from '../pwdgate'
import store from '../store'

const EMPTY = Object.freeze({ old: '', new1: '', new2: '' })
const busy = ref(false)
const f = ref({ ...EMPTY })
const who = computed(() => store.user?.display_name
  ? `${store.user.display_name}（${store.user.username}）` : (store.user?.username || ''))

async function submit() {
  if (busy.value) return
  const name = store.user?.username
  if (!name) return leave()                                   // 不知道是谁的令牌：只能回登录页重来
  if (!f.value.old || !f.value.new1) return ElMessage.warning('请填写当前口令和新口令')
  if (!/^(?=.*\d).{8,}$/.test(f.value.new1)) return ElMessage.warning('新口令至少 8 位，且要含数字')
  if (f.value.new1 === f.value.old) return ElMessage.warning('新口令不能与管理员重置的口令相同')
  if (f.value.new1 !== f.value.new2) return ElMessage.warning('两次输入的新口令不一致')
  const newPwd = f.value.new1
  busy.value = true
  try {
    await changePwd({ old_password: f.value.old, new_password: newPwd })
  } catch (e) {
    ElMessage.error(String(e.message || e))
    busy.value = false
    return
  }
  f.value = { ...EMPTY }
  const r = await api('/api/auth/login', { method: 'POST', body: { username: name, password: newPwd } })
    .catch(() => null)
  busy.value = false
  pwdGate.on = false
  if (r && r.token) {
    setToken(r.token)
    store.user = r.user
    localStorage.setItem('hanhai_user', JSON.stringify(r.user))
    location.href = '/'
    return
  }
  sessionStorage.setItem('hh_pwd_set', '1')                  // 登录页落地后提示「口令已设置」
  localStorage.removeItem('hanhai_token')
  localStorage.removeItem('hanhai_user')
  location.href = '/login'
}

async function leave() {
  pwdGate.on = false
  f.value = { ...EMPTY }
  await store.logout()
}
</script>
<style scoped>
.pwg-lead { margin: 0 0 12px; font-size: 13.5px; line-height: 1.7; color: var(--hh-text); }
.pwg-who { margin-bottom: 14px; font-size: 12px; color: var(--hh-text3); }
.pwg-who b { color: var(--hh-text2); font-weight: 600; }
</style>
