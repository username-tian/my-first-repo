<template>
  <div v-drop="{ exts: KB_EXTS, onDrop: dropToUpload }">
    <!-- 整页都是拖放区：文件拖进来直接带进「添加内容」对话框 -->
    <h2 class="hh-page-head">
      知识库
      <span class="hh-sub">把制度、文档、表格放进来，回答时自动引用并注明出处</span>
      <span class="hh-ops">
        <el-button size="small" @click="pubDlg = false; shareDlg = false; $router.push('/friends')" v-if="hasFriendsMenu">好友共享</el-button>
        <el-button type="primary" size="small" @click="openNewKb">新建知识库</el-button>
        <el-button size="small" @click="openUpload">添加内容</el-button>
      </span>
    </h2>
    <!-- D161：检索档位——库里是伪向量（没有专用向量模型）时说明白；与系统设置页的「知识库检索」卡同一口径 -->
    <div v-if="retr && retr.vectors === 'pseudo'" class="hh-hint" style="margin:0 0 10px">
      当前没有专用向量模型，{{ retr.rerank ? '候选按字面匹配、由重排模型精排' : '检索按字面匹配' }}{{ retr.boost ? '（已启用无模型强化）' : '' }}：问法贴近原文时最准；配置向量模型后对条目「重新解析」即可按语义检索
    </div>

    <!-- 库空间 -->
    <div class="spaces">
      <div v-for="s in spaces" :key="s.id" class="sp" :class="{ on: s.id === cur }" role="button" tabindex="0"
           :title="'打开库：' + s.name" @click="load(s.id)" @keyup.enter="load(s.id)">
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
          <el-tag v-if="s.embed_model" size="small" type="success" effect="plain">语义检索</el-tag>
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

    <div class="hh-card hh-card--roomy">
      <!-- 类型切换 -->
      <div class="phd">
        <h3>{{ spaces.find(s => s.id === cur)?.name || '全部内容' }}{{ currentShared ? '（只读）' : '' }}</h3>
        <div class="exrow">
          <el-button size="small" :disabled="!sel.length" :loading="exporting" @click="doExport">
            导出所选{{ sel.length ? `（${sel.length}）` : '' }}
          </el-button>
          <el-button link size="small" type="primary" @click="openExports">导出记录</el-button>
          <el-button link size="small" type="primary" @click="openTest">检索测试</el-button>
          <!-- D152：按新切片算法重建本库（长段落再切 + 相邻块重叠），后台跑、占用向量化引擎，空闲时段做 -->
          <el-button v-if="cur && canManage" link size="small" type="primary"
                     :loading="reindex.status === 'running'" @click="startReindex">重建切片索引</el-button>
        </div>
        <div v-if="cur && reindex.id" class="reix" :class="{ run: reindex.status === 'running' }">
          <template v-if="reindex.status === 'running'">正在重建切片索引：已处理 {{ (reindex.done || 0) + (reindex.failed || 0) }} / {{ reindex.total }} 篇<template v-if="reindex.failed">（{{ reindex.failed }} 篇失败）</template>——每篇 {{ reindex.chunk_size }} 字、相邻块重叠 {{ reindex.overlap }} 字；会占用向量化引擎，建议避开使用高峰</template>
          <template v-else>上次重建切片索引：{{ reindex.done }} / {{ reindex.total }} 篇完成<template v-if="reindex.failed">，{{ reindex.failed }} 篇失败</template>（{{ reindex.finished_at }}）<span v-if="reindex.results?.some(r => r.embed === 'fallback')" class="warn">；有文档向量化失败暂用伪向量，可对其「重新解析」</span></template>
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
        <el-table-column label="标题" min-width="215">
          <template #default="{ row }">
            <el-icon class="kt" :size="15"><component :is="KIND_ICON[row.kind]" /></el-icon>
            <span class="ttitle click" title="点击预览解析内容" @click="previewDoc(row)">{{ row.title }}</span>
            <span v-if="row.kind === 'link' && row.meta?.url" class="lurl" @click.stop>内网链接</span>
            <!-- D161：扫描件没识别完（超过识别的张数 / 时长上限）——正文开头有同样的声明 -->
            <span v-if="row.meta?.parse?.partial" class="lurl"
                  :title="`扫描件只识别了前 ${row.meta.parse.partial.done} 页（共 ${row.meta.parse.partial.total} 页），其余页未识别；拆分成几个文件分次上传可以全部入库`">部分识别 {{ row.meta.parse.partial.done }}/{{ row.meta.parse.partial.total }} 页</span>
          </template>
        </el-table-column>
        <el-table-column prop="kind" label="类型" width="84">
          <template #default="{ row }">
            <el-tag size="small" :type="KT[row.kind]" effect="plain">{{ KIND_CN[row.kind] }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="!narrow" label="信息" min-width="150">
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
            <span v-else class="kmeta">{{ row.chunks }} 段</span>
          </template>
        </el-table-column>
        <el-table-column prop="updated_at" label="更新" width="100" />
        <el-table-column label="操作" width="165">
          <template #default="{ row }">
            <el-button v-if="row.kind !== 'link'" link size="small" type="primary" @click="preview(row)">预览</el-button>
            <template v-if="canManage">
              <el-button link size="small" :type="row.enabled ? 'warning' : 'success'" :loading="row._tg" @click="toggleDoc(row)">
                {{ row.enabled ? '停用' : '启用' }}
              </el-button>
              <el-dropdown class="more" trigger="click" placement="bottom-end" @command="c => ({ reparse, toword, del: delDoc })[c](row)">
                <el-button link size="small" type="primary">更多<el-icon class="caret"><ArrowDown /></el-icon></el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-if="row.kind !== 'link'" command="reparse" :disabled="row._tw">重新解析</el-dropdown-item>
                    <el-dropdown-item v-if="row.kind !== 'link'" command="toword" :disabled="row._rp">转 Word</el-dropdown-item>
                    <el-dropdown-item command="del" divided>删除</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </template>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 导出记录抽屉 -->
    <el-drawer v-model="exDlg" title="导出记录" size="420px">
      <div v-for="(e, i) in exports" :key="i" class="exitem">
        <div class="hh-info">
          <b>{{ e.obj }}</b>
          <span>{{ e.ts }}</span>
        </div>
      </div>
      <div v-if="!exports.length" class="hh-empty">暂无导出记录</div>
    </el-drawer>

    <!-- 预览抽屉 -->
    <el-drawer v-model="pv.show" :title="pv.title" size="46%">
      <div v-if="pv.rows.length" class="pvtable">
        <el-table :data="pv.rows" size="small" border>
          <el-table-column v-for="(c, i) in pv.cols" :key="i" :label="c" :prop="c" />
        </el-table>
        <div class="pvsrc">来源：{{ pv.title }} · {{ pv.rows.length }} 行</div>
      </div>
      <div v-else class="pvtext">{{ pv.text }}</div>
    </el-drawer>

    <!-- 文档预览抽屉（解析后切片） -->
    <el-drawer v-model="pvDoc.show" :title="pvDoc.title" size="520px">
      <div class="pvmeta">共 {{ pvDoc.total }} 段{{ pvDoc.total > 80 ? '，预览前 80 段' : '' }}</div>
      <div v-for="(c, i) in pvDoc.chunks" :key="i" class="pvchunk"><b>{{ i + 1 }}</b>{{ c }}</div>
    </el-drawer>

    <!-- 检索测试抽屉 -->
    <el-drawer v-model="testDlg" :title="`检索测试 · ${spaces.find(s => s.id === cur)?.name || ''}`" size="480px">
      <div class="trow">
        <el-input v-model="testQ" placeholder="输入一个文档里确定有答案的问题" @keyup.enter="runTest" />
        <el-button type="primary" size="small" :loading="testing" @click="runTest">测试</el-button>
      </div>
      <div class="hh-hint" style="margin:6px 0 10px">看找回的段落是否准确；分得太碎可以「重新解析」。</div>
      <div v-for="(h, i) in testHits" :key="i" class="thit">
        <div class="th">
          <b>{{ h.doc_title }}</b>
          <span>第 {{ h.page_no }} 段 · 相关度 {{ (h.score * 100).toFixed(0) }}%</span>
        </div>
        <div class="tc">{{ h.content }}</div>
      </div>
      <div v-if="tested && !testHits.length" class="hh-empty">没有找到相关内容：请确认这份内容没有停用，或换个说法再试</div>
    </el-drawer>

    <!-- 新建个人库 -->
    <el-dialog v-model="kbDlg" title="新建知识库" width="440" v-drop="{ exts: KB_EXTS, onDrop: fs => kbFiles = mergeFiles(kbFiles, fs) }">
      <el-form label-width="90px">
        <el-form-item label="库名"><el-input v-model="kbForm.name" maxlength="60" placeholder="如：我的项目资料库" /></el-form-item>
        <el-form-item label="添加文件">
          <label class="batchbox" v-drop="{ exts: KB_EXTS, onDrop: fs => kbFiles = mergeFiles(kbFiles, fs) }">
            <input type="file" multiple :accept="acceptOf(KB_EXTS)" hidden @change="e => { kbFiles = [...e.target.files]; e.target.value = '' }" />
            <span v-if="!kbFiles.length">选择文件（可选，支持多选，也可直接拖入）</span>
            <span v-else>已选 {{ kbFiles.length }} 个文件，创建后自动入库</span>
          </label>
        </el-form-item>
        <el-form-item label="语义检索">
          <el-select v-model="kbForm.embed_model" style="width:100%">
            <el-option value="" label="系统默认（推荐，跟随平台配置）" />
            <el-option v-for="m in embedModels" :key="m" :value="m" :label="m" />
          </el-select>
          <div class="hh-hint">一般保持默认即可；选了专用模型，这个库会按该模型做语义检索（模型不可用时自动回退默认）</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="kbDlg = false">取消</el-button>
        <el-button type="primary" :loading="kbBusy" @click="doNewKb">创建</el-button>
      </template>
    </el-dialog>

    <!-- 共享对话框 -->
    <el-dialog v-model="shareDlg" :title="`共享「${shareKb?.name || ''}」`" width="480">
      <div v-if="!friends.length" class="hh-hint" style="margin-bottom:10px">
        还没有好友——先到 <router-link to="/friends">好友</router-link> 页添加，共享只对已确认的好友生效。
      </div>
      <div class="hh-hint" style="margin-bottom:10px">
        共享后好友可以查阅，不能修改，立即生效。
        要让<b>整个组织或全员</b>都能用，请用库卡上的「发布」。
      </div>
      <div class="hh-shrlist">
        <div v-for="sh in shares" :key="sh.to_user" class="hh-shr">
          <span>{{ sh.to_user }}</span>
          <span class="t">{{ sh.ts }}</span>
          <el-button link size="small" type="danger" :loading="unBusy === sh.to_user" @click="unshare(sh)">撤销</el-button>
        </div>
        <div v-if="!shares.length" class="hh-hint">还没有共享给任何人</div>
      </div>
      <el-divider />
      <el-select v-model="shareTarget" filterable placeholder="选择好友" style="width:100%">
        <el-option v-for="f in friendOpts" :key="f.username" :value="f.username"
                   :label="`${f.display_name}（${f.username}）`" />
      </el-select>
      <template #footer>
        <el-button @click="shareDlg = false">关闭</el-button>
        <el-button type="primary" :disabled="!shareTarget" :loading="sharing" @click="doShare">共享给对方</el-button>
      </template>
    </el-dialog>

    <!-- 发布对话框（双审） -->
    <el-dialog v-model="pubDlg" :title="`发布「${pubKb?.name || ''}」`" width="480">
      <el-alert type="info" :closable="false" style="margin-bottom:12px"
        title="发布到组织：需经组长和安全保密管理员审批；全员公开：只需安全保密管理员审批。" />
      <el-radio-group v-model="pubForm.target" style="margin-bottom:12px">
        <el-radio-button value="org">发布到组织</el-radio-button>
        <el-radio-button value="global">全局公开</el-radio-button>
      </el-radio-group>
      <el-select v-if="pubForm.target === 'org'" v-model="pubForm.org_id" placeholder="选择你所在的组织" style="width:100%">
        <el-option v-for="t in myTeams" :key="t.id" :value="t.id" :label="`${t.name}（组长 ${t.owner}）`" />
      </el-select>
      <div v-else class="hh-hint">发布后全员可见，各人仅能检索其权限内的内容。</div>
      <template #footer>
        <el-button @click="pubDlg = false">取消</el-button>
        <el-button type="primary" :disabled="pubForm.target === 'org' && !pubForm.org_id" :loading="publishing" @click="doPublish">提交审批</el-button>
      </template>
    </el-dialog>

    <!-- 上传对话框（分类型）；整个对话框接拖放（拖到弹窗任意位置都算「文件」类型） -->
    <el-dialog v-model="dlg" title="添加内容到知识库" width="580"
               v-drop="{ exts: KB_EXTS, onDrop: fs => { form.kind = 'file'; form._files = mergeFiles(form._files, fs) } }">
      <el-form label-width="82px">
        <el-form-item label="内容类型">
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
          <div class="hh-hint" v-if="!writableSpaces.length">还没有可以添加内容的知识库（好友共享的库只能查阅）</div>
        </el-form-item>
        <el-form-item v-if="form.kind !== 'file'" label="标题">
          <el-input v-model="form.title" placeholder="标题" maxlength="120" show-word-limit />
        </el-form-item>
        <el-form-item v-if="form.kind === 'link'" label="链接地址">
          <el-input v-model="form.url" placeholder="内网地址，如 http://portal.intranet/x" />
        </el-form-item>
        <el-form-item v-else :label="form.kind === 'table' ? '数据 (CSV)' : form.kind === 'file' ? '文件' : '正文'">
          <div class="frow" v-if="form.kind === 'doc'">
            <input ref="fileEl" type="file" accept=".txt,.md" class="finput" @change="onFile" />
            <span class="hh-hint" v-if="form._fname">已读入 {{ form._fname }}（{{ form.content.length }} 字）</span>
          </div>
          <div class="frow" v-else-if="form.kind === 'file'">
            <label class="batchbox" v-drop="{ exts: KB_EXTS, onDrop: fs => form._files = mergeFiles(form._files, fs) }">
              <input type="file" multiple :accept="acceptOf(KB_EXTS)" hidden @change="e => { form._files = [...e.target.files]; e.target.value = '' }" />
              <span v-if="!form._files?.length">选择文件（可多选，也可直接拖入）</span>
              <span v-else>已选 {{ form._files.length }} 个文件，入库后自动分块检索</span>
            </label>
            <div class="hh-hint">支持 PDF、Word（含老版 .doc）、Excel（含 .xls）、PPT（含 .ppt）、图片、网页、纯文本、zip 整包。上传时逐个先解析，读不出内容的会说明原因。</div>
          </div>
          <el-form-item v-if="form.kind === 'file'">
            <el-checkbox v-model="form._deep">深度解析（图片/图纸走视觉模型识别标题栏与明细表，较慢）</el-checkbox>
          </el-form-item>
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
/** 知识库：库空间（个人/共享/组织）→ 条目（文档/表格/链接，解析切片向量化）→ 检索测试。
 *  共享走好友点对点只读授权；发布走双审；批量导出为登记制（D52，直接下载 + 全量留痕）。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ArrowDown, Document, Histogram, Link, Paperclip } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { confirmDanger } from '../ui'
import { api, fetchT, getToken } from '../api'
import { KB_EXTS, acceptOf, mergeFiles } from '../upload'
import store from '../store'

const KIND_CN = { doc: '文档', table: '表格', link: '链接', file: '文件' }
const KIND_ICON = { doc: Document, table: Histogram, link: Link, file: Paperclip }
const KT = { doc: 'info', table: 'success', link: 'warning', file: '' }
/** 窄视口（<1220px）隐藏「信息」列，保证「操作」列不被挤出可视区。
 *  监听用命名函数，卸载时移除——此前是匿名函数，离开页面后一直挂在 matchMedia 上 */
const narrowMq = matchMedia('(max-width: 1220px)')
const narrow = ref(narrowMq.matches)
const onNarrow = e => { narrow.value = e.matches }
narrowMq.addEventListener('change', onNarrow)
onBeforeUnmount(() => narrowMq.removeEventListener('change', onNarrow))
onBeforeUnmount(stopReixPoll)                     // D152：离开页面停掉重建进度轮询
const sharing = ref(false), unBusy = ref(''), publishing = ref(false)   // 共享 / 撤销共享 / 提交审批的进行中标志
const PUB_ST = {
  private: { l: '仅自己', t: 'info' },
  pending_leader: { l: '组长审批中', t: 'warning' },
  pending_sec: { l: '保密审批中', t: 'warning' },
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
  } catch (e) { ElMessage.error('读取内容失败') }
}
const cur = ref(null)
const kind = ref('all')
const dlg = ref(false), uping = ref(false), fileEl = ref()
const form = ref({ kind: 'doc', kb_id: null, title: '', content: '', url: '', _fname: '', _files: [], _deep: false })
const pv = ref({ show: false, title: '', rows: [], cols: [], text: '', cls: '' })
// 批量导出
const sel = ref([]), exporting = ref(false), exDlg = ref(false), exports = ref([])
// 个人库 / 共享 / 发布
const kbDlg = ref(false), kbBusy = ref(false), kbForm = ref({ name: '', embed_model: '' }), kbFiles = ref([])
const embedModels = ref([])
const retr = ref(null)                 // D161：检索档位（/api/llm/models?type=embedding 顺带带回；库里是伪向量时页顶提示）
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
const currentShared = computed(() => spaces.value.find(s => s.id === cur.value)?.shared_to_me)
const writableSpaces = computed(() => spaces.value.filter(s => s.writable))
const friendOpts = computed(() => {
  const shared = new Set(shares.value.map(s => s.to_user))
  return friends.value.filter(f => !shared.has(f.username))
})
const myTeams = computed(() => teams.value.filter(t => t.members.includes(user.value?.username) || t.owner === user.value?.username))

async function loadAll() {
  spaces.value = await api('/api/kb/spaces')
  api('/api/llm/models?type=embedding', { silent: true }).then(r => { retr.value = r.retrieval_mode || null }).catch(() => {})
  if (cur.value && !spaces.value.find(s => s.id === cur.value)) cur.value = null
  if (!cur.value && spaces.value.length) cur.value = spaces.value[0].id
  if (cur.value) await load(cur.value)
}

async function load(id) {
  cur.value = id
  stopReixPoll()                       // D152：切库就停上一个库的进度轮询，再读这个库的重建状态
  docs.value = await api('/api/kb/documents' + (id ? '?kb_id=' + id : ''))
  if (id) await pollReix()
}

function openUpload() {
  if (!writableSpaces.value.length) { ElMessage.warning('还没有可以添加内容的知识库（好友共享的库只能查阅）'); return }
  form.value = { kind: 'doc', kb_id: (cur.value && writableSpaces.value.find(s => s.id === cur.value)?.id) || writableSpaces.value[0].id, title: '', content: '', url: '', _fname: '', _files: [], _deep: false }
  dlg.value = true
}

function openNewKb() {
  kbForm.value = { name: '', embed_model: '' }
  kbFiles.value = []
  api('/api/llm/models?type=embedding').then(r => { embedModels.value = r.models || [] }).catch(() => {})
  kbDlg.value = true
}

/** 整页拖放：把文件带进「添加内容」对话框（切到「文件」类型）；没有可写库时 openUpload 自己会提示 */
function dropToUpload(files) {
  openUpload()
  if (dlg.value) { form.value.kind = 'file'; form.value._files = files }
}

/** 入库结果提示：失败的逐个说原因；zip 包里被跳过的成员（非文档）单独说一声；向量化降级照旧明示 */
function reportResults(results) {
  const bad = (results || []).filter(x => !x.ok && !x.skipped)
  if (bad.length) ElMessage.warning(bad.map(x => `${x.filename}：${x.error}`).join('；'))
  const skipped = (results || []).filter(x => x.skipped)
  if (skipped.length) ElMessage.info(skipped.map(x => x.error).join('；'))
  const fell = (results || []).filter(x => x.ok && x.warn)
  if (fell.length) ElMessage.warning(fell.map(x => `${x.filename}：${x.warn}`).join('；'))
}

async function doNewKb() {
  if (!kbForm.value.name.trim()) return ElMessage.warning('请填写知识库名称')
  kbBusy.value = true
  try {
    const r = await api('/api/kb/spaces', { method: 'POST', body: { name: kbForm.value.name.trim(), embed_model: kbForm.value.embed_model || '' } })
    let extra = ''
    if (kbFiles.value.length) {          // 建库同时批量入库
      const b = await batchUpload(r.id, kbFiles.value)
      extra = `，已导入 ${b.count}/${kbFiles.value.length} 个文件`
    }
    ElMessage.success(`知识库「${r.name}」已创建${extra}`)
    kbDlg.value = false
    await loadAll(); cur.value = r.id; await load(r.id)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { kbBusy.value = false }
}

async function delKb(s) {
  if (!(await confirmDanger(`删除知识库「${s.name}」？里面的全部内容和已共享出去的授权会一起删除，不能恢复。`, '删除知识库', '删除'))) return
  try {
    await api('/api/kb/spaces/' + s.id, { method: 'DELETE' })
    ElMessage.success('已删除')
    await loadAll()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

/** 撤回发布：已发布库要改内容（增删内容）必须先撤回、改完重新提交审批 */
async function unpub(s) {
  if (!(await confirmDanger(`撤回「${s.name}」的发布？其他人将立即看不到它，修改后需要重新提交审批。`, '撤回发布', '撤回'))) return
  try {
    await api(`/api/kb/spaces/${s.id}/unpublish`, { method: 'POST' })
    ElMessage.success('已撤回发布，现在只有你自己能看到')
    await loadAll()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

/** 当前选中库可维护（本人私有库，或经团队编辑授权）时显示条目管理操作 */
const canManage = computed(() => {
  const s = spaces.value.find(x => x.id === cur.value)
  return !!(s && s.writable)
})

async function toggleDoc(row) {
  row._tg = true
  try {
    await api(`/api/kb/documents/${row.id}/toggle`, { method: 'POST', body: { enabled: !row.enabled } })
    ElMessage.success(row.enabled ? '已停用，不再参与检索' : '已启用')
    await load(cur.value)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { row._tg = false }
}

async function toword(row) {
  row._tw = true
  try {
    const r = await fetchT('/api/kb/documents/' + row.id + '/toword', {
      method: 'POST', headers: { Authorization: 'Bearer ' + getToken() } })
    if (!r.ok) { ElMessage.error('转换失败：只有知识库的管理者才能转 Word'); return }
    const blob = await r.blob()
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = (row.title || '文档').slice(0, 40) + '.docx'
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 60_000)   // revoke 延迟（D70 陷阱第 4 处补漏）
    ElMessage.success('已生成 Word')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { row._tw = false }
}

async function reparse(row) {
  row._rp = true
  try {
    const r = await api(`/api/kb/documents/${row.id}/reparse`, { method: 'POST' })
    ElMessage.success(`已重新解析：${r.chunks} 段`)
    await load(cur.value)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { row._rp = false }
}

// D152：按库重建切片索引——后台任务（逐篇重切 + 重新向量化），这里只发起与轮询进度；切库 / 离开页面就停轮询
const reindex = ref({})
let reixTimer = null
function stopReixPoll() { if (reixTimer) { clearInterval(reixTimer); reixTimer = null } }
async function pollReix() {
  if (!cur.value) { reindex.value = {}; stopReixPoll(); return }
  try {
    const r = await api(`/api/kb/spaces/${cur.value}/reindex`)
    const wasRunning = reindex.value.status === 'running'
    reindex.value = r && r.id ? r : {}
    if (reindex.value.status === 'running') {
      if (!reixTimer) reixTimer = setInterval(pollReix, 3000)
    } else {
      stopReixPoll()
      if (wasRunning) {
        ElMessage.success(`切片索引重建完成：${reindex.value.done} / ${reindex.value.total} 篇` + (reindex.value.failed ? `（${reindex.value.failed} 篇失败）` : ''))
        await load(cur.value)
      }
    }
  } catch (e) { reindex.value = {}; stopReixPoll() }
}
async function startReindex() {
  const s = spaces.value.find(x => x.id === cur.value)
  const s_ = spaces.value.find(x => x.id === cur.value)
  const msg = `按新的切片算法重建「${s_?.name}」里全部文档的切片与向量？后台逐篇进行、完成后站内通知；期间会占用向量化引擎，建议避开使用高峰。原文档内容不变，只是切片更细、相邻切片带重叠。`
  if (!(await confirmDanger(msg, '重建切片索引', '开始重建'))) return
  try {
    const r = await api(`/api/kb/spaces/${cur.value}/reindex`, { method: 'POST' })
    ElMessage.info(`已开始重建：共 ${r.total} 篇，完成后站内通知`)
    await pollReix()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

async function delDoc(row) {
  if (!(await confirmDanger(`删除「${row.title}」？`, '删除内容', '删除'))) return
  try {
    await api('/api/kb/documents/' + row.id, { method: 'DELETE' })
    ElMessage.success('已删除')
    await load(cur.value)
  } catch (e) { ElMessage.error(String(e.message || e)) }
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
  if (sharing.value) return
  sharing.value = true
  try {
    await api(`/api/kb/spaces/${shareKb.value.id}/share`, { method: 'POST', body: { username: shareTarget.value } })
    ElMessage.success(`已共享给 ${shareTarget.value}`)
    shares.value = await api(`/api/kb/spaces/${shareKb.value.id}/shares`)
    shareTarget.value = ''
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { sharing.value = false }
}

async function unshare(sh) {
  unBusy.value = sh.to_user
  try {
    await api(`/api/kb/spaces/${shareKb.value.id}/share/${sh.to_user}`, { method: 'DELETE' })
    ElMessage.success(`已撤销对 ${sh.to_user} 的共享`)
    shares.value = await api(`/api/kb/spaces/${shareKb.value.id}/shares`)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { unBusy.value = '' }
}

async function openPublish(s) {
  pubKb.value = s
  pubForm.value = { target: 'org', org_id: null }
  try { teams.value = await api('/api/org/teams') } catch (e) { teams.value = [] }
  if (!myTeams.value.length) pubForm.value.target = 'global'
  pubDlg.value = true
}

async function doPublish() {
  if (publishing.value) return
  publishing.value = true
  try {
    const r = await api(`/api/kb/spaces/${pubKb.value.id}/publish`, {
      method: 'POST', body: { target: pubForm.value.target, org_id: pubForm.value.org_id || 0 }
    })
    ElMessage.success(r.status === 'pending_sec'
      ? '已提交，等待安全保密管理员审批'
      : '已提交，等待组长和安全保密管理员审批')
    pubDlg.value = false
    await loadAll()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { publishing.value = false }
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

/** 批量文件入库：格式清单见 upload.js（镜像后端）。先解析后入库——后端逐文件返回
 *  ok/error（读不出内容的说明原因），zip 包里非文档成员记为 skipped；
 * deep=图片走 VL 深度解析，图多时后端转异步任务（D109），此处轮询进度至完成 */
async function batchUpload(kbId, files, deep = false) {
  const fd = new FormData()
  fd.append('kb_id', kbId)
  if (deep) fd.append('deep', 'true')
  for (const f of files) fd.append('files', f)
  const res = await fetchT('/api/kb/documents/batch', {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + getToken() },
    body: fd
  }, 300_000)
  let r = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(r.detail || '批量入库失败')
  if (r.async && r.job_id) {           // D109 异步深度入库：轮询到完成
    while (true) {
      await new Promise(ok => setTimeout(ok, 5000))
      const pr = await api(`/api/kb/ingest/${r.job_id}`)
      if (pr.status === 'done') {
        reportResults(pr.results)
        return { count: pr.total - pr.failed, total: pr.total, results: pr.results, asyncDone: true }
      }
    }
  }
  reportResults(r.results)
  return r
}

async function doUpload() {
  const f = form.value
  if (f.kind === 'file') {
    if (!f._files?.length) return ElMessage.warning('请选择要入库的文件')
    uping.value = true
    try {
      const r = await batchUpload(f.kb_id, f._files, !!f._deep)
      // 没全部入库的不报成功：说清几成几败，具体原因由 reportResults 逐个提示
      const miss = Math.max(0, f._files.length - (r.count || 0))
      ;(miss > 0 ? ElMessage.warning : ElMessage.success)(
        `已入库 ${r.count} 个文件` + (miss > 0 ? `，${miss} 个未能入库（原因见提示）` : '（自动分块，可检索）'))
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
    ElMessage.success(`已添加：${r.title}（${KIND_CN[r.kind]} · ${r.chunks} 段，已进入检索）`)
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
      ElMessage.success('已导出')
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
  // revoke 延迟：同步回收会把异步启动的下载掐掉（内嵌 webview 尤甚）
  setTimeout(() => URL.revokeObjectURL(a.href), 60_000)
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
/* 操作列：折叠为 预览 / 停用 / 更多▾，保证单行不换行 */
.more { margin-left: 12px; vertical-align: middle; }
.caret { margin-left: 3px; font-size: 12px; }
.spaces { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; margin-bottom: 14px; }
.sp { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 9px; padding: 13px 14px; cursor: pointer; }
.sp:hover { border-color: var(--hh-primary); }
.sp.on { border-color: var(--hh-primary); box-shadow: 0 0 0 3px rgba(var(--hh-primary-rgb),.08); }
.nm { font-size: 13.5px; font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.mt { font-size: 11px; color: var(--hh-text3); margin-top: 3px; display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.spops { margin-top: 8px; border-top: 1px dashed var(--hh-border); padding-top: 6px; display: flex; gap: 2px; }
.ronly { font-size: 11px; color: var(--hh-text3); }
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
/* D152 重建切片索引的进度 / 结果行（标题栏下方，只在发起过重建的库里出现） */
.reix { margin: -4px 0 8px; font-size: 12px; color: var(--hh-text2); }
.reix.run { color: var(--hh-primary); }
.reix .warn { color: var(--el-color-warning); }
.exitem { display: flex; align-items: center; gap: 10px; padding: 10px 4px; border-bottom: 1px solid var(--hh-border); }
.exitem:last-of-type { border-bottom: 0; }
.pvtable { padding: 0 4px; }
.pvsrc { font-size: 11.5px; color: var(--hh-text3); margin-top: 10px; }
.pvtext { font-size: 13px; line-height: 1.9; white-space: pre-wrap; color: var(--hh-text2); }
</style>
