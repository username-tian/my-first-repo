<template>
  <div class="work" v-drop="{ exts: ATTACH_EXTS, onDrop: dropAttach }">
    <!-- 整页都是拖放区：文件拖进来即作为本任务附件 -->
    <!-- ================= 新任务页 ================= -->
    <section v-if="!started" class="home">
      <h1 class="greet">{{ greet }}，{{ user?.display_name || '欢迎' }}</h1>
      <div v-if="proEntries.length" class="hh-seg seg">
        <button type="button" :class="{ on: mode === 'office' }" @click="mode = 'office'"><el-icon :size="15"><Briefcase /></el-icon>日常办公</button>
        <button type="button" :class="{ on: mode === 'pro' }" @click="mode = 'pro'"><el-icon :size="15"><Grid /></el-icon>专业工作台</button>
      </div>
      <div class="entries">
        <template v-if="mode === 'office'">
          <!-- 场景入口来自真实数据（内置技能 + 我的专家）：点一下只把示例填进输入框，不直接发送 -->
          <button v-for="c in officeEntries" :key="c.key" type="button" class="hh-entry" :title="c.desc" @click="useEntry(c)">
            <el-icon :size="15"><component :is="c.icon" /></el-icon>{{ c.name }}
          </button>
          <router-link v-if="hasMenu('assistant')" class="hh-entry" to="/assistant?tab=expert" title="全部专家与技能">更多 ›</router-link>
        </template>
        <template v-else>
          <router-link v-for="p in proEntries" :key="p.key" class="hh-entry" :to="p.path" :title="p.d">
            <el-icon :size="15"><component :is="p.icon" /></el-icon>{{ p.t }}
          </router-link>
        </template>
      </div>
      <div class="hint" :class="{ show: hint }" aria-live="polite">{{ hint }}</div>
      <PromptBox ref="heroBox" v-model="q" variant="hero" :disabled="busy || ctxBusy" :busy="busy"
                 :kbs="kbOptions" :kb-sels="kbSels" :skills="skills" :skill-sel="skillSel" :assistant-name="assistantName"
                 :attach-names="attachNames" :models="models" :model-sel="modelSel" :fast-model="models[0] || ''"
                 :think-on="thinkOn" :models-live="modelsLive"
                 @send="send" @stop="stopGen" @attach="attachInput?.click()" @toggle-kb="toggleKb" @set-kbs="setKbs"
                 @pick-skill="v => skillSel = v" @clear-skill="skillSel = ''" @clear-assistant="clearAssistant"
                 @remove-attach="removeAttach" @pick-mode="pickMode" @pick-model="pickModel" />
      <div class="home-foot">回答仅供参考，请以正式文件为准</div>
    </section>

    <!-- ================= 任务页：对话区 + 产物区 ================= -->
    <section v-else class="task" :class="{ nopanel: !panelOpen }">
      <div class="conv">
        <div class="thead">
          <b :title="currentTitle">{{ currentTitle }}</b>
          <span v-if="assistantName" class="schip">{{ assistantName }}</span>
          <span class="sp" />
          <el-popover v-model:visible="moreOpen" placement="bottom-end" :width="216" trigger="click" popper-class="hh-navpop" :show-arrow="false">
            <template #reference>
              <button class="hh-iconbtn" type="button" title="更多"><el-icon><MoreFilled /></el-icon></button>
            </template>
            <div @click="moreOpen = false">
              <button class="np-i" type="button" @click="renameCurrent"><el-icon><EditPen /></el-icon>重命名</button>
              <button class="np-i" type="button" :disabled="!canCompress" :title="ctxTip" @click="compressCtx">
                <el-icon><Files /></el-icon>精简早期对话
              </button>
              <button class="np-i" type="button" @click="newChat"><el-icon><Plus /></el-icon>新建任务</button>
            </div>
          </el-popover>
          <button class="hh-iconbtn" :class="{ on: panelOpen }" type="button" title="产物区" @click="panelOpen = !panelOpen">
            <el-icon><Expand /></el-icon>
          </button>
        </div>

        <div class="log" ref="logEl" @click="onLogClick">
          <!-- 精简分界卡（D127）：以上 N 条已压成摘要（原文可展开、可撤销） -->
          <div v-if="ctxUpto && oldCount" class="ctxcard">
            <div class="ctxline">
              <el-icon :size="13"><CopyDocument /></el-icon>
              <span>以上 {{ oldCount }} 条已精简为摘要（{{ ctxSummary.length }} 字）· 后续提问只带摘要与最近几轮</span>
              <button class="ctxop" type="button" @click="ctxOpen = !ctxOpen">{{ ctxOpen ? '收起摘要' : '查看摘要' }}</button>
              <button class="ctxop" type="button" @click="toggleCtxExpand">{{ ctxExpand ? '收起原文' : '展开原文' }}</button>
              <button class="ctxop" type="button" :disabled="ctxBusy" @click="restoreCtx">撤销</button>
            </div>
            <div v-if="ctxOpen" class="ctxsum">{{ ctxSummary }}</div>
          </div>

          <div v-for="(m, i) in shownMsgs" :key="m._k" class="msg" :class="[m.role, { editing: editing === m }]">
            <!-- 用户消息：右对齐浅底气泡；最后一条可编辑后重发（D68） -->
            <div v-if="m.role === 'user'" class="bubble">
              <!-- 这轮提问带的附件（可以有多份，D135）；旧消息只有 file 一个名字 -->
              <div v-for="(fn, k) in (m.files ?? (m.file ? [m.file] : []))" :key="k" class="ufile" :title="fn">
                <el-icon :size="12"><Paperclip /></el-icon>{{ fn }}</div>
              <div v-if="editing === m" class="ueditbox">
                <div class="uedittag">编辑问题 · 保存后将删除旧回答并重新生成</div>
                <el-input v-model="editDraft" type="textarea" :autosize="{ minRows: 1, maxRows: 6 }" />
                <div class="ueditops">
                  <el-button size="small" @click="editing = null">取消</el-button>
                  <el-button size="small" type="primary" :disabled="!editDraft.trim()" @click="saveEdit(m)">保存并发送</el-button>
                </div>
              </div>
              <div v-else class="uwrap">
                <span v-html="esc(m.text) || '…'" />
                <button v-if="m.id && isLastUser(i) && !busy" class="uedit" title="编辑后重新发送" @click="startEdit(m)">编辑</button>
              </div>
            </div>

            <!-- 助手消息：头像 + 状态行 + 过程 + 正文 + 产物 + 操作行 -->
            <template v-else>
              <div class="aav">瀚</div>
              <div class="body">
                <!-- 状态行：生成中「正在处理 · N 秒」；完成后「已完成 · N 秒 · K 步」（有步骤才可展开） -->
                <div v-if="m._err || isLive(m, i) || m.tools?.length || (m._ms || 0) >= 5000" class="stat">
                  <template v-if="m._err"><i class="dot bad" />未完成</template>
                  <template v-else-if="isLive(m, i)"><i class="dot run" />正在处理 · {{ liveSecs(m) }} 秒</template>
                  <button v-else type="button" class="statbtn" :disabled="!m.tools?.length" @click="m._tsOpen = !m._tsOpen">
                    <i class="dot" />已完成<template v-if="m._ms"> · {{ secs(m._ms) }} 秒</template>
                    <template v-if="m.tools?.length">&nbsp;· {{ m.tools.length }} 步<el-icon class="car" :size="12" :class="{ open: m._tsOpen }"><CaretRight /></el-icon></template>
                  </button>
                </div>
                <div v-if="m.tools?.length && m._tsOpen" class="steps">
                  <div v-for="(t, j) in m.tools" :key="j"><i />{{ j + 1 }}. {{ t.label || t }}</div>
                </div>
                <div v-if="isLive(m, i) && (m.tool || (m.prog && !m.text && !m.think))" class="toolrun"><i class="dot run" />{{ m.tool || m.prog }}</div>

                <!-- 思考过程（推理模型）：生成中实时展开跟随，完成后自动收起、可手动开合（D49 三态） -->
                <div v-if="m.think" class="think"
                     :class="{ open: m._thinkOpen === true || (isLive(m, i) && m._thinkOpen !== false) }">
                  <button class="think-h" type="button" @click="toggleThink(m, i)">
                    <i class="tdot" />{{ isLive(m, i) ? '思考中 · 实时' : '思考过程' }}
                    <span class="tn">{{ isLive(m, i) ? m.think.length + ' 字' : (m._thinkOpen === true ? '收起' : '展开') }}</span>
                  </button>
                  <div v-if="m._thinkOpen === true || (isLive(m, i) && m._thinkOpen !== false)" class="think-b">{{ m.think.slice(-600) }}</div>
                </div>
                <div v-if="isLive(m, i) && !m.text && !m.think && !m.tool && !m.prog" class="waitdots"><span></span><span></span><span></span></div>

                <div class="md" :class="{ typing: isLive(m, i) }" v-html="md(m.text) || (isLive(m, i) ? '' : '…')"></div>

                <!-- 出错：独立提示 + 重试（此前把原始错误文字拼进回答正文） -->
                <div v-if="m._err" class="errbox" role="alert">
                  <el-icon :size="15"><WarningFilled /></el-icon><span>{{ m._err }}</span>
                  <button type="button" class="op" @click="retry(m)">重试</button>
                </div>

                <div v-for="(sv, ci) in m.charts" :key="ci" class="chartsvg" v-html="sv"></div>

                <!-- 引用出处 -->
                <div v-if="m.citations?.length || m.filtered_out" class="cites">
                  <div v-for="(c, j) in m.citations" :key="j" class="cite" :class="{ open: openCite === c.id }"
                       @click="openCite = openCite === c.id ? null : c.id">
                    <div class="cline">
                      <b>[{{ j + 1 }}]</b> {{ c.doc_title }} · 第{{ c.page_no }}段
                      <span class="exp">{{ openCite === c.id ? '收起' : '查看原文' }}</span>
                    </div>
                    <div v-if="openCite === c.id" class="raw">{{ c.content }}</div>
                  </div>
                  <div v-if="m.filtered_out" class="cite fgate">已滤除 {{ m.filtered_out }} 条与问题无关的内容</div>
                </div>

                <!-- 产物卡：点卡片在右侧产物区打开；右侧图标钮直接下载 -->
                <div v-if="m.artifact" class="artcard">
                  <button type="button" class="art" :title="canPreview(m.artifact) ? '预览' : '在产物区打开'" @click="openArt(m.artifact)">
                    <span class="fi" :class="fiKind(m.artifact.ext)"><el-icon :size="17"><component :is="fiIcon(m.artifact.ext)" /></el-icon></span>
                    <span class="ainfo"><b>{{ m.artifact.name }}.{{ m.artifact.ext || 'docx' }}</b><small>{{ fiLabel(m.artifact.ext) }}</small></span>
                  </button>
                  <button class="hh-iconbtn" type="button" title="下载" :disabled="dlBusy" @click="dlArt(m.artifact)">
                    <el-icon :class="{ 'is-loading': dlBusy }"><Download /></el-icon>
                  </button>
                </div>

                <!-- 操作行（图标）：复制 / 重新生成 / 导出 ▾ / 更多 ▾（版式、存为技能） -->
                <div class="ops">
                  <button class="hh-iconbtn" type="button" :title="copied === m ? '已复制' : '复制'" @click="copyMsg(m)">
                    <el-icon><Check v-if="copied === m" /><CopyDocument v-else /></el-icon>
                  </button>
                  <button v-if="i >= shownMsgs.length - 2" class="hh-iconbtn" type="button" title="重新生成" @click="regen">
                    <el-icon><Refresh /></el-icon>
                  </button>
                  <el-dropdown v-if="m.id" trigger="click" placement="bottom-end" @command="fmt => toDocMsg(m, fmt)">
                    <button class="hh-iconbtn" type="button" title="导出 Word / PDF / Excel / PPT" :disabled="m._doc">
                      <el-icon :class="{ 'is-loading': m._doc }"><Download /></el-icon>
                    </button>
                    <template #dropdown>
                      <el-dropdown-menu>
                        <el-dropdown-item command="docx">Word 文档</el-dropdown-item>
                        <el-dropdown-item command="pdf">PDF</el-dropdown-item>
                        <el-dropdown-item command="xlsx">Excel 表格</el-dropdown-item>
                        <el-dropdown-item v-if="caps.ppt" command="ppt">PPT 演示</el-dropdown-item>
                      </el-dropdown-menu>
                    </template>
                  </el-dropdown>
                  <el-popover v-model:visible="m._more" placement="bottom-end" :width="232" trigger="click" popper-class="hh-navpop" :show-arrow="false">
                    <template #reference>
                      <button class="hh-iconbtn" type="button" title="更多"><el-icon><MoreFilled /></el-icon></button>
                    </template>
                    <div class="np-h">导出版式</div>
                    <button v-for="s in stylePackOpts" :key="s.id || '_d'" type="button" class="np-i"
                            :class="{ on: (m._style || '') === s.id }" @click="m._style = s.id">
                      <el-icon><Check v-if="(m._style || '') === s.id" /><Document v-else /></el-icon>{{ s.name }}
                    </button>
                    <div class="np-div" />
                    <button class="np-i" type="button" @click="m._more = false; openSkillify(m)"><el-icon><MagicStick /></el-icon>存为技能</button>
                  </el-popover>
                </div>

                <!-- 追问建议：点一下直接提问 -->
                <div v-if="i === shownMsgs.length - 1 && m.suggest?.length" class="suggest">
                  <button v-for="(s, j) in m.suggest" :key="j" type="button" class="hh-entry" @click="q = s; send()">{{ s }}</button>
                </div>
              </div>
            </template>
          </div>
        </div>

        <div class="composer">
          <PromptBox ref="inlineBox" v-model="q" variant="inline" placeholder="继续补充或提修改意见，@ 选知识库，/ 调用技能"
                     :disabled="ctxBusy" :busy="busy"
                     :kbs="kbOptions" :kb-sels="kbSels" :skills="skills" :skill-sel="skillSel" :assistant-name="assistantName"
                     :attach-names="attachNames" :models="models" :model-sel="modelSel" :fast-model="models[0] || ''"
                     :think-on="thinkOn" :models-live="modelsLive"
                     @send="send" @stop="stopGen" @attach="attachInput?.click()" @toggle-kb="toggleKb" @set-kbs="setKbs"
                     @pick-skill="v => skillSel = v" @clear-skill="skillSel = ''" @clear-assistant="clearAssistant"
                     @remove-attach="clearAttach(false)" @pick-mode="pickMode" @pick-model="pickModel" />
        </div>
        <div class="note">回答仅供参考，请以正式文件为准</div>
      </div>

      <!-- 产物区：页签 + 内联预览（第一版支持 PDF；其余格式给下载） -->
      <aside v-if="panelOpen" class="res">
        <div class="rtabs">
          <button v-for="a in openArts" :key="a.id" type="button" class="rtab" :class="{ on: a.id === activeId }" :title="a.name" @click="activeId = a.id">
            <el-icon :size="15"><component :is="fiIcon(a.ext)" /></el-icon><span>{{ a.name }}</span>
            <i class="x" role="button" tabindex="0" aria-label="关闭" @click.stop="closeTab(a.id)" @keyup.enter.stop="closeTab(a.id)"><el-icon :size="11"><Close /></el-icon></i>
          </button>
          <el-popover v-model:visible="pickOpen" placement="bottom-start" :width="300" trigger="click" popper-class="hh-pbpop">
            <template #reference>
              <button class="hh-iconbtn" type="button" title="打开其它产物" :disabled="arts.length <= 1"><el-icon><Plus /></el-icon></button>
            </template>
            <div class="pop">
              <button v-for="a in arts" :key="a.id" type="button" class="pop-i" @click="openArt(a); pickOpen = false">
                <el-icon :size="14"><component :is="fiIcon(a.ext)" /></el-icon><span class="nm">{{ a.name }}.{{ a.ext || 'docx' }}</span>
              </button>
            </div>
          </el-popover>
          <span class="sp" />
          <button class="hh-iconbtn" type="button" title="下载" :disabled="!activeArt" @click="activeArt && dlArt(activeArt)"><el-icon><Download /></el-icon></button>
          <button class="hh-iconbtn" type="button" title="收起产物区" @click="panelOpen = false"><el-icon><Close /></el-icon></button>
        </div>
        <div class="rbody">
          <div v-if="!activeArt" class="rnone">
            <el-icon :size="36"><Document /></el-icon>
            <b>这次任务还没有产物</b>
            <span>让我把回答导出成 Word、PDF 或表格，文件会出现在这里。</span>
          </div>
          <iframe v-else-if="preview.kind === 'pdf'" :src="preview.url" class="pdf" title="产物预览"></iframe>
          <div v-else-if="preview.kind === 'loading'" class="rnone"><span>正在加载预览…</span></div>
          <div v-else class="rnone">
            <el-icon :size="36"><component :is="fiIcon(activeArt.ext)" /></el-icon>
            <b>{{ activeArt.name }}.{{ activeArt.ext || 'docx' }}</b>
            <span v-if="preview.err">{{ preview.err }}</span>
            <span v-else>这类文件暂不支持在线预览，下载后用相应软件打开。</span>
            <el-button type="primary" size="small" @click="dlArt(activeArt)">下载</el-button>
          </div>
        </div>
      </aside>
    </section>

    <!-- 附件上传（hero / 任务页共用入口；焦点归还逻辑在 onAttach） -->
    <input ref="attachInput" type="file" multiple :accept="acceptOf(ATTACH_EXTS)" hidden @change="onAttach" />

    <!-- 存为技能（D26）：把本条回答为止的对话总结成自建技能 -->
    <el-dialog v-model="skillDlg" title="存为技能" width="520">
      <el-input v-model="sk.name" placeholder="技能名（≤32 字）" maxlength="32" style="margin-bottom:10px" />
      <el-input v-model="sk.desc" placeholder="一句话描述（选填）" maxlength="120" style="margin-bottom:10px" />
      <el-input v-model="sk.prompt" type="textarea" :rows="7"
                :placeholder="sk.loading ? '正在总结本次对话的经验…' : '技能提示词（≥10 字）：做什么、怎么做、口径与注意事项'"
                :readonly="sk.loading" />
      <template #footer>
        <el-button @click="skillDlg = false">取消</el-button>
        <el-button type="primary" :loading="sk.saving" @click="saveSkill">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
/** 对话＝任务工作台（2026-11-24 改版，对标 WorkBuddy 类智能体工作台）：
 *  未开始＝「新任务页」（问候 + 日常办公/专业工作台 + 场景入口 + 大输入框），只有「描述任务」一步；
 *  开始后＝「任务页」（顶栏 / 状态行与过程 / 回答与产物卡 / 右侧产物区）。
 *  能力不变：SSE 流式问答、引用附出处、附件、导出 Word/PDF/Excel/PPT、存为技能、编辑重发（D68）、
 *  手动精简早期对话（D127）、草稿保留（D125）、流轮次号（D128）、读附件进度与图片预识别（D134）、
 *  一个任务带多份附件（D135）。
 *  会话列表已迁到应用侧栏（Layout.vue / store.convs），本页只管当前任务。 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Briefcase, Grid, MoreFilled, Expand, EditPen, Files, Plus, CaretRight, CopyDocument, Check, Close, Download,
         Refresh, WarningFilled, Document, Histogram, DataBoard, Picture, Tickets, MagicStick,
         Paperclip, Reading, Monitor, VideoCamera } from '@element-plus/icons-vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { api, chatStream, uploadFile, downloadArtifact, artifactBlob, toDoc, toPpt } from '../api'
import { ATTACH_EXTS, acceptOf, splitFiles, rejectText } from '../upload'
import store from '../store'
import { useCaps } from '../caps'
import { SCENES, SKILL_ICON, SKILL_EXAMPLE } from '../scenes'
import PromptBox from '../components/PromptBox.vue'

marked.setOptions({ breaks: true })

// —— caps 能力开关：D111 起 Chat 内面板/生成入口已下线（独立页面承接），
// 此处仅保留随流上送（后端消费 ctx/i2t/agent）与「导出 PPT」显隐（caps.ppt） ——
const { caps } = useCaps()

const q = ref(''), scene = ref('qa'), busy = ref(false), started = ref(false)
const msgs = ref([]), logEl = ref(), curId = ref(null)
const openCite = ref(null), copied = ref(null), aborter = ref(null)
const moreOpen = ref(false)
const user = computed(() => store.user)
const hasMenu = m => (user.value?.menus || []).includes(m)
/** 时段问候 + 姓名 */
const greet = computed(() => {
  const h = new Date().getHours()
  return h < 6 ? '夜深了' : h < 12 ? '上午好' : h < 18 ? '下午好' : '晚上好'
})

// ---------- 新任务页：模式切换 + 场景入口 ----------
const mode = ref('office'), hint = ref('')
let hintTimer = null, hintSkip = false   // hintSkip：入口预填示例触发 q 变化时，不清掉刚显示的提示
const PRO_ICONS = { bid: Tickets, research: Reading, codelab: Monitor, gent2i: Picture, genvid: VideoCamera }
const proEntries = computed(() => [
  { key: 'bid', t: '标书工作台', d: '招标与投标逐条比对，出偏离表和成稿' },
  { key: 'research', t: '科研工作台', d: '立项 / 结题审查、申报成册' },
  { key: 'codelab', t: '代码工坊', d: '写脚本、处理数据' },
  { key: 'gent2i', t: '文转图', d: '一句话生成配图' },
  { key: 'genvid', t: '视频制作', d: '一句话生成短视频' }
].filter(p => hasMenu(p.key)).map(p => ({ ...p, path: '/' + p.key, icon: PRO_ICONS[p.key] })))
/** 日常办公入口：内置技能在前，我的专家在后，最多 7 个（其余到「更多」） */
const officeEntries = computed(() => {
  const mine = customAssistants.value.slice(0, 2).map(a => ({ key: 'a' + a.id, type: 'assistant', value: 'agent:' + a.id,
    name: a.name, desc: a.desc || '我创建的专家', example: a.chips?.[0] || '' }))
  const sk = skills.value.filter(s => s.builtin).slice(0, 7 - mine.length).map(s => ({ key: 's' + s.key, type: 'skill', skill: s.key,
    name: s.name, desc: s.desc, example: SKILL_EXAMPLE[s.key] || s.desc, needKb: s.key === 'zdwenda' }))
  const out = [...sk, ...mine]
  const experts = Object.entries(SCENES).filter(([k]) => k.startsWith('expert_'))
    .map(([k, v]) => ({ key: 'a' + k, type: 'assistant', value: k, name: v.label, ...v }))
  for (const e of experts) if (out.length < 7) out.push(e)
  return out.map(c => ({ ...c, icon: c.icon || SKILL_ICON[c.skill] || MagicStick }))
})
/** 点入口：选好技能/专家（要依据的顺手带上知识库），把示例填进输入框——不直接发送 */
function useEntry(c) {
  if (c.type === 'skill') skillSel.value = c.skill
  else scene.value = c.value
  if (c.needKb && !kbSels.value.length) setKbs(kbOptions.value.map(k => k.id))
  hintSkip = true
  q.value = c.example || ''
  hint.value = '已帮你填好示例，可以修改；按回车或点发送才开始'
  clearTimeout(hintTimer)
  hintTimer = setTimeout(() => { hintTimer = null; hint.value = '' }, 8000)
  nextTick(() => { hintSkip = false; heroBox.value?.focus() })
}
watch(q, (v, old) => {   // 用户一动输入框，提示就让位
  if (hint.value && !hintSkip && v !== old) { clearTimeout(hintTimer); hintTimer = null; hint.value = '' }
})

// ---------- 上下文：知识库 / 技能 / 专家 / 附件 ----------
const kbSels = ref([]), skillSel = ref(''), skills = ref([]), kbOptions = ref([])
const customAssistants = ref([])
const attachFiles = ref([])          // 本任务挂载的附件（D135 可多份）：[{ id, name, size }]，id=0 表示还在上传
const attachNames = computed(() => attachFiles.value.map(f => f.name))
const attachInput = ref(null)
const heroBox = ref(null)
function toggleKb(id) {
  const i = kbSels.value.indexOf(id)
  if (i >= 0) kbSels.value.splice(i, 1)
  else kbSels.value.push(id)
}
function setKbs(ids) { kbSels.value = [...ids] }
function pickAssistant(v) { scene.value = v }
function clearAssistant() { scene.value = 'qa' }
const customAssistant = computed(() =>
  scene.value.startsWith('agent:')
    ? customAssistants.value.find(a => 'agent:' + a.id === scene.value)
    : null)
const assistantName = computed(() => scene.value.startsWith('expert_')
  ? SCENES[scene.value].label
  : customAssistant.value ? customAssistant.value.name : '')
const currentTitle = computed(() => store.convs.find(h => h.id === curId.value)?.title || '新任务')

/** 清空附件：不再随问提供（会话内其余轮次不受影响）。silent=切换任务/新建时的系统清空，不弹提示 */
function clearAttach(silent = false) {
  const had = attachFiles.value.length
  attachFiles.value = []
  if (had && !silent) ElMessage.info('已移除附件')
}
/** 移除其中一份（输入框上方附件标签的 ✕，D135） */
function removeAttach(i) {
  const f = attachFiles.value[i]
  if (!f) return
  attachFiles.value.splice(i, 1)
  ElMessage.info(`已移除附件《${f.name}》`)
}

// ---------- 模型：自动（快速档）/ 深度思考 / 高级指定 ----------
const models = ref([]), modelSel = ref(''), modelsLive = ref(false)
// 深度思考默认关（D125：问 1+1 直出，要深答再开）
const thinkOn = ref(localStorage.getItem('hh_think') === '1')
/** 手选记忆（D125）：切过就记住，下次进对话页直接用 */
watch(modelSel, v => { if (v && modelsLive.value) localStorage.setItem('hh_model', v) })
function pickMode(mo) {
  const ms = models.value, on = mo === 'deep'
  thinkOn.value = on
  localStorage.setItem('hh_think', on ? '1' : '0')
  // 深度思考联动模型：开→快速档升深度档，关→深度档回快速档；只动「联动位」，手选的其它模型不打扰
  if (on && modelSel.value === ms[0] && ms[1]) modelSel.value = ms[1]
  else if (!on && modelSel.value === ms[1] && ms[0]) modelSel.value = ms[0]
}
function pickModel(m) { modelSel.value = m }

/** 草稿跨页保留（D125）：未发送的输入/附件/上下文选择存 sessionStorage，回来原样找回 */
const DRAFT_KEY = 'hh_chat_draft'
function saveDraft() {
  if (started.value || busy.value) return
  try {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({
      q: q.value, attachFiles: attachFiles.value.filter(f => f.id).map(f => ({ id: f.id, name: f.name })),
      kbSels: kbSels.value, skillSel: skillSel.value, scene: scene.value
    }))
  } catch (e) { /* 配额满等异常不挡对话 */ }
}
watch([q, attachFiles, kbSels, skillSel, scene], saveDraft, { deep: true })
function restoreDraft() {
  try {
    const d = JSON.parse(sessionStorage.getItem(DRAFT_KEY) || 'null')
    if (!d || started.value) return
    if (d.q) q.value = d.q
    if (Array.isArray(d.attachFiles)) attachFiles.value = d.attachFiles.filter(f => f && f.id).map(f => ({ id: f.id, name: f.name || '' }))
    else if (d.attachId) attachFiles.value = [{ id: d.attachId, name: d.attachName || '' }]     // 改版前存的草稿
    if (Array.isArray(d.kbSels) && d.kbSels.length) kbSels.value = d.kbSels
    if (d.skillSel) skillSel.value = d.skillSel
    if (d.scene) scene.value = d.scene
  } catch (e) { /* 坏数据忽略 */ }
}
function clearDraft() { try { sessionStorage.removeItem(DRAFT_KEY) } catch (e) { /* */ } }

function esc(s) {
  return (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/\n/g, '<br>')
}
/** Markdown 渲染：先转义再 marked，最后 DOMPurify 消毒；代码块包语言标签+复制按钮（D68） */
function md(s) {
  const safe = esc(s || '').replace(/<br>/g, '\n')
  let html = DOMPurify.sanitize(marked.parse(safe))
  html = html.replace(/<pre><code( class="language-([\w+#.-]+)")?>/g,
    (_m, _c, lang) => `<div class="codeblock"><div class="cb-hd"><span>${lang || '代码'}</span><button type="button" class="cb-copy">复制</button></div><pre><code>`)
  return html.replace(/<\/code><\/pre>/g, '</code></pre></div>')
}

/** 错误文案：把浏览器底层网络错误换成用户看得懂的话 */
function errText(e) {
  const m = String(e?.message || e || '')
  if (/failed to fetch|networkerror|load failed|network request failed/i.test(m)) return '网络连接中断，请稍后重试'
  return m || '出了点问题，请重试'
}

async function loadSelectors() {
  try { skills.value = await api('/api/skills', { silent: true }) } catch (e) { /* */ }
  try { customAssistants.value = await api('/api/agents?kind=assistant', { silent: true }) } catch (e) { /* */ }
  try {
    const kbs = await api('/api/kb/spaces', { silent: true })
    kbOptions.value = kbs.map(k => ({
      id: k.id, name: k.name,
      tag: k.mine ? '我的' : k.shared_to_me ? '共享' : (k.scope === 'global' ? '公开' : k.scope === 'dept' ? '部门' : '组织')
    }))
  } catch (e) { /* */ }
  try {
    const m = await api('/api/llm/models', { silent: true })
    models.value = m.models
    // 默认＝注册表第一项（快速档）；用户上次手选优先（hh_model 记忆）
    const saved = localStorage.getItem('hh_model')
    modelSel.value = (saved && m.models.includes(saved)) ? saved : (m.models[0] || m.default)
    modelsLive.value = !!m.live
  } catch (e) { /* */ }
}

// ---------- 编辑重发（D68）----------
const editing = ref(null), editDraft = ref('')
function isLastUser(i) {
  return shownMsgs.value.map(m => m.role).lastIndexOf('user') === i
}
function startEdit(m) {
  editing.value = m
  editDraft.value = m.text || ''
}
async function saveEdit(m) {
  const t = editDraft.value.trim()
  editing.value = null
  if (!t || t === m.text || busy.value) return
  const idx = msgs.value.indexOf(m)
  msgs.value.splice(idx + 1)        // 其后旧回答本地移除（服务端 regen 同步删除）
  m.text = t
  await stream(t, { regen: true, regenQuery: t })
}

/** 代码块复制（事件委托：点击时取 code.textContent，代码不进 HTML 属性） */
async function onLogClick(e) {
  const btn = e.target.closest('.cb-copy')
  if (!btn) return
  const code = btn.closest('.codeblock')?.querySelector('pre code')?.textContent || ''
  try {
    await navigator.clipboard.writeText(code)
    btn.textContent = '已复制 ✓'
    setTimeout(() => { btn.textContent = '复制' }, 1500)
  } catch (err) { /* 剪贴板不可用（非安全上下文）时静默 */ }
}

/** 思考面板开合（D49 三态）：按当前可见开合状态取反 */
function toggleThink(m, i) {
  const open = m._thinkOpen === true || (isLive(m, i) && m._thinkOpen !== false)
  m._thinkOpen = !open
}

// ---------- 手动精简早期对话（D127）----------
const ctxUpto = ref(0), ctxSummary = ref(''), ctxOpen = ref(false), ctxExpand = ref(false), ctxBusy = ref(false)
const oldCount = computed(() => ctxUpto.value
  ? msgs.value.filter(m => m.id && m.id <= ctxUpto.value).length : 0)
/** 消息区渲染源：已精简的早期消息默认折叠（分界卡可展开/撤销）；流式新消息无 id 恒算近期 */
const shownMsgs = computed(() => ctxUpto.value && !ctxExpand.value
  ? msgs.value.filter(m => !(m.id && m.id <= ctxUpto.value)) : msgs.value)
/** 仍会随提问送模型的正文字数（摘要 + 未精简消息） */
const liveChars = computed(() => ctxSummary.value.length + msgs.value.reduce(
  (n, m) => n + ((m.id && m.id <= ctxUpto.value) ? 0 : (m.text || '').length), 0))
const ctxHeavy = computed(() => liveChars.value > 5000)   // 本地档 ~70 字/s：5000 字≈70s/轮
const canCompress = computed(() => !!curId.value && !busy.value && !ctxBusy.value && msgs.value.length >= 6)
const ctxTip = computed(() => ctxUpto.value
  ? `已把较早的 ${oldCount.value} 条精简成摘要；未精简部分约 ${liveChars.value - ctxSummary.value.length} 字${ctxHeavy.value ? '，偏长，建议再精简' : ''}。原文保留，可撤销。`
  : `把较早的对话压成要点摘要，之后提问只带摘要和最近几轮，更快、更省额度。原文保留，可撤销。当前 ${msgs.value.length} 条消息 / 约 ${liveChars.value} 字${ctxHeavy.value ? '——偏长，建议精简' : ''}`)
async function compressCtx() {
  if (!canCompress.value) return
  try {
    await ElMessageBox.confirm(
      `将把较早的对话压成要点摘要（保留最近 4 条原文）：之后提问只带摘要与最近几轮，更快、更省额度。原文保留，可随时撤销。约需 1 分钟，期间不能发送新消息。`,
      '精简早期对话', { confirmButtonText: '精简', cancelButtonText: '取消' })
  } catch (e) { return }   // 用户取消：无事
  ctxBusy.value = true
  try {
    const r = await api(`/api/chat/convs/${curId.value}/ctx/compress`, {
      method: 'POST', timeoutMs: 600_000,
      body: { model: modelsLive.value ? (modelSel.value || '') : '' } })
    ctxUpto.value = r.upto
    ctxSummary.value = r.summary
    ctxOpen.value = ctxExpand.value = false
    await nextTick()
    logEl.value?.scrollTo({ top: 1e9 })
    ElMessage.success(`已把 ${r.compressed_msgs} 条（${r.chars} 字）精简成摘要（${r.summary_chars} 字），原文保留、可撤销`)
  } catch (e) {
    const msg = String(e.message || e)
    if (/不足|暂不执行/.test(msg)) ElMessage.warning(msg)
    else ElMessage.error(`未精简：${msg}`)
  } finally { ctxBusy.value = false }
}
/** 撤销：清掉落库摘要与截止位，全部原文恢复参与对话 */
async function restoreCtx() {
  if (!curId.value) return
  ctxBusy.value = true
  try {
    await api(`/api/chat/convs/${curId.value}/ctx`, { method: 'DELETE' })
    ctxUpto.value = 0; ctxSummary.value = ''
    await nextTick()
    logEl.value?.scrollTo({ top: 1e9 })
    ElMessage.success('已撤销：全部原文重新参与对话')
  } catch (e) {
    ElMessage.error(`撤销失败：${e.message || e}`)
  } finally { ctxBusy.value = false }
}
async function toggleCtxExpand() {
  ctxExpand.value = !ctxExpand.value
  await nextTick()
  logEl.value?.scrollTo({ top: ctxExpand.value ? 0 : 1e9 })
}
function renameCurrent() {
  const c = store.convs.find(h => h.id === curId.value)
  if (c) store.renameConv(c)
}

// ---------- 产物区 ----------
const panelOpen = ref(false), openIds = ref([]), activeId = ref(null), pickOpen = ref(false)
const preview = reactive({ kind: 'none', url: '', err: '' })
/** 本次任务的全部产物（按消息顺序去重） */
const arts = computed(() => {
  const seen = new Set(), out = []
  for (const m of msgs.value) {
    const a = m.artifact
    if (a && a.id && !seen.has(a.id)) { seen.add(a.id); out.push(a) }
  }
  return out
})
const openArts = computed(() => openIds.value.map(id => arts.value.find(a => a.id === id)).filter(Boolean))
const activeArt = computed(() => arts.value.find(a => a.id === activeId.value) || null)
/** 第一版只内联预览 PDF（浏览器自带阅读器）；其余格式给下载 */
const canPreview = a => (a?.ext || '').toLowerCase() === 'pdf'
const FI = { docx: Document, pdf: Document, xlsx: Histogram, csv: Histogram, pptx: DataBoard, default: Files }
const fiIcon = ext => FI[(ext || 'docx').toLowerCase()] || FI.default
const fiKind = ext => 'k-' + ({ docx: 'w', doc: 'w', pdf: 'p', xlsx: 's', csv: 's', pptx: 't' }[(ext || '').toLowerCase()] || 'o')
const fiLabel = ext => ({ docx: 'Word 文档', pdf: 'PDF', xlsx: 'Excel 表格', csv: 'CSV 表格', pptx: 'PPT 演示' }[(ext || '').toLowerCase()] || (ext || '文件'))
function openArt(a) {
  if (!openIds.value.includes(a.id)) openIds.value.push(a.id)
  activeId.value = a.id
  panelOpen.value = true
}
function closeTab(id) {
  openIds.value = openIds.value.filter(x => x !== id)
  if (activeId.value === id) activeId.value = openIds.value[openIds.value.length - 1] || null
}
function dropPreview() {
  if (preview.url) { URL.revokeObjectURL(preview.url); preview.url = '' }
}
/** 取产物字节做预览：生成中的任务按 artifactBlob 的节奏重试 */
async function loadPreview() {
  dropPreview()
  const a = activeArt.value
  preview.err = ''
  if (!a || !canPreview(a)) { preview.kind = 'none'; return }
  preview.kind = 'loading'
  try {
    preview.url = URL.createObjectURL(await artifactBlob(a.id))
    preview.kind = 'pdf'
  } catch (e) {
    preview.err = errText(e)
    preview.kind = 'none'
  }
}
watch(activeId, loadPreview)
watch(panelOpen, v => { if (!v) dropPreview() })
onBeforeUnmount(dropPreview)
const dlBusy = ref(false)   // 同一时刻只下载一个产物（按钮转圈 + 禁用，防连点）
async function dlArt(a) {
  if (!a || dlBusy.value) return
  dlBusy.value = true
  try {
    // 文件名带时刻后缀（D84）：多次导出/同名产物在下载目录可区分
    const ts = new Date().toTimeString().slice(0, 8).replace(/:/g, '')
    await downloadArtifact(a.id, `${a.name}-${ts}.${a.ext || 'docx'}`)
    ElMessage.success('已开始下载')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { dlBusy.value = false }
}

// ---------- 打开 / 新建任务 ----------
let msgSeq = 0   // 消息稳定 key：折叠/展开已精简消息时列表头部长度会变，index key 会整列重渲染
const NEW_MSG = () => ({ _style: '', _more: false, _tsOpen: false, _thinkOpen: null })
async function openConv(id) {
  if (busy.value) {
    ElMessage.warning('正在生成，先点停止再切换任务')
    // 侧栏已经把地址改成了目标任务：把地址拨回当前任务，否则之后再点同一个任务不触发
    // 路由变化（表现为「点了没反应」）
    if (Number(route.query.conv) === id) router.replace({ path: '/chat', query: curId.value ? { conv: curId.value } : {} })
    return
  }
  let d
  try {
    d = await api('/api/chat/history/' + id)
  } catch (e) {
    // 侧栏直达的任务已被删除/无权：给出明确提示，不变成未处理 rejection 干等
    return ElMessage.error('打不开这个任务：它可能已被删除，或不在你的名下')
  }
  curId.value = id
  started.value = true
  ctxUpto.value = d.ctx?.upto || 0       // 精简状态恢复：分界卡位置 + 摘要预览（折叠态）
  ctxSummary.value = d.ctx?.summary || ''
  ctxOpen.value = ctxExpand.value = false
  // 切换任务＝干净的上下文：附件、技能、专家、知识范围都不从别处带入
  // （否则在首页选的东西会悄悄影响这个旧任务的下一轮提问）
  clearAttach(true)
  skillSel.value = ''; kbSels.value = []; scene.value = 'qa'
  msgs.value = d.messages.map(m => ({
    id: m.id, role: m.role, text: m.content, _k: ++msgSeq, ...NEW_MSG(),
    // 工具步骤留档：历史任务里也能回溯当时做了什么
    tools: (m.meta?.tools || []).map(x => ({ label: x })), tool: '',
    // 引用出处与追问建议持久化：历史重载恢复引用卡
    citations: (m.meta?.hits?.length ? m.meta.hits : null),
    // 这轮提问带的附件名（可以有多份，D135）；旧消息只有 meta.file 一个
    files: m.meta?.files || (m.meta?.file ? [m.meta.file] : []),
    filtered_out: m.meta?.filtered_out || 0,
    suggest: m.meta?.suggest || [],
    artifact: m.meta?.artifact_job_id
      ? { id: m.meta.artifact_job_id, name: m.meta.artifact_name || '产物', ext: m.meta.artifact_ext || 'docx' } : null,
    charts: m.meta?.charts || []
  }))
  // 这个任务已有的产物：备好页签（面板开着就直接看到最近一个）；没有产物则把面板收起
  const list = arts.value
  if (list.length) { const last = list[list.length - 1]; openIds.value = [last.id]; activeId.value = last.id }
  else { openIds.value = []; activeId.value = null; panelOpen.value = false }
  await nextTick()
  logEl.value?.scrollTo({ top: 1e9 })
}
function newChat() {
  if (busy.value) return ElMessage.warning('正在生成，先点停止再新建任务')
  started.value = false; msgs.value = []; curId.value = null; q.value = ''; openCite.value = null
  editing.value = null
  ctxUpto.value = 0; ctxSummary.value = ''    // 精简状态随任务走，新任务清零
  openIds.value = []; activeId.value = null
  clearAttach(true)   // 新任务静默清空挂载附件（没附件就不提示）
  skillSel.value = ''; kbSels.value = []; scene.value = 'qa'   // 新任务＝干净的上下文（要依据的入口会自动再带上知识库）
}

// ---------- 附件 ----------
/** 加一批附件（点选可多选、拖放可多份，D135）：逐份上传，都留在本任务里，每轮随问提供（✕ 逐份移除）。
 *  此前一次只能带一份，传第二份会替换第一份——「按这两份文件出一份合同」做不到。
 *  格式清单见 upload.js（镜像后端）；后端上传即解析（先解析后定论），读不出内容时带回原因，这里当场告诉用户。
 *  同名同大小的不重复加；超上限、类型不合规的当场提示，不影响其余文件；上传失败的那份自动移除。 */
const MAX_ATTACH = 10                   // 与后端 chat.MAX_ATTACH 一致
const IMG_ATTACH = /\.(png|jpe?g|bmp|webp|gif|tiff?)$/i
async function attachMany(list) {
  const { ok, bad } = splitFiles(list, ATTACH_EXTS)
  if (bad.length) ElMessage.warning(rejectText(bad))
  const fresh = ok.filter(f => !attachFiles.value.some(x => x.name === f.name && x.size === f.size))
  const room = Math.max(MAX_ATTACH - attachFiles.value.length, 0)
  if (fresh.length > room) ElMessage.warning(`一个任务最多带 ${MAX_ATTACH} 份附件，多出的 ${fresh.length - room} 份没有添加`)
  const batch = fresh.slice(0, room)
  if (!batch.length) return
  for (const f of batch) attachFiles.value.push({ id: 0, name: f.name, size: f.size })      // 先占位
  const results = await Promise.all(batch.map(async f => {
    try {
      // warm：图片传完即后台预跑视觉理解（D134）——用户组织问题的时间里先把慢的那一路做掉
      return { f, r: await uploadFile(f, { warm: true }) }
    } catch (err) { return { f, err } }
  }))
  let added = 0
  for (const { f, r, err } of results) {
    const i = attachFiles.value.findIndex(x => x.id === 0 && x.name === f.name && x.size === f.size)
    if (err) {
      if (i >= 0) attachFiles.value.splice(i, 1)
      ElMessage.error(`《${f.name}》上传失败：${String(err.message || err)}`)
      continue
    }
    if (i >= 0) attachFiles.value.splice(i, 1, { id: r.id, name: r.filename, size: f.size })
    added++
    // 图片识别不出文字不拦：对话侧可能走视觉理解（caps.i2t）
    if (!r.text_chars && !IMG_ATTACH.test(r.filename)) {
      ElMessage.warning(`《${r.filename}》读不到内容：${r.reason || '没有文字层（可能是扫描件），请先做文字识别，或换文字版'}`)
    }
  }
  if (added) ElMessage.success(added === 1 ? '已添加附件，本任务每轮都会参考它' : `已添加 ${added} 份附件，本任务每轮都会参考它们`)
}
async function onAttach(e) {
  const fs = Array.from(e.target.files || [])
  e.target.value = ''                                  // 允许重选同名文件
  await attachMany(fs)
  await nextTick()
  // 焦点从隐藏的 file input 归还输入框——此前焦点滞留 file input，后续按键（含中文）全部丢失
  ;(started.value ? inlineBox : heroBox).value?.focus?.()
}
/** 整页拖放：白名单外的文件已由 v-drop 就近提示，这里收下合规的（可以多份） */
function dropAttach(files) { return attachMany(files) }
const inlineBox = ref(null)

// ---------- 发送与流式 ----------
async function send() {
  if (!q.value.trim() || busy.value) return
  if (attachFiles.value.some(f => !f.id)) return ElMessage.warning('附件还在上传，稍等一下再发送')
  let question = q.value.trim()
  // /技能名 直呼：前缀命中技能即挂上并剥掉，其余原样发送
  const slash = question.match(/^\/([^\s/]{1,32})\s*([\s\S]*)$/)
  if (slash) {
    const hit = skills.value.find(s => s.name === slash[1] || s.key === slash[1])
    if (hit) {
      skillSel.value = hit.key
      question = slash[2].trim() || `请按「${hit.name}」的要求处理`
    }
  }
  q.value = ''
  hint.value = ''
  started.value = true
  await nextTick()
  msgs.value.push({ role: 'user', text: question, files: [...attachNames.value], file: attachNames.value[0] || null, _k: ++msgSeq })
  await stream(question)
}

async function stream(question, opts = {}) {
  // 精简进行中不发新消息（摘要与对话抢同一个推理槽，只会互相拖慢）
  if (ctxBusy.value) return ElMessage.warning('正在精简早期对话，请等它完成后再发送')
  // reactive：SSE 回调持续写 a.text，必须是响应式代理才能驱动打字机渲染
  const a = reactive({ role: 'assistant', id: null, text: '', citations: null, filtered_out: 0, artifact: null,
    think: '', tool: '', prog: '', tools: [], suggest: [], charts: [], _err: '', _t0: Date.now(), _ms: 0, ...NEW_MSG(),
    answered: false, _k: ++msgSeq })
  msgs.value.push(a)
  busy.value = true
  aborter.value = new AbortController()
  startTick()
  // 回答落库后服务端先发 answered，界面随即解锁（操作行/输入框恢复）；产物直出与追问建议在流尾
  // 继续、晚到照常渲染。期间用户可能已开新一轮——轮次号只让「当前这轮流」收尾时复位 busy
  const mySeq = ++streamSeq
  const usedFiles = attachFiles.value.filter(f => f.id)   // 本任务挂载的附件（D135 可多份）
  try {
    await chatStream(question, ev => {
      if (ev.type === 'meta') {
        curId.value = ev.conv_id
        // 用户消息 id 回填（编辑按钮挂在最后一条用户消息上）
        const lu = [...msgs.value].reverse().find(x => x.role === 'user')
        if (lu && !lu.id && ev.user_msg_id) lu.id = ev.user_msg_id
      }
      else if (ev.type === 'citations') { a.citations = ev.records; a.filtered_out = ev.filtered_out }
      else if (ev.type === 'delta') { a.text += ev.text }
      else if (ev.type === 'tool') { a.tool = ev.label; a.tools.push({ label: ev.label }) }
      // progress = 读附件 / 识别图片文字的进度（D134）：只在不调模型的前置阶段出现，同时是流的心跳；
      // 正文或思考一开始就收起，不计入「步骤」
      else if (ev.type === 'progress') { a.prog = ev.text }
      else if (ev.type === 'suggest') { a.suggest = ev.items || [] }
      else if (ev.type === 'answered') {
        a.answered = true; a._ms = Date.now() - a._t0
        if (streamSeq === mySeq) { busy.value = false; stopTick() }
      }
      else if (ev.type === 'think') {
        a.think += ev.text
        // 思考框跟随滚动：贴底显示最新内容
        nextTick(() => { const el = document.querySelector('.think.open .think-b'); if (el) el.scrollTop = el.scrollHeight })
      }
      // ctxnote = 上下文提示（本轮因预算未带早期消息 / 长附件将切换备用模型），停留久一点
      else if (ev.type === 'ctxnote') ElMessage({ type: 'info', message: ev.text, duration: 9000, showClose: true })
      // ctx = 早期对话被自动整理成要点（D136）：分界卡即时出现；原文保持展开——用户正聊着，不把消息收起来
      else if (ev.type === 'ctx') { ctxUpto.value = ev.upto; ctxSummary.value = ev.summary || ''; ctxExpand.value = true }
      else if (ev.type === 'saved') a.id = ev.msg_id
      else if (ev.type === 'chart') (a.charts = a.charts || []).push(ev.svg)
      else if (ev.type === 'artifact') { a.artifact = { id: ev.job_id, name: ev.name, ext: ev.ext || 'docx' }; openArt(a.artifact) }
      // 自动吸底：本轮仍在生成、或视口本就贴底时才跟随——answered 之后晚到的追问建议/产物卡
      // 不把正在往上翻看的用户拽回底部
      nextTick(() => {
        const el = logEl.value
        if (el && (busy.value || el.scrollHeight - el.scrollTop - el.clientHeight < 160)) el.scrollTo({ top: 1e9 })
      })
    }, {
      convId: curId.value, signal: aborter.value.signal,
      // 知识范围语义：未选库 = 不检索（[]，直接回答）；选了 = 限定这些库。null（检索全部可见库）保留给 API 调用方
      kbIds: kbSels.value.length ? [...kbSels.value] : [],
      skill: skillSel.value || '', scene: scene.value,
      // 重新生成复用原提问：不携带当前挂起的附件，附件仍留给下一次新提问；
      // 编辑重发：regenQuery 替换最后一条提问内容（服务端删旧答案）
      // file_id 是旧字段：回退到旧后端时至少还带得上第一份；file_ids 是全部
      fileId: opts.regen ? null : (usedFiles[0]?.id ?? null),
      fileIds: opts.regen || !usedFiles.length ? null : usedFiles.map(f => f.id),
      model: modelsLive.value ? (modelSel.value || '') : '',
      docTitle: question.slice(0, 16),
      regen: !!opts.regen,
      regenQuery: opts.regenQuery || '',
      think: thinkOn.value,
      // 深度思考关＝不挂智能体工具（10 个工具 schema 占提示词 87%，冷预填 64s→2s 全在这）；
      // 开＝深度档全能力（工具+思考）。走 D82 现成 caps.agent 开关，think 本身只管思考段
      caps: { ...caps.value, agent: thinkOn.value }
    })
    store.loadConvs()
    clearDraft()   // 首问已落库成任务，草稿使命完成
    // 附件不再「一次性」：保持挂载直到用户点 ✕ 或开新任务——多轮追问同一文件（D41）
  } catch (e) {
    // answered 之后的流尾（产物/追问建议）出错不往已出完的回答上贴错误
    if (e.name !== 'AbortError') { if (!a.answered) a._err = errText(e) }
    else { store.loadConvs(); clearDraft() }   // 停止生成：任务与半截回答服务端已落库，侧栏及时可见
  } finally {
    if (streamSeq === mySeq) {
      if (!a._ms) a._ms = Date.now() - a._t0
      busy.value = false; aborter.value = null   // 只让当前轮流复位
      stopTick()
    }
  }
}
let streamSeq = 0   // 对话流轮次号（D128）
function stopGen() { aborter.value?.abort() }
/** 出错后重试：去掉出错的那条，按「重新生成」重来（服务端删旧答案） */
async function retry(m) {
  const lastUser = [...msgs.value].reverse().find(x => x.role === 'user')
  if (!lastUser || busy.value) return
  const i = msgs.value.indexOf(m)
  if (i >= 0) msgs.value.splice(i, 1)
  await stream(lastUser.text, { regen: true })
}

// ---------- 生成计时（状态行「正在处理 · N 秒」/「已完成 · N 秒」）----------
const now = ref(Date.now())
let ticker = null
function startTick() {
  if (!ticker) { now.value = Date.now(); ticker = setInterval(() => { now.value = Date.now() }, 1000) }
}
function stopTick() { if (ticker) { clearInterval(ticker); ticker = null } }
onBeforeUnmount(stopTick)
const isLive = (m, i) => busy.value && i === shownMsgs.value.length - 1
const liveSecs = m => Math.max(1, Math.round((now.value - (m._t0 || now.value)) / 1000))
const secs = ms => Math.max(1, Math.round(ms / 1000))

async function regen() {
  const lastUser = [...msgs.value].reverse().find(m => m.role === 'user')
  if (!lastUser || busy.value) return
  const lastIdx = msgs.value.map(m => m.role).lastIndexOf('assistant')
  if (lastIdx >= 0) msgs.value.splice(lastIdx, 1)
  // regen：后端复用最后一条提问并删除其后旧答案，不重复插入提问
  await stream(lastUser.text, { regen: true })
}

async function copyMsg(m) {
  try { await navigator.clipboard.writeText(m.text); copied.value = m; setTimeout(() => copied.value = null, 1500) } catch (e) { /* */ }
}

// ---------- 导出（Word / PDF / Excel / PPT）：生成后在产物区打开，不再自动下载 ----------
/** 样式包目录（/api/styles）：导出版式的数据源；拉不到时只有默认版式 */
const stylePacks = ref([])
const stylePackOpts = computed(() => [{ id: '', name: '默认版式' }, ...stylePacks.value.map(s => ({ id: s.id, name: s.name }))])
async function toDocMsg(m, fmt = 'docx') {
  if (!m.id) return ElMessage.warning('这条回答还在生成，稍后再导出')
  m._doc = true
  try {
    const r = fmt === 'ppt' ? await toPpt(m.id, m._style || '') : await toDoc(m.id, fmt, m._style || '')
    m.artifact = { id: r.id, name: r.name, ext: r.ext || fmt }
    openArt(m.artifact)
  } catch (err) { ElMessage.error(String(err.message || err)) } finally { m._doc = false }
}

// ---------- 存为技能（D26）：总结本次对话 → 自建技能 ----------
const skillDlg = ref(false)
const sk = reactive({ name: '', desc: '', prompt: '', loading: false, saving: false })
async function openSkillify(m) {
  const lastQ = [...msgs.value].reverse().find(x => x.role === 'user' && x.text)
  sk.name = (lastQ ? lastQ.text : '对话经验').slice(0, 16)
  sk.desc = '从对话总结的技能'
  sk.prompt = ''
  sk.loading = true; skillDlg.value = true
  try {
    const r = await api('/api/chat/skillify', { method: 'POST', body: { conv_id: curId.value, msg_id: m.id } })
    sk.prompt = r.draft || ''
  } catch (e) {
    ElMessage.error('总结失败，可以手动填写提示词')
  } finally { sk.loading = false }
}
async function saveSkill() {
  if (!sk.name.trim()) return ElMessage.warning('请填技能名')
  if (sk.prompt.trim().length < 10) return ElMessage.warning('提示词至少 10 字')
  sk.saving = true
  try {
    await api('/api/agents', { method: 'POST', body: { kind: 'skill', name: sk.name.trim(), desc: sk.desc.trim(), prompt: sk.prompt.trim() } })
    ElMessage.success('已存为技能，以后在输入框里打 / 就能调用')
    skillDlg.value = false
    skills.value = await api('/api/skills', { silent: true })
  } catch (e) {
    ElMessage.error((e && e.detail) || '保存失败')
  } finally { sk.saving = false }
}

// ---------- 路由联动（侧栏任务列表 / 新建任务 / 其它页面带参进入）----------
const route = useRoute()
const router = useRouter()
watch(curId, v => { store.convId = v })
watch(() => route.query.conv, v => {
  const id = Number(v)
  if (id > 0 && id !== curId.value) openConv(id)
  else if (!id && started.value && route.name === 'chat') newChat()
})
watch(() => store.newTick, () => { if (route.name === 'chat') newChat() })

onMounted(async () => {
  await store.loadConvs()
  await loadSelectors()
  try { stylePacks.value = (await api('/api/styles', { silent: true })).styles || [] } catch (e) { /* 空目录=默认版式 */ }
  const qk = Number(route.query.kb)
  if (qk > 0 && kbOptions.value.some(k => k.id === qk)) kbSels.value = [qk]
  const a = route.query.assistant
  if (a && (SCENES[a] || String(a).startsWith('agent:'))) scene.value = a
  if (SCENES[scene.value]?.needKb && !kbSels.value.length) setKbs(kbOptions.value.map(k => k.id))
  if (route.query.skill) skillSel.value = String(route.query.skill)
  // 侧栏 / 工作台直达：带 conv 打开该任务本身
  const cv = Number(route.query.conv)
  if (cv > 0) { await openConv(cv); return }
  // 知识库页「总结本库」等入口：带 kb+q 直达即问（只带 q 则仅预填，不自动发送）
  const rq = String(route.query.q || '')
  if (rq) { q.value = rq; if (qk > 0) send(); else nextTick(() => heroBox.value?.focus()) }
  // 草稿恢复：无直达参数时，把上次未发送的输入/附件/上下文原样找回来
  // （此前写的是 cv <= 0：没带 conv 参数时 Number(undefined) 是 NaN，条件恒假，恢复从未触发——D125 实际没生效）
  if (!(cv > 0) && !rq) restoreDraft()
})
</script>
<style scoped>
/* 容器查询锚点：产物区按对话区可用宽度决定「并排 / 压窄 / 浮层」三档 */
.work { height: 100%; container-type: inline-size; }

/* ---------- 新任务页 ---------- */
.home { height: 100%; overflow-y: auto; display: flex; flex-direction: column; align-items: center; padding: 9vh 24px 28px; }
.greet { font-family: var(--hh-serif); font-size: 32px; font-weight: 600; line-height: 1.3; letter-spacing: .04em; color: var(--hh-ink); }
.seg { margin-top: 18px; }
.entries { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; margin-top: 26px; max-width: 880px; min-height: 36px; }
.hint { height: 28px; margin-top: 10px; font-size: 12.5px; line-height: 28px; color: var(--hh-text3); opacity: 0;
  transition: opacity var(--hh-t) var(--hh-ease); }
.hint.show { opacity: 1; }
.home :deep(.pb) { width: 760px; max-width: 100%; }
.home-foot { margin-top: 10px; font-size: 12px; color: var(--hh-text3); }

/* ---------- 任务页 ---------- */
.task { height: 100%; display: grid; grid-template-columns: minmax(0, 1fr) minmax(380px, 44%); }
.task.nopanel { grid-template-columns: minmax(0, 1fr) 0; }
.conv { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.thead { flex: none; display: flex; align-items: center; gap: 4px; height: 58px; padding: 0 14px 0 26px; }
.thead b { margin-right: 4px; font-size: 15px; font-weight: 650; color: var(--hh-ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.thead .sp { flex: 1; }
.schip { flex: none; height: 22px; padding: 0 9px; border-radius: 999px; background: var(--hh-primary-tint);
  color: var(--hh-primary); font-size: 11px; font-weight: 600; line-height: 22px; }
.log { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 18px; padding: 6px 48px 12px; }

/* 精简分界卡（D127） */
.ctxcard { padding: 8px 12px; border: 1px dashed var(--hh-border-strong); border-radius: 10px; background: var(--hh-primary-tint); }
.ctxline { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; font-size: 11.5px; color: var(--hh-text2); }
.ctxline .el-icon { color: var(--hh-primary); }
.ctxop { padding: 0 2px; border: 0; background: none; color: var(--hh-primary); font-family: inherit; font-size: 11.5px; cursor: pointer; }
.ctxop:hover { text-decoration: underline; }
.ctxop:disabled { color: var(--hh-text3); cursor: not-allowed; }
.ctxsum { margin-top: 8px; padding-top: 8px; border-top: 1px dashed var(--hh-border-strong); font-size: 12px;
  color: var(--hh-text2); white-space: pre-wrap; }

/* 用户消息 */
.msg { display: flex; gap: 12px; }
.msg.user { justify-content: flex-end; }
.msg.user .bubble { max-width: 76%; padding: 10px 15px; border-radius: 16px 16px 4px 16px; background: var(--hh-raised); font-size: 14px; }
.ufile { display: inline-flex; align-items: center; gap: 4px; max-width: 240px; margin-bottom: 6px; padding: 2px 8px; border-radius: 6px;
  background: var(--hh-surface); font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.uwrap { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; }
.uedit { padding: 2px 8px; border: 0; border-radius: 5px; background: none; color: var(--hh-text3);
  font-family: inherit; font-size: 11px; cursor: pointer; }
.uedit:hover { background: var(--hh-hover); color: var(--hh-primary); }
.ueditbox { display: grid; gap: 8px; width: 100%; min-width: 320px; }
.uedittag { font-size: 11px; font-weight: 600; letter-spacing: .02em; color: var(--hh-primary); }
.ueditops { display: flex; justify-content: flex-end; gap: 8px; }

/* 助手消息 */
.aav { flex: none; width: 30px; height: 30px; margin-top: 2px; border-radius: 50%; background: var(--hh-primary); color: #fff;
  display: flex; align-items: center; justify-content: center; font-family: var(--hh-serif); font-size: 12px; font-weight: 600; }
.msg.assistant .body { flex: 1; min-width: 0; padding-top: 3px; }
/* 状态行 */
.stat { min-height: 22px; margin: -3px 0 6px; font-size: 12.5px; color: var(--hh-text2); }
.statbtn { display: inline-flex; align-items: center; gap: 6px; margin-left: -8px; padding: 2px 8px; border: 0; border-radius: 999px;
  background: none; color: inherit; font-family: inherit; font-size: 12.5px; cursor: pointer;
  transition: background-color var(--hh-t) var(--hh-ease), color var(--hh-t) var(--hh-ease); }
.statbtn:not(:disabled):hover { background: var(--hh-hover); color: var(--hh-ink); }
.statbtn:disabled { cursor: default; }
.statbtn .car { color: var(--hh-text3); transition: transform var(--hh-t) var(--hh-ease); }
.statbtn .car.open { transform: rotate(90deg); }
.dot { flex: none; width: 7px; height: 7px; border-radius: 50%; background: var(--el-color-success); }
.dot.run { background: var(--hh-primary); animation: wdot 1.2s ease-in-out infinite; }
.dot.bad { background: var(--el-color-danger); }
.steps { margin: 0 0 10px; padding: 6px 12px; border: 1px solid var(--hh-border); border-radius: 10px; background: var(--hh-surface); }
.steps div { display: flex; align-items: center; gap: 9px; padding: 3px 0; font-size: 12.5px; color: var(--hh-text2); }
.steps div + div { border-top: 1px dashed var(--hh-border); }
.steps div i { flex: none; width: 6px; height: 6px; border-radius: 50%; background: var(--el-color-success); }
.toolrun { display: inline-flex; align-items: center; gap: 7px; margin-bottom: 8px; padding: 4px 12px; border-radius: 999px;
  background: var(--hh-primary-tint); color: var(--hh-primary); font-size: 12px; }
/* 出错提示 */
.errbox { display: flex; align-items: center; gap: 8px; margin-top: 10px; padding: 8px 12px; border: 1px solid var(--el-color-danger-light-5);
  border-radius: 10px; background: var(--el-color-danger-light-9); color: var(--el-color-danger); font-size: 13px; }
.errbox span { flex: 1; min-width: 0; }
.op { flex: none; padding: 2px 10px; border: 1px solid currentColor; border-radius: 999px; background: none; color: inherit;
  font-family: inherit; font-size: 12px; cursor: pointer; }
.op:hover { background: var(--el-color-danger-light-7); }
/* 引用出处 */
.cites { display: grid; gap: 6px; margin-top: 12px; }
.cite { padding: 6px 10px; border: 1px solid var(--hh-border); border-left: 3px solid var(--hh-primary); border-radius: 8px;
  background: var(--hh-surface); font-size: 12px; cursor: pointer;
  transition: border-color var(--hh-t) var(--hh-ease); }
.cite:hover { border-color: var(--hh-primary); }
.cite.fgate { border-left-color: var(--hh-border-strong); color: var(--hh-text3); cursor: default; }
.cline { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.exp { margin-left: auto; color: var(--hh-primary); font-size: 11.5px; white-space: nowrap; }
.raw { margin-top: 8px; padding: 8px 10px; border-radius: 6px; background: var(--hh-bubble); font-size: 12px;
  color: var(--hh-text2); line-height: 1.7; white-space: pre-wrap; }
/* 产物卡 */
.artcard { display: flex; align-items: center; gap: 4px; margin-top: 12px; }
.art { display: flex; align-items: center; gap: 10px; max-width: 360px; padding: 8px 12px 8px 9px; border: 1px solid var(--hh-border);
  border-radius: 12px; background: var(--hh-surface); text-align: left; cursor: pointer;
  transition: border-color var(--hh-t) var(--hh-ease), box-shadow var(--hh-t) var(--hh-ease), transform var(--el-transition-duration-fast) var(--hh-ease); }
.art:hover { border-color: var(--hh-border-strong); box-shadow: var(--hh-shadow-md); transform: translateY(-1px); }
.fi { flex: none; width: 32px; height: 32px; border-radius: 8px; display: flex; align-items: center; justify-content: center; color: #fff; }
.fi.k-w { background: var(--hh-fdoc); } .fi.k-p { background: var(--hh-fpdf); } .fi.k-s { background: var(--hh-fsheet); }
.fi.k-t { background: var(--hh-fslide); } .fi.k-o { background: var(--hh-ffile); }
.ainfo { min-width: 0; }
.ainfo b { display: block; max-width: 240px; font-size: 13px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ainfo small { font-size: 11.5px; color: var(--hh-text3); }
/* 操作行 */
.ops { display: flex; align-items: center; gap: 2px; margin-top: 6px; margin-left: -6px; }
.suggest { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.suggest .hh-entry { font-size: 12.5px; }
/* 输入条 */
.composer { flex: none; padding: 4px 18px 0; }
.note { flex: none; padding: 7px 0 9px; text-align: center; font-size: 12px; color: var(--hh-text3); }

/* 产物区 */
.res { display: flex; flex-direction: column; min-width: 0; min-height: 0; border-left: 1px solid var(--hh-border);
  background: var(--hh-surface); overflow: hidden; }
.rtabs { flex: none; display: flex; align-items: center; gap: 4px; height: 58px; padding: 0 10px 0 12px; border-bottom: 1px solid var(--hh-border); }
.rtab { display: flex; align-items: center; gap: 7px; max-width: 230px; height: 34px; padding: 0 6px 0 10px; border: 0; border-radius: 10px;
  background: var(--hh-raised); color: var(--hh-text2); font-family: inherit; font-size: 13px; cursor: pointer;
  transition: background-color var(--hh-t) var(--hh-ease), color var(--hh-t) var(--hh-ease); }
.rtab:hover { color: var(--hh-ink); }
.rtab.on { background: var(--hh-primary-tint); color: var(--hh-primary); }
.rtab .el-icon { flex: none; }
.rtab span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rtab .x { display: inline-flex; align-items: center; justify-content: center; width: 18px; height: 18px; border-radius: 5px;
  font-style: normal; color: var(--hh-text3); cursor: pointer; }
.rtab .x:hover { background: var(--hh-hover); color: var(--hh-ink); }
.rtabs .sp { flex: 1; }
.rbody { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.pdf { flex: 1; width: 100%; border: 0; background: var(--hh-raised); }
.rnone { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px; padding: 24px;
  text-align: center; color: var(--hh-text3); font-size: 13px; }
.rnone b { font-size: 14px; font-weight: 600; color: var(--hh-ink); word-break: break-all; }
.rnone span { max-width: 280px; line-height: 1.7; }
.rnone .el-icon { opacity: .6; }
.rnone .el-button { margin-top: 6px; }
.np-div { height: 1px; margin: 6px 4px; background: var(--hh-border); }

/* Markdown */
.md { font-size: 14.5px; }
.md :deep(p) { margin: 0 0 8px; line-height: 1.8; }
.md :deep(p:last-child) { margin-bottom: 0; }
.md :deep(ol), .md :deep(ul) { margin: 4px 0 8px; padding-left: 20px; }
.md :deep(li) { margin: 3px 0; line-height: 1.75; }
.md :deep(strong) { color: var(--hh-text); }
.md :deep(h1), .md :deep(h2), .md :deep(h3), .md :deep(h4) { margin: 12px 0 6px; font-size: 15px; }
.md :deep(code) { padding: 1px 5px; border-radius: 4px; background: var(--hh-codebg); font-family: var(--hh-mono); font-size: 12.5px; }
.md :deep(pre) { margin: 8px 0; padding: 12px 14px; border-radius: 8px; background: #1e293b; color: #e2e8f0; overflow-x: auto; }
.md :deep(pre code) { padding: 0; background: transparent; color: inherit; font-size: 12.5px; line-height: 1.6; }
.md :deep(table) { width: 100%; margin: 8px 0; border-collapse: collapse; font-size: 12.5px; }
.md :deep(th), .md :deep(td) { padding: 6px 10px; border: 1px solid var(--hh-border); text-align: left; }
.md :deep(th) { background: var(--hh-thbg); font-weight: 600; }
.md :deep(blockquote) { margin: 8px 0; padding: 6px 12px; border-left: 3px solid var(--hh-primary); border-radius: 0 6px 6px 0;
  background: rgba(var(--hh-primary-rgb), .05); color: var(--hh-text2); }
.md :deep(.codeblock) { margin: 8px 0; border: 1px solid var(--hh-border); border-radius: 8px; overflow: hidden; }
.md :deep(.codeblock pre) { margin: 0; border-radius: 0; }
.md :deep(.cb-hd) { display: flex; align-items: center; justify-content: space-between; padding: 5px 12px;
  border-bottom: 1px solid rgba(255, 255, 255, .06); background: #243044; color: #9fb0c8; font-family: var(--hh-mono); font-size: 11px; }
.md :deep(.cb-copy) { padding: 2px 10px; border: 0; border-radius: 5px; background: rgba(255, 255, 255, .08); color: #cdd9e8;
  font-family: inherit; font-size: 11px; cursor: pointer; }
.md :deep(.cb-copy:hover) { background: rgba(255, 255, 255, .18); color: #fff; }
.md :deep(.chartsvg) { margin: 8px 0; }
.md.typing::after { content: "▍"; margin-left: 1px; color: var(--hh-primary); animation: blink 1s steps(1) infinite; }

/* 思考面板与等待动效 */
.think { margin: 0 0 8px; border-left: 3px solid var(--hh-border-strong); border-radius: 4px; background: var(--hh-primary-tint); }
.think-h { display: flex; align-items: center; gap: 7px; width: 100%; padding: 6px 10px; border: 0; background: none;
  color: var(--hh-text2); font-family: inherit; font-size: 12px; cursor: pointer; }
.think-h .tn { margin-left: auto; opacity: .75; }
.tdot { flex: none; width: 7px; height: 7px; border-radius: 50%; background: var(--hh-primary); }
.think.open .tdot { animation: wdot 1.2s ease-in-out infinite; }
.think-b { max-height: 132px; padding: 0 10px 8px; overflow-y: auto; font-size: 12px; line-height: 1.7; color: var(--hh-text2); white-space: pre-wrap; }
.waitdots { display: inline-flex; gap: 5px; padding: 6px 2px; }
.waitdots span { width: 7px; height: 7px; border-radius: 50%; background: var(--hh-primary); opacity: .3; animation: wdot 1.2s ease-in-out infinite; }
.waitdots span:nth-child(2) { animation-delay: .22s; }
.waitdots span:nth-child(3) { animation-delay: .36s; }
@keyframes wdot { 0%, 60%, 100% { transform: translateY(0); opacity: .3; } 30% { transform: translateY(-5px); opacity: .9; } }
@keyframes blink { 50% { opacity: 0; } }

/* ---------- 响应式（按对话区可用宽度）：并排 → 压窄 → 产物区浮层 ---------- */
@container (max-width: 980px) {
  .task { grid-template-columns: minmax(0, 1fr) minmax(320px, 46%); }
  .log { padding: 6px 28px 12px; }
}
@container (max-width: 780px) {
  .task { display: block; position: relative; }
  .conv { height: 100%; }   /* 脱离 grid 后不再自动撑满，显式给高度，否则输入条被内容顶出视口 */
  .res { position: absolute; top: 0; right: 0; bottom: 0; z-index: 5; width: min(520px, calc(100% - 56px));
    border-left: 1px solid var(--hh-border-strong); box-shadow: var(--hh-shadow-md); }
  .log { padding: 6px 18px 12px; }
  .greet { font-size: 26px; }
}
</style>
