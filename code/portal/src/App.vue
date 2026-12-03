<template>
  <router-view />
  <!-- 管理员重置口令后的强制改密：挂在应用根上，任何路由（含数据大屏、登录页）都会弹出 -->
  <PwdMustChange />
</template>
<script setup>
import PwdMustChange from './components/PwdMustChange.vue'
</script>
