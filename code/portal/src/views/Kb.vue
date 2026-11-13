<template>
  <div>
    <h2 class="ph">
      知识库
      <span class="sub">库空间 · 多类型条目 · 超出您权限的内容自动不可见</span>
      <span style="float:right; display:flex; gap:8px">
        <el-button size="small" @click="pubDlg = false; shareDlg = false; $router.push('/friends')" v-if="hasFriendsMenu">好友共享</el-button>
        <el-button type="primary" size="small" @click="openNewKb">＋ 新建个人库</el-button>
        <el-button size="small" @click="openUpload">＋ 添加条目</el-button>
      </span>
    </h2>

    <!-- 库空间 -->
    <div class="spaces">
      <div v-for="s in spaces" :key="s.id" class="sp" :class="{ on: s.id === cur }" @click="load(s.id)">
        <div class="nm">
          {{ s.name }}
          <el-tag v-if="s.mine" size="small" type="primary">我的</el-tag>
          <el-tag v-else-if="s.shared_to_me" size="small" type="warning">共享</el-tag>
          <el-tag v-if="s.scope === 'global' && !s.mine" size="small" type="info" effect="plain">公开</el-tag>
        </div>
        <div class="mt">
          {{ { global: '全局', dept: '部门', personal: '个人' }[s.scope] }}
          <el-tag v-if="s.mine" size="small" :type="PUB_ST[s.pub_status]?.t || 'info'" style="margin-left:4px">{{ PUB_ST[s.pub_status]?.l || s.pub_status }}</el-tag>
        </div>
        <div v-if="s.grants?.length" class="mt">
          <el-tag v-for="g in s.grants" :key="g.team" size="small"
                  :type="g.can_edit ? 'success' : 'info'" effect="plain" style="margin-right:4px">
            {{ g.team }}{{ g.can_edit ? '·可维护' : '' }}
          </el-tag>
          <el-tag v-if="s.embed_model" size="small" type="warning" effect="plain">向量 · {{ s.embed_model }}</el-tag>
        </div>
        <div class="mt">{{ s.note }}</div>
        <div class="spops">
          <el-button link size="small" type="primary" @click.stop="$router.push('/chat?kb=' + s.id)">在此库提问</el-button>
          <el-button link size="small" type="primary" @click.stop="$router.push('/chat?kb=' + s.id + '&q=' + encodeURIComponent('总结这个知识库的主要内容'))">总结本库</el-button>
        </div>
        <div v-if="s.mine" class="spops" @click.stop>
          <el-button link size="small" type="primary" @click="openShare(s)">共享</el-button>
          <el-button v-if="s.pub_status !== 'published'" link size="small" type="primary" @click="openPublish(s)">发布</el-button>
          <el-button v-else link size="small" type="warning" @click="unpub(s)">撤回发布</el-button>
          <el-button link size="small" type="danger" @click="delKb(s)">删除</el-button>
        </div>
        <div v-else-if="s.shared_to_me" class="spops" @click.stop>
          <span class="ronly">好友共享 · 只读</span>
        </div>
      </div>
    </div>

    <div class="panel">
      <!-- 类型切换 -->
      <div class="phd">
        <h3>{{ spaces.find(s => s.id === cur)?.name || '全部条目' }}{{ currentShared ? '（只读）' : '' }}</h3>
        <div class="exrow">
          <el-button size="small" :disabled="!sel.length" :loading="exporting" @click="doExport">
            导出所选{{ sel.length ? `（${sel.length}）` : '' }}
          </el-button>
          <el-button link size="small" type="primary" @click="openExports">导出记录</el-button>
          <el-button link size="small" type="primary" @click="openTest">检索测试</el-button>
          <span class="exrule">导出即留痕 · 全程审计（保密员可在审计中心回查）</span>
        </div>
        <el-radio-group v-model="kind" size="small">
          <el-radio-button value="all">全部 {{ counts.all }}</el-radio-button>
          <el-radio-button value="doc">文档 {{ counts.doc }}</el-radio-button>
          <el-radio-button value="table">表格 {{ counts.table }}</el-radio-button>
          <el-radio-button value="link">链接 {{ counts.link }}</el-radio-button>
          <el-radio-button value="file">文件 {{ counts.file }}</el-radio-button>
        </el-radio-group>
          <el-input v-model="docFilter" size="small" clearable placeholder="按标题过滤" style="width:170px;margin-left:10px" />
      </div>

      <el-table :data="shown" size="default" @selection-change="sel = $event">
        <el-table-column type="selection" width="42" />
        <el-table-column label="标题" min-width="260">
          <template #default="{ row }">
            <el-icon class="kt" :size="15"><component :is="KIND_ICON[row.kind]" /></el-icon>
            <span class="ttitle click" title="点击预览解析内容" @click="previewDoc(row)">{{ row.title }}</span>
            <span v-if="row.kind === 'link' && row.meta?.url" class="lurl" @click.stop>内网链接</span>
          </template>
        </el-table-column>
        <el-table-column prop="kind" label="类型" width="84">
          <template #default="{ row }">
            <el-tag size="small" :type="KT[row.kind]" effect="plain">{{ KIND_CN[row.kind] }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="信息" min-width="150">
          <template #default="{ row }">
            <span class="kmeta">
              {{ row.kind === 'table' ? (row.meta?.rows ?? '?') + ' 行数据' :
                 row.kind === 'link' ? (row.meta?.url || '').slice(0, 30) :
                 row.kind === 'file' ? (row.meta?.filename || '附件') : 'v' + row.version }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="96">
          <template #default="{ row }">
            <el-tag v-if="!row.enabled" size="small" type="danger" effect="plain">已停用</el-tag>
            <span v-else class="kmeta">{{ row.chunks }} 切片</span>
          </template>
        </el-table-column>
        <el-table-column prop="updated_at" label="更新" width="100" />
        <el-table-column label="操作" width="215">
          <template #default="{ row }">
            <el-button v-if="row.kind !== 'link'" link size="small" type="primary" @click="preview(row)">预览</el-button>
            <template v-if="canManage">
              <el-button link size="small" :type="row.enabled ? 'warning' : 'success'" @click="toggleDoc(row)">
                {{ row.enabled ? '停用' : '启用' }}
              </el-button>
              <el-button v-if="row.kind !== 'link'" link size="small" type="primary" @click="reparse(row)">重解析</el-button>
              <el-button v-if="row.kind !== 'link'" link size="small" @click="toword(row)">Word</el-button>
              <el-button link size="small" type="danger" @click="delDoc(row)">删除</el-button>
            </template>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 导出记录抽屉 -->
    <el-drawer v-model="exDlg" title="导出记录" size="420px">
      <div v-for="(e, i) in exports" :key="i" class="exitem">
        <div class="exinfo">
          <b>{{ e.obj }}</b>
          <span>{{ e.ts }} · 已留痕审计</span>
        </div>
      </div>
      <div v-if="!exports.length" class="empty2">暂无导出记录</div>
    </el-drawer>

    <!-- 预览抽屉 -->
    <el-drawer v-model="pv.show" :title="pv.title" size="46%">
      <div v-if="pv.rows.length" class="pvtable">
        <el-table :data="pv.rows" size="small" border>
          <el-table-column v-for="(c, i) in pv.cols" :key="i" :label="c" :prop="c" />
        </el-table>
        <div class="pvsrc">来源：{{ pv.title }} · 切片 {{ pv.rows.length }} 行</div>
      </div>
      <div v-else class="pvtext">{{ pv.text }}</div>
    </el-drawer>

    <!-- 文档预览抽屉（解析后切片） -->
    <el-drawer v-model="pvDoc.show" :title="pvDoc.title" size="520px">
      <div class="pvmeta">共 {{ pvDoc.total }} 个切片{{ pvDoc.total > 80 ? '，预览前 80 片' : '' }}</div>
      <div v-for="(c, i) in pvDoc.chunks" :key="i" class="pvchunk"><b>{{ i + 1 }}</b>{{ c }}</div>
    </el-drawer>

    <!-- 检索测试抽屉 -->
    <el-drawer v-model="testDlg" :title="`检索测试 · ${spaces.find(s => s.id === cur)?.name || ''}`" size="480px">
      <div class="trow">
        <el-input v-model="testQ" placeholder="输入一个文档里确定有答案的问题" @keyup.enter="runTest" />
        <el-button type="primary" size="small" :loading="testing" @click="runTest">测试</el-button>
      </div>
      <div class="fhint" style="margin:6px 0 10px">看返回片段是否准确；切得太碎时可对条目「重解析」。</div>
      <div v-for="(h, i) in testHits" :key="i" class="thit">
        <div class="th">
          <b>{{ h.doc_title }}</b>
          <span>第 {{ h.page_no }} 段 · 相关度 {{ (h.score * 100).toFixed(0) }}%</span>
        </div>
        <div class="tc">{{ h.content }}</div>
      </div>
      <div v-if="tested && !testHits.length" class="empty2">未命中：确认条目未停用、问题关键词与文档一致</div>
    </el-drawer>

    <!-- 新建个人库 -->
    <el-dialog v-model="kbDlg" title="新建个人知识库" width="440">
      <el-form label-width="90px">
        <el-form-item label="库名"><el-input v-model="kbForm.name" maxlength="60" placeholder="如：我的项目资料库" /></el-form-item>
        <el-form-item label="导入文件">
          <label class="batchbox" @dragover.prevent @drop.prevent="dropFiles($event)">
            <input type="file" multiple accept=".pdf,.docx,.txt,.md,.csv,.json,.jpg,.jpeg,.png,.bmp,.webp" hidden @change="e => { kbFiles = [...e.target.files]; e.target.value = '' }" />
            <span v-if="!kbFiles.length">选择文件（可选，支持多选）</span>
            <span v-else>已选 {{ kbFiles.length }} 个文件，创建后自动入库</span>
          </label>
        </el-form-item>
        <el-form-item label="检索模型（高级）">
          <el-select v-model="kbForm.embed_model" style="width:100%">
            <el-option value="" label="系统默认（推荐，跟随平台配置）" />
            <el-option v-for="m in embedModels" :key="m" :value="m" :label="m" />
          </el-select>
          <div class="fhint">选具体模型＝该库切片与检索用真向量化（端点不可用时自动回退系统默认）；
            相关性阈值按系统默认口径标定，专用向量化模型（如 bge-m3）上线前建议保持系统默认</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="kbDlg = false">取消</el-button>
        <el-button type="primary" :loading="kbBusy" @click="doNewKb">创建</el-button>
      </template>
    </el-dialog>

    <!-- 共享对话框 -->
    <el-dialog v-model="shareDlg" :title="`共享「${shareKb?.name || ''}」`" width="480">
      <div v-if="!friends.length" class="fhint" style="margin-bottom:10px">
        还没有好友——先到 <router-link to="/friends">好友</router-link> 页添加，共享只对已确认的好友生效。
      </div>
      <div class="fhint" style="margin-bottom:10px">
        只读共享：好友可检索浏览，不能修改——点对点授权<b>即时生效、不走审批</b>（全程留痕可审计）。
        要开放给<b>组织或全员</b>？请用库卡的「发布」，走 组长内容审 → 保密审 双审。
      </div>
      <div class="shrlist">
        <div v-for="sh in shares" :key="sh.to_user" class="shr">
          <span>{{ sh.to_user }}</span>
          <span class="t">{{ sh.ts }}</span>
          <el-button link size="small" type="danger" @click="unshare(sh)">撤销</el-button>
        </div>
        <div v-if="!shares.length" class="fhint">当前未共享给任何人</div>
      </div>
      <el-divider />
      <el-select v-model="shareTarget" filterable placeholder="选择好友" style="width:100%">
        <el-option v-for="f in friendOpts" :key="f.username" :value="f.username"
                   :label="`${f.display_name}（${f.username}）`" />
      </el-select>
      <template #footer>
        <el-button @click="shareDlg = false">关闭</el-button>
        <el-button type="primary" :disabled="!shareTarget" @click="doShare">共享给对方</el-button>
      </template>
    </el-dialog>

    <!-- 发布对话框（双审） -->
    <el-dialog v-model="pubDlg" :title="`发布「${pubKb?.name || ''}」`" width="480">
      <el-alert type="info" :closable="false" style="margin-bottom:12px"
        title="双审发布：组织内需 组长内容审 + 安全保密管理员保密审 两票通过；全局公开仅保密审。" />
      <el-radio-group v-model="pubForm.target" style="margin-bottom:12px">
        <el-radio-button value="org">发布到组织</el-radio-button>
        <el-radio-button value="global">全局公开</el-radio-button>
      </el-radio-group>
      <el-select v-if="pubForm.target === 'org'" v-model="pubForm.org_id" placeholder="选择您所在的组织" style="width:100%">
        <el-option v-for="t in myTeams" :key="t.id" :value="t.id" :label="`${t.name}（组长 ${t.owner}）`" />
      </el-select>
      <div v-else class="fhint">发布后全员可见，各人仅能检索其权限内的内容。</div>
      <template #footer>
        <el-button @click="pubDlg = false">取消</el-button>
        <el-button type="primary" :disabled="pubForm.target === 'org' && !pubForm.org_id" @click="doPublish">提交双审</el-button>
      </template>
    </el-dialog>

    <!-- 上传对话框（分类型） -->
    <el-dialog v-model="dlg" title="添加条目到知识库" width="580">
      <el-form label-width="82px">
        <el-form-item label="条目类型">
          <el-radio-group v-model="form.kind">
            <el-radio-button value="doc">文档</el-radio-button>
            <el-radio-button value="table">表格</el-radio-button>
            <el-radio-button value="link">链接</el-radio-button>
            <el-radio-button value="file">文件</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="目标库">
          <el-select v-model="form.kb_id" style="width:100%">
            <el-option v-for="s in writableSpaces" :key="s.id" :value="s.id"
                       :label="`${s.name}${s.mine ? '（我的）' : ''}`" />
          </el-select>
          <div class="fhint" v-if="!writableSpaces.length">暂无可写入的库（共享库为只读）</div>
        </el-form-item>
        <el-form-item v-if="form.kind !== 'file'" label="标题">
          <el-input v-model="form.title" placeholder="条目标题" maxlength="120" show-word-limit />
        </el-form-item>
        <el-form-item v-if="form.kind === 'link'" label="链接地址">
          <el-input v-model="form.url" placeholder="内网地址，如 http://portal.intranet/x" />
        </el-form-item>
        <el-form-item v-else :label="form.kind === 'table' ? '数据 (CSV)' : form.kind === 'file' ? '文件' : '正文'">
          <div class="frow" v-if="form.kind === 'doc'">
            <input ref="fileEl" type="file" accept=".txt,.md" class="finput" @change="onFile" />
            <span class="fhint" v-if="form._fname">已读入 {{ form._fname }}（{{ form.content.length }} 字）</span>
          </div>
          <div class="frow" v-else-if="form.kind === 'file'">
            <label class="batchbox" @dragover.prevent @drop.prevent="dropFiles($event)">
              <input type="file" multiple accept=".pdf,.docx,.txt,.md,.csv,.json,.jpg,.jpeg,.png,.bmp,.webp" hidden @change="e => { form._files = [...e.target.files]; e.target.value = '' }" />
              <span v-if="!form._files?.length">选择文件（可多选：PDF / Word / 文本 / 数据）</span>
              <span v-else>已选 {{ form._files.length }} 个文件，入库后自动分块检索</span>
            </label>
          </div>
          <el-input v-if="form.kind !== 'file'" v-model="form.content" type="textarea" :rows="form.kind === 'table' ? 8 : 7"
            :placeholder="form.kind === 'table' ? '每行一条记录，逗号分隔（首行为表头）\n如：型号,完成率\nA型,87.5' : '粘贴正文，或选择文件自动读入；按空行分段自动切块'" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dlg = false">取消</el-button>
        <el-button type="primary" :loading="uping" @click="doUpload">入库</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { Document, Histogram, Link, Paperclip } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, fetchT, getToken } from '../api'
import store from '../store'

const KIND_CN = { doc: '文档', table: '表格', link: '链接', file: '文件' }
const KIND_ICON = { doc: Document, table: Histogram, link: Link, file: Paperclip }
const KT = { doc: 'info', table: 'success', link: 'warning', file: '' }
const PUB_ST = {
  private: { l: '私有', t: 'info' },
  pending_leader: { l: '待组长审', t: 'warning' },
  pending_sec: { l: '待保密审', t: 'warning' },
  published: { l: '已发布', t: 'success' },
  rejected: { l: '已驳回', t: 'danger' }
}

const spaces = ref([])
const docs = ref([])
const pvDoc = reactive({ show: false, title: '', chunks: [], total: 0 })
async function previewDoc(row) {
  if (row.kind === 'link') return
  pvDoc.show = true; pvDoc.title = row.title; pvDoc.chunks = []; pvDoc.total = 0
  try {
    const arr = await api('/api/kb/documents/' + row.id + '/chunks')
    pvDoc.total = arr.length
    pvDoc.chunks = arr.slice(0, 80)
  } catch (e) { ElMessage.error('读取切片失败') }
}
const OK_EXT = /[.](pdf|docx|txt|md|csv|json)$/i
function dropFiles(e) {
  const fs = [...(e.dataTransfer?.files || [])].filter(f => OK_EXT.test(f.name))
  if (!fs.length) return ElMessage.warning('仅支持 PDF / Word / 文本 / 数据 / 图片')
  if (kbDlg.value) kbFiles.value = fs
  else form._files = fs
}
const cur = ref(null)
const kind = ref('all')
const dlg = ref(false), uping = ref(false), fileEl = ref()
const form = ref({ kind: 'doc', kb_id: null, title: '', content: '', url: '', _fname: '', _files: [] })
const pv = ref({ show: false, title: '', rows: [], cols: [], text: '', cls: '' })
// 批量导出
const sel = ref([]), exporting = ref(false), exDlg = ref(false), exports = ref([])
// 个人库 / 共享 / 发布
const kbDlg = ref(false), kbBusy = ref(false), kbForm = ref({ name: '', embed_model: '' }), kbFiles = ref([])
const embedModels = ref([])
const shareDlg = ref(false), shareKb = ref(null), shares = ref([]), shareTarget = ref('')
const pubDlg = ref(false), pubKb = ref(null), pubForm = ref({ target: 'org', org_id: null })
const friends = ref([]), teams = ref([])
const user = computed(() => store.user)
const hasFriendsMenu = computed(() => (user.value?.menus || []).includes('friends'))

const counts = computed(() => {
  const c = { all: docs.value.length, doc: 0, table: 0, link: 0, file: 0 }
  docs.value.forEach(d => { if (c[d.kind] != null) c[d.kind]++ })
  return c
})
const docFilter = ref('')
const shown = computed(() => {
  let a = kind.value === 'all' ? docs.value : docs.value.filter(d => d.kind === kind.value)
  const k = docFilter.value.trim()
  return k ? a.filter(d => d.title.includes(k)) : a
})
const canPreview = computed(() => docs.value.some(d => d.kind !== 'link'))
const currentShared = computed(() => spaces.value.find(s => s.id === cur.value)?.shared_to_me)
const writableSpaces = computed(() => spaces.value.filter(s => s.writable))
const friendOpts = computed(() => {
  const shared = new Set(shares.value.map(s => s.to_user))
  return friends.value.filter(f => !shared.has(f.username))
})
const myTeams = computed(() => teams.value.filter(t => t.members.includes(user.value?.username) || t.owner === user.value?.username))

async function loadAll() {
  spaces.value = await api('/api/kb/spaces')
  if (cur.value && !spaces.value.find(s => s.id === cur.value)) cur.value = null
  if (!cur.value && spaces.value.length) cur.value = spaces.value[0].id
  if (cur.value) await load(cur.value)
}

async function load(id) {
  cur.value = id
  docs.value = await api('/api/kb/documents' + (id ? '?kb_id=' + id : ''))
}

function openUpload() {
  if (!writableSpaces.value.length) { ElMessage.warning('暂无可写入的库（共享库只读）'); return }
  form.value = { kind: 'doc', kb_id: (cur.value && writableSpaces.value.find(s => s.id === cur.value)?.id) || writableSpaces.value[0].id, title: '', content: '', url: '', _fname: '', _files: [] }
  dlg.value = true
}

function openNewKb() {
  kbForm.value = { name: '', embed_model: '' }
  kbFiles.value = []
  api('/api/llm/models?type=embedding').then(r => { embedModels.value = r.models || [] }).catch(() => {})
  kbDlg.value = true
}

async function doNewKb() {
  if (!kbForm.value.name.trim()) return ElMessage.warning('请填库名')
  kbBusy.value = true
  try {
    const r = await api('/api/kb/spaces', { method: 'POST', body: { name: kbForm.value.name.trim(), embed_model: kbForm.value.embed_model || '' } })
    let extra = ''
    if (kbFiles.value.length) {          // 建库同时批量入库
      const b = await batchUpload(r.id, kbFiles.value)
      extra = `，已导入 ${b.count}/${kbFiles.value.length} 个文件`
    }
    ElMessage.success(`个人库「${r.name}」已创建${extra}`)
    kbDlg.value = false
    await loadAll(); cur.value = r.id; await load(r.id)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { kbBusy.value = false }
}

async function delKb(s) {
  try {
    await ElMessageBox.confirm(`删除个人库「${s.name}」及其全部条目与共享授权？不可恢复。`, '删除确认', { type: 'warning' })
    await api('/api/kb/spaces/' + s.id, { method: 'DELETE' })
    ElMessage.success('已删除（写审计）')
    await loadAll()
  } catch (e) { if (e !== 'cancel') ElMessage.error(String(e.message || e)) }
}

/** 撤回发布：已发布库要改内容（增删条目）必须先撤回、改完重新走双审 */
async function unpub(s) {
  try {
    await ElMessageBox.confirm(`撤回「${s.name}」的发布？组织/全局成员将立即不可见，修改后需重新双审。`, '撤回发布', { type: 'warning' })
    await api(`/api/kb/spaces/${s.id}/unpublish`, { method: 'POST' })
    ElMessage.success('已撤回发布，库转回私有（写审计）')
    await loadAll()
  } catch (e) { if (e !== 'cancel') ElMessage.error(String(e.message || e)) }
}

/** 当前选中库可维护（本人私有库，或经团队编辑授权）时显示条目管理操作 */
const canManage = computed(() => {
  const s = spaces.value.find(x => x.id === cur.value)
  return !!(s && s.writable)
})

async function toggleDoc(row) {
  try {
    await api(`/api/kb/documents/${row.id}/toggle`, { method: 'POST', body: { enabled: !row.enabled } })
    ElMessage.success(row.enabled ? '已停用（退出检索，条目保留可审计）' : '已启用（恢复检索）')
    await load(cur.value)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function toword(row) {
  const r = await fetchT('/api/kb/documents/' + row.id + '/toword', {
    method: 'POST', headers: { Authorization: 'Bearer ' + getToken() } })
  if (!r.ok) { ElMessage.error('转换失败（需库管理权限）'); return }
  const blob = await r.blob()
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = (row.title || '文档').slice(0, 40) + '.docx'
  a.click(); URL.revokeObjectURL(a.href)
  ElMessage.success('已生成 Word（文本版，版式不还原）')
}

async function reparse(row) {
  try {
    const r = await api(`/api/kb/documents/${row.id}/reparse`, { method: 'POST' })
    ElMessage.success(`已重解析：${r.chunks} 个切片（v${r.version}）`)
    await load(cur.value)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function delDoc(row) {
  try {
    await ElMessageBox.confirm(`删除条目「${row.title}」？`, '删除确认', { type: 'warning' })
    await api('/api/kb/documents/' + row.id, { method: 'DELETE' })
    ElMessage.success('已删除（写审计）')
    await load(cur.value)
  } catch (e) { if (e !== 'cancel') ElMessage.error(String(e.message || e)) }
}

async function openShare(s) {
  shareKb.value = s; shareTarget.value = ''
  shares.value = await api(`/api/kb/spaces/${s.id}/shares`)
  try {
    const fr = await api('/api/friends')
    friends.value = fr.friends
  } catch (e) { friends.value = [] }
  shareDlg.value = true
}

async function doShare() {
  try {
    await api(`/api/kb/spaces/${shareKb.value.id}/share`, { method: 'POST', body: { username: shareTarget.value } })
    ElMessage.success(`已共享给 ${shareTarget.value}（只读 · 好友密级过滤仍生效）`)
    shares.value = await api(`/api/kb/spaces/${shareKb.value.id}/shares`)
    shareTarget.value = ''
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function unshare(sh) {
  try {
    await api(`/api/kb/spaces/${shareKb.value.id}/share/${sh.to_user}`, { method: 'DELETE' })
    ElMessage.success(`已撤销对 ${sh.to_user} 的共享`)
    shares.value = await api(`/api/kb/spaces/${shareKb.value.id}/shares`)
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function openPublish(s) {
  pubKb.value = s
  pubForm.value = { target: 'org', org_id: null }
  try { teams.value = await api('/api/org/teams') } catch (e) { teams.value = [] }
  if (!myTeams.value.length) pubForm.value.target = 'global'
  pubDlg.value = true
}

async function doPublish() {
  try {
    const r = await api(`/api/kb/spaces/${pubKb.value.id}/publish`, {
      method: 'POST', body: { target: pubForm.value.target, org_id: pubForm.value.org_id || 0 }
    })
    ElMessage.success(r.status === 'pending_sec'
      ? '已提交保密审（安全保密管理员审批）'
      : '已提交双审：先组长内容审，通过后进入保密审')
    pubDlg.value = false
    await loadAll()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

function onFile(e) {
  const f = e.target.files?.[0]
  if (!f) return
  const rd = new FileReader()
  rd.onload = () => {
    form.value.content = String(rd.result || '')
    form.value._fname = f.name
    if (!form.value.title) form.value.title = f.name.replace(/\.[^.]+$/, '')
    if (form.value.kind === 'file') form.value.meta_filename = f.name
  }
  rd.readAsText(f, 'utf-8')
}

async function preview(row) {
  try {
    const chs = await api(`/api/kb/documents/${row.id}/chunks`)
    pv.value = { show: true, title: row.title, rows: [], cols: [], text: '' }
    if (row.kind === 'table') {
      const all = (chs[0]?.content || '').split('\n').filter(Boolean)
      const cols = all[0].split(',').map(s => s.trim())
      const rows = all.slice(1).map(l => Object.fromEntries(cols.map((c, i) => [c, (l.split(',')[i] || '').trim()])))
      pv.value.cols = cols; pv.value.rows = rows
    } else {
      pv.value.text = chs.map((c, i) => `【${i + 1}】${c}`).join('\n\n')
    }
  } catch (e) {
    ElMessage.error(String(e.message || e))
  }
}

/** 批量文件入库：pdf/docx/txt/md/csv/json，逐文件返回结果 */
async function batchUpload(kbId, files) {
  const fd = new FormData()
  fd.append('kb_id', kbId)
  for (const f of files) fd.append('files', f)
  const res = await fetchT('/api/kb/documents/batch', {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + getToken() },
    body: fd
  }, 300_000)
  const r = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(r.detail || '批量入库失败')
  const bad = (r.results || []).filter(x => !x.ok)
  if (bad.length) ElMessage.warning(bad.map(x => `${x.filename}：${x.error}`).join('；'))
  return r
}

async function doUpload() {
  const f = form.value
  if (f.kind === 'file') {
    if (!f._files?.length) return ElMessage.warning('请选择要入库的文件')
    uping.value = true
    try {
      const r = await batchUpload(f.kb_id, f._files)
      ElMessage.success(`已入库 ${r.count} 个文件（自动分块，可检索）`)
      dlg.value = false
      await load(f.kb_id)
    } catch (e) { ElMessage.error(String(e.message || e)) } finally { uping.value = false }
    return
  }
  if (!f.title.trim()) { ElMessage.warning('标题必填'); return }
  if (f.kind === 'link' && !f.url.trim()) { ElMessage.warning('链接类型必须填 URL'); return }
  if (f.kind !== 'link' && !f.content.trim()) { ElMessage.warning('内容必填'); return }
  uping.value = true
  try {
    const body = { kb_id: f.kb_id, title: f.title.trim(), kind: f.kind, content: f.content, url: f.url }
    if (f.kind === 'file' && f.meta_filename) {
      body.content = `文件：${f.meta_filename}\n\n${f.content}`
    }
    const r = await api('/api/kb/documents', { method: 'POST', body })
    ElMessage.success(`已入库：${r.title}（${KIND_CN[r.kind]} · ${r.chunks} 个切片，已进入检索）`)
    dlg.value = false
    load(f.kb_id)
  } catch (e) {
    ElMessage.error(String(e.message || e))
  } finally { uping.value = false }
}

async function doExport() {
  if (!sel.value.length) return
  exporting.value = true
  try {
    const res = await fetchT('/api/kb/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + getToken() },
      body: JSON.stringify({ doc_ids: sel.value.map(d => d.id) })
    })
    if (res.status === 200) {
      blobSave(await res.blob(), 'hanhai-export.zip')   // 登记制：直接下载，全量留痕
      ElMessage.success('已导出（登记制 · 已写审计）')
    } else {
      const r = await res.json().catch(() => ({}))
      ElMessage.error(String(r.detail || res.status))
    }
  } finally { exporting.value = false }
}

function blobSave(blob, name) {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = name
  a.click()
  URL.revokeObjectURL(a.href)
}

async function openExports() {
  exDlg.value = true
  try { exports.value = await (await import('../api')).api('/api/kb/exports') } catch (e) { /* */ }
}

// 检索测试（DAP：解析完先自测再交付）
const testDlg = ref(false), testQ = ref(''), testHits = ref([]), testing = ref(false), tested = ref(false)
function openTest() { if (!cur.value) return ElMessage.warning('请先选择知识库'); testDlg.value = true }
async function runTest() {
  if (!testQ.value.trim()) return
  testing.value = true
  try {
    const r = await api(`/api/kb/spaces/${cur.value}/test`, { method: 'POST', body: { query: testQ.value.trim() } })
    testHits.value = r.records; tested.value = true
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { testing.value = false }
}

onMounted(loadAll)
</script>
<style scoped>
.ph { font-size: 18px; font-weight: 600; margin-bottom: 16px; overflow: hidden; }
.sub { font-size: 12px; color: var(--hh-text3); font-weight: 400; margin-left: 10px; }
.spaces { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; margin-bottom: 14px; }
.sp { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 13px 14px; cursor: pointer; }
.sp:hover { border-color: var(--hh-primary); }
.sp.on { border-color: var(--hh-primary); box-shadow: 0 0 0 3px rgba(var(--hh-primary-rgb),.08); }
.nm { font-size: 13.5px; font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.mt { font-size: 11px; color: var(--hh-text3); margin-top: 3px; display: flex; align-items: center; }
.spops { margin-top: 8px; border-top: 1px dashed var(--hh-border); padding-top: 6px; display: flex; gap: 2px; }
.ronly { font-size: 11px; color: var(--hh-text3); }
.panel { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 16px 18px; }
.phd { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; flex-wrap: wrap; gap: 8px; }
.phd h3 { font-size: 14px; font-weight: 600; }
.kt { margin-right: 8px; color: var(--hh-text3); flex: none; }
/* 检索测试抽屉 */
.trow { display: flex; gap: 8px; }
.thit { border: 1px solid var(--hh-border); border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; }
.th { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 4px; }
.th b { font-size: 12.5px; }
.th span { font-size: 11px; color: var(--hh-text3); }
.tc { font-size: 12px; line-height: 1.7; color: var(--hh-text2); }
.ttitle { font-size: 13px; color: var(--hh-text); }
.lurl { margin-left: 8px; font-size: 11px; color: var(--hh-primary); border: 1px solid var(--hh-border); border-radius: 5px; padding: 1px 6px; }
.kmeta { font-size: 12px; color: var(--hh-text3); word-break: break-all; }
.fhint { font-size: 11.5px; color: var(--hh-text3); margin-top: 4px; }
.frow { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; width: 100%; }
.ttitle.click { cursor: pointer; }
.ttitle.click:hover { color: var(--hh-primary); }
.pvmeta { font-size: 12px; color: var(--hh-text3); margin-bottom: 10px; }
.pvchunk { font-size: 12.5px; line-height: 1.8; padding: 8px 10px; border: 1px solid var(--hh-border); border-radius: 8px; margin-bottom: 8px; white-space: pre-wrap; color: var(--hh-text); }
.pvchunk b { color: var(--hh-primary); margin-right: 8px; font-size: 11px; }
.batchbox { display: inline-flex; align-items: center; height: 32px; border: 1px dashed var(--hh-border-strong); border-radius: 8px; padding: 0 14px; font-size: 12px; color: var(--hh-text2); cursor: pointer; background: var(--hh-surface); }
.batchbox:hover { border-color: var(--hh-primary); color: var(--hh-primary); }
.finput { font-size: 12px; color: var(--hh-text2); }
.finput::file-selector-button { border: 1px solid var(--hh-border); border-radius: 6px; background: var(--hh-surface); padding: 4px 10px; margin-right: 8px; cursor: pointer; font-size: 12px; }
.exrow { display: flex; align-items: center; gap: 10px; }
.exrule { font-size: 11px; color: var(--hh-text3); }
.exitem { display: flex; align-items: center; gap: 10px; padding: 10px 4px; border-bottom: 1px solid var(--hh-border); }
.exitem:last-of-type { border-bottom: 0; }
.exinfo { flex: 1; min-width: 0; }
.exinfo b { display: block; font-size: 12.5px; }
.exinfo span { font-size: 11px; color: var(--hh-text3); }
.empty2 { font-size: 12px; color: var(--hh-text3); text-align: center; padding: 20px 0; }
.pvtable { padding: 0 4px; }
.pvsrc { font-size: 11.5px; color: var(--hh-text3); margin-top: 10px; }
.pvtext { font-size: 13px; line-height: 1.9; white-space: pre-wrap; color: var(--hh-text2); }
.shrlist { display: grid; gap: 4px; }
.shr { display: flex; align-items: center; gap: 10px; font-size: 13px; padding: 6px 10px; border: 1px solid var(--hh-border); border-radius: 8px; }
.shr .t { flex: 1; font-size: 11px; color: var(--hh-text3); }
</style>
