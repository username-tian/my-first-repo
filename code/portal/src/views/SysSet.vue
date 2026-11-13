<template>
  <div>
    <h2 class="ph">系统设置 <span class="sub">系统管理员 · 运维 / 模型 / 技能上架 · 全程审计</span></h2>

    <div class="tabs">
      <button :class="{ on: tab === 'llm' }" @click="tab = 'llm'">模型配置</button>
      <button :class="{ on: tab === 'ops' }" @click="tab = 'ops'; loadOps()">服务运维</button>
      <button :class="{ on: tab === 'skill' }" @click="tab = 'skill'; loadSkills()">技能上架</button>
    </div>

    <!-- 模型配置 -->
    <div v-if="tab === 'llm'">
      <div class="cards">
        <div class="card ok"><div class="lb">后端 API</div><div class="v">运行中</div><div class="z">127.0.0.1:8000 · FastAPI</div></div>
        <div class="card" :class="llm.base_url ? 'ok' : 'warn'">
          <div class="lb">LLM 推理</div>
          <div class="v">{{ llm.base_url ? '真模型' : '模拟模式' }}</div>
          <div class="z">{{ llm.base_url || '未配置端点，走内置模拟回答' }}</div>
        </div>
      </div>
      <div class="panel">
        <div class="phd">
          <h3>推理端点</h3>
          <el-tag v-if="llm.base_url" type="success" size="small">● 已接入真模型</el-tag>
          <el-tag v-else type="warning" size="small">● 模拟模式</el-tag>
          <el-button type="primary" size="small" :loading="saving" style="margin-left:auto" @click="saveEndpoint">保存端点</el-button>
        </div>
        <el-form label-width="96px" label-position="left" class="llmform">
          <el-form-item label="端点地址">
            <el-input v-model="llm.base_url" placeholder="OpenAI 兼容端点，如 http://vllm-a:8000/v1（留空 = 内置模拟回答）" clearable />
            <div class="fhint">配好后新对话即走该端点（SSE 流式）；vLLM / Ollama / 内网推理网关均可</div>
          </el-form-item>
          <el-form-item label="API 密钥">
            <div class="keyrow">
              <el-tag :type="llm.key_set ? 'success' : 'info'" size="small">
                {{ llm.key_set ? '已配置（环境变量注入）' : '未配置（内网免密端点可不配）' }}
              </el-tag>
              <span class="fhint">密钥经环境变量 HANHAI_LLM_API_KEY 注入，页面不回显、不落库</span>
            </div>
          </el-form-item>
          <el-form-item label=" ">
            <el-button :loading="testing" @click="testLlm">测试连通</el-button>
          </el-form-item>
        </el-form>
        <div v-if="testRes" class="testbox" :class="testRes.ok ? 'good' : 'bad'">
          <span class="tdot"></span>
          <b>{{ testRes.ok ? '连通正常' : '连通失败' }}</b>
          <span class="tmsg">{{ testRes.msg }}</span>
          <span v-if="testRes.ms != null" class="tms">{{ testRes.ms }} ms</span>
        </div>
      </div>

      <div class="panel">
        <div class="phd">
          <h3>模型列表</h3>
          <span class="fhint" style="margin:0">操作即时生效并写审计；对话模型供全员选择器，向量化模型建库时可选</span>
          <el-button type="primary" size="small" @click="openModelDlg()">＋ 添加模型</el-button>
        </div>
        <div v-for="(m, i) in models" :key="i" class="mrow" :class="{ off: !m.enabled }">
          <span class="mico" :class="m.type">{{ m.type === 'chat' ? '对' : '量' }}</span>
          <div class="minfo">
            <b>{{ m.name }}</b>
            <span>{{ m.note || (m.type === 'chat' ? '对话模型' : '向量化模型') }}</span>
          </div>
          <span class="mdft">
            <el-tag v-if="m.type === 'chat' && m.name === defaultModel" size="small" type="primary">默认</el-tag>
            <el-button v-else-if="m.type === 'chat'" link size="small"
                       :disabled="!m.enabled" @click="setDefault(m)">设为默认</el-button>
          </span>
          <el-switch v-model="m.enabled" :loading="m._busy" @change="toggleModel(m)" />
          <el-button link size="small" type="primary" @click="openModelDlg(i)">编辑</el-button>
          <el-button link size="small" type="danger" @click="delModel(i)">删除</el-button>
        </div>
        <div v-if="!models.length" class="empty">暂无模型条目；至少需要一个启用的对话模型</div>
        <div class="fhint" style="margin-top:10px">
          DAP 经验：向量化模型决定检索效果——同组各库选同一个模型，检索口径才一致；切换向量模型后存量库需重新解析。
        </div>
      </div>

      <!-- 添加/编辑模型 -->
      <el-dialog v-model="mdlDlg" :title="mdlIdx >= 0 ? `编辑模型 · ${models[mdlIdx]?.name || ''}` : '添加模型'" width="440">
        <el-form label-width="88px">
          <el-form-item label="模型名称">
            <el-input v-model="mdl.name" maxlength="64" placeholder="如 qwen2.5-32b（对话）/ bge-m3（向量化）" />
          </el-form-item>
          <el-form-item label="类型">
            <el-radio-group v-model="mdl.type">
              <el-radio-button value="chat">对话模型</el-radio-button>
              <el-radio-button value="embedding">向量化模型</el-radio-button>
            </el-radio-group>
            <div class="fhint">对话模型用于问答；向量化模型决定知识库检索口径</div>
          </el-form-item>
          <el-form-item label="备注"><el-input v-model="mdl.note" maxlength="60" placeholder="选填，如：日常问答 / 复杂推理" /></el-form-item>
          <el-form-item label="启用"><el-switch v-model="mdl.enabled" /></el-form-item>
          <el-form-item v-if="mdl.type === 'chat' && mdl.enabled" label="设为默认">
            <el-switch v-model="mdl.is_default" />
            <span class="fhint" style="margin-left:8px">默认模型是对话页未选择时的兜底</span>
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="mdlDlg = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="saveModelDlg">{{ mdlIdx >= 0 ? '保存' : '添加' }}</el-button>
        </template>
      </el-dialog>
    </div>

    <!-- 服务运维 -->
    <div v-else-if="tab === 'ops'">
      <div class="cards" v-if="st">
        <div class="card ok"><div class="lb">版本 / 运行</div><div class="v">v{{ st.version }}</div><div class="z">Python {{ st.python }} · 已运行 {{ st.uptime_min }} 分钟</div></div>
        <div class="card ok"><div class="lb">数据库</div><div class="v">{{ fmtKB(st.db_bytes) }}</div><div class="z">SQLite WAL · 产物 {{ fmtKB(st.uploads_bytes) }}</div></div>
        <div class="card"><div class="lb">用户 / 文档</div><div class="v">{{ st.counts.users }} / {{ st.counts.documents }}</div><div class="z">任务 {{ st.counts.jobs }} · 审计 {{ st.counts.audit_logs }} 条</div></div>
      </div>
      <div class="panel">
        <div class="phd">
          <h3>备份与恢复</h3>
          <el-button type="primary" size="small" :loading="backing" @click="doBackup">立即备份</el-button>
        </div>
        <div class="fhint" style="margin-bottom:10px">
          在线一致性备份（SQLite backup API，含 WAL）；恢复采用“暂存 + 重启替换”，不直接覆盖运行中的库。
        </div>
        <el-table :data="backups" size="small">
          <el-table-column prop="file" label="备份文件" min-width="240" />
          <el-table-column label="大小" width="100">
            <template #default="{ row }">{{ fmtKB(row.bytes) }}</template>
          </el-table-column>
          <el-table-column prop="ts" label="时间" width="110" />
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button link size="small" type="primary" @click="doRestore(row)">恢复</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="!backups.length" class="empty">暂无备份</div>
      </div>
    </div>

    <!-- 技能上架 -->
    <div v-else>
      <div class="panel">
        <div class="phd">
          <h3>全局技能（表驱动上架）</h3>
          <el-button type="primary" size="small" @click="dlg = true">＋ 上架技能</el-button>
        </div>
        <div class="fhint" style="margin-bottom:10px">
          上架后全员在对话输入卡「技能」中可见；下架立即隐藏。内置技能（代码内置）只读展示。
        </div>
        <div class="skrow" v-for="g in globals" :key="g.id">
          <div class="skinfo">
            <b>{{ g.name }}</b>
            <span>{{ g.desc || '（无描述）' }}</span>
          </div>
          <el-tag size="small" :type="g.pub_status === 'published' ? 'success' : 'info'">
            {{ g.pub_status === 'published' ? '已上架' : '已下架' }}
          </el-tag>
          <el-button link size="small" type="primary" @click="shelve(g)">
            {{ g.pub_status === 'published' ? '下架' : '上架' }}
          </el-button>
        </div>
        <div v-if="!globals.length" class="empty">暂无自上架的全局技能</div>
        <el-divider />
        <div class="fhint" style="margin-bottom:6px">内置技能（只读）</div>
        <div class="btags">
          <el-tag v-for="b in builtins" :key="b.key" size="small">{{ b.name }}</el-tag>
        </div>
      </div>
    </div>

    <!-- 上架对话框 -->
    <el-dialog v-model="dlg" title="上架全局技能" width="520">
      <el-form label-width="76px">
        <el-form-item label="名称"><el-input v-model="form.name" maxlength="32" /></el-form-item>
        <el-form-item label="描述"><el-input v-model="form.desc" maxlength="120" placeholder="选择器里的一句话说明" /></el-form-item>
        <el-form-item label="提示词">
          <el-input v-model="form.prompt" type="textarea" :rows="6" maxlength="4000" show-word-limit
                    placeholder="技能指令，如：你是保密提醒助手，在每次回答末尾附加保密提示…" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dlg = false">取消</el-button>
        <el-button type="primary" :loading="saving2" @click="doPublish">上架</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'

const tab = ref('llm')
const llm = ref({ base_url: '', model: '', models: [], key_set: false })
const models = ref([])          // 模型注册表（DAP 式：列表展示 + 弹窗增改 + 操作即时生效）
const defaultModel = ref('')
const mdlDlg = ref(false), mdlIdx = ref(-1)
const mdl = ref({ name: '', type: 'chat', enabled: true, is_default: false, note: '' })
const saving = ref(false), testing = ref(false), testRes = ref(null)
const st = ref(null), backups = ref([]), backing = ref(false)
const globals = ref([]), builtins = ref([])
const dlg = ref(false), saving2 = ref(false)
const form = ref({ name: '', desc: '', prompt: '' })

function fmtKB(n) {
  if (n == null) return '—'
  return n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB'
}

async function loadOps() {
  try {
    st.value = await api('/api/sys/status')
    backups.value = await api('/api/sys/backups')
  } catch (e) { /* */ }
}

async function loadSkills() {
  try {
    const [rows, all] = await Promise.all([
      api('/api/agents?kind=skill'),
      api('/api/skills')
    ])
    globals.value = rows.filter(r => r.owner === '')
    builtins.value = all.filter(s => s.builtin)
  } catch (e) { /* */ }
}

async function doBackup() {
  backing.value = true
  try {
    const r = await api('/api/sys/backup', { method: 'POST' })
    ElMessage.success(`已备份：${r.file}（写审计）`)
    await loadOps()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { backing.value = false }
}

async function doRestore(row) {
  try {
    await ElMessageBox.confirm(
      `用备份「${row.file}」恢复数据库？恢复副本将暂存，重启服务后生效（当前数据会被覆盖）。`,
      '恢复确认', { type: 'warning' })
  } catch (e) { return }
  try {
    const r = await api('/api/sys/restore', { method: 'POST', body: { file: row.file } })
    ElMessage.success(r.msg + '（写审计）')
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function doPublish() {
  const f = form.value
  if (!f.name.trim() || f.prompt.trim().length < 10) return ElMessage.warning('名称必填，提示词至少 10 字')
  saving2.value = true
  try {
    await api('/api/agents', { method: 'POST', body: { kind: 'skill', name: f.name.trim(), desc: f.desc.trim(), prompt: f.prompt.trim(), as_global: true } })
    ElMessage.success(`「${f.name.trim()}」已上架，全员可用（写审计）`)
    dlg.value = false
    form.value = { name: '', desc: '', prompt: '' }
    await loadSkills()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving2.value = false }
}

async function shelve(g) {
  try {
    await api(`/api/agents/${g.id}/shelve`, { method: 'POST' })
    ElMessage.success(g.pub_status === 'published' ? '已下架（写审计）' : '已重新上架（写审计）')
    await loadSkills()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

onMounted(async () => {
  try {
    const c = await api('/api/llm/config')
    llm.value = c
    models.value = (c.models || []).map(m => ({ ...m }))
    defaultModel.value = c.model || (models.value.find(m => m.is_default)?.name) || ''
  } catch (e) { /* 非 sys 忽略 */ }
})

/** 全量提交注册表（每个操作即时生效，DAP 式：点即保存） */
async function persistModels(okMsg) {
  const entries = models.value.map(m => ({
    name: (m.name || '').trim(), type: m.type, enabled: m.enabled,
    is_default: m.type === 'chat' && m.name === defaultModel.value,
    note: (m.note || '').trim()
  })).filter(m => m.name)
  if (!entries.some(m => m.type === 'chat' && m.enabled)) {
    return ElMessage.warning('至少需要一个启用的对话模型')
  }
  if (!entries.some(m => m.type === 'chat' && m.enabled && m.is_default)) {
    defaultModel.value = entries.find(m => m.type === 'chat' && m.enabled).name
  }
  saving.value = true
  try {
    const r = await api('/api/llm/config', { method: 'POST', body: { base_url: llm.value.base_url, models: entries } })
    llm.value.model = r.model || defaultModel.value
    models.value = models.value.map(m => ({ ...m, _busy: false }))
    if (okMsg) ElMessage.success(`${okMsg}（写审计）`)
  } catch (e) {
    ElMessage.error(String(e.message || e))
    throw e
  } finally { saving.value = false }
}

async function saveEndpoint() {
  saving.value = true
  try {
    await api('/api/llm/config', { method: 'POST', body: {
      base_url: llm.value.base_url,
      models: models.value.map(m => ({ name: m.name, type: m.type, enabled: m.enabled,
                                       is_default: m.type === 'chat' && m.name === defaultModel.value,
                                       note: m.note || '' }))
    } })
    ElMessage.success('端点已保存（写审计），新对话生效')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

function openModelDlg(i) {
  mdlIdx.value = i ?? -1
  mdl.value = i >= 0
    ? { ...models.value[i] }
    : { name: '', type: 'chat', enabled: true, is_default: false, note: '' }
  mdlDlg.value = true
}

async function saveModelDlg() {
  const f = mdl.value
  const name = (f.name || '').trim()
  if (!name) return ElMessage.warning('模型名称必填')
  if (models.value.some((m, j) => j !== mdlIdx.value && m.name === name)) {
    return ElMessage.warning('已存在同名模型')
  }
  if (mdlIdx.value >= 0) {
    Object.assign(models.value[mdlIdx.value], { ...f, name })
  } else {
    models.value.push({ ...f, name })
  }
  if (f.is_default && f.type === 'chat') defaultModel.value = name
  try {
    await persistModels(mdlIdx.value >= 0 ? `已更新 ${name}` : `已添加 ${name}`)
    mdlDlg.value = false
  } catch (e) { /* 失败提示已弹，留在弹窗 */ }
}

async function setDefault(m) {
  defaultModel.value = m.name
  await persistModels(`默认模型已切换为 ${m.name}`)
}

async function toggleModel(m) {
  m._busy = true
  try {
    await persistModels(m.enabled ? `已启用 ${m.name}` : `已停用 ${m.name}`)
  } catch (e) {
    m.enabled = !m.enabled   // 保存失败回滚开关
  } finally {
    m._busy = false
  }
}

async function delModel(i) {
  const m = models.value[i]
  try {
    await ElMessageBox.confirm(`删除模型「${m.name}」？使用它的库/助手会回退到系统默认。`, '删除确认', { type: 'warning' })
  } catch (e) { return }
  models.value.splice(i, 1)
  await persistModels(`已删除 ${m.name}`)
}

async function testLlm() {
  testing.value = true; testRes.value = null
  const t0 = performance.now()
  try {
    const r = await api('/api/llm/test', { method: 'POST' })
    testRes.value = { ...r, ms: Math.round(performance.now() - t0) }
  } catch (e) {
    testRes.value = { ok: false, msg: String(e.message || e), ms: Math.round(performance.now() - t0) }
  } finally { testing.value = false }
}
</script>
<style scoped>
.ph { font-size: 18px; font-weight: 600; margin-bottom: 16px; }
.sub { font-size: 12px; color: var(--hh-text3); font-weight: 400; margin-left: 10px; }
.tabs { display: flex; gap: 22px; border-bottom: 1px solid var(--hh-border); margin-bottom: 16px; }
.tabs button { border: 0; background: none; padding: 8px 2px 10px; margin-bottom: -1px; font-size: 13.5px; font-weight: 500; color: var(--hh-text2); cursor: pointer; border-bottom: 2px solid transparent; }
.tabs button.on { color: var(--hh-primary); font-weight: 600; border-bottom-color: var(--hh-primary); }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; }
.card { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 14px 16px; border-left: 3px solid var(--hh-border); }
.card.ok { border-left-color: #30a46c; }
.card.warn { border-left-color: #d97706; }
.lb { font-size: 12px; color: var(--hh-text2); }
.v { font-size: 16px; font-weight: 600; margin: 2px 0; }
.z { font-size: 11.5px; color: var(--hh-text3); word-break: break-all; }
.panel { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 16px 18px; margin-top: 14px; }
.panel:first-of-type { margin-top: 0; }
.panel h3 { font-size: 14px; font-weight: 600; margin-bottom: 10px; }
.phd { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; }
.phd h3 { margin-bottom: 0; }
.phd .el-button { margin-left: auto; }
.llmform :deep(.el-form-item) { margin-bottom: 16px; }
.fhint { font-size: 11.5px; color: var(--hh-text3); margin-top: 4px; }
.keyrow { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.btnrow { display: flex; gap: 8px; }
.mrow { display: flex; align-items: center; gap: 12px; padding: 10px 2px; border-bottom: 1px solid var(--hh-border); }
.mrow:last-of-type { border-bottom: 0; }
.mrow.off .minfo b, .mrow.off .minfo span { color: var(--hh-text3); }
.mico { width: 30px; height: 30px; border-radius: 8px; flex: none; display: flex; align-items: center; justify-content: center; font-size: 13px; font-weight: 600; }
.mico.chat { background: rgba(160, 42, 110, .09); color: var(--hh-primary); }
.mico.embedding { background: rgba(48, 115, 164, .10); color: #3073a4; }
.minfo { flex: 1; min-width: 0; }
.minfo b { display: block; font-size: 13.5px; }
.minfo span { font-size: 11.5px; color: var(--hh-text3); }
.mdft { width: 76px; flex: none; text-align: center; }
.testbox { display: flex; align-items: center; gap: 10px; border-radius: 10px; padding: 10px 14px; font-size: 13px; }
.testbox.good { background: #ecfdf3; border: 1px solid #abefc6; color: #067647; }
.testbox.bad { background: #fef3f2; border: 1px solid #fecdca; color: #b42318; }
.tdot { width: 8px; height: 8px; border-radius: 999px; background: currentColor; }
.tmsg { color: var(--hh-text2); font-size: 12px; }
.tms { margin-left: auto; font-variant-numeric: tabular-nums; font-size: 12.5px; font-weight: 600; }
.skrow { display: flex; align-items: center; gap: 12px; padding: 10px 4px; border-bottom: 1px solid var(--hh-border); }
.skrow:last-of-type { border-bottom: 0; }
.skinfo { flex: 1; min-width: 0; }
.skinfo b { display: block; font-size: 13px; }
.skinfo span { font-size: 11.5px; color: var(--hh-text3); }
.btags { display: flex; gap: 6px; flex-wrap: wrap; }
.empty { font-size: 12px; color: var(--hh-text3); text-align: center; padding: 16px 0; }
</style>
