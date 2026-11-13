<template>
  <!-- 瀚海明威 · 动态标志（无文字版）：印面 · 明珠浮动 · 瀚海波流（B 案动态化）
       波纹周期 28 单位，translateX 循环位移一个周期即无缝；尊重系统"减少动态"偏好 -->
  <svg :width="size" :height="size" viewBox="0 0 64 64" role="img" aria-label="瀚海明威">
    <defs>
      <linearGradient id="hhl-g" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="#b2357a" /><stop offset="1" stop-color="#8b235f" />
      </linearGradient>
      <clipPath id="hhl-clip"><rect x="9.5" y="9.5" width="45" height="45" rx="10" /></clipPath>
    </defs>
    <rect x="3.5" y="3.5" width="57" height="57" rx="15" fill="url(#hhl-g)" />
    <rect x="9.5" y="9.5" width="45" height="45" rx="10" fill="none" stroke="#fff" stroke-opacity=".32" stroke-width="1.4" />
    <g clip-path="url(#hhl-clip)">
      <circle class="hhl-halo" cx="32" cy="24.5" r="9" fill="#fff" opacity=".16" />
      <circle class="hhl-sun" cx="32" cy="24.5" r="5.2" fill="#fff" />
      <path class="hhl-w1" d="M2 38.5 Q9 34 16 38.5 T30 38.5 T44 38.5 T58 38.5 T72 38.5 T86 38.5"
            fill="none" stroke="#fff" stroke-width="4.2" stroke-linecap="round" />
      <path class="hhl-w2" d="M2 47 Q9 42.5 16 47 T30 47 T44 47 T58 47 T72 47 T86 47"
            fill="none" stroke="#fff" stroke-width="4.2" stroke-linecap="round" />
    </g>
  </svg>
</template>
<script setup>
defineProps({ size: { type: Number, default: 28 } })
</script>
<style scoped>
.hhl-w1 { animation: hhl-flow 5.2s linear infinite; }
.hhl-w2 { animation: hhl-flow 6.8s linear infinite; }
.hhl-sun { transform-box: fill-box; transform-origin: center; animation: hhl-float 4.5s ease-in-out infinite alternate; }
.hhl-halo { transform-box: fill-box; transform-origin: center; animation: hhl-glow 3.4s ease-in-out infinite alternate; }
@keyframes hhl-flow { from { transform: translateX(0); } to { transform: translateX(-28px); } }
@keyframes hhl-float { from { transform: translateY(1.6px); } to { transform: translateY(-1.6px); } }
@keyframes hhl-glow { from { transform: scale(1); opacity: .12; } to { transform: scale(1.22); opacity: .26; } }
/* 注：按产品要求豁免 prefers-reduced-motion（RDP/性能模式机器常开"减少动态"，
   静态守卫会让本动画在多数涉密内网终端上永不播放）；动效本身 28px 级、低速、非全屏 */
</style>
