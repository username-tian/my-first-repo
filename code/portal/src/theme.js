/** 主题引擎：皮肤（主色系）× 明暗模式 × 自定义主色，localStorage 持久化。
 * 挂载方式：<html data-hh-skin="zihong|qinghua|songyan|zhusha|custom" data-hh-mode="light|dark">
 * 内置皮肤的颜色变量在 style.css 的皮肤块里；custom 由这里现算（与白/黑混色）写入行内变量。
 * 黑夜模式同时切换 html.dark（Element Plus 官方暗色变量随之生效）。 */
import { reactive } from 'vue'

export const SKINS = [
  { id: 'zihong', name: '纸墨紫红', accent: '#a02a6e', desc: '默认 · 公文档案体系' },
  { id: 'qinghua', name: '青花瓷蓝', accent: '#2f5bc7', desc: '沉静 · 经典院墙蓝' },
  { id: 'songyan', name: '松烟墨绿', accent: '#2f7d5a', desc: '内敛 · 案卷绿' },
  { id: 'zhusha', name: '朱砂印红', accent: '#b03535', desc: '庄重 · 印泥朱砂' }
]

const KEY = 'hh_theme'

function load() {
  const base = { skin: 'zihong', mode: 'light', custom: '' }
  try { return { ...base, ...JSON.parse(localStorage.getItem(KEY) || '{}') } }
  catch { return base }
}

const state = reactive(load())

/* —— 颜色工具：hex ↔ rgb，与白/黑混色 —— */
function toRGB(hex) {
  const n = hex.replace('#', '')
  return [parseInt(n.slice(0, 2), 16), parseInt(n.slice(2, 4), 16), parseInt(n.slice(4, 6), 16)]
}
const hex2 = v => v.toString(16).padStart(2, '0')
const mixW = (rgb, t) => rgb.map(c => Math.round(c + (255 - c) * t))
const mixB = (rgb, t) => rgb.map(c => Math.round(c * (1 - t)))
const css = (rgb, a) => a === undefined ? `#${hex2(rgb[0])}${hex2(rgb[1])}${hex2(rgb[2])}` : `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${a})`

function applyCustom(hex) {
  const rgb = toRGB(hex)
  const h = document.documentElement.style
  h.setProperty('--hh-primary', css(rgb))
  h.setProperty('--hh-primary-hover', css(mixB(rgb, .18)))
  h.setProperty('--hh-primary-tint', css(rgb, .08))
  h.setProperty('--hh-primary-rgb', `${rgb[0]},${rgb[1]},${rgb[2]}`)
  h.setProperty('--el-color-primary', css(rgb))
  h.setProperty('--el-color-primary-dark-2', css(mixB(rgb, .2)))
  h.setProperty('--el-color-primary-light-3', css(mixW(rgb, .3)))
  h.setProperty('--el-color-primary-light-5', css(mixW(rgb, .5)))
  h.setProperty('--el-color-primary-light-7', css(mixW(rgb, .7)))
  h.setProperty('--el-color-primary-light-8', css(mixW(rgb, .8)))
  h.setProperty('--el-color-primary-light-9', css(mixW(rgb, .9)))
}

function clearCustom() {
  const props = ['--hh-primary', '--hh-primary-hover', '--hh-primary-tint', '--hh-primary-rgb',
    '--el-color-primary', '--el-color-primary-dark-2', '--el-color-primary-light-3',
    '--el-color-primary-light-5', '--el-color-primary-light-7', '--el-color-primary-light-8',
    '--el-color-primary-light-9']
  props.forEach(p => document.documentElement.style.removeProperty(p))
}

function apply() {
  const el = document.documentElement
  el.dataset.hhMode = state.mode
  el.classList.toggle('dark', state.mode === 'dark')
  if (state.custom && /^#[0-9a-fA-F]{6}$/.test(state.custom)) {
    el.dataset.hhSkin = 'custom'
    applyCustom(state.custom)
  } else {
    el.dataset.hhSkin = state.skin
    clearCustom()
  }
  localStorage.setItem(KEY, JSON.stringify({ skin: state.skin, mode: state.mode, custom: state.custom }))
}

function setMode(m) { state.mode = m; apply() }
function setSkin(id) { state.skin = id; state.custom = ''; apply() }
function setCustom(hex) { state.custom = hex; apply() }
function resetCustom() { state.custom = ''; apply() }

export function useTheme() {
  return { state, SKINS, setMode, setSkin, setCustom, resetCustom }
}
/** 应用启动时同步调用（挂载前设置 <html> 属性，避免暗色闪白） */
export function initTheme() { apply() }
