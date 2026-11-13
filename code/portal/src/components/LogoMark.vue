<template>
  <!-- 瀚海明微 · 官方徽标（D23）：双 H 连字（外竖笔顶端斜切，取"上升"势）+ 四角星光。
       brand＝紫红底·粉白 H（亮色门户，与平台紫红主色同族）；dark＝藏蓝底·鎏金 H（大屏/深色物料）。
       星光呼吸为唯一动效（小幅低速）；沿旧例不挂 prefers-reduced-motion 守卫（涉密终端常开"减少动态"）。 -->
  <svg :width="size" :height="size" viewBox="0 0 64 64" role="img" aria-label="瀚海明微">
    <defs>
      <radialGradient :id="uid + 'bg'" cx=".5" cy=".42" r=".8">
        <stop offset="0" :stop-color="variant === 'dark' ? '#122A55' : '#7A2549'" />
        <stop offset="1" :stop-color="variant === 'dark' ? '#0D2145' : '#5A1A3C'" />
      </radialGradient>
      <linearGradient :id="uid + 'lt'" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" :stop-color="variant === 'dark' ? '#F5D48A' : '#FFFFFF'" />
        <stop offset="1" :stop-color="variant === 'dark' ? '#D89A3E' : '#F2C9DC'" />
      </linearGradient>
      <radialGradient :id="uid + 'gl'" cx=".5" cy=".5" r=".5">
        <stop offset="0" :stop-color="variant === 'dark' ? '#FFF6DC' : '#FFFFFF'" stop-opacity=".85" />
        <stop offset="1" stop-color="#FFFFFF" stop-opacity="0" />
      </radialGradient>
    </defs>
    <rect x="3.5" y="3.5" width="57" height="57" rx="15" :fill="`url(#${uid}bg)`"
          :stroke="variant === 'dark' ? '#E0A94F' : 'none'" stroke-opacity=".3" stroke-width="1" />
    <rect x="6.5" y="6.5" width="51" height="51" rx="12" fill="none"
          :stroke="variant === 'dark' ? '#E0A94F' : '#C98BA8'" stroke-opacity=".38" stroke-width="1" />
    <circle class="hhm-glow" cx="32" cy="14" r="10.5" :fill="`url(#${uid}gl)`" />
    <path d="M32 6 Q33.3 12.7 38 14 Q33.3 15.3 32 22 Q30.7 15.3 26 14 Q30.7 12.7 32 6 Z"
          :fill="variant === 'dark' ? '#FFF6DC' : '#FFFFFF'" />
    <path :fill="`url(#${uid}lt)`" d="M15 30.5 L19.5 26 V50 H15 Z M24.5 26 H29 V50 H24.5 Z
             M19.5 35.75 H24.5 V40.25 H19.5 Z M35 26 H39.5 V50 H35 Z
             M39.5 35.75 H44.5 V40.25 H39.5 Z M44.5 26 L49 30.5 V50 H44.5 Z" />
  </svg>
</template>
<script setup>
import { computed } from 'vue'
const props = defineProps({
  size: { type: Number, default: 28 },
  variant: { type: String, default: 'brand' },   // brand | dark
})
const uid = computed(() => `hhm-${props.variant}-`)
</script>
<style scoped>
.hhm-glow { transform-box: fill-box; transform-origin: center; animation: hhm-breathe 3.2s ease-in-out infinite alternate; }
@keyframes hhm-breathe { from { opacity: .5; transform: scale(.92); } to { opacity: 1; transform: scale(1.12); } }
</style>
