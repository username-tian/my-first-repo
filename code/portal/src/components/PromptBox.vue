<template>
  <div class="pb" :class="[variant, { focus: focused }]">
    <!-- 输入区（已选上下文 + 文本框 + 联想菜单）：菜单以它为定位基准，始终贴在底部控件行上方，不随控件行折成几行而变 -->
    <div class="pb-body">
      <!-- 已选上下文：专家 / 技能 / 附件（知识库走「知识范围」胶囊）；附件可以有多份，逐份可移除 -->
      <div v-if="chips.length" class="pb-chips">
        <span v-for="c in chips" :key="c.k" class="ctxchip" :title="c.tip">
          <el-icon :size="12"><component :is="c.icon" /></el-icon>
          <!-- 附件标签的文件名可点开预览（D141）；其它胶囊只显示文字 -->
          <span v-if="c.open" class="op" role="button" tabindex="0" :aria-label="'预览 ' + c.label"
                @click="$emit(c.open, c.arg)" @keyup.enter.stop="$emit(c.open, c.arg)">{{ c.label }}</span>
          <template v-else>{{ c.label }}</template>
          <i class="cx" role="button" tabindex="0" :aria-label="c.aria"
             @click="$emit(c.ev, c.arg)" @keyup.enter="$emit(c.ev, c.arg)">✕</i>
        </span>
      </div>

      <textarea ref="taEl" :value="modelValue" rows="1" :placeholder="placeholder" :disabled="disabled"
                @input="onInput" @keydown="onKey" @focus="focused = true" @blur="onBlur"
                @click="syncCaret" @keyup="onKeyUp"></textarea>

      <!-- 行首打「/」调用技能、打「@」选知识库：联想菜单，↑↓ 选择、回车选用、Esc 关闭 -->
      <div v-if="menu.open" class="pb-menu" role="listbox">
        <div class="pb-mh">{{ menu.kind === 'skill' ? '技能' : '知识库' }}<span>{{ menu.kind === 'skill' ? '回车选用' : '可多选' }}</span></div>
        <button v-for="(it, i) in menu.items" :key="it.key" type="button" class="pb-mi" :class="{ on: i === menu.idx, sel: it.checked }"
                role="option" :aria-selected="i === menu.idx" @mousedown.prevent @mousemove="menu.idx = i" @click="pick(it)">
          <el-icon :size="14"><component :is="it.icon" /></el-icon><span class="nm">{{ it.name }}</span>
          <small v-if="it.desc" class="d">{{ it.desc }}</small>
          <span v-if="it.tag" class="tag">{{ it.tag }}</span>
        </button>
        <div v-if="!menu.items.length" class="pb-none">{{ menu.kind === 'skill' ? '没有匹配的技能' : '没有可见的知识库' }}</div>
        <button v-if="menu.kind === 'kb'" type="button" class="pb-mi lnk" @mousedown.prevent @click="go('/kb')">管理知识库 ↗</button>
      </div>
    </div>

    <div class="pb-row">
      <button class="hh-iconbtn" type="button" title="添加附件（PDF / Word / Excel / PPT / 图片 / 文本，可一次选多份，也可直接拖入页面）" @click="$emit('attach')">
        <el-icon :size="17"><Plus /></el-icon>
      </button>

      <!-- 知识范围：未选择＝直接回答；选了库＝从库里找依据并逐条注明出处
           面板往哪边开、开多高由 fitPop 按按钮上下的剩余空间定（D159：此前首页固定向下 + 固定 380 磅，窗口矮一点就被窗口底边截住） -->
      <el-popover :placement="pop.kb.place" :width="316" trigger="click" popper-class="hh-pbpop" @before-enter="fitPop('kb')">
        <template #reference>
          <button ref="kbBtnEl" class="hh-pillbtn" :class="{ muted: !kbSels.length }" type="button"
                  :title="kbSels.length ? '本次任务查找的知识范围，点击调整' : '选择知识库后，回答会从库里查找依据并注明出处；也可以在输入框里打 @'"
                  @pointerdown="fitPop('kb')">
            <el-icon :size="14"><Collection /></el-icon>知识范围：{{ scopeLabel }}<el-icon class="car" :size="12"><ArrowDown /></el-icon>
          </button>
        </template>
        <div class="pop" :style="{ maxHeight: pop.kb.max + 'px' }">
          <button type="button" class="pop-i" :class="{ sel: allOn }" @click="$emit('set-kbs', kbs.map(k => k.id))">
            <el-icon :size="14"><Files /></el-icon><span class="nm">全部知识库</span><span class="tag">{{ kbs.length }} 个</span>
          </button>
          <label v-for="k in kbs" :key="k.id" class="pop-i chk">
            <input type="checkbox" :checked="kbSels.includes(k.id)" @change="$emit('toggle-kb', k.id)" />
            <span class="nm">{{ k.name }}</span><span class="tag">{{ k.tag }}</span>
          </label>
          <div v-if="!kbs.length" class="pop-none">还没有可见的知识库</div>
          <button type="button" class="pop-i lnk" @click="go('/kb')">管理知识库 ↗</button>
        </div>
      </el-popover>

      <!-- 模型：自动（默认）/ 高级指定（D155：「深度模式」开关已去掉——它绑死一个模型；要不要用工具由模型自己判断） -->
      <el-popover :placement="pop.model.place" :width="304" trigger="click" popper-class="hh-pbpop" @before-enter="fitPop('model')">
        <template #reference>
          <button ref="modelBtnEl" class="hh-pillbtn" type="button" :disabled="!modelsLive"
                  :title="modelsLive ? '模型：自动用快速档，也可以指定；查知识库、出文件、改文件这些事平台会按需要自动调用工具，不用手动切换' : '推理服务未接入，请联系系统管理员'"
                  @pointerdown="fitPop('model')">
            <el-icon :size="14"><Cpu /></el-icon>{{ modelLabel }}<el-icon class="car" :size="12"><ArrowDown /></el-icon>
          </button>
        </template>
        <div class="pop" :style="{ maxHeight: pop.model.max + 'px' }">
          <button type="button" class="pop-i" :class="{ sel: isAuto }" @click="$emit('pick-mode', 'auto')">
            <el-icon :size="14"><Cpu /></el-icon>
            <span class="nm">自动<small class="d">日常问题用快速档；做 PPT / 写文稿自动改用出稿分工的模型</small></span>
            <el-icon v-if="isAuto" class="ok" :size="14"><Check /></el-icon>
          </button>
          <div class="pop-h">高级：指定模型</div>
          <button v-for="m in models" :key="m" type="button" class="pop-i mono" :class="{ sel: !isAuto && modelSel === m }"
                  @click="$emit('pick-model', m)">
            <span class="nm">{{ m }}</span><span v-if="m === fastModel" class="tag">快速</span>
          </button>
        </div>
      </el-popover>

      <!-- 沙箱占用（D150）：出文件 / 格式转换 / 代码运行共用的执行池，有人用时才显示「在跑/上限」；
           自己的任务在排队时带上位置。只读提示，没有交互 -->
      <span v-if="sandbox && (sandbox.running || sandbox.queued)" class="hh-pillbtn sb" :class="{ full: sandbox.running >= sandbox.cap }"
            :title="sandboxTip" aria-live="polite">
        <el-icon :size="14"><Monitor /></el-icon>沙箱 {{ sandbox.running }}/{{ sandbox.cap }}<template v-if="sandbox.queued"> · 排队 {{ sandbox.queued }}</template><template v-if="sandbox.my && sandbox.my.position"> · 我第 {{ sandbox.my.position }} 位</template>
      </span>

      <!-- 文档水印（D139）：仅系统策略为「允许用户选择」时出现；开＝导出的文件附加操作人水印 -->
      <button v-if="wmOptional" class="hh-pillbtn wm" :class="{ muted: !wmOn }" type="button"
              :title="wmOn ? '导出的 Word / PDF / PPT / Excel 会附加操作人水印，点击关闭' : '导出的文件不带水印（审计仍会记录），点击开启'"
              :aria-pressed="wmOn" @click="$emit('toggle-wm')">
        <el-icon :size="14"><Stamp /></el-icon>水印：{{ wmOn ? '开' : '关' }}
      </button>

      <button v-if="busy" class="hh-send stop" type="button" title="停止生成" @click="$emit('stop')">
        <el-icon :size="15"><VideoPause /></el-icon>
      </button>
      <button v-else class="hh-send" :class="{ on: canSend }" type="button" :disabled="disabled || !canSend"
              title="发送（回车）" @click="$emit('send')">
        <el-icon :size="17"><Top /></el-icon>
      </button>
    </div>
  </div>
</template>
<script setup>
/** 输入框（2026-11-24 工作台改版；取代原 CtxAdd「＋」弹层）：首页大输入框（hero）与任务页
 *  底部输入条（inline）共用一个组件——一句话描述任务 + ＋附件 + 知识范围 + 模型（自动 /
 *  高级指定）+ 发送/停止。行首「/」调用技能、「@」选知识库。
 *  纯受控组件：业务状态全部留在父级（Chat.vue 单一数据源），这里只回传意图。
 *  口径提醒：「知识范围：未选择」＝不检索直接回答（后端 kb_ids=[]）；选了库才会带出处。 */
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Plus, ArrowDown, Top, Collection, MagicStick, Cpu, Files, Check, VideoPause, Paperclip, Lightning, Stamp, Monitor } from '@element-plus/icons-vue'

const props = defineProps({
  modelValue: { type: String, default: '' },
  variant: { type: String, default: 'hero' },            // hero=首页大输入框；inline=任务页底部输入条
  placeholder: { type: String, default: '描述你要做的事，@ 选知识库，/ 调用技能' },
  disabled: { type: Boolean, default: false },           // 不可发送（压缩上下文进行中）
  busy: { type: Boolean, default: false },               // 生成中：发送键换成停止键
  kbs: { type: Array, default: () => [] },               // [{id,name,tag}]
  kbSels: { type: Array, default: () => [] },            // 已选库 id
  skills: { type: Array, default: () => [] },            // [{key,name,desc,builtin}]
  skillSel: { type: String, default: '' },
  assistantName: { type: String, default: '' },
  attachNames: { type: Array, default: () => [] },       // 本任务的附件文件名（D135 可多份），逐份显示、逐份可移除
  attachName: { type: String, default: '' },             // 旧的单附件写法（兼容）
  models: { type: Array, default: () => [] },
  modelSel: { type: String, default: '' },
  fastModel: { type: String, default: '' },              // 注册表首项（快速档）＝「自动」位
  modelsLive: { type: Boolean, default: false },
  wmOn: { type: Boolean, default: true },                // D139：文档水印开关状态（父级按账号持久化）
  wmOptional: { type: Boolean, default: false },         // 系统策略 optional 时才显示水印胶囊
  sandbox: { type: Object, default: null }               // D150：沙箱占用 { running, cap, queued, my:{position} }；null＝旧后端，不显示
})
const emit = defineEmits(['update:modelValue', 'send', 'stop', 'attach', 'toggle-kb', 'set-kbs',
  'pick-skill', 'clear-skill', 'clear-assistant', 'remove-attach', 'open-attach', 'pick-mode', 'pick-model', 'toggle-wm'])
const router = useRouter()
const go = p => router.push(p)

/** D150 沙箱胶囊的悬停说明：在跑 / 排队 / 上限，自己的位置 */
const sandboxTip = computed(() => {
  const s = props.sandbox
  if (!s) return ''
  const mine = s.my && s.my.position ? `；你的任务排第 ${s.my.position} 位` : ''
  return `沙箱：生成文件、转换格式、运行代码共用的执行池。现在 ${s.running} 个在跑（上限 ${s.cap}）、${s.queued} 个在排队${mine}。`
    + (s.running >= s.cap ? '已到上限，新任务会先排队。' : '')
})

const taEl = ref()
const focused = ref(false)
const canSend = computed(() => !!String(props.modelValue || '').trim() && !props.disabled)

const chips = computed(() => {
  const out = []
  const sk = props.skills.find(s => s.key === props.skillSel)
  if (props.assistantName) out.push({ k: 'a', icon: MagicStick, label: props.assistantName,
    tip: '当前使用的专家（点 ✕ 取消）', aria: '取消专家', ev: 'clear-assistant' })
  if (sk || props.skillSel) out.push({ k: 's', icon: Lightning, label: sk?.name || props.skillSel,
    tip: '本次使用的技能（点 ✕ 取消）', aria: '取消技能', ev: 'clear-skill' })
  const files = props.attachNames.length ? props.attachNames : (props.attachName ? [props.attachName] : [])
  files.forEach((name, i) => out.push({ k: 'f' + i + ':' + name, icon: Paperclip, label: name,
    tip: '附件：随本任务每轮提供；点文件名可预览，点 ✕ 移除这一份', aria: '移除附件 ' + name, ev: 'remove-attach', arg: i,
    open: 'open-attach' }))
  return out
})

const scopeLabel = computed(() => {
  const sel = props.kbSels
  if (!sel.length) return props.kbs.length ? '未选择' : '暂无'
  if (sel.length === 1) return props.kbs.find(k => k.id === sel[0])?.name || '1 个知识库'
  return `${sel.length} 个知识库`
})
const allOn = computed(() => props.kbs.length > 0 && props.kbSels.length === props.kbs.length)

/** 「自动」＝停在快速档模型上；指定了别的模型就显示模型名（D155：深度模式开关已去掉，不再有「深度模式」这个显示态） */
const isAuto = computed(() => props.modelsLive && (!props.modelSel || props.modelSel === props.fastModel))
const modelLabel = computed(() => !props.modelsLive ? '未接入'
  : isAuto.value ? '自动' : props.modelSel)

/** 弹出面板（知识范围 / 模型）往哪边开、开多高：按按钮上下的剩余空间定——内容放得下就按原偏好（首页向下、对话页底部
 *  向上），放不下就开向空间大的一边，面板高度按那一侧的空间封顶（装不下才在面板里滚动）。
 *  D159（用户反馈「知识库的选取默认是下面展开，都看不全」）：此前按位置写死方向、面板固定 380 磅高，窗口矮一点
 *  面板就被窗口底边截住。按下按钮时量一次（在弹层打开之前），before-enter 再量一次兜键盘触发。 */
const kbBtnEl = ref(), modelBtnEl = ref()
const POP_ROW = 38                                   // 面板一行的大致高度（磅）：估内容自然高度用
const pop = reactive({
  kb: { place: props.variant === 'hero' ? 'bottom-start' : 'top-start', max: 380 },
  model: { place: props.variant === 'hero' ? 'bottom-end' : 'top-end', max: 380 },
})
function fitPop(kind) {
  const el = kind === 'kb' ? kbBtnEl.value : modelBtnEl.value
  if (!el || typeof window === 'undefined') return
  const r = el.getBoundingClientRect(), gap = 24
  const below = window.innerHeight - r.bottom - gap, above = r.top - gap
  const rows = (kind === 'kb' ? props.kbs.length : props.models.length) + 2      // 首项（全部 / 自动）+ 底部链接
  const want = rows * POP_ROW + 16
  const preferBelow = props.variant === 'hero'
  const useBelow = want <= (preferBelow ? below : above) ? preferBelow : below >= above
  pop[kind].place = (useBelow ? 'bottom' : 'top') + (kind === 'kb' ? '-start' : '-end')
  pop[kind].max = Math.max(200, Math.min(620, useBelow ? below : above) - 14)
}

// ---------- 联想菜单（/ 技能、@ 知识库）----------
const menu = reactive({ open: false, kind: 'skill', start: 0, idx: 0, items: [] })
const MENU_KEYS = new Set(['ArrowDown', 'ArrowUp', 'Enter', 'Tab'])
function openMenu(kind, start, q) {
  const kw = q.toLowerCase()
  menu.kind = kind; menu.start = start
  if (kind === 'skill') {
    menu.items = props.skills.filter(s => !kw || s.name.toLowerCase().includes(kw))
      .map(s => ({ key: s.key, name: s.name, desc: s.desc, tag: s.builtin ? '内置' : '自建', icon: Lightning, checked: s.key === props.skillSel }))
  } else {
    menu.items = props.kbs.filter(k => !kw || k.name.toLowerCase().includes(kw))
      .map(k => ({ key: k.id, name: k.name, tag: k.tag, icon: Collection, checked: props.kbSels.includes(k.id) }))
  }
  const first = menu.items.findIndex(it => !it.checked)
  menu.idx = first < 0 ? 0 : first
  menu.open = true
}
/** 光标前紧跟「/词」或「@词」（仅在行首）才触发——句中的网址、邮箱不受影响。
 *  判断一律读输入框的实时内容：props.modelValue 要等父组件下一轮渲染才跟上，拿它判断会慢一拍
 *  （打「/」不弹、打下一个小字符时才弹出上一个的菜单）。 */
function syncCaret() {
  const el = taEl.value
  if (!el) return
  const pos = el.selectionStart
  const before = el.value.slice(0, pos)
  let m = /(?:^|\n)[ \t]*\/([^\s/]{0,16})$/.exec(before)
  if (m) return openMenu('skill', pos - m[1].length - 1, m[1])
  m = /(?:^|\n)[ \t]*@([^\s@]{0,16})$/.exec(before)
  if (m) return openMenu('kb', pos - m[1].length - 1, m[1])
  menu.open = false
}
function pick(it) {
  const el = taEl.value
  const v = el ? el.value : String(props.modelValue || '')
  const pos = el?.selectionStart ?? v.length
  // 去掉触发词「/词」「@词」；技能单选即替换，知识库多选（再打 @ 可继续加）
  const next = v.slice(0, menu.start) + v.slice(Math.max(menu.start, pos))
  const kind = menu.kind
  menu.open = false
  emit('update:modelValue', next)
  if (kind === 'skill') emit('pick-skill', it.key)
  else emit('toggle-kb', it.key)   // 联想项的编号统一放在 key 上（此前误取 it.id → 选中后发出 undefined，范围显示成「1 个知识库」）
  nextTick(() => { taEl.value?.focus(); taEl.value?.setSelectionRange(next.length, next.length); autogrow() })
}
function onKey(e) {
  if (e.isComposing || e.keyCode === 229) return       // 拼音组合中/选字回车不触发（IME 安全）
  if (menu.open) {
    const n = menu.items.length
    if (e.key === 'ArrowDown') { e.preventDefault(); if (n) menu.idx = (menu.idx + 1) % n; return }
    if (e.key === 'ArrowUp') { e.preventDefault(); if (n) menu.idx = (menu.idx - 1 + n) % n; return }
    if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); if (menu.items[menu.idx]) pick(menu.items[menu.idx]); return }
    if (e.key === 'Escape') { e.preventDefault(); menu.open = false; return }
  }
  if (e.key !== 'Enter' || e.shiftKey) return           // Shift+Enter 换行
  e.preventDefault()
  if (canSend.value) emit('send')
}
function onInput(e) {
  emit('update:modelValue', e.target.value)
  autogrow(); syncCaret()
}
/** 联想菜单处理过的按键，松键时不再重算菜单——重算会把 ↑↓ 刚移动的高亮弹回原位、
 *  把 Esc 刚关掉的菜单重新弹开。其余按键（方向左右、Home/End 等移动了光标的）照常重算 */
function onKeyUp(e) {
  if (e.key === 'Escape' || (menu.open && MENU_KEYS.has(e.key))) return
  syncCaret()
}
function onBlur() { focused.value = false; menu.open = false }
/** 自增高（hero 3–8 行、inline 1–7 行，超出行内滚动） */
function autogrow() {
  const el = taEl.value
  if (!el) return
  const max = props.variant === 'hero' ? 200 : 170
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight + 2, max) + 'px'
}
watch(() => props.modelValue, () => nextTick(autogrow))
defineExpose({ focus: () => taEl.value?.focus() })
</script>
<style scoped>
.pb { position: relative; background: var(--hh-surface); border: 1px solid var(--hh-border-strong); border-radius: 22px;
  padding: 14px 14px 10px; box-shadow: var(--hh-shadow-md); transition: border-color var(--hh-t) var(--hh-ease), box-shadow var(--hh-t) var(--hh-ease); }
.pb.focus { border-color: rgba(var(--hh-primary-rgb), .5);
  box-shadow: 0 0 0 4px rgba(var(--hh-primary-rgb), .08), var(--hh-shadow-md); }
.pb.inline { border-radius: 20px; box-shadow: var(--hh-shadow-sm); }
.pb textarea { display: block; width: 100%; min-height: 84px; max-height: 200px; padding: 4px 4px 8px; border: 0; outline: 0; resize: none;
  background: transparent; color: var(--hh-text); font-family: inherit; font-size: 15px; line-height: 1.65; overflow-y: auto; }
.pb.inline textarea { min-height: 26px; max-height: 170px; padding: 8px 4px 4px; }
.pb textarea::placeholder { color: var(--hh-text3); }
.pb textarea:disabled { opacity: .6; }
.pb-chips { display: flex; flex-wrap: wrap; gap: 6px; padding: 0 2px 8px; }
/* 可换行：可用宽度放不下整行时胶囊折到下一行，发送/停止键靠 margin-left:auto 贴最后一行右端、始终可点
 * （此前不换行 + 子项全 flex:none，窄视口下停止键被顶出可视区，生成中无法停止） */
.pb-row { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.pb-row .hh-send { margin-left: auto; }
/* 已选上下文 chip：品牌色浅底 + 发丝描边，✕ 移除 */
.ctxchip { display: inline-flex; align-items: center; gap: 5px; height: 26px; padding: 0 4px 0 9px; border: 1px solid rgba(var(--hh-primary-rgb), .3);
  border-radius: 8px; background: var(--hh-primary-tint); color: var(--hh-primary); font-size: 12px; font-weight: 500; max-width: 220px; white-space: nowrap; }
.ctxchip .el-icon { flex: none; opacity: .85; }
.ctxchip .op { overflow: hidden; text-overflow: ellipsis; cursor: pointer; }
.ctxchip .op:hover, .ctxchip .op:focus-visible { text-decoration: underline; outline: none; }
.ctxchip .cx { display: inline-flex; align-items: center; justify-content: center; width: 18px; height: 18px; margin-left: 2px; border-radius: 5px;
  font-style: normal; font-size: 11px; cursor: pointer; opacity: .7; }
.ctxchip .cx:hover { opacity: 1; background: rgba(var(--hh-primary-rgb), .15); }
/* 输入区：联想菜单的定位基准（原先以整个 .pb 为基准、bottom:58px 按单行控件行写死，控件行折成两行后菜单压住第一行胶囊） */
.pb-body { position: relative; }
/* 联想菜单：底边离控件行 10px；左右 -4px 抵消 .pb 的 14px 内边距，与改动前（离 .pb 边 10px）等宽 */
.pb-menu { position: absolute; z-index: 5; left: -4px; right: -4px; bottom: 10px; max-height: 300px; overflow-y: auto;
  padding: 6px; background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 14px; box-shadow: var(--hh-shadow-md); }
.pb-mh { display: flex; justify-content: space-between; padding: 6px 10px 5px; font-size: 11.5px; font-weight: 600; letter-spacing: .04em; color: var(--hh-text3); }
.pb-mh span { font-weight: 400; letter-spacing: 0; }
.pb-mi { display: flex; align-items: center; gap: 9px; width: 100%; padding: 8px 10px; border: 0; border-radius: 9px; background: none;
  color: var(--hh-text); font-family: inherit; font-size: 13px; text-align: left; cursor: pointer; }
.pb-mi .el-icon { color: var(--hh-text3); flex: none; }
.pb-mi.on, .pb-mi:hover { background: var(--hh-hover); }
.pb-mi.on .el-icon, .pb-mi.sel .el-icon { color: var(--hh-primary); }
.pb-mi .nm { flex: none; font-weight: 500; }
.pb-mi .d { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; color: var(--hh-text3); }
.pb-mi .tag { flex: none; font-size: 11px; color: var(--hh-text3); }
.pb-mi.lnk { color: var(--hh-primary); font-size: 12.5px; }
.pb-none { padding: 10px; text-align: center; font-size: 12.5px; color: var(--hh-text3); }
/* D150 沙箱占用胶囊：只读；到上限时用警示色 */
.hh-pillbtn.sb { cursor: default; color: var(--hh-text2); }
.hh-pillbtn.sb.full { color: var(--hh-warn, #b45309); }
</style>
