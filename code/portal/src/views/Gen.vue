<template>
  <div class="gen-page">
    <div class="hh-page-head hh-page-head--flex">
      <h2>{{ isT2i ? '文转图' : '视频制作' }}</h2>
      <span class="d">{{ isT2i ? '提示词生成图片 · 产物自动附操作人水印 · 全程审计' :
        '提示词渲染短视频 · 任务留痕 · 产物入产物库' }}</span>
    </div>

    <div class="hh-card hh-card--shadow card">
      <div class="head">新建任务</div>
      <el-input v-model="prompt" type="textarea" :rows="3" maxlength="2000" show-word-limit
                :placeholder="isT2i ? '描述想生成的画面（如：一条金色的东方龙，云海背景，工笔画风格）'
                : '描述视频内容（如：小兔在草地上跳跃，2 秒）'" />
      <div class="ops">
        <!-- D94 模型切换：拉取该账号可用的 image_gen / video_gen 端点列表
             （sys 在「系统设置·模型服务」注册多个同类端点后即可在此切换） -->
        <el-select v-model="model" style="width:190px" size="small"
                   :placeholder="models.length ? '选择模型' : '未注册可用端点'">
          <el-option v-for="mm in models" :key="mm" :value="mm" :label="mm" />
        </el-select>
        <el-select v-if="isT2i" v-model="size" style="width:120px" size="small">
          <el-option value="512x512" label="512×512" />
          <el-option value="768x768" label="768×768" />
        </el-select>
        <el-select v-else v-model="seconds" style="width:120px" size="small">
          <el-option v-for="s in 5" :key="s" :value="s" :label="`${s} 秒`" />
        </el-select>
        <el-button type="primary" size="small" :disabled="!prompt.trim() || busy" @click="submit">
          {{ busy ? '提交中…' : '提交任务' }}
        </el-button>
        <span class="hint">本机 CPU 渲染较慢（{{ isT2i ? '分钟级' : '分钟-小时级' }}），可离开本页，完成后有站内通知</span>
      </div>
    </div>

    <div class="hh-card hh-card--shadow card">
      <div class="head">我的任务（最近 20 条）</div>
      <el-empty v-if="!jobs.length && !loading" description="暂无任务，先在上方提交第一条" :image-size="56" />
      <div v-for="j in jobs" :key="j.id" class="row">
        <span class="st" :class="j.status">{{ stLabel(j.status) }}</span>
        <span class="p" :title="j.prompt">{{ j.prompt }}</span>
        <span class="time">{{ j.created_at }}</span>
        <el-button v-if="j.status === 'done'" link type="primary" size="small" @click="dl(j)">下载</el-button>
        <!-- D123 真实使用：失败原因直接可见（原来只有 hover title），并支持一键重提同提示词 -->
        <template v-else-if="j.status === 'failed'">
          <span class="err" :title="j.error">{{ (j.error || '失败原因未知').slice(0, 44) }}</span>
          <el-button link type="primary" size="small" @click="retry(j)">重试</el-button>
        </template>
      </div>
    </div>
  </div>
</template>

<!-- D87 生成任务台（页面版）：文转图 / 视频制作独立菜单（gent2i/genvid），由保密管理员
     在「角色与权限」矩阵按角色开放；提交走 /api/gen/*（后端同校验菜单权限）。
     D111：Chat 内弹窗版生成入口（GenPanel）与能力面板已下线——本页是唯一生成入口。 -->
<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api, genSubmit, genJobs, genDownload } from '../api'

const route = useRoute()
const kind = computed(() => (route.name === 'genvid' ? 'vid' : 't2i'))
const isT2i = computed(() => kind.value === 't2i')

const prompt = ref('')
const size = ref('512x512')
const seconds = ref(2)
const models = ref([])          // D94：该账号可用的同类生成端点（可切换）
const model = ref('')
const busy = ref(false)
const loading = ref(false)
const jobs = ref([])
let timer = null

function stLabel(s) {
  return { queued: '排队', running: '生成中', done: '完成', failed: '失败' }[s] || s
}

async function load() {
  loading.value = true
  try {
    jobs.value = (await genJobs(kind.value)).jobs || []
    if (timer) clearTimeout(timer)
    if (jobs.value.some(j => j.status === 'queued' || j.status === 'running')) {
      timer = setTimeout(load, 3000)
    }
  } catch (e) { /* 列表失败不打断页面 */ } finally { loading.value = false }
}

/** D94 拉取该类型对该账号开放的模型列表（type= 类型目录 8 类之一）；
 *  默认取端点注册的 default，切换后随提交上送（gen.py 校验类型与名单） */
async function loadModels() {
  try {
    const t = isT2i.value ? 'image_gen' : 'video_gen'
    const r = await api(`/api/llm/models?type=${t}`)
    models.value = r.models || []
    model.value = r.default || models.value[0] || ''
  } catch (e) { models.value = []; model.value = '' }
}

async function submit() {
  busy.value = true
  try {
    const body = { prompt: prompt.value.trim(), size: size.value,
                   seconds: seconds.value, model: model.value }
    await genSubmit(kind.value, body)
    ElMessage.success('已提交，生成中——完成后有站内通知')
    prompt.value = ''
    await load()
  } catch (e) {
    ElMessage.error(String(e.message || e.detail || e))
  } finally { busy.value = false }
}

async function dl(j) {
  try {
    await genDownload(j.id, j.artifact || `gen_${j.kind}_${j.id}.png`)
    ElMessage.success('已开始下载（详见浏览器下载目录）')
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

/** 失败任务一键重试：回填原提示词再提交（参数取当前选择器值，可先调整再点重试） */
function retry(j) {
  prompt.value = j.prompt || ''
  if (prompt.value.trim()) submit()
}

watch(kind, () => { prompt.value = ''; loadModels(); load() })
onMounted(() => { loadModels(); load() })
onBeforeUnmount(() => { if (timer) clearTimeout(timer) })
</script>

<style scoped>
.gen-page { max-width: 860px; margin: 0 auto; }
.card { margin-bottom: 14px; }
.card .head { font-weight: 600; margin-bottom: 10px; }
.ops { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.hint { font-size: 12px; color: var(--hh-text3); flex: 1; }
.row { display: flex; align-items: center; gap: 8px; padding: 5px 0; font-size: 13px; }
.st { width: 46px; flex: none; }
.st.done { color: var(--hh-ok, #0f8a4c); }
.st.failed { color: var(--el-color-danger); }
.st.running { color: var(--el-color-warning); }
.p { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.time { color: var(--hh-text3); font-size: 12px; }
.err { color: var(--el-color-danger); font-size: 12px; cursor: help; }
</style>
