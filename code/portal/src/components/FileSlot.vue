<template>
  <div class="fslot">
    <div class="upbox" :class="{ on: items.length }" v-drop="{ exts, onDrop: fs => add(fs) }" @click="pick">
      <slot name="icon"><el-icon :size="20"><Upload /></el-icon></slot>
      <b>{{ items.length ? `${title} · ${items.length} 份` : title }}</b>
      <span>{{ items.length ? `共 ${kbOf(totalBytes)}${nBusy ? ` · 上传中 ${nBusy} 份` : ''} · 可继续添加` : hint }}</span>
    </div>
    <ul v-if="items.length" class="flist" @click.stop>
      <li v-for="(f, i) in items" :key="f.key" :class="[f.state, { unreadable: f.state === 'ok' && !f.text_chars }]">
        <el-icon v-if="f.state === 'uploading'" class="is-loading"><Loading /></el-icon>
        <el-icon v-else-if="f.state === 'ok' && f.text_chars > 0" class="ok"><CircleCheck /></el-icon>
        <el-icon v-else class="bad"><WarningFilled /></el-icon>
        <b class="fn" :title="f.filename">{{ f.filename }}</b>
        <span class="fs" :title="f.error || f.reason">{{ statusOf(f) }}</span>
        <button class="rm" type="button" title="移除" @click="remove(i)"><el-icon><Close /></el-icon></button>
      </li>
    </ul>
    <input ref="fileEl" type="file" multiple :accept="acceptOf(exts)" hidden @change="onPick" />
  </div>
</template>

<script setup>
/** 标书工作台的上传框（2026-11-26 多文件）：一个框放多份原件——招标文件常拆成正文 / 图纸 /
 *  清单 / 澄清答疑，投标文件分商务标 / 技术标。此前一个框只放一份，多拖了只取第一个。
 *  逐份上传并就地显示结果（文字量 / 读不出文字的原因 / 上传失败的原因）。读不出文字的留在
 *  列表里标出来，由页面决定是否剔除——不悄悄丢掉，也不拦住其余文件。
 *  用法：<FileSlot v-model="files" title="上传招标文件" hint="…" :exts="TENDER_EXTS" />
 *  列表项：{ key, filename, size, state: uploading|ok|failed, id, text_chars, reason, error } */
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { CircleCheck, Close, Loading, Upload, WarningFilled } from '@element-plus/icons-vue'
import { uploadFile } from '../api'
import { acceptOf } from '../upload'

const MAX_FILES = 20                       // 与后端 bid.MAX_FILES 一致
const MAX_BYTES = 10 * 1024 * 1024         // 与后端 /api/files 的单份上限一致

const props = defineProps({
  modelValue: { type: Array, default: () => [] },
  title: { type: String, default: '上传文件' },
  hint: { type: String, default: '' },
  exts: { type: Array, default: () => [] },
})
const emit = defineEmits(['update:modelValue'])
const fileEl = ref(null)
const items = computed(() => props.modelValue || [])
const nBusy = computed(() => items.value.filter(f => f.state === 'uploading').length)
const totalBytes = computed(() => items.value.reduce((n, f) => n + (f.size || 0), 0))
const kbOf = n => (n < 1024 ? '<1KB' : n < 10240 ? `${(n / 1024).toFixed(1)}KB` : `${Math.round(n / 1024)}KB`)

function pick() { fileEl.value?.click() }
function onPick(e) {
  const fs = Array.from(e.target.files || [])
  e.target.value = ''
  add(fs)
}

function statusOf(f) {
  if (f.state === 'uploading') return f.slow ? '正在识别图片里的文字（扫描件较慢，请稍候）…' : '上传中…'
  if (f.state === 'failed') return `上传失败：${f.error}`
  return f.text_chars > 0 ? `${kbOf(f.size)} · 文字 ${f.text_chars} 字` : `读不出文字：${f.reason}`
}

function patch(key, changes) {
  emit('update:modelValue', items.value.map(x => (x.key === key ? { ...x, ...changes } : x)))
}

function remove(i) {
  emit('update:modelValue', items.value.filter((_, k) => k !== i))
}

/** 一批文件追加进框（点选与拖放共用）：同名同大小视为同一份；超限的当场标失败，不发请求 */
function add(files) {
  const list = items.value.slice()
  const fresh = []
  for (const f of files) {
    const key = `${f.name}/${f.size}`
    if (list.some(x => x.key === key && x.state !== 'failed')) continue
    if (list.length >= MAX_FILES) { ElMessage.warning(`一个上传框最多放 ${MAX_FILES} 份文件`); break }
    const item = { key, filename: f.name, size: f.size, state: 'uploading', slow: false,
                   id: 0, text_chars: 0, reason: '', error: '' }
    list.push(item)
    fresh.push([f, item])
  }
  emit('update:modelValue', list)
  for (const [f, item] of fresh) {
    if (f.size > MAX_BYTES) { patch(item.key, { state: 'failed', error: '超过 10MB 上限' }); continue }
    const timer = setTimeout(() => patch(item.key, { slow: true }), 4000)      // 扫描件要识别图片文字，慢
    uploadFile(f).then(
      r => { clearTimeout(timer); patch(item.key, { id: r.id, text_chars: r.text_chars || 0, reason: r.reason || '', state: 'ok' }) },
      err => { clearTimeout(timer); patch(item.key, { state: 'failed', error: String(err.message || err) }) })
  }
}

defineExpose({ add })
</script>

<style scoped>
.fslot { display: flex; flex-direction: column; gap: 6px; width: 300px; max-width: 100%; }
.upbox { display: flex; flex-direction: column; align-items: center; gap: 2px; padding: 12px 10px;
  border: 1.5px dashed var(--el-border-color); border-radius: 9px; cursor: pointer;
  transition: all .22s var(--hh-ease); background: var(--el-bg-color-page); }
.upbox:hover, .upbox.is-dragover { border-color: var(--el-color-primary); }
.upbox.on { border-style: solid; border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.upbox b { font-size: 12.5px; }
.upbox span { font-size: 11px; color: var(--el-text-color-secondary); text-align: center; }
.flist { margin: 0; padding: 4px 0; list-style: none; border: 1px solid var(--el-border-color-lighter);
  border-radius: 9px; background: var(--el-bg-color); }
.flist li { display: flex; align-items: center; gap: 6px; padding: 5px 8px; font-size: 12px; min-width: 0; }
.flist li + li { border-top: 1px dashed var(--el-border-color-lighter); }
.flist .el-icon { flex: none; color: var(--el-text-color-secondary); }
.flist .ok { color: var(--el-color-success); }
.flist .bad, .flist li.unreadable .fn, .flist li.unreadable .fs { color: var(--el-color-danger); }
.flist .fn { flex: none; max-width: 46%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
.flist .fs { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  color: var(--el-text-color-secondary); font-size: 11.5px; }
.rm { flex: none; display: inline-flex; align-items: center; padding: 2px; border: 0; border-radius: 6px;
  background: none; color: var(--el-text-color-secondary); cursor: pointer; }
.rm:hover { color: var(--el-color-danger); background: var(--el-color-danger-light-9); }
</style>
