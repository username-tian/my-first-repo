<template>
  <!-- D90 填满式仪表盘：根容器占满 .main 高度，快捷入口/最近对话两卡等高拉伸
       填满剩余空间——此前自然高度 + 右列限高 336px，大窗口下半屏全空（用户实锤） -->
  <div class="dash">
    <h2 class="hh-page-head">工作台</h2>
    <div class="cards">
      <div class="hh-card"><div class="lb">当前身份</div><div class="v">{{ user?.role_label }}</div><div class="z">{{ user?.dept || '无部门' }}</div></div>
      <div v-if="hasMenu('assistant')" class="hh-card link" role="button" tabindex="0" title="查看我创建的技能"
           @click="$router.push('/assistant')" @keyup.enter="$router.push('/assistant')">
        <div class="lb">我的技能</div><div class="v">{{ stats.skills }}</div><div class="z">我创建的技能</div>
      </div>
      <div v-if="hasMenu('kb')" class="hh-card link" role="button" tabindex="0" title="查看我创建的知识库"
           @click="$router.push('/kb')" @keyup.enter="$router.push('/kb')">
        <div class="lb">我的知识库</div><div class="v">{{ stats.kbs }}</div>
        <div class="z">我创建的库<template v-if="stats.shared"> · 另有 {{ stats.shared }} 个共享</template></div>
      </div>
    </div>
    <div class="duo">
    <div class="hh-card hh-card--roomy">
      <h3>快捷入口</h3>
      <div class="tiles">
        <div v-for="t in tiles" :key="t.to" class="tile" role="button" tabindex="0"
             @click="$router.push(t.to)" @keyup.enter="$router.push(t.to)">
          <el-icon :size="18"><component :is="t.icon" /></el-icon>
          <b>{{ t.t }}</b>
          <span>{{ t.d }}</span>
        </div>
      </div>
    </div>
    <div class="hh-card hh-card--roomy recent">
      <h3 class="rowh">最近对话<el-button link size="small" class="all" @click="$router.push('/chat')">查看全部</el-button></h3>
      <div class="rc-list hh-scroll-slim">
        <div v-for="c in recent" :key="c.id" class="rc" role="button" tabindex="0" title="打开该会话"
             @click="$router.push('/chat?conv=' + c.id)" @keyup.enter="$router.push('/chat?conv=' + c.id)">
          <span class="rc-t">{{ c.title || '未命名会话' }}</span>
          <span class="rc-m">{{ c.created_at }}</span>
        </div>
        <div v-if="!recent.length" class="hh-empty">还没有任务：点左上角「新建任务」或「开始对话」</div>
      </div>
    </div>
    </div>
  </div>
</template>
<script setup>
/** 工作台：身份卡 + 资产计数（我的技能/知识库，D45）+ 快捷入口 + 最近对话。
 *  计数拉取失败静默置 0，不阻塞页面；最近对话按标题去重取前 12 条。 */
import { computed, onMounted, ref } from 'vue'
import { ChatLineRound, Collection, MagicStick } from '@element-plus/icons-vue'
import store from '../store'
const user = computed(() => store.user)
const ALL_TILES = [
  { to: '/chat', t: '开始对话', d: '提问 · 起草 · 查依据', icon: ChatLineRound, menu: 'chat' },
  { to: '/kb', t: '知识库', d: '制度文档 · 团队授权共享', icon: Collection, menu: 'kb' },
  { to: '/assistant', t: '专家与技能', d: '专属专家 · 自建技能', icon: MagicStick, menu: 'assistant' }
]
const tiles = computed(() => ALL_TILES.filter(t => (user.value?.menus || []).includes(t.menu)))
/** 资产计数卡（D45）：取代恒显「运行中」的空卡——创建数是用户自己的东西，比系统常量有意义 */
const hasMenu = m => (user.value?.menus || []).includes(m)
const stats = ref({ skills: 0, kbs: 0, shared: 0 })
const recent = ref([])
onMounted(async () => {
  const { api } = await import('../api')
  if (hasMenu('assistant')) {
    api('/api/agents?kind=skill').then(r => {
      stats.value.skills = r.filter(a => a.mine).length
    }).catch(() => { /* 拉不到计数就保持 0，不阻塞页面 */ })
  }
  if (hasMenu('kb')) {
    api('/api/kb/spaces').then(r => {
      const mine = r.filter(s => s.mine).length
      stats.value.kbs = mine
      stats.value.shared = r.length - mine
    }).catch(() => { /* */ })
  }
  try {
    const seen = new Set()
    recent.value = (await api('/api/chat/history'))
      .filter(c => { const t = c.title || '未命名会话'; if (seen.has(t)) return false; seen.add(t); return true })
      .slice(0, 12)
  } catch (e) { /* */ }
})
</script>
<style scoped>
/* D90 填满式布局：占满 .main 可视高度；duo 两卡等高拉伸，列表内部滚 */
.dash { height: 100%; display: flex; flex-direction: column; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; flex: none; }
.hh-card.link { cursor: pointer; transition: border-color .22s var(--hh-ease); }
.hh-card.link:hover { border-color: var(--hh-primary); }
.lb { font-size: 12px; color: var(--hh-text2); }
.v { font-size: 24px; font-weight: 650; margin: 2px 0; letter-spacing: -.02em; font-family: var(--hh-mono); color: var(--hh-ink); }  /* D76 数据值：等宽+墨色+加重 */
.z { font-size: 11.5px; color: var(--hh-text3); }
.hh-card h3 { font-size: 14px; font-weight: 600; margin-bottom: 12px; }
.duo { display: grid; grid-template-columns: minmax(0, 2.2fr) minmax(260px, 1fr); gap: 14px; margin-top: 14px; flex: 1; min-height: 240px; align-items: stretch; }
@media (max-width: 980px) { .duo { grid-template-columns: 1fr; } }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)); gap: 10px; align-content: start; }
.tile { border: 1px solid var(--hh-border); border-radius: 10px; padding: 12px 14px; cursor: pointer; display: grid; gap: 2px; transition: color .22s var(--hh-ease), border-color .22s var(--hh-ease), background-color .22s var(--hh-ease); }
.tile:hover { border-color: var(--hh-primary); background: var(--hh-hover); }
.tile:active { border-color: var(--hh-primary); background: var(--hh-primary-tint); }
.tile .el-icon { justify-self: start; color: var(--hh-primary); background: rgba(var(--hh-primary-rgb),.08); border-radius: 8px; padding: 7px; width: auto; height: auto; }
.tile b { font-size: 13px; margin-top: 2px; color: var(--hh-ink); }
.tile span { font-size: 11px; color: var(--hh-text3); }
/* 最近对话卡：随可用高度拉伸，列表内部滚（去掉固定 336px 封顶） */
.recent { display: flex; flex-direction: column; min-height: 0; }
.rc-list { flex: 1; min-height: 120px; overflow-y: auto; margin: 0 -6px; padding: 0 6px; }
.hh-card h3.rowh { display: flex; align-items: baseline; justify-content: space-between; }
.hh-card h3 .all { font-size: 11.5px; height: auto; padding: 0; }
.rc { display: flex; align-items: center; gap: 10px; padding: 9px 10px; border-radius: 8px; cursor: pointer; }
.rc:hover { background: var(--hh-hover); }
.rc-t { flex: 1; min-width: 0; font-size: 12.5px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rc-m { font-size: 11px; color: var(--hh-text3); flex: none; }
</style>
