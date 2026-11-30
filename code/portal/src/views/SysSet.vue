<template>
  <div>
    <h2 class="hh-page-head">系统设置 <span class="hh-sub">系统管理员 · 运维 / 模型 / 技能上架 · 全程审计</span></h2>

    <!-- D110 开箱引导：两步部署检查（推理 / 建库），数据全部来自本页已加载的 sys 接口；
         全部就绪后整卡收起，避免常驻噪音。D116：坐席授权从用户面整体下线（后端机制保留）。 -->
    <div v-if="!setupAllDone" class="hh-card hh-card--roomy setup">
      <div class="setup-hd">
        <h3>部署检查</h3>
        <span class="s">{{ setupDoneCount }}/2 已完成 · 全部完成后本卡自动收起</span>
      </div>
      <div class="steps">
        <div class="step" :class="{ done: stepModel }">
          <i class="n">{{ stepModel ? '✓' : '1' }}</i>
          <div class="hh-info"><b>接入推理服务</b><span>配置 OpenAI 兼容端点或注册本地模型（模型配置页）</span></div>
          <el-button v-if="!stepModel" size="small" type="primary" @click="tab = 'llm'">去配置</el-button>
        </div>
        <div class="step" :class="{ done: stepKb }">
          <i class="n">{{ stepKb ? '✓' : '2' }}</i>
          <div class="hh-info"><b>建立知识库</b><span>导入制度文档，对话即可附出处引用</span></div>
          <el-button v-if="!stepKb" size="small" @click="goKb">去建库</el-button>
        </div>
      </div>
    </div>

    <div class="hh-tabs">
      <button :class="{ on: tab === 'llm' }" @click="tab = 'llm'">模型配置</button>
      <button :class="{ on: tab === 'ops' }" @click="tab = 'ops'; loadOps()">服务运维</button>
      <button :class="{ on: tab === 'skill' }" @click="tab = 'skill'; loadSkills()">技能上架</button>
    </div>

    <!-- 模型配置 -->
    <div v-if="tab === 'llm'">
      <div class="cards">
        <div class="hh-card card ok"><div class="lb">后端 API</div><div class="v">运行中</div><div class="z">127.0.0.1:8000 · FastAPI</div></div>
        <div class="hh-card card" :class="llm.base_url ? 'ok' : 'warn'">
          <div class="lb">LLM 推理</div>
          <div class="v">{{ llm.base_url ? '已接入' : '未接入' }}</div>
          <div class="z">{{ llm.base_url || '未配置推理端点 · 请配置 OpenAI 兼容服务' }}</div>
        </div>
      </div>
      <div class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>推理端点</h3>
          <el-tag v-if="llm.base_url" type="success" size="small">● 已接入</el-tag>
          <el-tag v-else type="warning" size="small">● 未接入推理服务</el-tag>
          <el-button type="primary" size="small" :loading="saving" style="margin-left:auto" @click="saveEndpoint">保存端点</el-button>
        </div>
        <el-form label-width="96px" label-position="left" class="llmform">
          <el-form-item label="端点地址">
            <el-input v-model="llm.base_url" placeholder="OpenAI 兼容端点，如 http://vllm-a:8000/v1（留空 = 无真实推理能力，对话走内置占位回答）" clearable />
          </el-form-item>
          <el-form-item label="API 密钥">
            <div class="keyrow">
              <el-tag :type="llm.key_set ? 'success' : 'info'" size="small">
                {{ llm.key_set ? '已配置（环境变量注入）' : '未配置（内网免密端点可不配）' }}
              </el-tag>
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

      <div class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>模型列表</h3>
          <el-button type="primary" size="small" @click="openModelDlg()">＋ 添加模型</el-button>
        </div>
        <div v-for="(m, i) in models" :key="i" class="mrow" :class="{ off: !m.enabled }">
          <span class="mico" :class="m.type">{{ TYPE_META.find(t => t.id === m.type)?.icon || '模' }}</span>
          <div class="hh-info">
            <b>{{ m.name }}</b>
            <span>{{ m.note || TYPE_META.find(t => t.id === m.type)?.label || m.type }}{{ m.allowed_users?.length ? ` · 仅 ${m.allowed_users.length} 人` : '' }}{{ m.base_url ? ' · 专属端点' : '' }}{{ m.tier ? ` · ${TIER_LABEL[m.tier] || m.tier}档` : '' }}</span>
          </div>
          <span class="mdft">
            <el-tag v-if="m.type === 'chat' && m.name === defaultModel" size="small" type="primary">默认</el-tag>
            <el-button v-else-if="m.type === 'chat'" link size="small"
                       :disabled="!m.enabled" @click="setDefault(m)">设为默认</el-button>
          </span>
          <span class="mlab" :class="{ off: !m.enabled }">{{ m.enabled ? '开放使用' : '已关闭' }}</span>
          <el-switch v-model="m.enabled" :loading="m._busy" @change="toggleModel(m)" />
          <el-button link size="small" type="primary" @click="openModelDlg(i)">编辑</el-button>
          <el-button link size="small" type="danger" :loading="delBusy === i" @click="delModel(i)">删除</el-button>
        </div>
        <div v-if="!models.length" class="hh-empty">暂无模型条目；至少需要一个启用的对话模型</div>
      </div>

      <!-- 添加/编辑模型（Cherry 式配置弹窗：类型目录 + 专属端点 + 参数胶囊 + 测试连接） -->
      <el-dialog v-model="mdlDlg" :title="mdlIdx >= 0 ? `编辑模型 · ${models[mdlIdx]?.name || ''}` : '添加模型'" width="580">
        <el-form label-position="top" class="mdlform" @submit.prevent>
          <div class="frow2">
            <el-form-item label="模型名称 *">
              <el-input v-model="mdl.name" maxlength="64" placeholder="调用时的 model 标识，如 qwen3.5-32b / bge-m3" />
            </el-form-item>
            <el-form-item label="类型 *">
              <el-select v-model="mdl.type" style="width:100%">
                <el-option-group v-for="g in TYPE_GROUPS" :key="g.id" :label="g.label">
                  <el-option v-for="t in TYPE_META.filter(x => x.group === g.id)" :key="t.id"
                             :value="t.id" :label="`${t.icon}  ${t.label}`" />
                </el-option-group>
              </el-select>
            </el-form-item>
          </div>

          <el-form-item label="备注">
            <el-input v-model="mdl.note" maxlength="60" placeholder="选填，如：日常问答 / 复杂推理" />
          </el-form-item>

          <div class="sec">接入端点（留空 = 统一端点）</div>
          <div class="frow2">
            <el-form-item label="专属端点地址">
              <el-input v-model="mdl.base_url" placeholder="https://api.deepseek.com/v1 或 http://127.0.0.1:8081/v1" clearable />
            </el-form-item>
            <el-form-item label="密钥环境变量名">
              <div class="keyenv">
                <el-input v-model="mdl.api_key_env" placeholder="如 HANHAI_KEY_DEEPSEEK" />
                <el-tag v-if="mdl.api_key_env" size="small" :type="keyStatus[mdl.api_key_env] ? 'success' : 'info'">
                  {{ keyStatus[mdl.api_key_env] ? '已注入' : '未设置' }}
                </el-tag>
              </div>
            </el-form-item>
          </div>
          <div class="quickrow">
            <span>快速填：</span>
            <button type="button" class="hh-pill" @click="mdl.base_url = 'https://api.deepseek.com/v1'">DeepSeek</button>
            <button type="button" class="hh-pill" @click="mdl.base_url = 'https://api.moonshot.cn/v1'">Kimi</button>
            <button type="button" class="hh-pill" @click="mdl.base_url = 'https://open.bigmodel.cn/api/paas/v4'">GLM</button>
            <button type="button" class="hh-pill" @click="mdl.base_url = 'http://127.0.0.1:8081/v1'">本地 llama.cpp</button>
          </div>
          <div class="hh-hint warn" v-if="isExternalUrl">
            该模型将经此端点外联（数据出境到第三方 API）——涉密环境禁用外联端点，仅限开发 / 非涉密部署使用
          </div>
          <div class="hh-hint warn" v-if="isExternalUrl && offlineMode">
            离线部署基线已启用：该外联端点已被阻断（用户不可见、调用视同未配置）；如需放行仅限开发机设置 HANHAI_ALLOW_EXTERNAL=1
          </div>

          <template v-if="mdl.type === 'chat'">
            <div class="sec">高级</div>
            <div class="frow2">
              <el-form-item label="能力档">
                <el-select v-model="mdl.tier" style="width:100%"
                           title="D96 模型无关性：标注后平台按档位放行能力（工具编排/编排松绑），不再按端点位置猜测；留空=自动判定">
                  <el-option value="" label="自动（按端点判定）" />
                  <el-option value="standard" label="标准档（防幻觉体系）" />
                  <el-option value="strong" label="强档（工具编排 · 松绑）" />
                  <el-option value="flagship" label="旗舰档（≥ 强档）" />
                </el-select>
              </el-form-item>
              <el-form-item label="备用模型">
                <el-select v-model="mdl.fallback" clearable placeholder="无（连接失败即报错）" style="width:100%"
                           title="主模型连接失败时自动切换（D39）">
                  <el-option v-for="m in models.filter(x => x.type === 'chat' && x.name !== mdl.name)"
                             :key="m.name" :value="m.name" :label="m.name" />
                </el-select>
              </el-form-item>
            </div>
            <div class="frow2">
              <el-form-item label="上下文窗口">
                <el-input v-model="mdl.context_len" placeholder="0 = 未知" />
                <div class="quickrow">
                  <button type="button" v-for="p in [131072, 262144, 524288, 1048576]" :key="p"
                          class="hh-pill" @click="mdl.context_len = p">{{ p >= 1048576 ? p / 1048576 + 'M' : p / 1024 + 'k' }}</button>
                </div>
              </el-form-item>
              <el-form-item label="最大输出">
                <el-input v-model="mdl.max_tokens" placeholder="0 = 不限制" />
                <div class="quickrow">
                  <button type="button" v-for="p in [4096, 8192, 16384, 32768]" :key="p"
                          class="hh-pill" @click="mdl.max_tokens = p">{{ p / 1024 + 'k' }}</button>
                </div>
              </el-form-item>
            </div>
          </template>

          <el-form-item label="使用名单">
            <el-select v-model="mdl.allowed_users" multiple filterable clearable collapse-tags collapse-tags-tooltip
                       placeholder="留空 = 全员可用" style="width:100%">
              <el-option v-for="u in userOptions" :key="u.username" :value="u.username"
                         :label="`${u.display_name}（${u.username}）`" />
            </el-select>
          </el-form-item>
          <div class="frow2">
            <el-form-item label="开放使用">
              <el-switch v-model="mdl.enabled" />
            </el-form-item>
            <el-form-item v-if="mdl.type === 'chat' && mdl.enabled" label="设为默认">
              <el-switch v-model="mdl.is_default" />
            </el-form-item>
          </div>
        </el-form>
        <template #footer>
          <div class="dlgfoot">
            <el-button :loading="mdlTesting" @click="testModelConn"><el-icon v-if="!testing"><RefreshRight /></el-icon>测试连接</el-button>
            <span v-if="testMsg" class="testmsg" :class="{ ok: testOk, warn: testWarn }">{{ testMsg }}</span>
            <span style="flex:1"></span>
            <el-button @click="mdlDlg = false">取消</el-button>
            <el-button type="primary" :loading="saving" @click="saveModelDlg">{{ mdlIdx >= 0 ? '保存' : '添加' }}</el-button>
          </div>
        </template>
      </el-dialog>
      <!-- D116：坐席授权 UI（面板+上传弹窗）整体隐藏——开发/演示机不启用；
           后端 F9 接口与 make_license.py 签发工具保留，交付客户时前端恢复入口即可 -->
    </div>

    <!-- 服务运维 -->
    <div v-else-if="tab === 'ops'">
      <div class="cards" v-if="st">
        <div class="hh-card card ok"><div class="lb">版本 / 运行</div><div class="v">v{{ st.version }}</div><div class="z">Python {{ st.python }} · 已运行 {{ st.uptime_min }} 分钟</div></div>
        <div class="hh-card card ok"><div class="lb">数据库</div><div class="v">{{ fmtKB(st.db_bytes) }}</div><div class="z">{{ st.db_engine === 'postgresql' ? 'PostgreSQL' : 'SQLite' }} · 产物 {{ fmtKB(st.uploads_bytes) }}</div></div>
        <div class="hh-card card"><div class="lb">用户 / 文档</div><div class="v">{{ st.counts.users }} / {{ st.counts.documents }}</div><div class="z">任务 {{ st.counts.jobs }} · 审计 {{ st.counts.audit_logs }} 条</div></div>
      </div>
      <!-- D116：坐席授权面板下线（用户拍板不启用）；后端 F9 机制保留 -->
      <div class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>备份与恢复</h3>
          <div class="wmrow">
            <span class="wmlb">全局水印</span>
            <el-switch v-model="wmOn" @change="setWm" title="涉密防截屏溯源：账号+姓名平铺全站（D39）" />
          </div>
          <el-button type="primary" size="small" :loading="backing" @click="doBackup">立即备份</el-button>
        </div>
        <div class="hh-hint" style="margin-bottom:10px">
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
              <el-button link size="small" type="primary" :loading="restoring" @click="doRestore(row)">恢复</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="!backups.length" class="hh-empty">暂无备份</div>
      </div>
    </div>

    <!-- 技能上架 -->
    <div v-else>
      <div class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>全局技能（表驱动上架）</h3>
          <el-button type="primary" size="small" @click="dlg = true">＋ 上架技能</el-button>
        </div>
        <div class="hh-hint" style="margin-bottom:10px">
          上架后全员在对话输入卡「技能」中可见；下架立即隐藏。内置技能（代码内置）只读展示。
        </div>
        <div class="skrow" v-for="g in globals" :key="g.id">
          <div class="hh-info">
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
        <div v-if="!globals.length" class="hh-empty">暂无自上架的全局技能</div>
        <el-divider />
        <div class="hh-hint" style="margin-bottom:6px">内置技能（只读）</div>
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
/** 系统设置（系统管理员）：服务状态总览、模型服务（对话/向量/多模态端点与连通测试）、
 *  备份恢复、全局技能上架；全部变更写审计。LLM 配置存库、30s 缓存热生效。
 *  D110 生产化：开箱引导三步检查（推理/建库/授权）；模拟话术改商用话术；DB 引擎如实显示。 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { RefreshRight } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { confirmDanger } from '../ui'
const restoring = ref(false), delBusy = ref(-1)   // 恢复数据库 / 删除模型 的进行中标志
import { api } from '../api'

const tab = ref('llm')
const router = useRouter()
const llm = ref({ base_url: '', model: '', models: [], key_set: false })
const models = ref([])          // 模型注册表（DAP 式：列表展示 + 弹窗增改 + 操作即时生效）
const defaultModel = ref('')
const mdlDlg = ref(false), mdlIdx = ref(-1)
// D21 模型目录 8 类（与后端 cfg.MODEL_TYPES 对应；market = 市面参考，随行情更新）
const TYPE_META = [
  // 生成能力（业务用户可感知可选择）
  { id: 'chat', icon: '对', label: '对话模型（大语言）', group: 'gen', market: '开源 Qwen3.5 / DeepSeek V4 / GLM-5.3 / Kimi K2.6（可自托管）；联网 GPT-5.x / Claude / Gemini 3.1' },
  { id: 'vision', icon: '视', label: '视觉理解（图转文）', group: 'gen', market: 'Qwen3-VL / GLM-4.6V（自托管）；联网 GPT-4o / Gemini' },
  { id: 'image_gen', icon: '绘', label: '图像生成（文转图）', group: 'gen', market: 'Qwen-Image / FLUX / SD3.5（自托管）；联网 DALL·E / Seedream' },
  { id: 'video_gen', icon: '影', label: '视频生成', group: 'gen', market: 'Wan 2.2 / CogVideoX（自托管）；联网 Sora / 可灵' },
  { id: 'asr', icon: '听', label: '语音识别（音转文）', group: 'gen', market: 'Whisper-v3 / Paraformer（自托管）；联网 Qwen3-ASR' },
  { id: 'tts', icon: '声', label: '语音合成（文转音）', group: 'gen', market: 'CosyVoice 2 / F5-TTS（自托管）；联网 Qwen-TTS' },
  // 知识检索流水线（系统按流程调用；业务用户无需理解，不出现在用户选择器）
  { id: 'embedding', icon: '量', label: '向量化（建库/检索）', group: 'pipe', market: 'BGE-M3 / Qwen3-Embedding / Jina v4；联网 text-embedding-3——不确定就选 BGE-M3' },
  { id: 'rerank', icon: '排', label: '重排（检索精排）', group: 'pipe', market: 'BGE-Reranker-v2-m3 / Qwen3-Reranker；联网 Cohere Rerank 4' },
  { id: 'parser', icon: '切', label: '文档解析/切片（PDF→文本）', group: 'pipe', market: 'MinerU / olmOCR / Qwen3-VL 文档版面解析；也可用规则切片（不配模型）' }
]
const TYPE_GROUPS = [
  { id: 'gen', label: '生成能力（用户可选）' },
  { id: 'pipe', label: '知识检索流水线（系统调用，用户无需选择）' }
]
const TIER_LABEL = { standard: '标准', strong: '强', flagship: '旗舰' }   // D96 能力档徽标（仅已标注时显示）
const isExternalUrl = computed(() => {
  const u = (mdl.value.base_url || '').trim()
  return !!u && !u.includes('127.0.0.1') && !u.includes('localhost')
    && !/^http:\/\/10\./.test(u) && !/^http:\/\/192\.168\./.test(u)
})
const mdl = ref({ name: '', type: 'chat', enabled: true, is_default: false, note: '', allowed_users: [],
                  base_url: '', api_key_env: '', context_len: 0, max_tokens: 0, fallback: '', tier: '' })
const userOptions = ref([]), keyStatus = ref({})
const offlineMode = ref(false), wmOn = ref(true)   // D39：离线基线阻断状态 / 全局水印开关
const mdlTesting = ref(false), testMsg = ref(''), testOk = ref(false), testWarn = ref(false)

async function testModelConn() {
  mdlTesting.value = true; testMsg.value = ''
  try {
    const r = await api('/api/llm/test_model', { method: 'POST', body: {
      base_url: mdl.value.base_url || '', api_key_env: mdl.value.api_key_env || '',
      model: mdl.value.name || '', type: mdl.value.type || 'chat' } })
    // D69 三态：只有真实调用 2xx 才绿；401=密钥无效=红；无法自动验证=橙（不得显示"正常"）
    testOk.value = !!r.ok
    testWarn.value = !r.ok && r.level === 'warn'
    testMsg.value = r.ok
      ? `可用（${r.msg}${r.ms != null ? ' · ' + r.ms + 'ms' : ''}）`
      : (r.level === 'warn' ? `未能验证：${r.msg}` : `不可用：${r.msg}`)
  } catch (e) { testOk.value = false; testWarn.value = false; testMsg.value = '测试失败：' + String(e.message || e) }
  finally { mdlTesting.value = false }
}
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
    // D116：/api/license 拉取停用（坐席授权 UI 已整体下线；后端接口保留沉睡）
  } catch (e) { /* */ }
}

/** D110 开箱引导（D115 起两步）：数据全部来自本页既有 sys 接口（不加新依赖）；
 *  推理=统一端点或任一启用模型的专属端点；建库=平台文档总数>0。
 *  D116：坐席授权从用户面整体下线（检查步+面板+上传弹窗），交付客户时恢复。 */
const stepModel = computed(() => !!llm.value.base_url ||
  models.value.some(m => m.type === 'chat' && m.enabled && (m.base_url || '').trim()))
const stepKb = computed(() => (st.value?.counts?.documents || 0) > 0)
const setupDoneCount = computed(() => [stepModel.value, stepKb.value].filter(Boolean).length)
const setupAllDone = computed(() => setupDoneCount.value === 2)
function goKb() { router.push('/kb') }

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
    ElMessage.success(`已备份：${r.file}`)
    await loadOps()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { backing.value = false }
}

async function doRestore(row) {
  if (!(await confirmDanger(`用备份「${row.file}」恢复数据库？恢复副本将暂存，重启服务后生效（当前数据会被覆盖）。`, '恢复确认', '恢复'))) return
  restoring.value = true
  try {
    const r = await api('/api/sys/restore', { method: 'POST', body: { file: row.file } })
    ElMessage.success(r.msg)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { restoring.value = false }
}

async function doPublish() {
  const f = form.value
  if (!f.name.trim() || f.prompt.trim().length < 10) return ElMessage.warning('名称必填，提示词至少 10 字')
  saving2.value = true
  try {
    await api('/api/agents', { method: 'POST', body: { kind: 'skill', name: f.name.trim(), desc: f.desc.trim(), prompt: f.prompt.trim(), as_global: true } })
    ElMessage.success(`「${f.name.trim()}」已上架，全员可用`)
    dlg.value = false
    form.value = { name: '', desc: '', prompt: '' }
    await loadSkills()
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving2.value = false }
}

async function shelve(g) {
  try {
    await api(`/api/agents/${g.id}/shelve`, { method: 'POST' })
    ElMessage.success(g.pub_status === 'published' ? '已下架' : '已重新上架')
    await loadSkills()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

onMounted(async () => {
  try {
    const c = await api('/api/llm/config')
    llm.value = c
    models.value = (c.models || []).map(m => ({
      allowed_users: [], base_url: '', api_key_env: '', fallback: '', tier: '', ...m,
      context_len: m.context_len || 0, max_tokens: m.max_tokens || 0
    }))
    userOptions.value = c.user_options || []
    keyStatus.value = c.key_status || {}
    offlineMode.value = !!c.offline           // D39：离线基线（外联端点已阻断）
    defaultModel.value = c.model || (models.value.find(m => m.is_default)?.name) || ''
  } catch (e) { /* 非 sys 忽略 */ }
  loadOps()                                    // D110：开箱引导需要 st（文档计数），进页即拉（ops 页签再点时幂等重拉）
  try {
    const me = await api('/api/me')           // D39：全局水印开关回显（只在切换时写）
    wmOn.value = me.wm !== false
  } catch (e) { /* */ }
})

/** D39 全局水印开关：涉密防截屏溯源；改动写审计、全员即时生效（下次 /api/me 后） */
async function setWm(on) {
  try { await api('/api/admin/wm', { method: 'POST', body: { on } }) }
  catch (e) { ElMessage.error(String(e.message || e)) }
}

/** 全量提交注册表（每个操作即时生效，DAP 式：点即保存） */
async function persistModels(okMsg) {
  const entries = models.value.map(m => ({
    name: (m.name || '').trim(), type: m.type, enabled: m.enabled,
    is_default: m.type === 'chat' && m.name === defaultModel.value,
    note: (m.note || '').trim(),
    allowed_users: m.allowed_users || [],
    base_url: (m.base_url || '').trim(), api_key_env: (m.api_key_env || '').trim(),
    context_len: Number(m.context_len) || 0, max_tokens: Number(m.max_tokens) || 0,
    fallback: (m.fallback || '').trim(), tier: (m.tier || '').trim()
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
    if (okMsg) ElMessage.success(`${okMsg}`)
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
      // D96 顺手修：此前映射漏 fallback（与 tier）——「保存端点」会把全部备用模型/档位标注冲空
      models: models.value.map(m => ({ name: m.name, type: m.type, enabled: m.enabled,
                                       is_default: m.type === 'chat' && m.name === defaultModel.value,
                                       note: m.note || '', allowed_users: m.allowed_users || [],
                                       base_url: m.base_url || '', api_key_env: m.api_key_env || '',
                                       context_len: m.context_len || 0, max_tokens: m.max_tokens || 0,
                                       fallback: m.fallback || '', tier: m.tier || '' }))
    } })
    ElMessage.success('已保存，新对话生效')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { saving.value = false }
}

function openModelDlg(i) {
  mdlIdx.value = i ?? -1
  mdl.value = i >= 0
    ? { allowed_users: [], base_url: '', api_key_env: '', context_len: 0, max_tokens: 0, fallback: '', tier: '', ...models.value[i] }
    : { name: '', type: 'chat', enabled: true, is_default: false, note: '', allowed_users: [],
        base_url: '', api_key_env: '', context_len: 0, max_tokens: 0, fallback: '', tier: '' }
  testMsg.value = ''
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
  if (!(await confirmDanger(`删除模型「${m.name}」？使用它的库/助手会回退到系统默认。`, '删除确认', '删除'))) return
  delBusy.value = i
  try {
    models.value.splice(i, 1)
    await persistModels(`已删除 ${m.name}`)
  } finally { delBusy.value = -1 }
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
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; }
.card { border-left: 3px solid var(--hh-border); }
.card.ok { border-left-color: #30a46c; }
.card.warn { border-left-color: #d97706; }
/* D110 开箱引导卡 */
.setup { margin-bottom: 14px; border-left: 3px solid var(--hh-primary); }
.setup-hd { display: flex; align-items: baseline; gap: 10px; margin-bottom: 10px; }
.setup-hd h3 { font-size: 14px; font-weight: 600; }
.setup-hd .s { font-size: 11.5px; color: var(--hh-text3); }
.steps { display: grid; gap: 8px; }
.step { display: flex; align-items: center; gap: 12px; padding: 9px 12px; border: 1px solid var(--hh-border); border-radius: 8px; }
.step .n { width: 22px; height: 22px; border-radius: 999px; background: var(--hh-raised); color: var(--hh-text3);
  display: flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 600; flex: none; font-family: var(--hh-mono); }
.step.done { border-color: rgba(103, 194, 61, .45); background: rgba(103, 194, 61, .07); }
.step.done .n { background: var(--el-color-success, #67c23a); color: #fff; }
.step.done .hh-info b, .step.done .hh-info span { color: var(--hh-text3); }
.step .el-button { margin-left: auto; }
.lb { font-size: 12px; color: var(--hh-text2); }
.v { font-size: 16px; font-weight: 600; margin: 2px 0; }
.z { font-size: 11.5px; color: var(--hh-text3); word-break: break-all; }
.panel { margin-top: 14px; }
.panel:first-of-type { margin-top: 0; }
.panel h3 { font-size: 14px; font-weight: 600; margin-bottom: 10px; }
.phd { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; }
.phd h3 { margin-bottom: 0; }
.wmrow { margin-left: auto; display: flex; align-items: center; gap: 6px; }
.wmlb { font-size: 12px; color: var(--hh-text2); }
.phd .el-button { margin-left: auto; }
.llmform :deep(.el-form-item) { margin-bottom: 16px; }
.keyrow { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.btnrow { display: flex; gap: 8px; }
.mrow { display: flex; align-items: center; gap: 12px; padding: 10px 2px; border-bottom: 1px solid var(--hh-border); }
.mrow:last-of-type { border-bottom: 0; }
.mrow.off .hh-info b, .mrow.off .hh-info span { color: var(--hh-text3); }
.mlab { font-size: 11px; color: var(--hh-text2); flex: none; width: 52px; text-align: right; }
.mlab.off { color: var(--hh-text3); }
/* Cherry 式模型配置弹窗 */
.mdlform :deep(.el-form-item) { margin-bottom: 12px; }
.frow2 { display: grid; grid-template-columns: 1fr 1fr; gap: 0 14px; }
.sec { font-size: 12.5px; font-weight: 600; color: var(--hh-ink); margin: 10px 0 6px;
  padding-left: 8px; border-left: 3px solid var(--hh-primary); }
.quickrow { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 6px; }
.quickrow > span { font-size: 11px; color: var(--hh-text3); }
.keyenv { display: flex; align-items: center; gap: 7px; width: 100%; }
.keyenv .el-input { flex: 1; }
.dlgfoot { display: flex; align-items: center; gap: 10px; }
.testmsg { font-size: 12px; color: var(--el-color-danger, #d92d20); }
.testmsg.ok { color: var(--el-color-success, #12805c); }
.testmsg.warn { color: #b8860b; }   /* D69：无法自动验证的端点——橙，不冒充正常 */
.hh-hint.warn { color: #b54708; background: rgba(255, 200, 87, .12); border-radius: 7px; padding: 6px 10px; }
.mico.rerank { background: #7a5af8; }
.mico.vision, .mico.image_gen { background: #0ea5e9; }
.mico.video_gen { background: #d946ef; }
.mico.asr, .mico.tts { background: #12805c; }
.mico.parser { background: #b45309; }
.mico { width: 30px; height: 30px; border-radius: 8px; flex: none; display: flex; align-items: center; justify-content: center; font-size: 13px; font-weight: 600; }
.mico.chat { background: rgba(160, 42, 110, .09); color: var(--hh-primary); }
.mico.embedding { background: rgba(48, 115, 164, .10); color: #3073a4; }
.mdft { width: 76px; flex: none; text-align: center; }
.testbox { display: flex; align-items: center; gap: 10px; border-radius: 10px; padding: 10px 14px; font-size: 13px; }
.testbox.good { background: #ecfdf3; border: 1px solid #abefc6; color: #067647; }
.testbox.bad { background: #fef3f2; border: 1px solid #fecdca; color: #b42318; }
.tdot { width: 8px; height: 8px; border-radius: 999px; background: currentColor; }
.tmsg { color: var(--hh-text2); font-size: 12px; }
.tms { margin-left: auto; font-size: 12.5px; font-weight: 600; }
.skrow { display: flex; align-items: center; gap: 12px; padding: 10px 4px; border-bottom: 1px solid var(--hh-border); }
.skrow:last-of-type { border-bottom: 0; }
.btags { display: flex; gap: 6px; flex-wrap: wrap; }
</style>
