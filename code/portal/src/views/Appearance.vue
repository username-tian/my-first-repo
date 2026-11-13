<template>
  <div class="ap-page">
    <div class="ph"><h2>皮肤与外观</h2><span class="d">皮肤 × 明暗模式 · 即选即用 · 本浏览器记住</span></div>

    <!-- 明暗模式 -->
    <div class="panel">
      <h3>明暗模式</h3>
      <div class="modegrid">
        <button v-for="m in MODES" :key="m.id" type="button" class="modecard"
                :class="{ on: state.mode === m.id }" @click="setMode(m.id)">
          <div class="mock" :class="m.id">
            <i class="bar a"></i><i class="bar b"></i><i class="bar c"></i>
            <span class="dot"></span>
          </div>
          <div class="mt">
            <b>{{ m.name }}</b>
            <span>{{ m.desc }}</span>
          </div>
          <span class="ck" aria-hidden="true">✓</span>
        </button>
      </div>
    </div>

    <!-- 内置皮肤 -->
    <div class="panel">
      <h3>内置皮肤</h3>
      <div class="skingrid">
        <button v-for="sk in SKINS" :key="sk.id" type="button" class="skincard"
                :class="{ on: !state.custom && state.skin === sk.id }" @click="setSkin(sk.id)">
          <span class="swatch" :style="{ background: sk.accent }">
            <i :style="{ background: accentLight(sk.accent, .78) }"></i>
            <i :style="{ background: accentLight(sk.accent, .45) }"></i>
          </span>
          <div class="mt"><b>{{ sk.name }}</b><span>{{ sk.desc }}</span></div>
          <span class="ck" aria-hidden="true">✓</span>
        </button>
      </div>
    </div>

    <!-- 定制主色 -->
    <div class="panel">
      <h3>定制主色</h3>
      <div class="customrow">
        <el-color-picker v-model="pickColor" :show-alpha="false" />
        <el-input v-model="pickColor" style="width:130px" placeholder="#a02a6e" maxlength="7" />
        <el-button type="primary" :disabled="!isValid" @click="applyCustomColor">应用自定义色</el-button>
        <el-button v-if="state.custom" @click="resetCustom">恢复内置皮肤（{{ currentSkinName }}）</el-button>
        <span v-else class="tip">当前未启用自定义色</span>
      </div>
      <div class="note">自定义色将覆盖内置皮肤的主色（按钮 / 链接 / 焦点框 / 图表重点色全部随动）。
        建议选择中深色并保证与白字对比 ≥ 4.5:1；两处阴影与浅色阶梯由系统自动混色生成。</div>
    </div>

    <!-- 实时预览 -->
    <div class="panel">
      <h3>实时预览</h3>
      <div class="preview">
        <div class="pcol">
          <div class="lb">组件</div>
          <div class="row">
            <el-button type="primary">主按钮</el-button>
            <el-button>次按钮</el-button>
            <el-link type="primary">文字链接</el-link>
            <el-switch :model-value="true" />
            <el-radio :model-value="1" :label="1">单选</el-radio>
          </div>
          <div class="row">
            <el-tag>内部</el-tag><el-tag type="warning">秘密</el-tag><el-tag type="danger">机密</el-tag>
            <el-tag type="success">已发布</el-tag><el-tag type="info">停用</el-tag>
          </div>
          <div class="row"><el-input model-value="输入框底色随明暗模式" style="width:240px" /></div>
        </div>
        <div class="pcol">
          <div class="lb">令牌</div>
          <div class="toks">
            <div><i style="background:var(--hh-primary)"></i>--hh-primary <b>{{ primaryHex }}</b></div>
            <div><i style="background:var(--hh-surface);border:1px solid var(--hh-border)"></i>面板 / 底色 / 描边</div>
            <div><i style="background:var(--hh-text);width:8px;height:8px;border-radius:2px"></i>正文 / 次要 / 弱化</div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useTheme } from '../theme'

const { state, SKINS, setMode, setSkin, setCustom, resetCustom } = useTheme()
const MODES = [
  { id: 'light', name: '白天', desc: '暖纸底 · 默认' },
  { id: 'dark', name: '黑夜', desc: '墨夜底 · 护眼' }
]
const pickColor = ref(state.custom || '#a02a6e')
const isValid = computed(() => /^#[0-9a-fA-F]{6}$/.test(pickColor.value))
const currentSkinName = computed(() => SKINS.find(s => s.id === state.skin)?.name || '')
const primaryHex = computed(() => state.custom || SKINS.find(s => s.id === state.skin)?.accent || '')

function applyCustomColor() {
  if (!isValid.value) return ElMessage.warning('请输入 6 位十六进制色值，如 #a02a6e')
  setCustom(pickColor.value.toLowerCase())
  ElMessage.success('已应用自定义主色')
}
function accentLight(hex, t) {
  const n = hex.replace('#', '')
  const c = i => Math.round(parseInt(n.slice(i, i + 2), 16) + (255 - parseInt(n.slice(i, i + 2), 16)) * t)
  return `rgb(${c(0)},${c(2)},${c(4)})`
}
</script>

<style scoped>
.ap-page { max-width: 980px; }
.ph { display: flex; align-items: baseline; gap: 12px; margin-bottom: 16px; }
.ph h2 { font-family: var(--hh-serif); font-size: 19px; font-weight: 600; color: var(--hh-ink); }
.ph .d { font-size: 12.5px; color: var(--hh-text3); }
.panel { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px;
  box-shadow: var(--hh-shadow-sm); padding: 16px 18px; margin-bottom: 14px; }
.panel h3 { font-size: 14px; font-weight: 600; color: var(--hh-ink); margin-bottom: 13px; }

.modegrid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
.modecard { position: relative; display: flex; gap: 13px; align-items: center; text-align: left;
  border: 1px solid var(--hh-border); border-radius: 11px; background: var(--hh-surface);
  padding: 12px 14px; cursor: pointer; font-family: inherit; transition: border-color .15s, box-shadow .15s; }
.modecard:hover { border-color: var(--hh-border-strong); }
.modecard.on { border-color: var(--hh-primary); box-shadow: 0 0 0 3px var(--hh-primary-tint); }
.mock { width: 74px; height: 52px; border-radius: 8px; padding: 7px 8px; display: flex; flex-direction: column; gap: 5px; flex: none; position: relative; border: 1px solid var(--hh-border); }
.mock.light { background: #f6f3ec; }
.mock.dark { background: #14110d; }
.mock .bar { height: 5px; border-radius: 3px; }
.mock .a { width: 70%; background: var(--hh-primary); }
.mock .b { width: 88%; background: var(--hh-border-strong); }
.mock .c { width: 52%; background: var(--hh-border-strong); }
.mock .dot { position: absolute; right: 7px; bottom: 6px; width: 9px; height: 9px; border-radius: 999px; background: var(--hh-primary); }
.mt b { display: block; font-size: 13.5px; color: var(--hh-ink); }
.mt span { font-size: 11.5px; color: var(--hh-text3); }
.ck { position: absolute; top: 9px; right: 11px; width: 19px; height: 19px; border-radius: 999px;
  background: var(--hh-primary); color: #fff; font-size: 11px; display: none; align-items: center; justify-content: center; }
.modecard.on .ck, .skincard.on .ck { display: flex; }

.skingrid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; }
.skincard { position: relative; display: flex; gap: 13px; align-items: center; text-align: left;
  border: 1px solid var(--hh-border); border-radius: 11px; background: var(--hh-surface);
  padding: 12px 14px; cursor: pointer; font-family: inherit; transition: border-color .15s, box-shadow .15s; }
.skincard:hover { border-color: var(--hh-border-strong); }
.skincard.on { border-color: var(--hh-primary); box-shadow: 0 0 0 3px var(--hh-primary-tint); }
.swatch { width: 46px; height: 46px; border-radius: 10px; flex: none; position: relative; overflow: hidden; }
.swatch i { position: absolute; left: 0; bottom: 0; width: 100%; height: 14px; }
.swatch i:nth-child(2) { bottom: 14px; height: 10px; }

.customrow { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.tip { font-size: 12px; color: var(--hh-text3); }
.note { font-size: 11.5px; color: var(--hh-text3); line-height: 1.7; margin-top: 10px; }

.preview { display: grid; grid-template-columns: 1.4fr 1fr; gap: 16px; }
.pcol .lb { font-size: 11px; letter-spacing: .1em; color: var(--hh-text3); margin-bottom: 8px; }
.row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 12px; }
.toks { display: grid; gap: 8px; font-size: 12px; color: var(--hh-text2); }
.toks div { display: flex; align-items: center; gap: 8px; }
.toks i { width: 15px; height: 15px; border-radius: 4px; flex: none; }
.toks b { font-family: 'JetBrains Mono', 'Noto Sans SC', monospace; color: var(--hh-text); }
@media (max-width: 760px) { .preview { grid-template-columns: 1fr; } }
</style>
