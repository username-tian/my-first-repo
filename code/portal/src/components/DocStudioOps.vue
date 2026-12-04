<template>
  <!-- D164 出稿子系统（docs/docstudio-design.md §3.6）：产物卡三个明确操作的弹窗。
       打开时先查 GET /api/docs/{id} 拿权威的 can_*（点击时再查，不给每张产物卡常驻多一次请求）；
       接口返回的模板名 / 说明 / 文档标题一律文本插值，不做任何 v-html。 -->
  <div>
    <!-- 换模板：拉模板清单，列出名称与说明，单选 + 预览说明文字 -->
    <el-dialog v-model="dlg.restyle" title="换模板" width="560" :close-on-click-modal="false">
      <div v-loading="loading" class="dsbody">
        <div v-if="info" class="dshead">
          <b>{{ info.title || '这份产物' }}</b>
          <span>当前：{{ fmtName(info.format) }}<template v-if="curTplName"> · {{ curTplName }}</template></span>
        </div>
        <template v-if="templates.length">
          <el-radio-group v-model="selTpl" class="tplist">
            <div v-for="t in templates" :key="t.id" class="trow" :class="{ on: selTpl === t.id }">
              <el-radio :value="t.id">
                <b>{{ t.name }}</b>
                <small>{{ t.note }}</small>
              </el-radio>
            </div>
          </el-radio-group>
          <div v-if="selTplNote" class="dsnote">版式说明：{{ selTplNote }}</div>
          <div class="dslead">只换版式不改内容，不调用模型，一般在 10 秒内出新文件。</div>
        </template>
        <div v-else-if="!loading" class="dsempty">{{ loadErr || '这个格式暂时没有可选模板' }}</div>
      </div>
      <template #footer>
        <el-button @click="dlg.restyle = false">取消</el-button>
        <el-button type="primary" :loading="submitting" :disabled="!selTpl" @click="submit">确定换模板</el-button>
      </template>
    </el-dialog>

    <!-- 导出为…：列出这份产物可导出的目标格式（中文名） -->
    <el-dialog v-model="dlg.export" title="导出为…" width="440" :close-on-click-modal="false">
      <div v-loading="loading" class="dsbody">
        <div v-if="info" class="dshead">
          <b>{{ info.title || '这份产物' }}</b>
          <span>当前：{{ fmtName(info.format) }}</span>
        </div>
        <template v-if="formats.length">
          <el-radio-group v-model="selFmt" class="tplist">
            <div v-for="f in formats" :key="f.format" class="trow" :class="{ on: selFmt === f.format }">
              <el-radio :value="f.format">
                <b>{{ f.name }}</b>
                <small>同一份内容按新格式重新排版导出</small>
              </el-radio>
            </div>
          </el-radio-group>
        </template>
        <div v-else-if="!loading" class="dsempty">{{ loadErr || '这份产物暂时没有可导出的格式' }}</div>
      </div>
      <template #footer>
        <el-button @click="dlg.export = false">取消</el-button>
        <el-button type="primary" :loading="submitting" :disabled="!selFmt" @click="submit">开始导出</el-button>
      </template>
    </el-dialog>

    <!-- 修改：多行文本框填修改意见（为空不给提交）；调模型同步等待，可能要几分钟 -->
    <el-dialog v-model="dlg.revise" title="修改内容" width="560" :close-on-click-modal="false">
      <div class="dsbody">
        <div v-if="info" class="dshead">
          <b>{{ info.title || '这份产物' }}</b>
          <span>按意见改写正文后重新排版出稿；页数与既有要求自动沿用</span>
        </div>
        <el-input v-model="feedback" type="textarea" :rows="5" maxlength="2000" show-word-limit
                  placeholder="例：把第二章的费用标准调低一档，并补充出差审批流程，其余部分不动" />
        <div class="dslead">提交后模型改写期间本弹窗保持等待；生成完成前产物卡会先显示排队位置。</div>
      </div>
      <template #footer>
        <el-button @click="dlg.revise = false">取消</el-button>
        <el-button type="primary" :loading="submitting" :disabled="!feedback.trim()" @click="submit">提交修改</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
/** D164 出稿子系统：产物卡「换模板 / 导出为… / 修改」三个动作的弹窗与提交（Chat.vue 持有本组件）。
 *  用法：ref 后调 open(action, artifact)，action ∈ restyle | export | revise；
 *  提交成功 emit('submitted', { action, job, warnings })，产物卡的更新与系统小字由父组件做。 */
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { docInfo, docTemplates, docRestyle, docExport, docRevise } from '../api'

const ACTION_TEXT = { restyle: '换模板', export: '导出', revise: '修改' }
const FORMAT_NAMES = { docx: 'Word 文档', doc: 'Word 文档', pdf: 'PDF 文档', xlsx: 'Excel 表格', xls: 'Excel 表格',
  pptx: 'PPT 演示', ppt: 'PPT 演示', csv: 'CSV 表格' }
const fmtName = f => FORMAT_NAMES[String(f || '').toLowerCase()] || (f ? String(f).toUpperCase() : '—')

const emit = defineEmits(['submitted'])
const dlg = reactive({ restyle: false, export: false, revise: false })
const curAction = ref('')
const info = ref(null)            // GET /api/docs/{id} 的返回（权威 can_* 口径）
const loading = ref(false), submitting = ref(false), loadErr = ref('')
const templates = ref([]), selTpl = ref('')
const formats = ref([]), selFmt = ref('')
const feedback = ref('')

const curTplName = computed(() => templates.value.find(t => t.id === info.value?.template)?.name || '')
const selTplNote = computed(() => templates.value.find(t => t.id === selTpl.value)?.note || '')

/** export_formats 兼容两种形态：['pdf', …]（格式码）或 [{ format|id, name|label }]（带中文名）——
 *  统一成 { format, name }，格式码按本地对照表给中文名 */
function normFormats(list) {
  const out = []
  for (const it of list || []) {
    if (typeof it === 'string') {
      const f = it.toLowerCase()
      out.push({ format: f, name: fmtName(f) })
    } else if (it && typeof it === 'object') {
      const f = String(it.format || it.id || it.value || '').toLowerCase()
      if (f) out.push({ format: f, name: it.name || it.label || fmtName(f) })
    }
  }
  return out.filter((x, i, a) => a.findIndex(y => y.format === x.format) === i)
}

/** 父组件入口：action ∈ restyle | export | revise，artifact 是产物卡上的对象（须有任务 id） */
async function open(action, artifact) {
  const jobId = artifact?.id
  if (!jobId || loading.value) return
  curAction.value = action
  info.value = null
  templates.value = []
  selTpl.value = ''
  formats.value = []
  selFmt.value = ''
  feedback.value = ''
  loadErr.value = ''
  loading.value = true
  try {
    const d = await docInfo(jobId)
    info.value = d
    const can = { restyle: !!d.can_restyle, export: !!d.can_export, revise: !!d.can_revise }
    if (!can[action]) {
      // 后端权威判定不放行（旧产物三项全 false；404 / 无权在 api() 里已抛错）
      ElMessage.info(`这份产物当前不能${ACTION_TEXT[action] || '操作'}`
        + (d.source_kind === 'legacy' || (!can.restyle && !can.revise && !can.export)
          ? '：这份是旧版出的，重新生成后才能换模板 / 改内容' : ''))
      return
    }
    if (action === 'restyle') {
      try {
        templates.value = (await docTemplates(d.format)).templates || []
      } catch (e) {
        loadErr.value = `模板清单加载失败：${String(e.message || e)}`
      }
      if (!templates.value.length) {
        if (loadErr.value) ElMessage.error(loadErr.value)
        else ElMessage.info('这个格式暂时没有可选模板')
        return
      }
      selTpl.value = templates.value.some(t => t.id === d.template) ? d.template : templates.value[0].id
    } else if (action === 'export') {
      formats.value = normFormats(d.export_formats)
      if (!formats.value.length) { ElMessage.info('这份产物暂时没有可导出的格式'); return }
      const other = formats.value.find(f => f.format !== String(d.format || '').toLowerCase())
      selFmt.value = (other || formats.value[0]).format
    }
    dlg[action] = true
  } catch (e) {
    ElMessage.error(`打不开这份产物的信息：${String(e.message || e)}`)
  } finally { loading.value = false }
}

/** 提交动作：拿到出稿任务后交给父组件（产物卡更新为排队中 / 可下载 + 对话区系统小字） */
async function submit() {
  const jobId = info.value?.job_id
  if (!jobId || submitting.value) return
  if (curAction.value === 'revise' && !feedback.value.trim()) return
  submitting.value = true
  try {
    const r = curAction.value === 'restyle' ? await docRestyle(jobId, selTpl.value)
      : curAction.value === 'export' ? await docExport(jobId, selFmt.value)
      : await docRevise(jobId, feedback.value.trim())
    const job = r?.job || {}
    const warns = Array.isArray(r?.warnings) ? r.warnings.filter(Boolean) : []
    if (warns.length) ElMessage({ type: 'warning', message: `平台提示：${warns.join('；')}`.slice(0, 300), showClose: true })
    emit('submitted', { action: curAction.value, job })
    dlg.restyle = dlg.export = dlg.revise = false
  } catch (e) {
    ElMessage.error(String(e.message || e))   // 429（沙箱忙）等错误文案里已带「约 N 秒后可重试」
  } finally { submitting.value = false }
}

defineExpose({ open })
</script>
<style scoped>
.dsbody { min-height: 96px; }
.dshead { display: flex; flex-direction: column; gap: 2px; margin-bottom: 12px; padding: 8px 12px; border-radius: 8px; background: var(--hh-surface); }
.dshead b { font-size: 13.5px; font-weight: 600; color: var(--hh-ink); word-break: break-all; }
.dshead span { font-size: 12px; color: var(--hh-text3); }
.tplist { display: grid; gap: 8px; width: 100%; }
.trow { padding: 8px 12px; border: 1px solid var(--hh-border); border-radius: 10px; background: var(--hh-surface);
  transition: border-color var(--hh-t) var(--hh-ease); }
.trow.on { border-color: var(--hh-primary); background: var(--hh-primary-tint); }
.trow :deep(.el-radio) { display: flex; align-items: flex-start; width: 100%; height: auto; margin-right: 0; padding: 0; }
.trow :deep(.el-radio__label) { display: flex; flex-direction: column; gap: 2px; line-height: 1.5; }
.trow :deep(.el-radio__label b) { font-size: 13px; font-weight: 600; color: var(--hh-ink); }
.trow :deep(.el-radio__label small) { font-size: 11.5px; color: var(--hh-text3); }
.dsnote { margin-top: 10px; padding: 8px 12px; border-radius: 8px; background: var(--hh-raised); font-size: 12px; line-height: 1.6; color: var(--hh-text2); }
.dslead { margin-top: 10px; font-size: 12px; color: var(--hh-text3); }
.dsempty { display: flex; align-items: center; justify-content: center; min-height: 80px; font-size: 13px; color: var(--hh-text3); }
</style>
