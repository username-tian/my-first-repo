<template>
  <div>
    <h2 class="ph">
      好友
      <span class="sub">双向确认 · 仅用于知识库共享授权（不做社交功能）· 解除好友即撤销双向共享</span>
    </h2>

    <!-- 我的团队（组长自行增减本组成员：即选即加，无需审批） -->
    <div v-if="myTeams.length" class="tcard">
      <h3>我带领的团队</h3>
      <div v-for="t in myTeams" :key="t.id" class="trow2">
        <b class="tn">{{ t.name }}</b>
        <div class="tmem">
          <el-tag v-for="m in t.members" :key="m" size="small" type="info" closable @close="delMem(t, m)">{{ m }}</el-tag>
          <el-select :model-value="t._pick || []" multiple filterable remote :remote-method="searchDirectory"
                     size="small" class="memsel" :loading="dirLoading"
                     placeholder="＋ 搜索加人（即选即加）"
                     @focus="mt = t; directory = []"
                     @change="v => quickAdd(t, v)">
            <el-option v-for="r in directory" :key="r.username" :value="r.username"
                       :label="`${r.display_name}（${r.username}）`" :disabled="t.members.includes(r.username)" />
          </el-select>
        </div>
      </div>
      <div class="fhint">组长增减成员<b>即时生效、无需审批</b>（操作自动留痕）；建组 / 换组长 / 知识库授权由保密管理员在「组织与团队」页操作</div>
    </div>

    <div class="cols">
      <!-- 添加好友 -->
      <div class="card">
        <h3>添加好友</h3>
        <div class="srow">
          <el-input v-model="kw" placeholder="按用户名或姓名搜索" clearable @keyup.enter="search" />
          <el-button type="primary" @click="search">搜索</el-button>
        </div>
        <div class="results">
          <div v-for="r in results" :key="r.username" class="urow">
            <div class="av">{{ r.display_name?.[0] }}</div>
            <div class="uinfo">
              <b>{{ r.display_name }}</b>
              <span>{{ r.username }} · {{ r.dept || '无部门' }}</span>
            </div>
            <el-tag v-if="isFriend(r.username)" size="small" type="success">已是好友</el-tag>
            <el-tag v-else-if="isOutgoing(r.username)" size="small" type="info">申请中</el-tag>
            <el-button v-else size="small" type="primary" plain @click="req(r)">加好友</el-button>
          </div>
          <div v-if="searched && !results.length" class="empty">没有匹配的用户</div>
        </div>
      </div>

      <!-- 我的好友 -->
      <div class="card">
        <h3>我的好友（{{ d.friends.length }}）</h3>
        <div class="flist">
          <div v-for="f in d.friends" :key="f.username" class="urow">
            <div class="av">{{ f.display_name?.[0] }}</div>
            <div class="uinfo">
              <b>{{ f.display_name }}</b>
              <span>{{ f.username }} · {{ f.dept || '无部门' }}</span>
            </div>
            <el-button link size="small" type="primary" @click="goShare">共享库给对方</el-button>
            <el-button link size="small" type="danger" @click="remove(f)">删除</el-button>
          </div>
          <div v-if="!d.friends.length" class="empty">暂无好友，从左侧搜索添加</div>
        </div>
      </div>

      <!-- 请求 -->
      <div class="card">
        <h3>收到的请求（{{ d.incoming.length }}）</h3>
        <div class="flist">
          <div v-for="r in d.incoming" :key="r.id" class="urow">
            <div class="uinfo">
              <b>{{ r.username }}</b>
              <span>{{ r.ts }}</span>
            </div>
            <el-button size="small" type="success" @click="accept(r)">接受</el-button>
            <el-button size="small" type="danger" plain @click="reject(r)">拒绝</el-button>
          </div>
          <div v-if="!d.incoming.length" class="empty">暂无新请求</div>
        </div>
        <template v-if="d.outgoing.length">
          <el-divider />
          <h3>我发出的（{{ d.outgoing.length }}）</h3>
          <div class="flist">
            <div v-for="r in d.outgoing" :key="r.id" class="urow">
              <div class="uinfo"><b>{{ r.username }}</b><span>等待对方确认 · {{ r.ts }}</span></div>
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>
<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRouter } from 'vue-router'
import { api } from '../api'
import store from '../store'

const router = useRouter()
const kw = ref(''), results = ref([]), searched = ref(false)
const d = ref({ friends: [], incoming: [], outgoing: [] })
// 我的团队（组长日常增减成员：即选即加，无需审批）
const myTeams = ref([]), mt = ref(null), directory = ref([]), dirLoading = ref(false)

async function load() { d.value = await api('/api/friends') }

async function loadTeams() {
  try {
    const ts = await api('/api/org/teams')
    const me = store.user?.username
    if (me) myTeams.value = ts.filter(t => t.owner === me)
  } catch (e) { myTeams.value = [] }
}

/** 通讯录远程搜索（加成员选人用） */
async function searchDirectory(q) {
  if (!q || !q.trim()) { directory.value = []; return }
  dirLoading.value = true
  try {
    directory.value = await api('/api/users/directory?q=' + encodeURIComponent(q.trim()))
  } finally { dirLoading.value = false }
}

/** 即选即加（D53）：行内选择器选中即入组，弹窗/确认按钮两步全省；失败提示原因 */
async function quickAdd(t, picked) {
  const fresh = (picked || []).filter(x => !t.members.includes(x))
  t._pick = []
  if (!fresh.length) return
  try {
    const r = await api(`/api/org/teams/${t.id}/members`, { method: 'POST', body: { usernames: fresh } })
    ElMessage.success(`已加入 ${r.added.length} 人（即时生效，操作已留痕）`)
    await loadTeams()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function delMem(t, m) {
  try {
    await api(`/api/org/teams/${t.id}/members/${m}`, { method: 'DELETE' })
    ElMessage.success(`已移除 ${m}（写审计）`)
    await loadTeams()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}
const isFriend = u => d.value.friends.some(f => f.username === u)
const isOutgoing = u => d.value.outgoing.some(f => f.username === u)

async function search() {
  if (!kw.value.trim()) return
  results.value = await api('/api/users/directory?q=' + encodeURIComponent(kw.value.trim()))
  searched.value = true
}

async function req(r) {
  try {
    await api('/api/friends/requests', { method: 'POST', body: { username: r.username } })
    ElMessage.success(`已向 ${r.display_name} 发送好友申请（写审计）`)
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function accept(r) {
  try {
    await api(`/api/friends/requests/${r.id}/accept`, { method: 'POST' })
    ElMessage.success(`已与 ${r.username} 成为好友，现在可以在知识库页共享库给对方`)
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function reject(r) {
  try {
    await api(`/api/friends/requests/${r.id}/reject`, { method: 'POST' })
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function remove(f) {
  try {
    await ElMessageBox.confirm(`解除与 ${f.display_name}（${f.username}）的好友关系？双向知识库共享将同时撤销。`, '解除好友', { type: 'warning' })
    await api('/api/friends/' + f.username, { method: 'DELETE' })
    ElMessage.success('已解除（双向共享已撤销，写审计）')
    await load()
  } catch (e) { if (e !== 'cancel') ElMessage.error(String(e.message || e)) }
}

function goShare() {
  router.push('/kb')
  ElMessage.info('在知识库页选择「我的」库，点「共享」选择好友')
}

onMounted(() => { load(); loadTeams() })
</script>
<style scoped>
.ph { font-size: 18px; font-weight: 600; margin-bottom: 16px; }
.sub { font-size: 12px; color: var(--hh-text3); font-weight: 400; margin-left: 10px; }
.cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; align-items: start; }
.card { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 14px 16px; }
.card h3 { font-size: 13.5px; font-weight: 600; margin-bottom: 10px; }
.srow { display: flex; gap: 8px; margin-bottom: 10px; }
.results, .flist { display: grid; gap: 6px; }
.urow { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border: 1px solid var(--hh-border); border-radius: 9px; }
.av { width: 30px; height: 30px; border-radius: 999px; background: var(--hh-primary); color: #fff; display: flex; align-items: center; justify-content: center; font-size: 12.5px; font-weight: 600; flex: none; }
.uinfo { flex: 1; min-width: 0; }
.uinfo b { display: block; font-size: 13px; }
.uinfo span { font-size: 11px; color: var(--hh-text3); }
.empty { font-size: 12px; color: var(--hh-text3); text-align: center; padding: 14px 0; }
.tcard { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 14px 16px; margin-bottom: 14px; }
.tcard h3 { font-size: 13.5px; font-weight: 600; margin-bottom: 10px; }
.trow2 { display: flex; align-items: flex-start; gap: 14px; padding: 6px 0; border-top: 1px dashed var(--hh-border); }
.trow2:first-of-type { border-top: 0; }
.tn { font-size: 13px; flex: none; width: 110px; padding-top: 2px; }
.tmem { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; flex: 1; min-width: 0; }
.memsel { width: 200px; flex: none; }
.fhint { font-size: 11.5px; color: var(--hh-text3); margin-top: 8px; }
.fhint b { color: var(--hh-text2); font-weight: 600; }
</style>
