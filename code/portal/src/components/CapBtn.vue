<template>
  <button class="capbtn" :class="{ on: fullAcc }" type="button"
          :title="fullAcc ? '完全访问：全部可用能力已开启' : '受限模式：按需开启能力'"
          :aria-expanded="capsOpen ? 'true' : 'false'" @click="capsOpen = !capsOpen">
    <el-icon :size="13"><Key /></el-icon>{{ shieldLabel }}
  </button>
</template>
<script setup>
import { Key } from '@element-plus/icons-vue'
import { useCaps } from '../caps'
const { capsOpen, fullAcc, shieldLabel } = useCaps()
</script>
<style scoped>
.capbtn { display: inline-flex; align-items: center; gap: 6px; height: 30px; padding: 0 11px; border: 1px solid var(--hh-border); border-radius: 8px; background: var(--hh-surface); color: var(--hh-text2); font-size: 12px; font-weight: 500; cursor: pointer; white-space: nowrap; flex: none; transition: color .12s ease, border-color .12s ease, background-color .12s ease; }
.capbtn:hover { color: var(--hh-text); border-color: var(--hh-border-strong); }
.capbtn.on { border-color: var(--hh-primary); color: var(--hh-primary); background: var(--hh-primary-tint); }
</style>
