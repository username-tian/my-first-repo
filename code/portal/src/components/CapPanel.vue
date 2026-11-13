<template>
  <div v-if="capsOpen" class="cappanel">
    <div class="cphd">
      <b>权限与能力</b>
      <span class="cphint">开启后本对话可调用</span>
      <span class="sp"></span>
      <span class="seg">
        <button type="button" :class="{ on: !fullAcc }" @click="setMode(false)">受限模式</button>
        <button type="button" :class="{ on: fullAcc }" @click="setMode(true)">完全访问</button>
      </span>
    </div>
    <div v-for="c in CAPS" :key="c.id" class="caprow" :class="{ off: !caps[c.id] }">
      <span class="ci" :style="{ background: c.color }"><el-icon :size="14"><component :is="c.icon" /></el-icon></span>
      <div class="cmeta">
        <div class="cn">{{ c.name }}<span v-if="c.admin && !isSys" class="lock">仅系统管理员</span></div>
        <div class="cd">{{ c.desc }}</div>
      </div>
      <el-switch v-if="!c.admin || isSys" :model-value="caps[c.id]" size="small" :aria-label="c.name" @change="toggleCap(c.id)" />
    </div>
    <div class="capnote">完全访问＝一键启用全部可用能力；<b>密级过滤与全程审计不因授权豁免</b>。文转图 / 视频制作需在「模型服务」注册对应离线推理端点后生效。</div>
  </div>
</template>
<script setup>
import { useCaps } from '../caps'
const { CAPS, caps, capsOpen, isSys, fullAcc, setMode, toggleCap } = useCaps()
</script>
<style scoped>
.cappanel { margin-top: 10px; border: 1px solid var(--hh-border); border-radius: 10px; background: #f6f1e6; padding: 12px; text-align: left; }
.cphd { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
.cphd b { font-family: var(--hh-serif); font-size: 13px; font-weight: 500; color: var(--hh-ink); }
.cphint { font-size: 11px; color: var(--hh-text3); }
.sp { flex: 1; }
.seg { display: inline-flex; border: 1px solid var(--hh-border); border-radius: 8px; overflow: hidden; background: var(--hh-surface); }
.seg button { border: 0; background: none; padding: 4px 12px; font-size: 12px; color: var(--hh-text2); cursor: pointer; transition: color .12s ease, background-color .12s ease; }
.seg button.on { background: var(--hh-primary); color: #fff; }
.caprow { display: flex; align-items: center; gap: 10px; padding: 7px 10px; border: 1px solid var(--hh-border); border-radius: 9px; background: var(--hh-surface); margin-bottom: 6px; }
.ci { width: 28px; height: 28px; border-radius: 8px; display: flex; align-items: center; justify-content: center; color: #fff; flex: none; }
.caprow.off .ci { filter: grayscale(1); opacity: .55; }
.cmeta { flex: 1; min-width: 0; }
.cn { font-size: 12.5px; font-weight: 600; color: var(--hh-ink); }
.caprow.off .cn { color: var(--hh-text2); }
.lock { font-size: 10.5px; color: var(--hh-text3); border: 1px solid var(--hh-border); border-radius: 999px; padding: 0 7px; margin-left: 6px; font-weight: 400; }
.cd { font-size: 11px; color: var(--hh-text3); margin-top: 1px; line-height: 1.45; }
.capnote { font-size: 11px; color: var(--hh-text3); line-height: 1.6; padding: 2px 2px 0; }
.capnote b { color: var(--hh-text2); font-weight: 600; }
</style>
