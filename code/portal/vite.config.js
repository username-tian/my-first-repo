import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import legacy from '@vitejs/plugin-legacy'

// 版本号单一来源 = portal/package.json（与 CHANGELOG/main.py/admin.py 三处对表），
// 构建期注入 __APP_VERSION__ 供登录页产品身份栏显示
const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8'))

// D110 演示账号编译期闸门：两件套保证口令物理不进产物——
// ① __HH_DEMO_MODE__ 字面量常量（dev 恒开；生产 HH_DEMO=1 显式带回）；
// ② hh-demo-gate 插件：非演示构建把 LoginDemo.vue 解析为空桩模块——演示卡是
//   独立组件，桩替换后口令字符串零进入 bundle（仅靠 define+压缩器 DCE 不可靠：
//   v-if 分支里的 vnode 缓存赋值带副作用，esbuild 不消除，实测字符串仍被打进包）。
function hhDemoGate(demo) {
  const STUB = '\0hh-login-demo-stub'
  return {
    name: 'hh-demo-gate',
    enforce: 'pre',
    resolveId(id, importer) {
      if (!demo && id.endsWith('LoginDemo.vue') && importer && importer.includes('Login.vue')) return STUB
    },
    load(id) {
      if (id === STUB) return 'export default { name: "LoginDemoStub", render: () => null }'
    }
  }
}

export default defineConfig(({ mode }) => {
  const demo = mode !== 'production' || process.env.HH_DEMO === '1'
  return {
  define: {
    __APP_VERSION__: JSON.stringify(pkg.version),
    __HH_DEMO_MODE__: JSON.stringify(demo)
  },
  plugins: [
    hhDemoGate(demo),
    vue(),
    // D85 浏览器兼容（内网多内核现实）：双轨构建——modern 走新内核，legacy 出
    // SystemJS + core-js 语法转换与垫片包，覆盖 chrome>=64 / firefox>=60 /
    // safari>=12 / edge>=79（360/QQ 极速内核多为 Chromium 69+，内网旧机大量在役）。
    // 再往下的内核由 index.html 的能力闸门给出确定性降级提示（fetch-stream 无法
    // polyfill，对话流是硬依赖）。
    legacy({ targets: ['chrome >= 64', 'firefox >= 60', 'safari >= 12', 'edge >= 79'] }),
  ],
  server: {
    port: 5173,
    proxy: { '/api': 'http://127.0.0.1:8000' }
  }
  }
})
