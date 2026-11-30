<template>
  <div class="pb" :class="[variant, { focus: focused }]">
    <!-- 已选上下文：专家 / 技能 / 附件（知识库走「知识范围」胶囊）；附件可以有多份，逐份可移除 -->
    <div v-if="chips.length" class="pb-chips">
      <span v-for="c in chips" :key="c.k" class="ctxchip" :title="c.tip">
        <el-icon :size="12"><component :is="c.icon" /></el-icon>{{ c.label }}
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

    <div class="pb-row">
      <button class="hh-iconbtn" type="button" title="添加附件（PDF / Word / Excel / PPT / 图片 / 文本，可一次选多份，也可直接拖入页面）" @click="$emit('attach')">
        <el-icon :size="17"><Plus /></el-icon>
      </button>

      <!-- 知识范围：未选择＝直接回答；选了库＝从库里找依据并逐条注明出处 -->
      <el-popover :placement="variant === 'hero' ? 'bottom-start' : 'top-start'" :width="316" trigger="click" popper-class="hh-pbpop">
        <template #reference>
          <button class="hh-pillbtn" :class="{ muted: !kbSels.length }" type="button"
                  :title="kbSels.length ? '本次任务查找的知识范围，点击调整' : '选择知识库后，回答会从库里查找依据并注明出处；也可以在输入框里打 @'">
            <el-icon :size="14"><Collection /></el-icon>知识范围：{{ scopeLabel }}<el-icon class="car" :size="12"><ArrowDown /></el-icon>
          </button>
        </template>
        <div class="pop">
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

      <!-- 模型：自动（默认）/ 深度思考 / 高级指定 -->
      <el-popover :placement="variant === 'hero' ? 'bottom-end' : 'top-end'" :width="304" trigger="click" popper-class="hh-pbpop">
        <template #reference>
          <button class="hh-pillbtn" type="button" :disabled="!modelsLive"
                  :title="modelsLive ? '自动：日常问题快速作答；复杂问题可切到深度思考' : '推理服务未接入，请联系系统管理员'">
            <el-icon :size="14"><component :is="thinkOn ? MagicStick : Cpu" /></el-icon>{{ modelLabel }}<el-icon class="car" :size="12"><ArrowDown /></el-icon>
          </button>
        </template>
        <div class="pop">
          <button type="button" class="pop-i" :class="{ sel: isAuto }" @click="$emit('pick-mode', 'auto')">
            <el-icon :size="14"><Cpu /></el-icon>
            <span class="nm">自动<small class="d">日常问题快速作答</small></span>
            <el-icon v-if="isAuto" class="ok" :size="14"><Check /></el-icon>
          </button>
          <button type="button" class="pop-i" :class="{ sel: thinkOn }" @click="$emit('pick-mode', 'deep')">
            <el-icon :size="14"><MagicStick /></el-icon>
            <span class="nm">深度思考<small class="d">复杂问题更准：会自己查知识库、调用工具，首答较慢</small></span>
            <el-icon v-if="thinkOn" class="ok" :size="14"><Check /></el-icon>
          </button>
          <div class="pop-h">高级：指定模型</div>
          <button v-for="m in models" :key="m" type="button" class="pop-i mono" :class="{ sel: !thinkOn && !isAuto && modelSel === m }"
                  @click="$emit('pick-model', m)">
            <span class="nm">{{ m }}</span><span v-if="m === fastModel" class="tag">快速</span>
          </button>
        </div>
      </el-popover>

      <span class="sp" />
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
 *  深度思考 / 高级指定）+ 发送/停止。行首「/」调用技能、「@」选知识库。
 *  纯受控组件：业务状态全部留在父级（Chat.vue 单一数据源），这里只回传意图。
 *  口径提醒：「知识范围：未选择」＝不检索直接回答（后端 kb_ids=[]）；选了库才会带出处。 */
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Plus, ArrowDown, Top, Collection, MagicStick, Cpu, Files, Check, VideoPause, Paperclip, Lightning } from '@element-plus/icons-vue'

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
  thinkOn: { type: Boolean, default: false },
  modelsLive: { type: Boolean, default: false }
})
const emit = defineEmits(['update:modelValue', 'send', 'stop', 'attach', 'toggle-kb', 'set-kbs',
  'pick-skill', 'clear-skill', 'clear-assistant', 'remove-attach', 'pick-mode', 'pick-model'])
const router = useRouter()
const go = p => router.push(p)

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
    tip: '附件：随本任务每轮提供（点 ✕ 移除这一份）', aria: '移除附件 ' + name, ev: 'remove-attach', arg: i }))
  return out
})

const scopeLabel = computed(() => {
  const sel = props.kbSels
  if (!sel.length) return props.kbs.length ? '未选择' : '暂无'
  if (sel.length === 1) return props.kbs.find(k => k.id === sel[0])?.name || '1 个知识库'
  return `${sel.length} 个知识库`
})
const allOn = computed(() => props.kbs.length > 0 && props.kbSels.length === props.kbs.length)

/** 「自动」＝快速档且未开深度思考；深度思考开启时胶囊直接显示「深度思考」 */
const isAuto = computed(() => props.modelsLive && !props.thinkOn &&
  (!props.modelSel || props.modelSel === props.fastModel))
const modelLabel = computed(() => !props.modelsLive ? '未接入'
  : props.thinkOn ? '深度思考' : isAuto.value ? '自动' : props.modelSel)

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
.pb-row { display: flex; align-items: center; gap: 4px; }
.pb-row .sp { flex: 1; }
/* 已选上下文 chip：品牌色浅底 + 发丝描边，✕ 移除 */
.ctxchip { display: inline-flex; align-items: center; gap: 5px; height: 26px; padding: 0 4px 0 9px; border: 1px solid rgba(var(--hh-primary-rgb), .3);
  border-radius: 8px; background: var(--hh-primary-tint); color: var(--hh-primary); font-size: 12px; font-weight: 500; max-width: 220px; white-space: nowrap; }
.ctxchip .el-icon { flex: none; opacity: .85; }
.ctxchip .cx { display: inline-flex; align-items: center; justify-content: center; width: 18px; height: 18px; margin-left: 2px; border-radius: 5px;
  font-style: normal; font-size: 11px; cursor: pointer; opacity: .7; }
.ctxchip .cx:hover { opacity: 1; background: rgba(var(--hh-primary-rgb), .15); }
/* 联想菜单：浮在输入框内、底部一行之上 */
.pb-menu { position: absolute; z-index: 5; left: 10px; right: 10px; bottom: 58px; max-height: 300px; overflow-y: auto;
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
</style>
