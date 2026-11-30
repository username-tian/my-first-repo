<template>
  <div class="hint">
    <div class="hint-t">演示账号 · 密码均为 hanhai123</div>
    <div class="accts">
      <button v-for="a in ACCTS" :key="a.u" class="acct" type="button"
              :class="{ cur: cur === a.u }" @click="$emit('pick', a.u)">
        <b>{{ a.u }}</b><span>{{ a.r }}</span>
      </button>
    </div>
  </div>
</template>
<script setup>
/** 登录页演示账号卡（D110）：演示口令字符串的唯一载体独立成组件——生产构建由
 *  vite.config 的 hh-demo-gate 插件把本模块解析为空桩（口令物理不进产物）；
 *  dev server 与 HH_DEMO=1 构建才真实渲染。 */
defineProps({ cur: { type: String, default: '' } })
defineEmits(['pick'])
const ACCTS = [
  { u: 'zhang', r: '普通用户' }, { u: 'wang', r: '场景管理员 · 组长' },
  { u: 'zhaomin', r: '安全保密管理员' }, { u: 'qianjin', r: '审计员' }, { u: 'sunlei', r: '系统管理员' }
]
</script>
<style scoped>
.hint { margin-top: 22px; }
.hint-t { font-size: 11.5px; color: var(--hh-text3); margin-bottom: 8px; }
.accts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.acct { border: 1px solid var(--hh-border); background: var(--hh-surface); border-radius: 8px; padding: 7px 9px; text-align: left; cursor: pointer; display: grid; gap: 1px; min-width: 0; transition: border-color .22s var(--hh-ease); }
.acct:hover { border-color: var(--hh-border-strong); }
.acct.cur { border-color: var(--hh-primary); }
.acct b { font-size: 12px; color: var(--hh-text); font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.acct span { font-size: 10.5px; color: var(--hh-text3); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
</style>
