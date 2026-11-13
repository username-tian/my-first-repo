import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import App from './App.vue'
import router from './router'
import './style.css'
import { initTheme } from './theme'

// 挂载前应用主题（皮肤×明暗），避免黑夜模式下首帧闪白
initTheme()

createApp(App).use(router).use(ElementPlus).mount('#app')
