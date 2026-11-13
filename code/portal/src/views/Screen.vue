<template>
  <div class="screen" v-if="m">
    <div class="bg-grid" aria-hidden="true"></div>
    <div class="scanline" aria-hidden="true"></div>

    <header>
      <div class="hl">
        <LogoMark :size="34" variant="dark" />
        <div>
          <h1>瀚海明微 · 运营数据大屏</h1>
        </div>
      </div>
      <div class="hr">
        <div class="model" :title="m.model.live ? '推理端点在线' : '未配置端点，内置模拟'">
          <i class="dot" :class="{ live: m.model.live }"></i>{{ m.model.name }}{{ m.model.live ? '' : '（模拟）' }}
        </div>
        <div class="clock">{{ clock }}<span>{{ dateStr }} {{ week }}</span></div>
        <button class="back" @click="back">返回工作台</button>
      </div>
    </header>

    <section class="alerts" aria-live="polite">
      <template v-if="m.alerts?.length">
        <div v-for="(a, i) in m.alerts" :key="i" class="alert" :class="a.level">{{ a.label }}</div>
      </template>
      <div v-else class="alert ok"><i></i>系统正常 · 指标在轨</div>
    </section>

    <section class="kpis">
      <div class="kpi" v-for="k in kpiList" :key="k.id">
        <div class="v">{{ shown[k.id] ?? 0 }}<i>{{ k.unit || '' }}</i></div>
        <div class="l">{{ k.l }}</div>
        <div v-if="k.id === 'convs_today'" class="base">较昨日 {{ deltaText }}</div>
      </div>
    </section>

    <main class="grid">
      <!-- 左列 -->
      <div class="col">
        <div class="panel">
          <h3><i></i>近 7 日对话趋势</h3>
          <svg :key="tick" viewBox="0 0 320 128" class="trend" role="img" aria-label="近7日对话趋势">
            <defs>
              <linearGradient id="ag" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0" stop-color="#45e6ff" stop-opacity=".45" />
                <stop offset="1" stop-color="#45e6ff" stop-opacity="0" />
              </linearGradient>
            </defs>
            <g class="gl"><line x1="8" x2="312" y1="24" y2="24" /><line x1="8" x2="312" y1="56" y2="56" /><line x1="8" x2="312" y1="88" y2="88" /></g>
            <path :d="areaPath" fill="url(#ag)" class="fade" />
            <path :d="linePath" class="stroke" />
            <circle v-for="(p, i) in pts" :key="i" :cx="p.x" :cy="p.y" r="2.6" class="pt" :style="{ animationDelay: i * .12 + 's' }" />
            <text v-for="(p, i) in pts" :key="'t' + i" :x="p.x" :y="p.y - 7" class="tv">{{ p.v }}</text>
            <text v-for="(d, i) in days" :key="'d' + i" :x="12 + i * 49.3" y="122" class="td">{{ d }}</text>
          </svg>
        </div>
        <div class="panel">
          <h3><i></i>知识库文档 前 5</h3>
          <div v-if="!m.kb_top?.length" class="pempty">暂无知识库</div>
          <div class="hbar" v-for="(r, i) in m.kb_top" :key="r.name">
            <span class="n">{{ i + 1 }}. {{ r.name }}</span>
            <div class="track"><div class="fill f1" :style="{ width: pct(r.v, kbMax) }"></div></div>
            <span class="v">{{ r.v }}</span>
          </div>
        </div>
      </div>

      <!-- 中列 -->
      <div class="col">
        <div class="panel apanel">
          <h3><i></i>治理动作排行<span class="h3s">今日</span></h3>
          <div class="alist">
            <div class="qrow" v-for="(r, i) in m.actions" :key="r.a + i" :class="{ top: i === 0 }">
              <span class="rank">{{ i + 1 }}</span>
              <span class="q">{{ r.a }}</span>
              <div class="track"><div class="fill" :class="i === 0 ? 'f0' : 'f1'" :style="{ width: pct(r.v, actMax) }"></div></div>
              <span class="v">{{ r.v }} 次</span>
            </div>
            <div v-if="!m.actions?.length" class="pempty">今日暂无治理动作</div>
          </div>
        </div>
        <div class="panel mpanel">
          <h3><i></i>模型服务<span class="h3s">{{ (m.models || []).length }} 个注册</span></h3>
          <div v-if="!m.models?.length" class="pempty">未注册模型（内置模拟回答）</div>
          <div v-else class="mlist">
            <div v-for="mm in m.models" :key="mm.name" class="mrow" :class="{ off: !mm.enabled }">
              <i class="dot sm" :class="dotCls(mm)"></i>
              <span class="mname" :title="mm.name">{{ mm.name }}</span>
              <span class="mtag">{{ TYPE_LABEL[mm.type] || mm.type }}</span>
              <span v-if="mm.dft" class="mbdg dft">默认</span>
              <span v-if="mm.limited" class="mbdg lim">名单 {{ mm.limited }} 人</span>
              <span class="mst" :class="mm.enabled ? (mm.blocked ? 'w' : (mm.live ? 'ok' : 's')) : 'x'">{{ stLabel(mm) }}</span>
            </div>
          </div>
        </div>
        <div class="panel rowpanel">
          <h3><i></i>沙箱与审批</h3>
          <div class="ringwrap">
            <div class="ringbox">
              <svg viewBox="0 0 72 72" class="ring">
                <circle cx="36" cy="36" r="26" class="bgc" />
                <circle cx="36" cy="36" r="26" class="fgc" :stroke-dasharray="ringArc" />
              </svg>
              <div class="rcenter"><b>{{ successRate }}%</b><span>成功率</span></div>
            </div>
            <div class="chips">
              <div class="chip ok">沙箱完成<b>{{ m.kpis.jobs_done }}</b></div>
              <div class="chip bad">失败强杀<b>{{ m.kpis.jobs_fail }}</b></div>
              <div class="chip wait">待审单<b>{{ m.kpis.appr_pending }}</b></div>
              <div class="chip">会话总量<b>{{ m.kpis.convs }}</b></div>
            </div>
          </div>
        </div>
      </div>

      <!-- 右列 -->
      <div class="col">
        <div class="panel upanel">
          <h3><i></i>模型用量<span class="h3s">今日 token</span></h3>
          <template v-if="m.usage">
            <div class="uhead">
              <div class="ubig">{{ fmtTok(m.usage.today_total) }}</div>
              <div class="udelta">
                <span>较昨日 {{ m.usage.today_total >= m.usage.yesterday_total ? '+' : '' }}{{ fmtTok(m.usage.today_total - m.usage.yesterday_total) }}</span>
                <span class="usep">7 日 {{ fmtTok(m.usage.week_total) }} · {{ m.usage.calls_today }} 次调用</span>
              </div>
            </div>
            <div v-if="!m.usage.by_model?.length" class="pempty">今日暂无模型调用</div>
            <div v-else class="ulist">
              <div class="hbar" v-for="r in m.usage.by_model" :key="r.name">
                <span class="n" :title="r.name">{{ r.name }}</span>
                <div class="track"><div class="fill f1" :style="{ width: pct(r.v, usageMax) }"></div></div>
                <span class="v">{{ fmtTok(r.v) }}</span>
              </div>
            </div>
            <div class="unote">口径：端点回执 {{ Math.round((m.usage.api_ratio || 0) * 100) }}% · 其余字符估算</div>
          </template>
          <div v-else class="pempty">用量计量未启用</div>
        </div>
        <div class="panel">
          <h3><i></i>账号构成</h3>
          <div class="donutwrap">
            <div class="donutbox">
              <svg viewBox="0 0 96 96" class="donut">
                <circle cx="48" cy="48" r="34" class="bgc" />
                <circle v-for="(s, i) in donutSegs" :key="i" cx="48" cy="48" r="34"
                        :stroke="s.c" :stroke-dasharray="s.len + ' ' + (214 - s.len)" :stroke-dashoffset="s.off" />
              </svg>
              <div class="dcenter"><b>{{ m.kpis.users }}</b><span>在册账号</span></div>
            </div>
            <div class="legend">
              <div v-for="(s, i) in donutSegs" :key="i"><i :style="{ background: s.c }"></i>{{ s.name }} <b>{{ s.v }}</b></div>
            </div>
          </div>
        </div>
        <div class="panel">
          <h3><i></i>审计事件流</h3>
          <div class="stream">
            <div v-if="!m.audit_recent?.length" class="pempty">暂无审计事件</div>
            <div class="track">
              <div class="item" v-for="(e, i) in m.audit_recent" :key="'a' + i">
                <span class="ts">{{ e.ts }}</span><span class="us">{{ e.user }}</span>
                <span class="ac">{{ e.act }}</span>
              </div>
              <div class="item" v-for="(e, i) in m.audit_recent" :key="'b' + i" aria-hidden="true">
                <span class="ts">{{ e.ts }}</span><span class="us">{{ e.user }}</span>
                <span class="ac">{{ e.act }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </main>
  </div>
  <div class="screen loading" v-else>
    <div class="bg-grid" aria-hidden="true"></div>
    <p v-if="!loadErr">大屏数据加载中…</p>
    <div v-else class="errbox">
      <p>{{ loadErr.includes('403') || loadErr.includes('治理') ? '数据大屏为治理视角，当前账号无权访问' : '大屏数据加载失败：' + loadErr }}</p>
      <button class="back" @click="back">返回工作台</button>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import store from '../store'
import LogoMark from '../components/LogoMark.vue'
import { PAGES } from '../router'

const router = useRouter()
const m = ref(null)
const shown = reactive({})
const tick = ref(0)
const kpiList = [
  { id: 'users', l: '在册账号' }, { id: 'docs', l: '知识文档' },
  { id: 'convs_today', l: '今日会话' }, { id: 'active_today', l: '今日活跃' },
  { id: 'jobs_done', l: '沙箱产物' }, { id: 'audit_total', l: '审计链长' }
]

/* —— 数字滚动（rAF 缓动）—— */
function animateTo(id, target) {
  const from = Number(shown[id] || 0), t0 = performance.now()
  const step = t => {
    const p = Math.min(1, (t - t0) / 850)
    shown[id] = Math.round(from + (target - from) * (1 - Math.pow(1 - p, 3)))
    if (p < 1) requestAnimationFrame(step)
  }
  requestAnimationFrame(step)
}

/* —— 时钟 —— */
const clock = ref(''), dateStr = ref(''), week = ref('')
let timer = null
function tickClock() {
  const n = new Date(), p = x => String(x).padStart(2, '0')
  clock.value = `${p(n.getHours())}:${p(n.getMinutes())}:${p(n.getSeconds())}`
  dateStr.value = `${n.getFullYear()}-${p(n.getMonth() + 1)}-${p(n.getDate())}`
  week.value = '周' + '日一二三四五六'[n.getDay()]
}

/* —— 拉取与动画 —— */
const loadErr = ref('')
async function load() {
  try {
    const d = await api('/api/screen/metrics')
    m.value = d
    loadErr.value = ''
    kpiList.forEach(k => animateTo(k.id, d.kpis[k.id]))
    tick.value++
  } catch (e) {
    // 无权限（业务账号旧缓存菜单误入）/ 网络失败：给出明确态，不无限转圈
    loadErr.value = String(e.message || e)
  }
}

const days = computed(() => (m.value?.trend || []).map(t => t.d.slice(3)))
const pts = computed(() => {
  const t = m.value?.trend || [], max = Math.max(1, ...t.map(x => x.v))
  return t.map((x, i) => ({ x: 12 + i * 49.3, y: 90 - (x.v / max) * 62, v: x.v }))
})
const linePath = computed(() => pts.value.map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' '))
const areaPath = computed(() => (linePath.value ? `${linePath.value} L${(12 + 6 * 49.3).toFixed(1)} 96 L12 96 Z` : ''))

const kbMax = computed(() => Math.max(1, ...(m.value?.kb_top || []).map(r => r.v)))
const actMax = computed(() => Math.max(1, ...(m.value?.actions || []).map(r => r.v)))
const deltaText = computed(() => {
  const d = (m.value?.kpis.convs_today || 0) - (m.value?.kpis.convs_yesterday || 0)
  return d > 0 ? `+${d}` : `${d}`
})
const pct = (v, max) => `${Math.max(4, Math.round(v / max * 100))}%`
const successRate = computed(() => {
  const d = m.value?.kpis.jobs_done || 0, f = m.value?.kpis.jobs_fail || 0
  return d + f ? Math.round(d / (d + f) * 100) : 100
})
const ringArc = computed(() => `${(163.4 * successRate.value / 100).toFixed(1)} 163.4`)

const DCOLORS = ['#45e6ff', '#ff5ca8', '#9d7bff', '#ffc857', '#5cf2b3', '#ff8a5c']

/* —— 模型服务面板（D46）：全量注册表状态行；脱敏——只有名称/类型/开关/连通态/名单人数 —— */
const TYPE_LABEL = { chat: '对话', vision: '视觉', image_gen: '文生图', video_gen: '视频',
                     asr: '语音识别', tts: '语音合成', embedding: '向量化', rerank: '重排', parser: '解析' }
function stLabel(mm) {
  if (!mm.enabled) return '已停用'
  if (mm.blocked) return '外联阻断'
  return mm.live ? '在线' : '内置模拟'
}
function dotCls(mm) {
  if (!mm.enabled) return {}
  if (mm.blocked) return { warn: true }
  return mm.live ? { live: true } : { sim: true }
}
const donutSegs = computed(() => {
  const rs = m.value?.roles || [], total = rs.reduce((a, r) => a + r.v, 0) || 1
  let acc = 0
  return rs.map((r, i) => {
    const len = Math.max(2, r.v / total * 214 - 3)
    const seg = { name: r.role, v: r.v, c: DCOLORS[i % DCOLORS.length], len, off: -acc }
    acc += r.v / total * 214
    return seg
  })
})

/* —— 模型用量面板（D47a）：今日 token 总量 + 按模型分布 + 计量口径如实标注 —— */
const usageMax = computed(() => Math.max(1, ...(m.value?.usage?.by_model || []).map(r => r.v)))
function fmtTok(n) {
  const v = Number(n || 0)
  if (Math.abs(v) >= 1e6) return (v / 1e6).toFixed(1) + 'M'
  if (Math.abs(v) >= 1e3) return (v / 1e3).toFixed(1) + 'K'
  return String(v)
}

function back() {
  const first = (store.user?.menus || []).find(k => PAGES[k] && k !== 'screen')
  router.push(first ? PAGES[first].path : '/login')
}

let refresher = null
onMounted(() => {
  tickClock(); timer = setInterval(tickClock, 1000)
  load(); refresher = setInterval(() => { if (!document.hidden) load() }, 30000)
})
onUnmounted(() => { clearInterval(timer); clearInterval(refresher) })
</script>

<style scoped>
.screen { position: fixed; inset: 0; z-index: 50; overflow-x: hidden; overflow-y: auto;
  display: flex; flex-direction: column;
  background: radial-gradient(1100px 700px at 18% -10%, #1b1040 0%, transparent 55%),
    radial-gradient(900px 600px at 110% 15%, #06305a 0%, transparent 50%),
    linear-gradient(160deg, #060a1c 0%, #0a0f2a 55%, #070a1e 100%);
  color: #dceaff; font-family: 'Noto Serif SC', 'Source Han Serif SC', serif; }
.screen::-webkit-scrollbar { width: 8px; }
.screen::-webkit-scrollbar-thumb { background: rgba(90, 150, 255, .28); border-radius: 4px; }
.screen::-webkit-scrollbar-thumb:hover { background: rgba(90, 150, 255, .45); }
.screen::-webkit-scrollbar-track { background: transparent; }
.bg-grid { position: fixed; inset: 0; opacity: .5; pointer-events: none;   /* fixed：滚动时网格仍铺满可视区 */
  background-image: linear-gradient(rgba(80, 140, 255, .07) 1px, transparent 1px),
    linear-gradient(90deg, rgba(80, 140, 255, .07) 1px, transparent 1px);
  background-size: 44px 44px; mask-image: radial-gradient(80% 80% at 50% 40%, #000 30%, transparent 100%); }
.scanline { position: fixed; left: 0; right: 0; height: 120px; top: -140px; pointer-events: none;
  background: linear-gradient(180deg, transparent, rgba(69, 230, 255, .045), transparent);
  animation: scan 9s linear infinite; }
@keyframes scan { to { transform: translateY(calc(100vh + 280px)) } }

header { position: relative; display: flex; align-items: center; justify-content: space-between;
  padding: 16px 28px 10px; border-bottom: 1px solid rgba(90, 150, 255, .18); gap: 14px; flex-wrap: wrap; }
.hl { display: flex; align-items: center; gap: 13px; }

h1 { font-size: 23px; font-weight: 600; letter-spacing: .14em; margin: 0;
  background: linear-gradient(92deg, #eaf6ff 30%, #7fd8ff 55%, #ff8ec6 85%);
  -webkit-background-clip: text; background-clip: text; color: transparent;
  text-shadow: 0 0 26px rgba(90, 180, 255, .25); }
.hr { display: flex; align-items: center; gap: 18px; }
.model { font-size: 12px; color: #9fc3ee; display: flex; align-items: center; gap: 7px;
  border: 1px solid rgba(90, 150, 255, .25); border-radius: 999px; padding: 4px 13px; background: rgba(20, 40, 90, .35); }
.dot { width: 8px; height: 8px; border-radius: 999px; background: #8a93a8; }
.dot.live { background: #37e6a0; box-shadow: 0 0 8px #37e6a0; animation: pulse 1.8s ease-in-out infinite; }
.dot.warn { background: #ffc857; box-shadow: 0 0 8px rgba(255, 200, 87, .8); }
.dot.sim { background: #45e6ff; opacity: .55; }
.dot.sm { width: 7px; height: 7px; flex: none; }
@keyframes pulse { 50% { opacity: .45 } }
.clock { font-size: 24px; font-variant-numeric: tabular-nums; letter-spacing: .06em; color: #eaf6ff;
  text-shadow: 0 0 18px rgba(69, 230, 255, .35); display: flex; flex-direction: column; align-items: flex-end; line-height: 1.15; }
.clock span { font-size: 10.5px; color: #7d9cc9; letter-spacing: .12em; }
.back { border: 1px solid rgba(255, 140, 198, .45); background: rgba(160, 42, 110, .16); color: #ffb7da;
  border-radius: 8px; padding: 7px 15px; font: 12.5px/1 inherit; cursor: pointer; letter-spacing: .06em; transition: all .15s; }
.back:hover { background: rgba(160, 42, 110, .34); box-shadow: 0 0 14px rgba(255, 92, 168, .3); }

.alerts { position: relative; display: flex; gap: 10px; padding: 10px 28px 0; flex-wrap: wrap; }
.alert { display: inline-flex; align-items: center; gap: 8px; font-size: 12.5px; letter-spacing: .06em;
  border-radius: 999px; padding: 4px 14px; border: 1px solid rgba(255, 200, 87, .55);
  color: #ffd98a; background: rgba(255, 200, 87, .1); animation: blink 2.4s ease-in-out infinite; }
.alert.bad { border-color: rgba(255, 138, 92, .65); color: #ffb39a; background: rgba(255, 100, 70, .12); }
.alert.ok { border-color: rgba(55, 230, 160, .4); color: #8fe9c5; background: rgba(55, 230, 160, .07); animation: none; }
.alert.ok i { width: 7px; height: 7px; border-radius: 999px; background: #37e6a0; box-shadow: 0 0 8px #37e6a0; }
@keyframes blink { 50% { opacity: .6 } }
.kpi .base { font-size: 10.5px; color: #62809f; margin-top: 1px; }
.pempty { color: #5f7db0; font-size: 12px; text-align: center; padding: 26px 0; }
.kpis { position: relative; display: grid; grid-template-columns: repeat(6, 1fr); gap: 12px; padding: 14px 28px 4px; }
.kpi { text-align: center; padding: 10px 4px 8px; border: 1px solid rgba(90, 150, 255, .16);
  background: linear-gradient(180deg, rgba(24, 44, 96, .38), rgba(10, 18, 44, .55)); border-radius: 10px;
  clip-path: polygon(12px 0, 100% 0, 100% calc(100% - 12px), calc(100% - 12px) 100%, 0 100%, 0 12px); }
.kpi .v { font-size: 29px; font-weight: 600; font-variant-numeric: tabular-nums; color: #eaf6ff;
  text-shadow: 0 0 16px rgba(69, 230, 255, .4); }
.kpi .v i { font-style: normal; font-size: 12px; color: #7fd8ff; margin-left: 2px; }
.kpi .l { font-size: 11.5px; color: #7d9cc9; letter-spacing: .18em; margin-top: 3px; }

.grid { position: relative; flex: 1; min-height: 600px; display: grid; grid-template-columns: 1fr 1.15fr 1fr;
  gap: 14px; padding: 12px 28px 16px; }   /* min-height：视口 ≥~835px 一屏装下；更矮则整页滚动，面板不再被裁切 */
.col { display: flex; flex-direction: column; gap: 14px; min-height: 0; }
.panel { position: relative; flex: 1; min-height: 0; border: 1px solid rgba(90, 150, 255, .2); border-radius: 12px;
  background: linear-gradient(180deg, rgba(16, 28, 62, .66), rgba(8, 14, 34, .72));
  box-shadow: inset 0 0 34px rgba(30, 80, 180, .08); padding: 12px 15px 10px; overflow: hidden; }
.panel::before, .panel::after { content: ''; position: absolute; width: 14px; height: 14px; pointer-events: none; }
.panel::before { top: -1px; left: -1px; border-top: 2px solid #45e6ff; border-left: 2px solid #45e6ff; }
.panel::after { bottom: -1px; right: -1px; border-bottom: 2px solid #ff5ca8; border-right: 2px solid #ff5ca8; }
h3 { font-size: 13.5px; font-weight: 600; letter-spacing: .1em; margin: 0 0 10px; color: #cfe6ff;
  display: flex; align-items: center; gap: 8px; }
h3 i { width: 4px; height: 15px; background: linear-gradient(#45e6ff, #ff5ca8); border-radius: 2px; }
.h3s { margin-left: auto; font-size: 10px; color: #5f7db0; letter-spacing: .08em; }

.trend { width: 100%; height: auto; }
.trend .gl line { stroke: rgba(90, 150, 255, .12); stroke-width: 1; }
.trend .stroke { fill: none; stroke: #45e6ff; stroke-width: 2.2; stroke-linejoin: round; stroke-linecap: round;
  filter: drop-shadow(0 0 5px rgba(69, 230, 255, .55)); stroke-dasharray: 600; stroke-dashoffset: 600;
  animation: draw 1.6s ease-out forwards; }
@keyframes draw { to { stroke-dashoffset: 0 } }
.trend .fade { animation: fadein 1.8s ease-out both; }
@keyframes fadein { from { opacity: 0 } }
.trend .pt { fill: #0a122c; stroke: #7fe9ff; stroke-width: 1.6; animation: fadein .6s ease-out both; }
.trend .tv { font-size: 9.5px; fill: #9fd8ff; text-anchor: middle; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; }
.trend .td { font-size: 9px; fill: #62809f; text-anchor: middle; }

.hbar, .qrow { display: flex; align-items: center; gap: 9px; margin: 9px 0; }
.hbar .n { width: 108px; font-size: 12px; color: #b9d4f5; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: none; }
.qrow .rank { width: 20px; height: 20px; flex: none; border-radius: 6px; font-size: 11px; font-weight: 600;
  display: flex; align-items: center; justify-content: center; background: rgba(90, 150, 255, .14); color: #9fc3ee; }
.qrow.top .rank { background: linear-gradient(135deg, #ff5ca8, #b44df0); color: #fff; box-shadow: 0 0 10px rgba(255, 92, 168, .5); }
.qrow .q { flex: 1; min-width: 0; font-size: 12px; color: #cfe6ff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.track { flex: none; height: 8px; border-radius: 999px; background: rgba(90, 150, 255, .1); overflow: hidden; position: relative; }
.qrow .track { flex: 1; }
.fill { height: 100%; border-radius: 999px; transition: width 1s cubic-bezier(.2, .8, .2, 1); position: relative; }
.fill::after { content: ''; position: absolute; inset: 0; border-radius: 999px;
  background: linear-gradient(100deg, transparent 30%, rgba(255, 255, 255, .5) 50%, transparent 70%);
  background-size: 200% 100%; animation: shimmer 2.4s linear infinite; }
@keyframes shimmer { from { background-position: 180% 0 } to { background-position: -80% 0 } }
.f1 { background: linear-gradient(90deg, #1f9fd4, #45e6ff); box-shadow: 0 0 9px rgba(69, 230, 255, .45); }
.f0 { background: linear-gradient(90deg, #c22d82, #ff5ca8); box-shadow: 0 0 10px rgba(255, 92, 168, .5); }

/* 模型服务面板（D46）：注册表逐行状态；面板高度随三联列均分，列表在余量内滚动不裁切。
   治理排行同治（中列三联后均分高度变小，行距压缩 + 滚动兜底，矮窗口不再裁行） */
.apanel { display: flex; flex-direction: column; }
.alist { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; padding-right: 2px; }
.alist::-webkit-scrollbar { width: 5px; }
.alist::-webkit-scrollbar-thumb { background: rgba(90, 150, 255, .3); border-radius: 4px; }
.alist .qrow { margin: 5px 0; }
.mpanel { display: flex; flex-direction: column; }
.mlist { display: flex; flex-direction: column; gap: 4px; flex: 1; min-height: 0; overflow-y: auto; padding-right: 2px; }
.mlist::-webkit-scrollbar { width: 5px; }
.mlist::-webkit-scrollbar-thumb { background: rgba(90, 150, 255, .3); border-radius: 4px; }
.mrow { display: flex; align-items: center; gap: 8px; padding: 3.5px 8px; font-size: 12px;
  border: 1px solid rgba(90, 150, 255, .16); border-radius: 7px; background: rgba(20, 40, 90, .26); }
.mrow.off { opacity: .5; }
.mname { flex: 1; min-width: 0; color: #cfe6ff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; }
.mtag { flex: none; font-size: 10px; color: #7fd8ff; border: 1px solid rgba(69, 230, 255, .3);
  border-radius: 4px; padding: 0 5px; line-height: 16px; }
.mbdg { flex: none; font-size: 10px; border-radius: 4px; padding: 0 5px; line-height: 16px; }
.mbdg.dft { color: #ffb7da; border: 1px solid rgba(255, 92, 168, .45); background: rgba(160, 42, 110, .22); }
.mbdg.lim { color: #ffd98a; border: 1px solid rgba(255, 200, 87, .35); background: rgba(255, 200, 87, .08); }
.mst { flex: none; font-size: 11px; }
.mst.ok { color: #8fe9c5; } .mst.w { color: #ffd98a; } .mst.s { color: #7fd8ff; opacity: .8; } .mst.x { color: #62809f; }

/* 模型用量面板（D47a） */
.upanel { display: flex; flex-direction: column; }
.uhead { display: flex; align-items: baseline; gap: 14px; margin-bottom: 8px; flex-wrap: wrap; }
.ubig { font-size: 30px; font-weight: 600; color: #eaf6ff; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace;
  text-shadow: 0 0 16px rgba(69, 230, 255, .4); }
.udelta { display: flex; flex-direction: column; gap: 1px; font-size: 11px; color: #7fd8ff; }
.usep { color: #62809f; }
.ulist { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; justify-content: center; padding-right: 2px; }
.ulist::-webkit-scrollbar { width: 5px; }
.ulist::-webkit-scrollbar-thumb { background: rgba(90, 150, 255, .3); border-radius: 4px; }
.unote { font-size: 10px; color: #5f7db0; letter-spacing: .04em; margin-top: 6px; }
.hbar .v, .qrow .v { width: 52px; flex: none; font-size: 12px; color: #eaf6ff; text-align: right;
  white-space: nowrap; font-variant-numeric: tabular-nums; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; }

.ringwrap { display: flex; align-items: center; gap: 18px; }
.ringbox, .donutbox { position: relative; width: 128px; height: 128px; flex: none; }
.ring, .donut { width: 100%; height: 100%; display: block; transform: rotate(-90deg); }
.rcenter, .dcenter { position: absolute; inset: 0; display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 2px; pointer-events: none; }
.rcenter b { font-size: 17px; color: #eaf6ff; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; }
.rcenter span { font-size: 9px; color: #7d9cc9; letter-spacing: .1em; }
.ring .bgc, .ring .fgc, .donut circle { fill: none; stroke-width: 8; }
.ring .bgc { stroke: rgba(90, 150, 255, .13); }
.ring .fgc { stroke: #37e6a0; stroke-linecap: round; filter: drop-shadow(0 0 6px rgba(55, 230, 160, .5));
  transition: stroke-dasharray 1s ease; }
.chips { flex: 1; display: grid; grid-template-columns: 1fr 1fr; gap: 9px; }
.chip { border: 1px solid rgba(90, 150, 255, .22); border-radius: 9px; padding: 8px 11px; font-size: 11px;
  color: #9fc3ee; background: rgba(20, 40, 90, .3); display: flex; flex-direction: column; gap: 2px; }
.chip b { font-size: 19px; color: #eaf6ff; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; }
.chip.ok b { color: #5cf2b3; } .chip.bad b { color: #ff8a5c; } .chip.wait b { color: #ffc857; }

.donutwrap { display: flex; align-items: center; gap: 16px; }
.donut .bgc { stroke: rgba(90, 150, 255, .12); }
.donut circle:not(.bgc) { transition: stroke-dasharray .9s ease, stroke-dashoffset .9s ease; }
.dcenter b { font-size: 26px; font-weight: 600; color: #eaf6ff; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace;
  text-shadow: 0 0 14px rgba(69, 230, 255, .4); line-height: 1; }
.dcenter span { font-size: 10px; color: #7d9cc9; letter-spacing: .14em; line-height: 1; }
.legend { flex: 1; display: grid; gap: 6px; font-size: 11.5px; color: #b9d4f5; }
.legend div { display: flex; align-items: center; gap: 7px; }
.legend i { width: 9px; height: 9px; border-radius: 3px; flex: none; }
.legend b { margin-left: auto; color: #eaf6ff; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; }

.stream { position: relative; height: calc(100% - 34px); min-height: 120px; overflow: hidden;
  mask-image: linear-gradient(180deg, transparent, #000 12%, #000 88%, transparent); }
/* 事件流轨道与进度条轨道撞名（.track 通用规则给 8px 高 + overflow:hidden），
   这里必须覆写回来，否则 16 条事件被压成 8px 不可见（D17 遗留，D46 修复） */
.stream .track { height: auto; overflow: visible; display: flex; flex-direction: column; gap: 7px; animation: roll 22s linear infinite; }
.stream:hover .track { animation-play-state: paused; }
@keyframes roll { to { transform: translateY(-50%) } }
.item { display: flex; gap: 10px; align-items: baseline; font-size: 12px; padding: 6px 9px;
  border-left: 2px solid #2b6fb8; background: rgba(20, 40, 90, .28); border-radius: 0 7px 7px 0; }
.item .ts { color: #62809f; font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; font-size: 10.5px; flex: none; }
.item .us { color: #7fd8ff; flex: none; }
.item .ac { color: #cfe6ff; }

footer { display: none; }   /* 底部说明行已按 Wordless 原则移除 */
.loading { display: flex; align-items: center; justify-content: center; color: #7d9cc9; letter-spacing: .3em; }
.errbox { text-align: center; }
.errbox p { letter-spacing: .1em; margin-bottom: 16px; color: #ffb39a; }

@media (max-width: 1100px) {
  .grid { grid-template-columns: 1fr 1fr; }
  .kpis { grid-template-columns: repeat(3, 1fr); }
}
@media (max-width: 760px) {
  .grid { grid-template-columns: 1fr; min-height: 0; }
  .kpis { grid-template-columns: repeat(2, 1fr); }
}
</style>
