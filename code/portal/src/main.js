import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/dist/locale/zh-cn.mjs'
import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import App from './App.vue'
import router from './router'
import './style.css'
import { initTheme } from './theme'
import { installDrop } from './upload'

// 挂载前应用主题（皮肤×明暗），避免黑夜模式下首帧闪白
initTheme()

// Element Plus 中文 locale：MessageBox 按钮（取消/确定）、分页、日期等内置文案全量汉化
const app = createApp(App).use(router).use(ElementPlus, { locale: zhCn })
installDrop(app)      // v-drop 拖放指令 + 全站兜底（文件拖到页面任何位置都不让浏览器离开应用）
app.mount('#app')
