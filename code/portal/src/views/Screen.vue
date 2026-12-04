<template>
  <div class="screen" v-if="m">
    <div class="bg-grid" aria-hidden="true"></div>

    <header>
      <div class="hl">
        <LogoMark :size="34" variant="dark" />
        <div>
          <h1>瀚海明微 · 运营数据大屏</h1>
        </div>
      </div>
      <div class="hr">
        <div class="clock">{{ clock }}<span>{{ dateStr }} {{ week }}</span></div>
        <button class="back" @click="back">返回工作台</button>
      </div>
    </header>

    <section class="alerts" aria-live="polite">
      <template v-if="m.alerts?.length">
        <!-- D114：任务失败告警可点击下钻明细 -->
        <div v-for="(a, i) in m.alerts" :key="i" class="alert" :class="[a.level, { link: a.jobs }]"
             :title="a.jobs ? '点击查看失败任务明细' : ''"
             @click="a.jobs && (failedOpen = true)">{{ a.label }}</div>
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
      <!-- D92：面板可点击放大（标题栏 zoom-in，Esc/遮罩关闭）——小窗口/面板内容
           多时不再「无法完全展开」；h3s 副注补口径（这屏每个窗看什么） -->
      <!-- 左列 -->
      <div class="col">
        <div class="panel" :class="{ zoomed: zoom === 'trend' }">
          <h3 @click="zoom = zoom === 'trend' ? null : 'trend'" title="点击放大 / 缩回"><i></i>近 7 日对话趋势<span class="h3s">每日会话数</span></h3>
          <div class="pbody trendbox">
            <svg :key="tick" viewBox="0 0 320 128" class="trend" role="img" aria-label="近7日对话趋势">
              <defs>
                <linearGradient id="ag" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0" stop-color="#e8c987" stop-opacity=".4" />
                  <stop offset="1" stop-color="#e8c987" stop-opacity="0" />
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
        </div>
        <div class="panel" :class="{ zoomed: zoom === 'kb' }">
          <h3 @click="zoom = zoom === 'kb' ? null : 'kb'" title="点击放大 / 缩回"><i></i>知识库规模<span class="h3s">仅数量 · 库名不上屏</span></h3>
          <div class="pbody">
            <div v-if="!m.kb_stat || !m.kb_stat.libs" class="pempty">暂无知识库</div>
            <div v-else class="kbnums">
              <div class="kbnum"><b>{{ m.kb_stat.libs }}</b><span>在用知识库</span></div>
              <div class="kbnum"><b>{{ m.kb_stat.docs }}</b><span>在库文档</span></div>
            </div>
          </div>
        </div>
      </div>

      <!-- 中列 -->
      <div class="col">
        <div class="panel apanel" :class="{ zoomed: zoom === 'act' }">
          <h3 @click="zoom = zoom === 'act' ? null : 'act'" title="点击放大 / 缩回"><i></i>治理动作排行<span class="h3s">今日 · 共 {{ (m.actions || []).length }} 项</span></h3>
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
        <div class="panel mpanel" :class="{ zoomed: zoom === 'models' }">
          <h3 @click="zoom = zoom === 'models' ? null : 'models'" title="点击放大 / 缩回"><i></i>模型服务<span class="h3s">{{ (m.models || []).length }} 个注册 · 点击标题看全</span></h3>
          <div v-if="!m.models?.length" class="pempty">未注册模型</div>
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
        <div class="panel rowpanel" :class="{ zoomed: zoom === 'jobs' }">
          <h3 @click="zoom = zoom === 'jobs' ? null : 'jobs'" title="点击放大 / 缩回"><i></i>沙箱与审批<span class="h3s">任务成功率 · 审批存量</span></h3>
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
              <!-- D114：失败强杀可点击下钻明细 -->
              <div class="chip bad" :class="{ link: m.kpis.jobs_fail }"
                   :title="m.kpis.jobs_fail ? '点击查看失败任务明细' : ''"
                   @click="m.kpis.jobs_fail && (failedOpen = true)">失败强杀<b>{{ m.kpis.jobs_fail }}</b></div>
              <div class="chip wait">待审单<b>{{ m.kpis.appr_pending }}</b></div>
              <div class="chip">会话总量<b>{{ m.kpis.convs }}</b></div>
            </div>
          </div>
        </div>
      </div>

      <!-- 右列 -->
      <div class="col">
        <div class="panel upanel" :class="{ zoomed: zoom === 'usage' }">
          <h3 @click="zoom = zoom === 'usage' ? null : 'usage'" title="点击放大 / 缩回"><i></i>模型用量<span class="h3s">今日 token · 按模型</span></h3>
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
        <div class="panel" :class="{ zoomed: zoom === 'users' }">
          <h3 @click="zoom = zoom === 'users' ? null : 'users'" title="点击放大 / 缩回"><i></i>账号构成<span class="h3s">按角色</span></h3>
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
              <div v-for="(s, i) in donutSegs" :key="i" :title="s.name"><i :style="{ background: s.c }"></i><span class="ln">{{ s.name }}</span><b>{{ s.v }}</b></div>
            </div>
          </div>
        </div>
        <div class="panel" :class="{ zoomed: zoom === 'audit' }">
          <h3 @click="zoom = zoom === 'audit' ? null : 'audit'" title="点击放大 / 缩回"><i></i>审计事件流<span class="h3s">实时滚动 · 悬停暂停</span></h3>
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
    <!-- D92 放大态遮罩：点空白或按 Esc 关闭 -->
    <div v-if="zoom" class="zoommask" @click="zoom = null"></div>

    <!-- D114 失败任务下钻：元数据级明细（类型/任务号/操作人/时间；提示词与文件名不下发），Esc/遮罩/按钮关闭 -->
    <div v-if="failedOpen" class="fwrap" @click.self="failedOpen = false">
      <div class="fpanel">
        <div class="fhd">
          <h3 style="cursor: default" @click="failedOpen = false"><i></i>失败任务明细</h3>
          <span class="fsub">最近 {{ (m.failed_jobs || []).length }} 条 · 仅类型与时间不含内容</span>
          <button class="fclose" title="关闭（Esc）" @click="failedOpen = false">✕</button>
        </div>
        <div class="flist hh-scroll-slim">
          <div v-for="j in m.failed_jobs" :key="j.id" class="frow">
            <span class="ts">{{ j.ts }}</span>
            <span class="fkind">{{ j.kind }}</span>
            <span class="fname" :title="'任务号 · ' + j.id">{{ j.id }}</span>
            <span class="fuser" :title="'操作人 · ' + j.user">{{ j.user }}</span>
          </div>
          <div v-if="!m.failed_jobs?.length" class="pempty">无失败任务记录</div>
        </div>
      </div>
    </div>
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
/* D92 面板放大：zoom=面板 key（点标题栏切换；Esc/遮罩关闭）——
   小窗口/内容多时面板内部滚动有限，放大态原地铺开看全 */
const zoom = ref(null)
/* D114 失败任务下钻弹窗（告警位/失败强杀 chip 点击打开；Esc/遮罩/✕ 关闭） */
const failedOpen = ref(false)
function onKey(e) { if (e.key === 'Escape') { zoom.value = null; failedOpen.value = false } }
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

/* D110 品牌化配色：藏蓝底 + 鎏金强调（与 LogoMark dark 变体同源），环形图用
   金/钢蓝/藕紫/青瓷/陶红/灰蓝的低饱和序列——政务指挥中心气质，替代霓虹青粉 */
const DCOLORS = ['#e3bd6d', '#7fa3cf', '#b48ec7', '#69c39d', '#d98a6e', '#9fb3c8']

/* —— 模型服务面板（D46）：全量注册表状态行；脱敏——只有名称/类型/开关/连通态/名单人数 —— */
const TYPE_LABEL = { chat: '对话', vision: '视觉', image_gen: '文生图', video_gen: '视频',
                     asr: '语音识别', tts: '语音合成', embedding: '向量化', rerank: '重排', parser: '解析' }
function stLabel(mm) {
  if (!mm.enabled) return '已停用'
  if (mm.blocked) return '外联阻断'
  return mm.live ? '在线' : '未接入'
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
  window.addEventListener('keydown', onKey)          // D92：Esc 关闭放大面板
})
onUnmounted(() => { clearInterval(timer); clearInterval(refresher)
  window.removeEventListener('keydown', onKey) })
</script>

<style scoped>
.screen { position: fixed; inset: 0; z-index: 50; overflow: hidden;   /* D72：一屏自适应（≤760px 宽恢复滚动，见媒体查询） */
  display: flex; flex-direction: column;
  background: radial-gradient(1100px 700px at 18% -10%, #14295c 0%, transparent 55%),
    radial-gradient(900px 600px at 110% 15%, #0d2145 0%, transparent 50%),
    linear-gradient(160deg, #081021 0%, #0a1830 55%, #071226 100%);
  color: #e8e3d5; font-family: 'Noto Serif SC', 'Source Han Serif SC', serif; }
.screen::-webkit-scrollbar { width: 8px; }
.screen::-webkit-scrollbar-thumb { background: rgba(216, 178, 110, .28); border-radius: 4px; }
.screen::-webkit-scrollbar-thumb:hover { background: rgba(216, 178, 110, .45); }
.screen::-webkit-scrollbar-track { background: transparent; }
.bg-grid { position: fixed; inset: 0; opacity: .5; pointer-events: none;   /* fixed：滚动时网格仍铺满可视区 */
  background-image: linear-gradient(rgba(212, 175, 110, .05) 1px, transparent 1px),
    linear-gradient(90deg, rgba(212, 175, 110, .05) 1px, transparent 1px);
  background-size: 44px 44px; mask-image: radial-gradient(80% 80% at 50% 40%, #000 30%, transparent 100%); }
header { position: relative; display: flex; align-items: center; justify-content: space-between;
  padding: 16px 28px 10px; border-bottom: 1px solid rgba(240, 212, 138, .16); gap: 14px; flex-wrap: wrap; }
.hl { display: flex; align-items: center; gap: 13px; }

h1 { font-size: 23px; font-weight: 600; letter-spacing: .14em; margin: 0;
  background: linear-gradient(92deg, #f7ecd2 30%, #e8c987 55%, #caa45e 85%);
  -webkit-background-clip: text; background-clip: text; color: transparent;
  text-shadow: 0 0 26px rgba(216, 154, 62, .2); }
.hr { display: flex; align-items: center; gap: 18px; }
.dot { width: 8px; height: 8px; border-radius: 999px; background: #8a93a8; }
.dot.live { background: #37e6a0; box-shadow: 0 0 8px #37e6a0; animation: pulse 1.8s ease-in-out infinite; }
.dot.warn { background: #ffc857; box-shadow: 0 0 8px rgba(255, 200, 87, .8); }
.dot.sim { background: #d9b36a; opacity: .55; }
.dot.sm { width: 7px; height: 7px; flex: none; }
@keyframes pulse { 50% { opacity: .45 } }
.clock { font-size: 24px; font-variant-numeric: tabular-nums; letter-spacing: .06em; color: #f2e6c8;
  text-shadow: 0 0 18px rgba(216, 154, 62, .22); display: flex; flex-direction: column; align-items: flex-end; line-height: 1.15; }
.clock span { font-size: 10.5px; color: #9aa8bd; letter-spacing: .12em; }
.back { border: 1px solid rgba(240, 212, 138, .4); background: rgba(216, 154, 62, .12); color: #f0d9a8;
  border-radius: 8px; padding: 7px 15px; font: 12.5px/1 inherit; cursor: pointer; letter-spacing: .06em; transition: all .22s var(--hh-ease); }
.back:hover { background: rgba(216, 154, 62, .28); box-shadow: 0 0 14px rgba(216, 154, 62, .25); }

.alerts { position: relative; display: flex; gap: 10px; padding: 10px 28px 0; flex-wrap: wrap; }
.alert { display: inline-flex; align-items: center; gap: 8px; font-size: 12.5px; letter-spacing: .06em;
  border-radius: 999px; padding: 4px 14px; border: 1px solid rgba(255, 200, 87, .55);
  color: #ffd98a; background: rgba(255, 200, 87, .1); animation: blink 2.4s ease-in-out infinite; }
.alert.bad { border-color: rgba(255, 138, 92, .65); color: #ffb39a; background: rgba(255, 100, 70, .12); }
.alert.ok { border-color: rgba(55, 230, 160, .4); color: #8fe9c5; background: rgba(55, 230, 160, .07); animation: none; }
.alert.ok i { width: 7px; height: 7px; border-radius: 999px; background: #37e6a0; box-shadow: 0 0 8px #37e6a0; }
@keyframes blink { 50% { opacity: .6 } }
.kpi .base { font-size: 10.5px; color: #8a94a3; margin-top: 1px; }
.pempty { color: #8a94a3; font-size: 12px; text-align: center; padding: 26px 0; }
.kpis { position: relative; display: grid; grid-template-columns: repeat(6, 1fr); gap: 12px; padding: 14px 28px 4px; }
.kpi { text-align: center; padding: 10px 4px 8px; border: 1px solid rgba(216, 178, 110, .18);
  background: linear-gradient(180deg, rgba(20, 34, 66, .42), rgba(9, 16, 34, .6)); border-radius: 10px;
  clip-path: polygon(12px 0, 100% 0, 100% calc(100% - 12px), calc(100% - 12px) 100%, 0 100%, 0 12px); }
.kpi .v { font-size: 29px; font-weight: 600; font-variant-numeric: tabular-nums; color: #f2ead2;
  text-shadow: 0 0 16px rgba(216, 154, 62, .28); }
.kpi .v i { font-style: normal; font-size: 12px; color: #d9b36a; margin-left: 2px; }
.kpi .l { font-size: 11.5px; color: #9aa8bd; letter-spacing: .18em; margin-top: 3px; }

/* D72 大屏一屏自适应（用户报障：部分显示屏页面太长要滚动）：
   2026-11-14 重叠事故的教训是"面板不许缩"（缩了会被 overflow:hidden 裁内容）；
   本轮把每个面板的内容区改成可内部滚动的 flex 体（alist/mlist/ulist/pbody/stream），
   收缩从"裁切"变成"出滚动条"——shrink 由此变安全，整页不再滚动。
   历史根因注释保留于 git 历史：basis=auto + 整页滚动方案已被本方案取代。 */
.grid { position: relative; flex: 1 1 0; min-height: 0; display: grid; grid-template-columns: 1fr 1.15fr 1fr;
  gap: 14px; padding: 12px 28px 16px; }
.col { display: flex; flex-direction: column; gap: 14px; min-height: 0; overflow: hidden; }
.panel { position: relative; flex: 1 1 0; min-height: 104px; display: flex; flex-direction: column;
  border: 1px solid rgba(216, 178, 110, .18); border-radius: 10px;
  background: linear-gradient(180deg, rgba(15, 26, 52, .66), rgba(7, 13, 30, .72));
  box-shadow: inset 0 0 34px rgba(216, 154, 62, .05); padding: 12px 15px 10px; overflow: hidden; }
/* 面板内容体：占余量、可滚（D72） */
.pbody { flex: 1 1 auto; min-height: 56px; overflow-y: auto; }
.pbody::-webkit-scrollbar { width: 5px; }
.pbody::-webkit-scrollbar-thumb { background: rgba(216, 178, 110, .3); border-radius: 4px; }
.pbody.trendbox { display: flex; overflow: hidden; }
.panel::before, .panel::after { content: ''; position: absolute; width: 14px; height: 14px; pointer-events: none; }
.panel::before { top: -1px; left: -1px; border-top: 2px solid #e3bd6d; border-left: 2px solid #e3bd6d; }
.panel::after { bottom: -1px; right: -1px; border-bottom: 2px solid #b9822e; border-right: 2px solid #b9822e; }
h3 { font-size: 13.5px; font-weight: 600; letter-spacing: .1em; margin: 0 0 10px; color: #e3d9c2;
  display: flex; align-items: center; gap: 8px; cursor: zoom-in; user-select: none; }
h3 i { width: 4px; height: 15px; background: linear-gradient(#f5d48a, #b9822e); border-radius: 2px; }
.h3s { margin-left: auto; font-size: 10px; color: #8a94a3; letter-spacing: .08em; }
/* D92 放大提示符：h3 尾部小镜符，hover 才亮；放大态变缩回 */
h3::after { content: '⤢'; font-size: 11px; color: #7d6a45; margin-left: 4px; flex: none;
  transition: color .15s ease, transform .15s ease; }
h3:hover::after { color: #e3bd6d; }
.panel.zoomed h3 { cursor: zoom-out; }
.panel.zoomed h3::after { content: '✕'; }

/* D92 面板放大态：原地变全屏卡（同一 DOM，内容自然铺开、列表内部滚动） */
.zoommask { position: fixed; inset: 0; z-index: 58; background: rgba(3, 7, 18, .82); }

/* D114 失败任务下钻弹窗（藏蓝+鎏金同源） */
.alert.link { cursor: pointer; transition: background-color var(--hh-t) var(--hh-ease), border-color var(--hh-t) var(--hh-ease); }
.alert.link:hover { background: rgba(255, 100, 70, .28); border-color: rgba(255, 138, 92, .9); }
.chip.link { cursor: pointer; transition: border-color var(--hh-t) var(--hh-ease), background-color var(--hh-t) var(--hh-ease); }
.chip.link:hover { border-color: rgba(255, 138, 92, .8); background: rgba(217, 70, 30, .16); }
.fwrap { position: fixed; inset: 0; z-index: 58; background: rgba(3, 7, 18, .82);
  display: flex; align-items: center; justify-content: center; }
.fpanel { width: min(860px, 88vw); max-height: 72vh; display: flex; flex-direction: column;
  border: 1px solid rgba(216, 178, 110, .28); border-radius: 12px;
  background: linear-gradient(180deg, rgba(15, 26, 52, .97), rgba(7, 13, 30, .99));
  box-shadow: 0 26px 90px rgba(0, 0, 0, .55); padding: 16px 20px 14px; }
.fhd { display: flex; align-items: center; gap: 10px; flex: none; }
.fhd h3 { margin: 0; cursor: default; }
.fhd h3:hover::after { color: #7d6a45; }   /* 弹窗标题不是缩放入口，hover 不点亮缩放符 */
.fsub { margin-left: auto; font-size: 11px; color: #8a94a3; letter-spacing: .06em; }
.fclose { flex: none; width: 26px; height: 26px; border: 1px solid rgba(216, 178, 110, .3);
  background: none; color: #d9b36a; border-radius: 7px; cursor: pointer; font-size: 12px; }
.fclose:hover { background: rgba(216, 154, 62, .16); color: #f0d9a8; }
.flist { flex: 1; min-height: 0; overflow-y: auto; margin-top: 12px; padding-right: 4px; }
.flist::-webkit-scrollbar { width: 6px; }
.flist::-webkit-scrollbar-thumb { background: rgba(216, 178, 110, .3); border-radius: 4px; }
.frow { display: flex; align-items: center; gap: 10px; padding: 8px 12px; margin-bottom: 6px;
  font-size: 12.5px; border-left: 2px solid #d98a6e; background: rgba(18, 32, 62, .42);
  border-radius: 0 7px 7px 0; }
.frow .ts { flex: none; color: #8a94a3; font-family: var(--hh-mono); font-size: 11px; }
.frow .fkind { flex: none; color: #f0d9a8; border: 1px solid rgba(216, 154, 62, .4);
  border-radius: 4px; padding: 0 6px; line-height: 18px; font-size: 10.5px; }
.frow .fname { flex: 1; min-width: 0; color: #8a94a3; font-family: var(--hh-mono); font-size: 11px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.frow .fuser { flex: none; color: #d9b36a; }
.panel.zoomed { position: fixed; inset: 7vh 8vw; z-index: 60; flex: none; min-height: 0;
  box-shadow: 0 26px 90px rgba(0, 0, 0, .55); animation: zpop .16s ease; }
@keyframes zpop { from { transform: scale(.96); opacity: .4 } to { transform: scale(1); opacity: 1 } }

.trend { width: 100%; height: 100%; }   /* D72：随面板余量缩放（viewBox 保持比例） */
.trend .gl line { stroke: rgba(255, 255, 255, .08); stroke-width: 1; }
.trend .stroke { fill: none; stroke: #e8c987; stroke-width: 2.2; stroke-linejoin: round; stroke-linecap: round;
  filter: drop-shadow(0 0 5px rgba(232, 201, 135, .4)); stroke-dasharray: 600; stroke-dashoffset: 600;
  animation: draw 1.6s ease-out forwards; }
@keyframes draw { to { stroke-dashoffset: 0 } }
.trend .fade { animation: fadein 1.8s ease-out both; }
@keyframes fadein { from { opacity: 0 } }
.trend .pt { fill: #0d1830; stroke: #f0d9a8; stroke-width: 1.6; animation: fadein .6s ease-out both; }
.trend .tv { font-size: 9.5px; fill: #e8cf9a; text-anchor: middle; font-family: var(--hh-mono); }
.trend .td { font-size: 9px; fill: #8a94a3; text-anchor: middle; }

.hbar, .qrow { display: flex; align-items: center; gap: 9px; margin: 9px 0; }
/* 知识库规模面板：只回数量不回库名（三员分立），两块大数字 */
.kbnums { display: flex; align-items: center; justify-content: space-around; height: 100%; }
.kbnum { display: flex; flex-direction: column; align-items: center; gap: 6px; }
.kbnum b { font-size: 34px; font-weight: 600; font-variant-numeric: tabular-nums; color: #f2ead2;
  text-shadow: 0 0 18px rgba(216, 154, 62, .35); }
.kbnum span { font-size: 12px; color: #8a94a3; }
.hbar .n { width: 108px; font-size: 12px; color: #d5cdb8; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: none; }
.qrow .rank { width: 20px; height: 20px; flex: none; border-radius: 6px; font-size: 11px; font-weight: 600;
  display: flex; align-items: center; justify-content: center; background: rgba(216, 178, 110, .14); color: #e3bd6d; }
.qrow.top .rank { background: linear-gradient(135deg, #d89a3e, #f5d48a); color: #241a08; box-shadow: 0 0 10px rgba(216, 154, 62, .35); }
.qrow .q { flex: 1; min-width: 0; font-size: 12px; color: #e3d9c2; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.track { flex: none; height: 8px; border-radius: 999px; background: rgba(216, 178, 110, .1); overflow: hidden; position: relative; }
.qrow .track { flex: 1; }
.fill { height: 100%; border-radius: 999px; transition: width 1s cubic-bezier(.2, .8, .2, 1); position: relative; }
.fill::after { content: ''; position: absolute; inset: 0; border-radius: 999px;
  background: linear-gradient(100deg, transparent 30%, rgba(255, 255, 255, .3) 50%, transparent 70%);
  background-size: 200% 100%; animation: shimmer 2.4s linear infinite; }
@keyframes shimmer { from { background-position: 180% 0 } to { background-position: -80% 0 } }
.f1 { background: linear-gradient(90deg, #8a6a2f, #c9a35c); box-shadow: 0 0 9px rgba(201, 163, 92, .3); }
.f0 { background: linear-gradient(90deg, #d89a3e, #f5d48a); box-shadow: 0 0 10px rgba(216, 154, 62, .4); }

/* 模型服务面板（D46）：注册表逐行状态；面板高度随三联列均分，列表在余量内滚动不裁切。
   治理排行同治（中列三联后均分高度变小，行距压缩 + 滚动兜底，矮窗口不再裁行） */
.apanel { display: flex; flex-direction: column; }
.alist { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; padding-right: 2px; }
.alist::-webkit-scrollbar { width: 5px; }
.alist::-webkit-scrollbar-thumb { background: rgba(216, 178, 110, .3); border-radius: 4px; }
.alist .qrow { margin: 5px 0; }
.mpanel { display: flex; flex-direction: column; }
.mlist { display: flex; flex-direction: column; gap: 4px; flex: 1; min-height: 0; overflow-y: auto; padding-right: 2px; }
.mlist::-webkit-scrollbar { width: 5px; }
.mlist::-webkit-scrollbar-thumb { background: rgba(216, 178, 110, .3); border-radius: 4px; }
.mrow { display: flex; align-items: center; gap: 8px; padding: 4px 8px; min-height: 27px; line-height: 1.35; font-size: 12px;
  border: 1px solid rgba(216, 178, 110, .14); border-radius: 7px; background: rgba(18, 32, 62, .3); }
.mrow.off { opacity: .5; }
.mname { flex: 1; min-width: 0; color: #e3d9c2; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  font-family: var(--hh-mono); }
.mtag { flex: none; font-size: 10px; color: #d9b36a; border: 1px solid rgba(216, 154, 62, .35);
  border-radius: 4px; padding: 0 5px; line-height: 16px; }
.mbdg { flex: none; font-size: 10px; border-radius: 4px; padding: 0 5px; line-height: 16px; }
.mbdg.dft { color: #f2d9a0; border: 1px solid rgba(240, 212, 138, .5); background: rgba(216, 154, 62, .16); }
.mbdg.lim { color: #ffd98a; border: 1px solid rgba(255, 200, 87, .35); background: rgba(255, 200, 87, .08); }
.mst { flex: none; font-size: 11px; }
.mst.ok { color: #8fe9c5; } .mst.w { color: #ffd98a; } .mst.s { color: #d9b36a; opacity: .85; } .mst.x { color: #8a94a3; }

/* 模型用量面板（D47a） */
.upanel { display: flex; flex-direction: column; }
.uhead { display: flex; align-items: baseline; gap: 14px; margin-bottom: 8px; flex-wrap: wrap; }
.ubig { font-size: 30px; font-weight: 600; color: #f2ead2; font-family: var(--hh-mono);
  text-shadow: 0 0 16px rgba(216, 154, 62, .28); }
.udelta { display: flex; flex-direction: column; gap: 1px; font-size: 11px; color: #d9b36a; }
.usep { color: #8a94a3; }
.ulist { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; justify-content: center; padding-right: 2px; }
.ulist::-webkit-scrollbar { width: 5px; }
.ulist::-webkit-scrollbar-thumb { background: rgba(216, 178, 110, .3); border-radius: 4px; }
.unote { font-size: 10px; color: #8a94a3; letter-spacing: .04em; margin-top: 6px; }
.hbar .v, .qrow .v { width: 52px; flex: none; font-size: 12px; color: #f2ead2; text-align: right;
  white-space: nowrap; font-variant-numeric: tabular-nums; font-family: var(--hh-mono); }

.ringwrap { display: flex; align-items: center; gap: 18px; flex: 1; }   /* D72：面板变高弹性后内容垂直居中 */
.ringbox, .donutbox { position: relative; width: 128px; height: 128px; flex: none; }
.ring, .donut { width: 100%; height: 100%; display: block; transform: rotate(-90deg); }
.rcenter, .dcenter { position: absolute; inset: 0; display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 2px; pointer-events: none; }
.rcenter b { font-size: 17px; color: #f2ead2; font-family: var(--hh-mono); }
.rcenter span { font-size: 9px; color: #9aa8bd; letter-spacing: .1em; }
.ring .bgc, .ring .fgc, .donut circle { fill: none; stroke-width: 8; }
.ring .bgc { stroke: rgba(216, 178, 110, .14); }
.ring .fgc { stroke: #37e6a0; stroke-linecap: round; filter: drop-shadow(0 0 6px rgba(55, 230, 160, .5));
  transition: stroke-dasharray 1s ease; }
.chips { flex: 1; display: grid; grid-template-columns: 1fr 1fr; gap: 9px; }
.chip { border: 1px solid rgba(216, 178, 110, .2); border-radius: 9px; padding: 8px 11px; font-size: 11px;
  color: #b3ab97; background: rgba(18, 32, 62, .32); display: flex; flex-direction: column; gap: 2px; }
.chip b { font-size: 19px; color: #f2ead2; font-family: var(--hh-mono); }
.chip.ok b { color: #5cf2b3; } .chip.bad b { color: #ff8a5c; } .chip.wait b { color: #ffc857; }

.donutwrap { display: flex; align-items: center; gap: 16px; flex: 1; }
.donut .bgc { stroke: rgba(216, 178, 110, .12); }
.donut circle:not(.bgc) { transition: stroke-dasharray .9s ease, stroke-dashoffset .9s ease; }
.dcenter b { font-size: 26px; font-weight: 600; color: #f2ead2; font-family: var(--hh-mono);
  text-shadow: 0 0 14px rgba(216, 154, 62, .28); line-height: 1; }
.dcenter span { font-size: 10px; color: #9aa8bd; letter-spacing: .14em; line-height: 1; }
.legend { flex: 1; min-width: 0; display: grid; gap: 6px; font-size: 11.5px; color: #d5cdb8; align-content: center; }
.legend div { display: flex; align-items: center; gap: 7px; min-width: 0; }
.legend .ln { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.legend i { width: 9px; height: 9px; border-radius: 3px; flex: none; }
.legend b { margin-left: auto; color: #f2ead2; font-family: var(--hh-mono); flex: none; }

.stream { position: relative; height: calc(100% - 34px); min-height: 120px; overflow: hidden;
  mask-image: linear-gradient(180deg, transparent, #000 12%, #000 88%, transparent); }
/* 事件流轨道与进度条轨道撞名（.track 通用规则给 8px 高 + overflow:hidden），
   这里必须覆写回来，否则 16 条事件被压成 8px 不可见（D17 遗留，D46 修复） */
.stream .track { height: auto; overflow: visible; display: flex; flex-direction: column; gap: 7px; animation: roll 22s linear infinite; }
.stream:hover .track { animation-play-state: paused; }
@keyframes roll { to { transform: translateY(-50%) } }
.item { display: flex; gap: 10px; align-items: baseline; font-size: 12px; padding: 6px 9px;
  border-left: 2px solid #b98f4a; background: rgba(18, 32, 62, .3); border-radius: 0 7px 7px 0; }
.item .ts { color: #8a94a3; font-family: var(--hh-mono); font-size: 10.5px; flex: none; }
.item .us { color: #d9b36a; flex: none; }
.item .ac { color: #e3d9c2; }

footer { display: none; }   /* 底部说明行已按 Wordless 原则移除 */
.loading { display: flex; align-items: center; justify-content: center; color: #9aa8bd; letter-spacing: .3em; }
.errbox { text-align: center; }
.errbox p { letter-spacing: .1em; margin-bottom: 16px; color: #ffb39a; }

@media (max-width: 1100px) {
  .grid { grid-template-columns: 1fr 1fr; }
  .kpis { grid-template-columns: repeat(3, 1fr); }
}
@media (max-width: 760px) {
  /* 窄幅（单列堆叠）：恢复自然高度 + 整页滚动——一屏自适应只对桌面视口有意义 */
  .screen { overflow-y: auto; }
  .grid { grid-template-columns: 1fr; flex: 1 0 auto; min-height: 0; }
  .panel { flex: 1 0 auto; }
  .kpis { grid-template-columns: repeat(2, 1fr); }
}
/* D72 矮屏紧凑档（≤820px 高：720p/768p 笔记本与矮窗口）：
   压缩头部/KPI/间距与环形图尺寸，保证一屏装下；KPI 保持一行（覆盖 1100px 断点的 3 列） */
@media (max-height: 820px) and (min-width: 761px) {
  .kpis { grid-template-columns: repeat(6, 1fr); gap: 8px; padding: 8px 20px 2px; }
  .kpi { padding: 5px 4px 5px; }
  .kpi .v { font-size: 21px; }
  .kpi .l { font-size: 10px; letter-spacing: .1em; margin-top: 1px; }
  header { padding: 9px 20px 6px; }
  h1 { font-size: 19px; }
  .clock { font-size: 19px; }
  .alerts { padding: 6px 20px 0; }
  .grid { gap: 10px; padding: 8px 20px 10px; }
  .col { gap: 10px; }
  h3 { font-size: 12.5px; margin-bottom: 6px; }
  .panel { padding: 9px 12px 8px; min-height: 96px; }
  .hbar, .qrow { margin: 5px 0; }
  .ringbox, .donutbox { width: 104px; height: 104px; }
  .chip { padding: 5px 9px; gap: 1px; }
  .chip b { font-size: 16px; }
  .stream { min-height: 84px; }
  .item { padding: 4px 8px; font-size: 11.5px; }
  .pbody { min-height: 48px; }
}
/* D92 更矮窗口档（≤700px 高）：820 档基础再收紧——头部一行化、警示条并入
   顶栏高度预算，保证 1366×664 一类小本屏不裁底部面板 */
@media (max-height: 700px) and (min-width: 761px) {
  header { padding: 6px 16px 4px; }
  h1 { font-size: 17px; }
  .clock { font-size: 16px; }
  .alerts { padding: 2px 16px 0; }
  .alert { font-size: 10px; padding: 1px 9px; }
  .kpis { padding: 4px 14px 0; gap: 6px; }
  .kpi .v { font-size: 18px; }
  .kpi .l { font-size: 9.5px; }
  .grid { gap: 8px; padding: 5px 14px 8px; }
  .col { gap: 8px; }
  .panel { padding: 7px 10px 7px; min-height: 86px; }
  .ringbox, .donutbox { width: 92px; height: 92px; }
}
/* 极矮窗口兜底（<560px 高）：硬塞不下时允许整页滚动，宁可滚不可裁 */
@media (max-height: 560px) and (min-width: 761px) {
  .screen { overflow-y: auto; }
  .grid { flex: 1 0 auto; min-height: 420px; }
}
</style>
