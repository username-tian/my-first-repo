<template>
  <div class="work" v-drop="{ exts: ATTACH_EXTS, onDrop: dropAttach }">
    <div class="wgrid" :class="{ panel: panelOpen }">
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
                   :models-live="modelsLive" :wm-on="wmOn" :wm-optional="wmOptional" :sandbox="sandbox"
                   @send="send" @stop="stopGen" @attach="attachInput?.click()" @toggle-kb="toggleKb" @set-kbs="setKbs"
                   @pick-skill="v => skillSel = v" @clear-skill="skillSel = ''" @clear-assistant="clearAssistant"
                   @remove-attach="removeAttach" @open-attach="openAttach" @pick-mode="pickMode" @pick-model="pickModel" @toggle-wm="toggleWm" />
        <div class="home-foot">回答仅供参考，请以正式文件为准</div>
      </section>

      <!-- ================= 任务页：对话区 + 产物区 ================= -->
      <section v-else class="task">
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
                <!-- D153：这轮提问带了哪种技能 / 专家——回显在气泡上，看得出这一轮到底带没带 -->
                <div v-for="c in roleChips(m)" :key="c" class="ufile role" :title="c"><el-icon :size="12"><MagicStick /></el-icon>{{ c }}</div>
                <!-- 这轮提问带的附件（可以有多份，D135）；旧消息只有 file 一个名字 -->
                <!-- 带 id 的附件可点开预览 / 下载（D141）；旧消息回查不到 id 的只显示文件名 -->
                <div v-for="(fn, k) in (m.files ?? (m.file ? [m.file] : []))" :key="k" class="ufile"
                     :class="{ link: m.file_ids?.[k] }" :title="m.file_ids?.[k] ? '点开预览 / 下载' : fn"
                     :role="m.file_ids?.[k] ? 'button' : undefined" :tabindex="m.file_ids?.[k] ? 0 : undefined"
                     @click="openFile(m.file_ids?.[k], fn)" @keyup.enter="openFile(m.file_ids?.[k], fn)">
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
                  <!-- 状态行：生成中「正在处理 · N 秒」；完成后「已完成 · N 秒 · K 步」（有步骤才可展开）；被停止的也带秒数与悬停明细（D141） -->
                  <div v-if="m._err || m.status === 'cancelled' || isLive(m, i) || m.tools?.length || (m._ms || 0) >= 5000" class="stat" :title="m.status === 'cancelled' && m.stats ? statTip(m) : undefined">
                    <template v-if="m._err"><i class="dot bad" />未完成</template>
                    <template v-else-if="m.status === 'cancelled'"><i class="dot bad" />已停止 · 回答不完整<template v-if="m._ms"> · {{ secs(m._ms) }} 秒</template></template>
                    <template v-else-if="isLive(m, i)"><i class="dot run" />正在处理 · {{ liveSecs(m) }} 秒<template v-if="m.artifact && m.artifact.queue"> · 文件在沙箱排队（第 {{ m.artifact.queue }} 位）</template></template>
                    <button v-else type="button" class="statbtn" :disabled="!m.tools?.length && !m.stats" :title="statTip(m)" @click="m.tools?.length && (m._tsOpen = !m._tsOpen)">
                      <i class="dot" />已完成<template v-if="m._ms"> · {{ secs(m._ms) }} 秒</template>
                      <template v-if="m.tools?.length">&nbsp;· {{ m.tools.length }} 步<el-icon class="car" :size="12" :class="{ open: m._tsOpen }"><CaretRight /></el-icon></template>
                    </button>
                  </div>
                  <div v-if="m.tools?.length && m._tsOpen" class="steps">
                    <div v-for="(t, j) in m.tools" :key="j"><i />{{ j + 1 }}. {{ t.label || t }}</div>
                  </div>
                  <!-- 阶段行（D140 phase）：工具名 / 进度 / 正在停止 / 等待心跳，正文一开始就收起
                       （整理早期对话的进度走 prog，服务端只在一帧上标 compacting、随即被覆盖，不单列） -->
                  <div v-if="isLive(m, i) && (m.tool || m.phase === 'cancelling' || ((m.prog || m.wait) && !m.text && !m.think))" class="toolrun"><i class="dot run" />{{ m.phase === 'cancelling' ? '正在停止…' : (m.tool || m.prog || waitText(m.wait)) }}</div>

                  <!-- 思考过程（推理模型）：生成中实时展开跟随，完成后自动收起、可手动开合（D49 三态） -->
                  <div v-if="m.think" class="think"
                       :class="{ open: m._thinkOpen === true || (isLive(m, i) && m._thinkOpen !== false) }">
                    <button class="think-h" type="button" @click="toggleThink(m, i)">
                      <i class="tdot" />{{ isLive(m, i) ? '思考中 · 实时' : '思考过程' }}
                      <span class="tn">{{ isLive(m, i) ? m.think.length + ' 字' : (m._thinkOpen === true ? '收起' : '展开') }}</span>
                    </button>
                    <div v-if="m._thinkOpen === true || (isLive(m, i) && m._thinkOpen !== false)" class="think-b">{{ m.think.slice(-600) }}</div>
                  </div>
                  <div v-if="isLive(m, i) && !m.text && !m.think && !m.tool && !m.prog && !m.wait" class="waitdots"><span></span><span></span><span></span></div>

                  <div class="md" :class="{ typing: isLive(m, i) }" v-html="md(m.text) || (isLive(m, i) ? '' : '…')"></div>

                  <!-- 正文没写完（D137）：被单次输出上限截断——如实告知，并给「继续输出」 -->
                  <div v-if="m.trunc && !m._err" class="truncbox" role="status">
                    <el-icon :size="15"><WarningFilled /></el-icon><span>{{ typeof m.trunc === 'string' && m.trunc ? m.trunc : '回答达到单次输出上限，后面的内容没有生成' }}</span>
                    <button v-if="i === shownMsgs.length - 1" type="button" class="op" :disabled="busy" @click="continueOut()">继续输出</button>
                  </div>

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

                  <!-- 产物卡：点卡片在右侧产物区打开；右侧图标钮直接下载；卡下一行写版式 / 水印（D139）。
                       D164：新出稿产物（source_kind=docstudio）加「换模板 / 导出为… / 修改」三个明确操作（点击时再查权威 can_*）；
                       旧版产物（legacy）不显示，卡片悬停提示重新生成后才能换模板 / 改内容 -->
                  <template v-if="m.artifact">
                    <div class="artcard">
                      <button type="button" class="art" :title="artTitle(m.artifact)" @click="openArt(m.artifact)">
                        <span class="fi" :class="fiKind(m.artifact.ext)"><el-icon :size="17"><component :is="fiIcon(m.artifact.ext)" /></el-icon></span>
                        <span class="ainfo"><b>{{ artLabel(m.artifact) }}</b><small>{{ fiLabel(m.artifact.ext) }}<template v-if="m.artifact.label"> · {{ m.artifact.label }}</template></small></span>
                      </button>
                      <button class="hh-iconbtn" type="button" title="下载" :disabled="dlBusy" @click="dlArt(m.artifact)">
                        <el-icon :class="{ 'is-loading': dlBusy }"><Download /></el-icon>
                      </button>
                    </div>
                    <div v-if="canDocOps(m.artifact)" class="artops">
                      <button type="button" class="artop" title="同一份内容换内置模板重新排版（不调模型、不改内容）" @click="openDocOp('restyle', m)">换模板</button>
                      <button type="button" class="artop" title="同一份内容换格式导出（Word / PDF / PPT / Excel）" @click="openDocOp('export', m)">导出为…</button>
                      <button type="button" class="artop" title="填一句修改意见，平台改写内容后重新出稿" @click="openDocOp('revise', m)">修改</button>
                    </div>
                    <div v-if="artNote(m.artifact)" class="artnote">{{ artNote(m.artifact) }}</div>
                  </template>

                  <!-- 操作行（图标）：复制 / 重新生成 / 导出 ▾ / 更多 ▾（版式、存为技能） -->
                  <div class="ops">
                    <button class="hh-iconbtn" type="button" :title="copied === m ? '已复制' : '复制'" @click="copyMsg(m)">
                      <el-icon><Check v-if="copied === m" /><CopyDocument v-else /></el-icon>
                    </button>
                    <button v-if="i >= shownMsgs.length - 2" class="hh-iconbtn" type="button" title="重新生成" @click="regen">
                      <el-icon><Refresh /></el-icon>
                    </button>
                    <!-- 文件型产物（D151：转换 / 修改 / 脚本的输出）没有「导出正文 / 换版式」——它是用户的文件，不是这条回答的正文 -->
                    <el-dropdown v-if="m.id && m.artifact?.src !== 'file'" trigger="click" placement="bottom-end" @command="fmt => toDocMsg(m, fmt)">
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
                    <!-- D141：版式入口前置（原来藏在「更多」里、选了也不重出稿）——选中即按当前格式重新出稿并在右侧打开 -->
                    <el-dropdown v-if="m.id && m.artifact?.src !== 'file'" trigger="click" placement="bottom-end" popper-class="hh-navpop"
                                 @command="id => pickStyle(m, id)">
                      <button class="hh-iconbtn" type="button" :class="{ 'is-set': (m._style || convStyle) && (m._style || convStyle) !== 'gov-red' }"
                              title="版式：选了立刻按当前格式重新出稿，本任务后续产物沿用" :disabled="m._doc">
                        <el-icon><Brush /></el-icon>
                      </button>
                      <template #dropdown>
                        <el-dropdown-menu>
                          <li class="np-h">导出版式</li>
                          <el-dropdown-item v-for="s in stylePackOpts" :key="s.id || '_d'" :command="s.id"
                                            class="np-i" :class="{ on: (m._style || convStyle) === s.id }">
                            <el-icon><Check v-if="(m._style || convStyle) === s.id" /><Document v-else /></el-icon>{{ s.name }}
                          </el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                    <button class="hh-iconbtn" type="button" title="存为技能" @click="openSkillify(m)"><el-icon><MagicStick /></el-icon></button>
                  </div>

                  <!-- 追问建议：点一下直接提问 -->
                  <div v-if="i === shownMsgs.length - 1 && m.suggest?.length" class="suggest">
                    <button v-for="(s, j) in m.suggest" :key="j" type="button" class="hh-entry" @click="q = s; send()">{{ s }}</button>
                  </div>
                </div>
              </template>
            </div>

            <!-- D164：产物卡动作（换模板 / 导出 / 修改）提交后的系统小字，样式与产物提示一致 -->
            <div v-for="(n, k) in sysNotes" :key="'sn' + k" class="sysnote">{{ n }}</div>
          </div>

          <!-- D151 工作文件：本任务最近一份文件型产物（转换 / 修改 / 脚本的输出）——不用重新上传，直接说「把 X 改成 Y」
               「转成 PDF」就在它上面继续；输入框挂了别的附件时让位（那一轮以附件为准） -->
          <div v-if="workFile && !attachFiles.length" class="wfile">
            <el-icon :size="13"><Paperclip /></el-icon>
            <span>工作文件</span>
            <button type="button" class="wf" title="在产物区打开" @click="openArt(workFile)">{{ workFile.name }}</button>
            <span class="whint">直接说「把 X 改成 Y」「转成 PDF」就在它上面继续</span>
          </div>
          <div class="composer">
            <PromptBox ref="inlineBox" v-model="q" variant="inline" placeholder="继续补充或提修改意见，@ 选知识库，/ 调用技能"
                       :disabled="ctxBusy" :busy="busy"
                       :kbs="kbOptions" :kb-sels="kbSels" :skills="skills" :skill-sel="skillSel" :assistant-name="assistantName"
                       :attach-names="attachNames" :models="models" :model-sel="modelSel" :fast-model="models[0] || ''"
                       :models-live="modelsLive" :wm-on="wmOn" :wm-optional="wmOptional" :sandbox="sandbox"
                       @send="send" @stop="stopGen" @attach="attachInput?.click()" @toggle-kb="toggleKb" @set-kbs="setKbs"
                       @pick-skill="v => skillSel = v" @clear-skill="skillSel = ''" @clear-assistant="clearAssistant"
                       @remove-attach="clearAttach(false)" @open-attach="openAttach" @pick-mode="pickMode" @pick-model="pickModel" @toggle-wm="toggleWm" />
          </div>
          <div class="note">回答仅供参考，请以正式文件为准</div>
        </div>
      </section>

      <!-- 产物区：页签 + 内联预览。PDF / 图片 / 文本浏览器直接看；Word / PPT / Excel / 老格式后端转 PDF
           （LibreOffice，没装时退到文本概览并标注）；对话附件与生成产物同一套页签（D141） -->
      <aside v-if="panelOpen" class="res">
        <div class="rtabs">
          <button v-for="a in openArts" :key="a.id" type="button" class="rtab" :class="{ on: a.id === activeId }" :title="a.name" @click="activeId = a.id">
            <el-icon :size="15"><component :is="fiIcon(a.ext)" /></el-icon><span>{{ a.name }}</span>
            <i class="x" role="button" tabindex="0" aria-label="关闭" @click.stop="closeTab(a.id)" @keyup.enter.stop="closeTab(a.id)"><el-icon :size="11"><Close /></el-icon></i>
          </button>
          <!-- 列的是任务产物 + 对话附件（与页签同一份清单，D141）；标签写法同页签：附件名自带扩展名 -->
          <el-popover v-model:visible="pickOpen" placement="bottom-start" :width="300" trigger="click" popper-class="hh-pbpop">
            <template #reference>
              <button class="hh-iconbtn" type="button" title="打开其它产物" :disabled="allArts.length <= 1"><el-icon><Plus /></el-icon></button>
            </template>
            <div class="pop">
              <button v-for="a in allArts" :key="a.id" type="button" class="pop-i" @click="openArt(a); pickOpen = false">
                <el-icon :size="14"><component :is="fiIcon(a.ext)" /></el-icon><span class="nm">{{ artLabel(a) }}</span>
              </button>
            </div>
          </el-popover>
          <span class="sp" />
          <button class="hh-iconbtn" type="button" title="下载" :disabled="!activeArt" @click="activeArt && dlArt(activeArt)"><el-icon><Download /></el-icon></button>
          <button class="hh-iconbtn" type="button" title="收起产物区" @click="panelOpen = false"><el-icon><Close /></el-icon></button>
        </div>
        <div class="rbody">
          <div v-if="preview.note" class="rnote">{{ preview.note }}</div>
          <div v-if="!activeArt" class="rnone">
            <el-icon :size="36"><Document /></el-icon>
            <b>这次任务还没有产物</b>
            <span>让我把回答导出成 Word、PDF 或表格，文件会出现在这里。</span>
          </div>
          <iframe v-else-if="preview.kind === 'pdf'" :src="preview.url" class="pdf" title="文件预览"></iframe>
          <img v-else-if="preview.kind === 'img'" :src="preview.url" class="pimg" alt="">
          <pre v-else-if="preview.kind === 'text'" class="ptext">{{ preview.text }}</pre>
          <div v-else-if="preview.kind === 'loading'" class="rnone"><span>{{ preview.slow ? '首次打开 Word / PPT / Excel 要转成预览，大文件可能要十几秒…' : '正在加载预览…' }}</span></div>
          <div v-else class="rnone">
            <el-icon :size="36"><component :is="fiIcon(activeArt.ext)" /></el-icon>
            <b>{{ artLabel(activeArt) }}</b>
            <span v-if="preview.err">{{ preview.err }}</span>
            <span v-else>这类文件暂不支持在线预览，下载后用相应软件打开。</span>
            <el-button type="primary" size="small" @click="dlArt(activeArt)">下载</el-button>
          </div>
        </div>
      </aside>
    </div>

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

    <!-- D164 出稿子系统：产物卡「换模板 / 导出为… / 修改」的弹窗（提交成功后由 onDsSubmitted 更新产物卡） -->
    <DocStudioOps ref="dsOps" @submitted="onDsSubmitted" />
  </div>
</template>
<script setup>
/** 对话＝任务工作台（2026-11-24 改版，对标 WorkBuddy 类智能体工作台）：
 *  未开始＝「新任务页」（问候 + 日常办公/专业工作台 + 场景入口 + 大输入框），只有「描述任务」一步；
 *  开始后＝「任务页」（顶栏 / 状态行与过程 / 回答与产物卡 / 右侧产物区）。
 *  能力不变：SSE 流式问答、引用附出处、附件、导出 Word/PDF/Excel/PPT、存为技能、编辑重发（D68）、
 *  手动精简早期对话（D127）、草稿保留（D125）、流轮次号（D128）、读附件进度与图片预识别（D134）、
 *  一个任务带多份附件（D135）、出错态与重试（D137）、地址栏跟随任务 id 刷新可回显（D138）。
 *  离开页面不打断生成：服务端照常跑完落库，回来打开该任务时按 phase 续显「正在处理」并轮询到回答落库
 *  （applyHistory / startResume）；本页卸载后在途流只更新自己的消息，不再动界面。
 *  会话列表已迁到应用侧栏（Layout.vue / store.convs），本页只管当前任务。 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Briefcase, Grid, MoreFilled, Expand, EditPen, Files, Plus, CaretRight, CopyDocument, Check, Close, Download,
         Refresh, WarningFilled, Document, Histogram, DataBoard, Picture, Tickets, MagicStick, Brush,
         Paperclip, Reading, Monitor, VideoCamera } from '@element-plus/icons-vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { api, chatStream, chatCancel, uploadFile, downloadArtifact, toDoc, toPpt,
  previewBlob, previewUrl, downloadFile, getSandboxUsage } from '../api'
import { ATTACH_EXTS, acceptOf, splitFiles, rejectText } from '../upload'
import store from '../store'
import { useCaps } from '../caps'
import { SKILL_ICON, SKILL_EXAMPLE, EXPERT_ICON } from '../scenes'
import PromptBox from '../components/PromptBox.vue'
import DocStudioOps from '../components/DocStudioOps.vue'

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
/** 日常办公入口：内置技能在前，我的专家在后，最多 7 个（其余到「更多」）。
 *  D153：内置专家也占这 7 个位置——D84 加了三个产物技能后 8 个内置技能把位置占满，三个内置专家在首页
 *  再也不出现（只能从侧栏「专家」页进）；技能按 HOME_SKILL_ORDER 的优先级留位。
 *  D156：内置专家的卡片来自后端（store.experts，共 10 个），首页只放标了 home 的那几个；自建专家绑定了知识库的，
 *  入口说明里带一句 */
const HOME_SKILL_ORDER = ['pptmake', 'gwdraft', 'zdwenda', 'jyjiyao', 'shuju', 'zongjie', 'fangan', 'biaoshu',
  'xinxigao', 'pdfchenggao', 'sanfang']
const officeEntries = computed(() => {
  const experts = store.experts.filter(e => e.home).map(e => ({ key: 'a' + e.key, type: 'assistant', value: e.key,
    name: e.name, desc: e.desc, example: e.example, needKb: e.needKb, icon: EXPERT_ICON[e.key] || MagicStick }))
  const mine = customAssistants.value.slice(0, 2).map(a => {
    // 绑定的库里只预选当前账号看得见的（别人共享的专家可能绑了我看不到的库，后端同样会跳过）
    const kbIds = (a.kb_ids || []).filter(id => kbOptions.value.some(k => k.id === id))
    return { key: 'a' + a.id, type: 'assistant', value: 'agent:' + a.id, name: a.name,
      desc: (a.desc || '我创建的专家') + (kbIds.length ? ` · 已绑定知识库：${(a.kb_names || []).join('、')}` : ''),
      example: a.chips?.[0] || '', kbIds }
  })
  const room = Math.max(0, 7 - mine.length - experts.length)
  const sk = [...skills.value].filter(s => s.builtin)
    .sort((x, y) => HOME_SKILL_ORDER.indexOf(x.key) - HOME_SKILL_ORDER.indexOf(y.key)).slice(0, room).map(s => ({
      key: 's' + s.key, type: 'skill', skill: s.key, name: s.name, desc: s.desc,
      example: SKILL_EXAMPLE[s.key] || s.desc, needKb: s.key === 'zdwenda' }))
  return [...sk, ...mine, ...experts].map(c => ({ ...c, icon: c.icon || SKILL_ICON[c.skill] || MagicStick }))
})
/** 点入口：选好技能/专家（要依据的顺手带上知识库；自建专家绑了库的预选它的库），把示例填进输入框——不直接发送 */
function useEntry(c) {
  if (c.type === 'skill') skillSel.value = c.skill
  else scene.value = c.value
  if (c.needKb && !kbSels.value.length) setKbs(kbOptions.value.map(k => k.id))
  if (c.kbIds?.length && !kbSels.value.length) setKbs(c.kbIds)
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
function clearAssistant() { scene.value = 'qa' }
/** 这条提问带了哪种技能 / 专家（D153：提问气泡上回显）——技能名取 /api/skills，专家名取场景表或自建专家；
 *  只有 expert_* / agent:* 是专家，通用问答、公文写作这些基础场景不挂「专家」标签 */
function roleChips(m) {
  const out = []
  const sk = m.skill && (skills.value.find(s => s.key === m.skill)?.name || m.skill)
  if (sk) out.push(`技能 · ${sk}`)
  const sc = String(m.scene || '')
  const isExpert = sc.startsWith('expert_') || sc.startsWith('agent:')
  const ex = sc.startsWith('agent:')
    ? customAssistants.value.find(a => 'agent:' + a.id === sc)?.name : store.expertOf(sc)?.name
  if (isExpert && ex) out.push(`专家 · ${ex}`)
  return out
}
const customAssistant = computed(() =>
  scene.value.startsWith('agent:')
    ? customAssistants.value.find(a => 'agent:' + a.id === scene.value)
    : null)
const assistantName = computed(() => scene.value.startsWith('expert_')
  ? (store.expertOf(scene.value)?.name || '')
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
  if (f.id) closeTab('f' + f.id)   // 预览页签一并关掉，免得面板留着已移除文件的旧预览
  ElMessage.info(`已移除附件《${f.name}》`)
}

// ---------- 模型：自动（快速档）/ 高级指定 ----------
// D155：「深度模式」开关已去掉（用户要求）——它开着就换成固定的强档模型，没法指定模型。
// 要不要用工具（查知识库 / 读原文 / 出文件 / 改文件）不再让用户选：随流上送 caps.agent='auto'，
// 服务端先不挂工具问一句，模型判断需要才挂上正式跑（19 个工具的定义在本地 CPU 引擎上冷预填要两分钟，
// 简单问答不该等）。think 也不再上送（接口调用方才用）。
const models = ref([]), modelSel = ref(''), modelsLive = ref(false)
/** 手选记忆（D125）：切过就记住，下次进对话页直接用；停在快速档（＝「自动」）不记 */
watch(modelSel, v => {
  if (!modelsLive.value) return
  if (v && v !== models.value[0]) localStorage.setItem('hh_model', v)
  else localStorage.removeItem('hh_model')
})
function pickMode(mo) {
  // 菜单里只剩「自动」：回到快速档模型（上面的 watch 会顺带清掉手选记忆）
  if (mo === 'auto') modelSel.value = models.value[0] || ''
}
function pickModel(m) { modelSel.value = m }
// 文档水印（D139）：系统策略 optional 时输入框出现「水印」胶囊；开关按账号记在本地，默认开（涉密基线）
const wmOn = ref(true)
const wmOptional = computed(() => store.user?.doc_wm === 'optional')
const wmKey = () => 'hh_wm_' + (store.user?.username || '')
watch(() => store.user?.username, u => { if (u) wmOn.value = localStorage.getItem(wmKey()) !== '0' }, { immediate: true })
function toggleWm() {
  wmOn.value = !wmOn.value
  localStorage.setItem(wmKey(), wmOn.value ? '1' : '0')
}
/** 产物卡下的一行说明（D139）：样式切换告知 / 版式 / 无水印；D150：进沙箱队列时带排队位置（下载成功后清掉） */
function artNote(a) {
  const parts = []
  if (a?.queue) parts.unshift(`沙箱排队第 ${a.queue} 位，生成完成后可下载`)
  if (a?.note) parts.push(a.note)
  const sn = stylePackOpts.value.find(s => s.id && s.id === a?.style)?.name
  if (sn) parts.push(`版式：${sn}`)
  if (a?.wm === false) parts.push('无水印')
  return parts.join(' · ')
}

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

/** 等待期文案（D137 wait 事件）：前面有人在排就说清楚排几个 */
function waitText(w) {
  if (!w) return ''
  return w.ahead > 0 ? `模型繁忙：前面还有 ${w.ahead} 个请求 · 已等待 ${w.secs} 秒` : `模型正在处理 · 已等待 ${w.secs} 秒`
}
const secOf = ms => ms == null ? null : ms < 100 ? Math.round(ms) + ' 毫秒' : (ms / 1000).toFixed(1) + ' 秒'
/** 「已完成」的悬停提示：这一轮的时间花在哪（D137 stats 事件；D141 起随消息落库，刷新后也在）。
 *  没有 stats 的：历史载入的是升级前的回答；刚答完的是明细还没到（answered 先发解锁，stats 随后一帧） */
function statTip(m) {
  const t = m.stats?.timing
  if (!t) return m._hist ? '耗时明细：这条回答产生于升级前，没有计时' : '耗时明细：统计中…'
  const parts = []
  if (t.retrieval_ms > 0) parts.push('检索 ' + secOf(t.retrieval_ms))
  if (t.attach_ms > 0) parts.push('读附件 ' + secOf(t.attach_ms))
  if (t.queue_ms > 0) parts.push('排队 ' + secOf(t.queue_ms))
  if (t.prefill_ms > 0) parts.push('读入 ' + secOf(t.prefill_ms))
  if (t.ttft_ms != null) parts.push('首字 ' + secOf(t.ttft_ms))
  if (t.decode_ms > 0) parts.push('生成 ' + secOf(t.decode_ms) + (m.stats?.completion_tokens ? '（' + m.stats.completion_tokens + ' token）' : ''))
  if (m.stats?.model) parts.push('模型 ' + m.stats.model + (m.stats.deep_from ? '（深度模式自动升档）' : ''))   // D141
  if (m.stats?.auto_up) parts.push('出稿类请求在「自动」位上改用了快速任务模型 ' + m.stats.auto_up)   // D159
  return parts.length ? '耗时明细：' + parts.join(' · ') : '耗时明细：这一轮没有记录到分段耗时'
}
/** 截断后的「继续输出」：作为下一轮提问发出去（上下文里有上一条回答，模型会接着写） */
async function continueOut() {
  if (busy.value) return
  if (q.value.trim()) return ElMessage.warning('输入框里还有没发出去的内容，先发送或清空再点「继续输出」')
  q.value = '请紧接上一条回答的末尾继续输出，不要重复已有的内容。'
  await send()
}
/** 错误文案：把浏览器底层网络错误换成用户看得懂的话 */
function errText(e) {
  const m = String(e?.message || e || '')
  if (/failed to fetch|networkerror|load failed|network request failed/i.test(m)) return '网络连接中断，请稍后重试'
  return m || '出了点问题，请重试'
}

async function loadSelectors() {
  await store.loadExperts()      // D156：内置专家卡片（首页入口 / 气泡回显用）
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
const preview = reactive({ kind: 'none', url: '', text: '', err: '', note: '', slow: false })
/** 本次任务的全部产物（按消息顺序去重） */
const arts = computed(() => {
  const seen = new Set(), out = []
  for (const m of msgs.value) {
    const a = m.artifact
    if (a && a.id && !seen.has(a.id)) { seen.add(a.id); out.push(a) }
  }
  return out
})
/** 对话里上传过的附件（按消息顺序去重）：与产物共用产物区页签，id 加 'f' 前缀与任务 id 区分（D141）。
 *  输入框里还没发送的附件也算——发送前就能点标签核对文件（D141 实测补） */
const fileArt = (id, name) => ({ id: 'f' + id, src: 'file', name, ext: (name.split('.').pop() || '').toLowerCase() })
const fileArts = computed(() => {
  const seen = new Set(), out = []
  for (const m of msgs.value) {
    if (m.role !== 'user' || !m.file_ids?.length) continue
    const names = m.files ?? (m.file ? [m.file] : [])
    m.file_ids.forEach((id, k) => { if (id && names[k] && !seen.has(id)) { seen.add(id); out.push(fileArt(id, names[k])) } })
  }
  for (const f of attachFiles.value) {
    if (f.id && !seen.has(f.id)) { seen.add(f.id); out.push(fileArt(f.id, f.name)) }
  }
  return out
})
const allArts = computed(() => [...arts.value, ...fileArts.value])
/** 本任务的工作文件（D151）：最近一份文件型产物（转换 / 原地修改 / 脚本处理的输出，src=file）。服务端在用户没带附件、
 *  话里却在说文件时自动把它当输入，这里在输入框上方提示是哪一份 */
const workFile = computed(() => {
  for (let i = msgs.value.length - 1; i >= 0; i--) {
    const a = msgs.value[i].artifact
    if (a?.src === 'file' && a.id) return a
  }
  return null
})
const openArts = computed(() => openIds.value.map(id => allArts.value.find(a => a.id === id)).filter(Boolean))
const activeArt = computed(() => allArts.value.find(a => a.id === activeId.value) || null)
/** 可在线预览的类型（与后端 preview.PREVIEW_EXTS 同口径）：PDF / 图片 / 文本浏览器直接看；
 *  Word / PPT / Excel / 老办公格式后端转 PDF（没装转换组件时退到文本概览并标注） */
const PREVIEW_EXTS = new Set(['pdf', 'doc', 'docx', 'ppt', 'pptx', 'xls', 'xlsx', 'xlsm', 'odt', 'ods', 'odp', 'rtf', 'htm', 'html',
  'txt', 'md', 'csv', 'tsv', 'json', 'xml', 'log', 'png', 'jpg', 'jpeg', 'bmp', 'webp'])
const canPreview = a => PREVIEW_EXTS.has((a?.ext || '').toLowerCase())
const artLabel = a => (a.src === 'file' ? a.name : `${a.name}.${a.ext || 'docx'}`)
const FI = { docx: Document, doc: Document, pdf: Document, xlsx: Histogram, xls: Histogram, csv: Histogram, pptx: DataBoard, ppt: DataBoard, default: Files }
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
function openFile(id, name) { if (id) openArt(fileArt(id, name)) }          // 历史消息里的附件标签
function openAttach(i) { const f = attachFiles.value[i]; if (f?.id) openArt(fileArt(f.id, f.name)) }   // 输入框里的附件标签
let pvSeq = 0   // 预览请求序号：快速切换页签时丢弃迟到的旧结果
/** 取预览字节：PDF / 图片直接内联，文本读成文字；生成中的任务按 previewBlob 的节奏重试 */
async function loadPreview() {
  dropPreview()
  const a = activeArt.value, seq = ++pvSeq
  preview.err = ''; preview.note = ''; preview.text = ''; preview.slow = false
  if (!a || !canPreview(a)) { preview.kind = 'none'; return }
  preview.kind = 'loading'
  const slowT = setTimeout(() => { if (seq === pvSeq) preview.slow = true }, 2500)
  try {
    const r = await previewBlob(previewUrl(a.src, a.src === 'file' ? a.id.slice(1) : a.id))
    if (seq !== pvSeq) return
    if (r.kind === 'text') { preview.text = (await r.blob.text()).slice(0, 200000); preview.kind = 'text' }
    else { preview.url = URL.createObjectURL(r.blob); preview.kind = r.kind === 'img' ? 'img' : 'pdf' }
    if (a) a.queue = 0                        // D150：预览取到了＝已出队列（下载成功时也清），产物卡不再标排队位置
    if (r.mode === 'text') preview.note = '文本概览 · 版式不保真（服务器未安装转换组件或转换失败），完整版式请下载后查看'
  } catch (e) {
    if (seq !== pvSeq) return
    preview.err = errText(e)
    preview.kind = 'none'
  } finally { clearTimeout(slowT) }
}
watch(activeId, loadPreview)
// 收起时把预览态清空：否则重新展开会先按上一次的 kind 渲染出一个 src 为空的 iframe（白屏），
// 而 activeId 没变、不会再触发加载；展开时没有在途加载才补一次（openArt 同一拍已触发的不重复请求）
watch(panelOpen, v => {
  if (v) { if (preview.kind === 'none') loadPreview(); return }
  dropPreview(); pvSeq++; preview.kind = 'none'
})
onBeforeUnmount(dropPreview)
const dlBusy = ref(false)   // 同一时刻只下载一个产物（按钮转圈 + 禁用，防连点）
async function dlArt(a) {
  if (!a || dlBusy.value) return
  dlBusy.value = true
  try {
    // 文件名带时刻后缀（D84）：多次导出/同名产物在下载目录可区分
    const ts = new Date().toTimeString().slice(0, 8).replace(/:/g, '')
      if (a.src === 'file') await downloadFile(a.id.slice(1), a.name)
      else await downloadArtifact(a.id, `${a.name}-${ts}.${a.ext || 'docx'}`)
      a.queue = 0                                   // D150：下载成功＝已出队列，产物卡不再显示排队位置
      ElMessage.success('已开始下载')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { dlBusy.value = false }
}

// ---------- 打开 / 新建任务 ----------
let msgSeq = 0   // 消息稳定 key：折叠/展开已精简消息时列表头部长度会变，index key 会整列重渲染
const NEW_MSG = () => ({ _style: '', _tsOpen: false, _thinkOpen: null })
// D141：任务内选定的版式（空=未选，服务端按点名/继承/文档类型自动判）。选了随每次提问带给后端，
// 这样新产物沿用而不是下一条又回公文；切换任务时从该任务最近一份产物的版式恢复
const convStyle = ref('')

// ---------- 续显：离开页面不打断生成 ----------
// 生成在后台继续、服务端落库（产品决定）。用户回来打开该任务时不能是一个静止的半截页面：
// 按历史返回的 phase 判断是否仍在途，是就摆一条占位行（走现成的「正在处理 · N 秒」+ 等待动效），
// 轮询到 phase 回 idle（回答已落库）再用真实消息换掉占位行
const resuming = ref(false)      // 续显中：没有本地流（aborter 为空），「停止」只能置服务端取消位
let disposed = false             // 本实例已卸载：在途的流不打断（服务端照常生成、落库），只是不再动这个已销毁实例的界面
let resumeTimer = null, resumeSeq = 0, resumeKick = null
const RESUME_POLL_MS = 2500, RESUME_MAX_MS = 600_000   // 轮询间隔 / 最长续显 10 分钟
/** 停掉续显：清定时器、作废在途的那次轮询（序号对不上就丢弃）、撤掉占位行、停走秒 */
function stopResume() {
  clearTimeout(resumeTimer); resumeTimer = null
  resumeSeq++; resumeKick = null
  const was = resuming.value
  resuming.value = false
  if (was) { msgs.value = msgs.value.filter(m => !m._resuming); stopTick() }
}
/** 续显收尾（回答已落库 / 已停止 / 超时 / 连续取不到）：撤占位行、复位 busy；带了历史就套上去 */
function endResume(d) {
  stopResume()
  if (d) applyHistory(d)
  busy.value = false
  if (!disposed) nextTick(() => logEl.value?.scrollTo({ top: 1e9 }))
}
function startResume(id) {
  const seq = ++resumeSeq, t0 = Date.now()
  let fail = 0
  resuming.value = true
  busy.value = true
  startTick()                             // 「正在处理 · N 秒」靠这个计时器走秒
  const ph = reactive({ role: 'assistant', id: null, text: '', _k: ++msgSeq, _t0: Date.now(), _ms: 0, ...NEW_MSG(), _resuming: true })
  msgs.value.push(ph)
  const poll = async force => {
    let d = null
    try { d = await api('/api/chat/history/' + id, { silent: true }) } catch (e) { /* 这一轮取不到：稍后再试 */ }
    if (seq !== resumeSeq || disposed) return       // 已停（卸载 / 切走 / 已收尾）：迟到的响应丢弃
    if (curId.value !== id) return stopResume()     // 用户已切到别的任务
    if (d) { fail = 0; ph.phase = d.phase || '' }   // cancelling → 阶段行显示「正在停止…」
    else if (++fail >= 4) return endResume(null)    // 连续取不到（如任务已被删除）：不干等到超时
    // force=「停止」时服务端回 active=false（这一轮其实已不在途）：立刻收尾，不等下一次轮询
    if (d && (force || !d.phase || d.phase === 'idle') || Date.now() - t0 >= RESUME_MAX_MS) return endResume(d)
    resumeTimer = setTimeout(() => poll(false), RESUME_POLL_MS)
  }
  resumeKick = () => poll(true)
  resumeTimer = setTimeout(() => poll(false), RESUME_POLL_MS)
}
onBeforeUnmount(() => { disposed = true; stopResume() })

/** 把 /api/chat/history/{id} 的返回套到界面上：精简状态、消息映射、任务版式、末条未完成标记、产物页签。
 *  打开任务与续显收尾共用——续显时服务端已落库的回答原样换掉占位行（后台那一轮若自动精简过，分界卡也随之到位）。
 *  live=任务仍在生成（占位行随后顶上）：末条是提问属于正常在途，不补「未完成」行 */
function applyHistory(d, live = false) {
  const statsOf = m => (m.blocks || []).find(b => b?.type === 'stats') || null   // D141：随回答落库的分段计时
  ctxUpto.value = d.ctx?.upto || 0       // 精简状态恢复：分界卡位置 + 摘要预览（折叠态）
  ctxSummary.value = d.ctx?.summary || ''
  msgs.value = d.messages.map(m => ({
    id: m.id, role: m.role, text: m.content, _k: ++msgSeq, ...NEW_MSG(),
    _style: m.meta?.artifact_style || '',           // D141：版式下拉回显这条产物实际用的版式
    // 工具步骤留档：历史任务里也能回溯当时做了什么
    tools: (m.meta?.tools || []).map(x => ({ label: x })), tool: '',
    // 引用出处与追问建议持久化：历史重载恢复引用卡
    citations: (m.meta?.hits?.length ? m.meta.hits : null),
    // 这轮提问带的附件名（可以有多份，D135）；旧消息只有 meta.file 一个
    files: m.meta?.files || (m.meta?.file ? [m.meta.file] : []),
    file_ids: Array.isArray(m.meta?.file_ids) ? m.meta.file_ids : [],   // 与 files 对齐的附件 id（D141）：此前映射漏了它，历史里的附件标签点不开
    skill: m.meta?.skill || '', scene: m.meta?.scene || '',   // D153：这轮提问带的技能 / 专家（气泡上回显；重开任务时沿用）
    filtered_out: m.meta?.filtered_out || 0,
    suggest: m.meta?.suggest || [],
    trunc: !!m.meta?.truncated || m.status === 'truncated',   // 这条回答被单次输出上限截断过（D137；字段名与流式事件一致，否则刷新后提示不显示）
    // D151：产物两种来源——文件型（转换 / 修改 / 脚本的输出，artifact_file_id，走 /api/files 预览下载，名字自带扩展名）
    // 与出稿任务（artifact_job_id）。label = 处理方式（保真转换 / 原地修改 / 脚本处理…）随卡回显
    // D154：改过格式的文件型产物也带版式 / 水印（meta.artifact_style / artifact_wm），卡下回显「版式：X」
    artifact: m.meta?.artifact_file_id
      ? { ...fileArt(m.meta.artifact_file_id, m.meta.artifact_name || '文件'), ext: (m.meta.artifact_ext || '').toLowerCase(),
          label: m.meta.artifact_label || '', note: m.meta.artifact_note || '',
          style: m.meta.artifact_style || '', wm: m.meta.artifact_wm }
      : m.meta?.artifact_job_id
      ? { id: m.meta.artifact_job_id, name: m.meta.artifact_name || '产物', ext: m.meta.artifact_ext || 'docx',
          style: m.meta.artifact_style || '', wm: m.meta.artifact_wm, label: m.meta.artifact_label || '',
          note: m.meta.artifact_note || '',
          source_kind: m.meta.artifact_source_kind || m.meta.source_kind || '' } : null,   // D139：版式/水印随卡回显；D164：新出稿标记（chat.py 落 meta.artifact_source_kind，仅新出稿产物有此键；source_kind 为旧后端兜底）
    charts: m.meta?.charts || [],
    // D140：序号与结束状态（升级前的消息 status=done）
    seq: m.seq || 0, status: m.status || 'done',
    // D141：分段计时从 blocks 恢复——刷新后「已完成 · N 秒」与悬停明细照常显示；_hist 标记历史载入（没 stats 的是升级前的回答）
    stats: statsOf(m), _ms: statsOf(m)?.timing?.total_ms || 0, _hist: true
  }))
  // D141：恢复这个任务的版式选择 = 最近一份产物实际用的版式（没产物就回未选）
  const lastSty = [...d.messages].reverse().find(m => m.meta?.artifact_style)?.meta.artifact_style
  convStyle.value = lastSty || ''
  // D153：这个任务最后一条提问带的技能 / 专家 / 知识范围——继续聊时沿用。此前重开任务一律清空，下一轮追问
  // 就不带技能 / 专家了（刷新页面、切到别的任务再回来都会丢），用户体感是「调用了技能 / 专家，对话却不读它」。
  // 取的是这个任务自己的上下文，不是从首页 / 别的任务带入
  const lastQ = [...d.messages].reverse().find(m => m.role === 'user')
  if (lastQ?.meta?.skill) skillSel.value = String(lastQ.meta.skill)
  const lastScene = String(lastQ?.meta?.scene || '')
  if (lastScene) scene.value = lastScene
  if (Array.isArray(lastQ?.meta?.kb_ids)) kbSels.value = lastQ.meta.kb_ids.filter(id => kbOptions.value.some(k => k.id === id))
  // D140：末条回答出错——刷新后仍如实标「未完成」并给重试（非末条不给：重试只会重答最后一问）；
  // 被停止的（cancelled）不设 _err，模板按 status 显示「已停止 · 回答不完整」
  const lastM = msgs.value[msgs.value.length - 1]
  if (lastM && lastM.role === 'assistant' && !['done', 'truncated', 'cancelled'].includes(lastM.status)) {
    lastM._err = '这一轮没有完成，请重试'
  }
  // 末条是提问、没有回答落库（D137：空输出 / 出错前没出字不落占位消息）：补一条出错行，「重试」才有入口
  else if (lastM && lastM.role === 'user' && !live) {
    msgs.value.push({ role: 'assistant', id: null, text: '', _err: '这一轮没有完成，请重试', _k: ++msgSeq, ...NEW_MSG(), _hist: true })
  }
  // 这个任务已有的产物：备好页签（面板开着就直接看到最近一个）；没有产物则把面板收起
  const list = arts.value
  if (list.length) { const last = list[list.length - 1]; openIds.value = [last.id]; activeId.value = last.id }
  else { openIds.value = []; activeId.value = null; panelOpen.value = false }
}
let openSeq = 0   // 打开任务的请求序号：侧栏快速连点两个任务时，较慢的旧响应不得覆盖后点的那个
async function openConv(id) {
  if (busy.value) {
    ElMessage.warning('正在生成，先点停止再切换任务')
    // 侧栏已经把地址改成了目标任务：把地址拨回当前任务，否则之后再点同一个任务不触发
    // 路由变化（表现为「点了没反应」）
    if (Number(route.query.conv) === id) router.replace({ path: '/chat', query: curId.value ? { conv: curId.value } : {} })
    return
  }
  const seq = ++openSeq
  let d
  try {
    d = await api('/api/chat/history/' + id)
  } catch (e) {
    if (seq !== openSeq) return             // 已被后一次打开取代：这一次的失败不提示
    // 侧栏直达的任务已被删除/无权：给出明确提示，不变成未处理 rejection 干等
    return ElMessage.error('打不开这个任务：它可能已被删除，或不在你的名下')
  }
  if (seq !== openSeq) return               // 后发先至：以最后一次点击为准（否则界面是 A、地址栏是 B）
  // 拉取期间可能已在新任务页发出提问：这时不能套历史（会把在途回答冲掉，续显还会和在途流抢 busy），按「正在生成」处理
  if (busy.value) return openConv(id)
  stopResume()
  curId.value = id
  started.value = true
  ctxOpen.value = ctxExpand.value = false   // 精简分界卡默认折叠（位置与摘要随 applyHistory 恢复）
  // 切换任务＝干净的上下文：附件、技能、专家、知识范围都不从别处带入
  // （否则在首页选的东西会悄悄影响这个旧任务的下一轮提问）
  clearAttach(true)
  skillSel.value = ''; kbSels.value = []; scene.value = 'qa'
  const live = !!d.phase && d.phase !== 'idle'   // 还在生成（离开页面后后台继续）：套完历史接续显
  sysNotes.value = []                            // D164：动作回执小字随任务走，切换任务不把上一任务的小字带过来
  applyHistory(d, live)
  if (live) startResume(id)
  await nextTick()
  logEl.value?.scrollTo({ top: 1e9 })
}
function newChat() {
  if (busy.value) return ElMessage.warning('正在生成，先点停止再新建任务')
  stopResume()
  started.value = false; msgs.value = []; curId.value = null; q.value = ''; openCite.value = null
  editing.value = null
  convStyle.value = ''   // D141：新任务不继承别处选的版式
  ctxUpto.value = 0; ctxSummary.value = ''    // 精简状态随任务走，新任务清零
  sysNotes.value = []                         // D164：动作回执小字同上
  openIds.value = []; activeId.value = null
  clearAttach(true)   // 新任务静默清空挂载附件（没附件就不提示）
  skillSel.value = ''; kbSels.value = []; scene.value = 'qa'   // 新任务＝干净的上下文（要依据的入口会自动再带上知识库）
  // 地址栏的任务 id 也要清（侧栏的「新建任务」在 Layout 里已清，页内「⋯ → 新建任务」此前漏了）：
  // D138 之后每个任务都带 ?conv=N，地址停在旧任务上时再点侧栏里这个任务是同地址重复跳转、
  // 路由不变，界面停在新建页——表现为「点了没反应」。放在最后：started 已为 false，
  // 上面 route.query.conv 的监听不会再回调本函数
  if (Number(route.query.conv) > 0) router.replace({ path: '/chat', query: {} })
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
/** D140 幂等键：随请求上送，同会话同键的重发不重跑、后端回放既有回答。非安全上下文（内网 http）没有 randomUUID，退到时间戳 + 随机 */
const newPendingId = () => (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, '') : Date.now().toString(36) + Math.random().toString(36).slice(2, 10))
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
  // 幂等键记在提问消息上：首轮就失败、服务端没回任务 id 时，「重试」要带同一个键重发（见 retry）
  const pid = newPendingId()
  msgs.value.push({ role: 'user', text: question, files: [...attachNames.value], file: attachNames.value[0] || null,
    file_ids: attachFiles.value.filter(f => f.id).map(f => f.id), skill: skillSel.value, scene: scene.value,
    pendingId: pid, _k: ++msgSeq })
  await stream(question, { pendingId: pid })
}

async function stream(question, opts = {}) {
  // 精简进行中不发新消息（摘要与对话抢同一个推理槽，只会互相拖慢）
  if (ctxBusy.value) return ElMessage.warning('正在精简早期对话，请等它完成后再发送')
  // reactive：SSE 回调持续写 a.text，必须是响应式代理才能驱动打字机渲染
  const a = reactive({ role: 'assistant', id: null, text: '', citations: null, filtered_out: 0, artifact: null,
    think: '', tool: '', prog: '', tools: [], suggest: [], charts: [], _err: '', _t0: Date.now(), _ms: 0, ...NEW_MSG(),
    // D140 协议字段：帧序号 / 轮次 id / 阶段（preparing→streaming_text→awaiting_tools→…→terminal）/ 结束状态
    seq: 0, turn_id: '', phase: 'preparing', status: '',
    answered: false, _k: ++msgSeq })
  msgs.value.push(a)
  busy.value = true
  const ac = aborter.value = new AbortController()   // 本轮的中止器：兜底硬断与收尾判断都只认它
  startTick()
  // 回答落库后服务端先发 answered，界面随即解锁（操作行/输入框恢复）；产物直出与追问建议在流尾
  // 继续、晚到照常渲染。期间用户可能已开新一轮——轮次号只让「当前这轮流」收尾时复位 busy
  const mySeq = ++streamSeq
  // 这轮流所属的任务：meta 到达后以服务端给的为准。answered 之后用户可以切走，流尾迟到的帧据此
  // 判断「用户还在看这个任务吗」，不在就不许动它的版式 / 产物区
  let myConv = curId.value
  const usedFiles = attachFiles.value.filter(f => f.id)   // 本任务挂载的附件（D135 可多份）
  // D140 幂等键：由 send() 生成、记在提问消息上再传进来（首轮失败重试复用同一个）；regen 不新插提问，不带
  const pendingId = opts.regen ? '' : (opts.pendingId || '')
  try {
    await chatStream(question, ev => {
      // D140：每帧都带 seq / turn_id / phase（旧后端没有这三个字段，照常工作）
      if (ev.seq != null) a.seq = ev.seq
      if (ev.turn_id) a.turn_id = ev.turn_id
      if (ev.phase) a.phase = ev.phase
      if (ev.sandbox) applySandboxBrief(ev.sandbox)      // D150：沙箱占用随 meta 帧带一份最新值
      if (ev.type === 'meta') {
        myConv = curId.value = ev.conv_id
        if (ev.replay && !disposed) ElMessage.info('这条提问已经有了回答，显示的是原来的结果')
        // 草稿使命完成（meta 之前会话与首问已提交落库）：在这里清，不等流结束——流一长就是几分钟，期间用户
        // 可能早已离开：本页卸载后迟到的 clearDraft 会清掉他回来后新打的草稿；可要是留着，中途回到新任务页
        // 又会把已经发出去的提问当成没发的草稿恢复。regen 不涉及草稿，不动它
        if (!opts.regen) clearDraft()
        // D138：地址栏跟上服务端分配的任务 id——此前只记在内存里，整轮对话期间地址一直是 /chat，
        // 刷新后回到「新建任务」页，刚问的任务得去侧栏找回。curId 已先赋值，route.query.conv 的
        // watcher 看到 id 相同不会再去拉一遍历史；用户中途切到别的页面时不把人拽回来
        if (route.name === 'chat' && Number(route.query.conv) !== ev.conv_id) router.replace({ path: '/chat', query: { conv: ev.conv_id } })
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
      // wait = 模型迟迟不出字时的心跳（D137）：显示已等待时长 / 前面排了几个；正文或思考一开始就收起
      else if (ev.type === 'wait') { a.wait = ev; a.prog = '' }   // 模型阶段的等待接管进度行（读附件 / 自动整理那段已结束）
      // stats = 这一轮的分段计时（D137）：挂在「已完成」状态行的悬停提示上
      else if (ev.type === 'stats') a.stats = ev
      // truncated = 被单次输出上限截断（D137）
      else if (ev.type === 'truncated') a.trunc = ev.text || true
      // error = 这一轮没答完（D137 结束状态机）：原因一句话 + 重试；已出的正文留着
      else if (ev.type === 'error') { a._err = ev.message || '这一轮没有完成，请重试'; a.status = ev.status || 'error' }
      else if (ev.type === 'suggest') { a.suggest = ev.items || [] }
      else if (ev.type === 'answered') {
        a.answered = true; a._ms = Date.now() - a._t0; a.status = ev.status || 'done'   // D140：done / truncated / cancelled
        if (streamSeq === mySeq) { busy.value = false; stopTick() }
      }
      else if (ev.type === 'think') {
        a.think += ev.text
        // 思考框跟随滚动：贴底显示最新内容。本页已卸载时不滚——querySelector 是全局的，会滚到别的任务页上
        if (!disposed) nextTick(() => { const el = document.querySelector('.think.open .think-b'); if (el) el.scrollTop = el.scrollHeight })
      }
      // ctxnote = 上下文提示（本轮因预算未带早期消息 / 长附件将切换备用模型），停留久一点；到这儿自动整理已结束，进度行收起
      else if (ev.type === 'ctxnote') { a.prog = ''; if (!disposed) ElMessage({ type: 'info', message: ev.text, duration: 9000, showClose: true }) }
      // ctx = 早期对话被自动整理成要点（D136）：分界卡即时出现；原文保持展开——用户正聊着，不把消息收起来
      else if (ev.type === 'ctx') { a.prog = ''; ctxUpto.value = ev.upto; ctxSummary.value = ev.summary || ''; ctxExpand.value = true }
      else if (ev.type === 'saved') { a.id = ev.msg_id; if (ev.status) a.status = ev.status }
      else if (ev.type === 'chart') (a.charts = a.charts || []).push(ev.svg)
      else if (ev.type === 'artifact') {
        // queue_pos（D150）：产物任务进了沙箱队列时的位置；下载 / 预览遇到 409 会按服务端给的重试间隔等
        // D151：file_id = 文件型产物（转换 / 原地修改 / 脚本的输出，名字自带扩展名，预览 / 下载走 /api/files）；
        // job_id = 出稿任务。label = 处理方式（保真转换 / 原地修改 / 脚本处理…）；D154：改过格式的文件也带 style / wm
        a.artifact = ev.file_id
          ? { ...fileArt(ev.file_id, ev.name || '文件'), ext: (ev.ext || '').toLowerCase(), label: ev.label || '',
              note: ev.note || '', queue: Number(ev.queue_pos) || 0, style: ev.style || '', wm: ev.wm }
          : { id: ev.job_id, name: ev.name, ext: ev.ext || 'docx', style: ev.style || '', wm: ev.wm, label: ev.label || '',
              note: ev.note || '', queue: Number(ev.queue_pos) || 0,
              source_kind: ev.source_kind || '' }   // D164：docstudio=新出稿产物（产物卡显示换模板 / 导出 / 修改），旧路径没有这个字段
        a._style = ev.style || ''
        // 版式与产物区只跟着「用户正在看的任务」走：产物帧在 answered 之后才到，那时界面已解锁、用户可能已切到
        // 别的任务（或本页已卸载）——迟到的帧不许改掉别的任务的版式、把产物区弹开
        if (!disposed && myConv === curId.value) {
          if (ev.style !== undefined) convStyle.value = ev.style || ''   // D141：服务端实际用的版式（含自动判定）成为本任务后续默认
          openArt(a.artifact)
        }
      }
      // 自动吸底：本轮仍在生成、或视口本就贴底时才跟随——answered 之后晚到的追问建议/产物卡
      // 不把正在往上翻看的用户拽回底部；本页已卸载则没有可滚的元素
      if (!disposed) nextTick(() => {
        const el = logEl.value
        if (el && (busy.value || el.scrollHeight - el.scrollTop - el.clientHeight < 160)) el.scrollTo({ top: 1e9 })
      })
    }, {
      convId: curId.value, signal: ac.signal,
      // 知识范围语义：未选库 = 不检索（[]，直接回答）；选了 = 限定这些库。null（检索全部可见库）保留给 API 调用方
      kbIds: kbSels.value.length ? [...kbSels.value] : [],
      skill: skillSel.value || '', scene: scene.value,
      // 重新生成复用原提问：不携带当前挂起的附件（原提问带的附件由服务端按原消息恢复），挂着的附件仍留给下一次新提问；
      // 编辑重发：regenQuery 替换最后一条提问内容（服务端删旧答案）
      // file_id 是旧字段：回退到旧后端时至少还带得上第一份；file_ids 是全部
      fileId: opts.regen ? null : (usedFiles[0]?.id ?? null),
      fileIds: opts.regen || !usedFiles.length ? null : usedFiles.map(f => f.id),
      model: modelsLive.value ? (modelSel.value || '') : '',
      // D159：停在「自动」位（选中的就是注册表首项）时告诉服务端——出稿类请求这一轮由服务端改用出稿分工里的快速模型
      modelAuto: modelsLive.value && !!models.value[0] && modelSel.value === models.value[0],
      docTitle: question.slice(0, 16),
      regen: !!opts.regen,
      regenQuery: opts.regenQuery || '',
      pendingId,   // D140 幂等键
      style: convStyle.value || null,   // D141：任务内选定的版式（null=未选，服务端自动判）
      // 文档水印（D139）：只有系统策略 optional 时用户才有话语权；否则 null 交给策略
      wm: wmOptional.value ? wmOn.value : null,
      // 工具（查知识库 / 读原文 / 出文件 / 改文件）要不要挂由模型先判断（D155）：agent='auto' → 服务端第一轮不挂工具，
      // 模型回「需要工具」才挂上正式跑。此前深度模式关＝agent=false（完全不挂）、开＝true（恒挂，冷预填两分钟）
      caps: { ...caps.value, agent: 'auto' }
    })
    // 用户点了停止、读循环被 cancel 后正常收尾（reader.cancel 不抛错，走不到下面的 catch）：服务端把这一轮
    // 按 cancelled 落盘，界面如实标「已停止 · 回答不完整」——此前被当成「连接提前结束」报错
    if (ac.signal.aborted && !a.answered) a.status = 'cancelled'
    // 流正常结束却没等到 answered、也没有 error：按未完成处理，不留一条没有说明的半截回答
    else if (!a.answered && !a._err) a._err = '连接提前结束，回答可能不完整，请重试'
    store.loadConvs()
    // 附件不再「一次性」：保持挂载直到用户点 ✕ 或开新任务——多轮追问同一文件（D41）
  } catch (e) {
    // answered 之后的流尾（产物/追问建议）出错不往已出完的回答上贴错误
    if (e.name !== 'AbortError') { if (!a.answered) a._err = errText(e) }
    else {
      // 连接阶段就被停止（首包没到，fetch 自己抛 AbortError）：没有 answered 帧，不标的话这条落成「已完成」；
      // 任务与半截回答服务端已落库，侧栏及时可见
      if (!a.answered) a.status = 'cancelled'
      store.loadConvs()
    }
  } finally {
    // 兜底定时器只属于它为之武装的那一轮：上一轮的流尾收尾时不能把新一轮的兜底清掉
    // （否则新一轮卡在工具里时再也硬断不了）
    if (stopFallbackOwner === mySeq) { clearTimeout(stopFallback); stopFallback = null; stopFallbackOwner = 0 }
    if (streamSeq === mySeq) {
      if (!a._ms) a._ms = Date.now() - a._t0
      busy.value = false; aborter.value = null   // 只让当前轮流复位
      stopTick()
    }
  }
}
let streamSeq = 0   // 对话流轮次号（D128）
let stopFallback = null, stopFallbackOwner = 0   // 4 秒兜底硬断的定时器 + 它属于第几轮
/** 停止生成（D49 / D140）：先服务端停——置取消位后流在下一个 token / 工具边界停下，半截正文落盘
 *  status=cancelled、回 answered(cancelled)+done 才收流，引擎槽随即释放；界面继续读到收流帧，
 *  回答标「已停止」而不是「出错」。4 秒内没收到收流帧（卡在工具执行里）再硬断读取兜底。 */
function stopGen() {
  // 续显中没有本地流可断：置服务端取消位，等轮询收回（phase cancelling → idle）。
  // 服务端回 active=false＝这一轮其实已不在途（如服务重启后留下的陈旧 phase）：立刻收尾，不再干等
  if (resuming.value) {
    chatCancel(curId.value).then(r => { if (r && r.active === false && resumeKick) resumeKick() }).catch(() => {})
    return
  }
  if (curId.value && aborter.value) {
    chatCancel(curId.value).catch(() => {})   // 旧后端 / 不在途：忽略，走兜底硬断
    clearTimeout(stopFallback)
    const ac = aborter.value                  // 只断这一轮的流：4 秒内若已开新一轮，aborter 已换成新一轮的
    stopFallback = setTimeout(() => ac.abort(), 4000)
    stopFallbackOwner = streamSeq
  } else aborter.value?.abort()
}
/** 出错后重试：去掉出错的那条，按「重新生成」重来（服务端删旧答案、恢复原提问的附件）。
 *  首轮就失败且服务端没回任务 id（curId 仍空）——没有会话可供重新生成：带上原来的幂等键当新请求重发，
 *  后端按会话 + 键回放 / 重跑这一轮 */
async function retry(m) {
  const lastUser = [...msgs.value].reverse().find(x => x.role === 'user')
  if (!lastUser || busy.value) return
  const i = msgs.value.indexOf(m)
  if (i >= 0) msgs.value.splice(i, 1)
  if (!curId.value && lastUser.pendingId && !lastUser.id) return stream(lastUser.text, { pendingId: lastUser.pendingId })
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

// ---------- 沙箱占用（D150）：出文件 / 格式转换 / 代码运行共用的执行池 ----------
// 输入条上的胶囊：有人在用时显示「在跑/上限 · 排队」，自己的任务排队时带位置。每轮的 meta 帧带一份最新值，
// 另外进页与每 15 秒拉一次（别人的任务结束也要能反映）；接口失败（旧后端 / 未登录）就不显示
const sandbox = ref(null)
let sbTimer = null
async function loadSandbox() {
  try { applySandboxBrief(await getSandboxUsage()) } catch { /* 不显示 */ }
}
// 两个来源字段名不同：meta 帧的摘要是 cap，占用接口是 total_cap（走查时轮询一跑上限就显示成 undefined）
function applySandboxBrief(b) {
  if (!b || typeof b.running !== "number") return
  sandbox.value = { ...(sandbox.value || {}), running: b.running, cap: b.cap ?? b.total_cap, queued: b.queued, my: b.my }
}
onMounted(() => { loadSandbox(); sbTimer = setInterval(loadSandbox, 15000) })
onBeforeUnmount(() => { if (sbTimer) { clearInterval(sbTimer); sbTimer = null } })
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
/** 样式包目录（/api/styles）：导出版式的数据源；拉不到时只有默认版式。
 *  D141：目录本身已含默认包 gov-red「公文红头」，不再额外塞一个同参数的「默认版式」 */
const stylePacks = ref([])
const stylePackOpts = computed(() => stylePacks.value.length
  ? stylePacks.value.map(s => ({ id: s.id, name: s.name }))
  : [{ id: '', name: '默认版式' }])
async function toDocMsg(m, fmt = 'docx') {
  if (!m.id) return ElMessage.warning('这条回答还在生成，稍后再导出')
  m._doc = true
  try {
    const wm = wmOptional.value ? wmOn.value : null   // 导出与自动出稿共用同一个水印开关
    const r = fmt === 'ppt' ? await toPpt(m.id, m._style || '', wm) : await toDoc(m.id, fmt, m._style || '', wm)
    // queue（D150）：任务进了沙箱队列时的位置，产物卡据此标「排队第 n 位」（下载成功后清掉）；走查时漏了手动导出这条路径
    m.artifact = { id: r.id, name: r.name, ext: r.ext || fmt, style: r.style ?? (m._style || ''), wm: r.wm ?? wm,
                   queue: Number(r.queue_pos) || 0 }
    openArt(m.artifact)
  } catch (err) { ElMessage.error(String(err.message || err)) } finally { m._doc = false }
}
// D141：选版式 = 立刻按这条产物当前的格式重新出稿（右侧面板打开新稿），并在本任务内记住——
// 此前版式藏在「更多」里、选了没任何反应，要再去导出下拉点一次格式，用户自然觉得「样式一直没变」
async function pickStyle(m, id) {
  m._style = id
  convStyle.value = id
  const ext = m.artifact?.ext
  const fmt = ext === 'pptx' || ext === 'ppt' ? (caps.ppt ? 'ppt' : 'docx')
    : (['docx', 'pdf', 'xlsx'].includes(ext) ? ext : 'docx')
  await toDocMsg(m, fmt)
}

// ---------- D164 出稿子系统：产物卡上的「换模板 / 导出为… / 修改」 ----------
// 只对新出稿产物（source_kind=docstudio）显示；旧路径产物（无该字段 / legacy）不显示，
// 悬停卡片可见说明。三个动作弹窗在 DocStudioOps 组件里，点击时才查 /api/docs/{id} 拿权威 can_*。
const DS_ACTION_TEXT = { restyle: '换模板', export: '导出', revise: '修改' }
const sysNotes = ref([])          // 动作提交后的系统小字（本会话内的回执，刷新后以产物卡与审计为准）
const dsOps = ref(null)
let dsTargetMsg = null            // 提交成功后要把哪条消息的产物卡更新为新任务
/** 新出稿产物才有三个明确操作（文件型产物 src=file 永远没有） */
const canDocOps = a => !!a && !a.src && !!a.id && a.source_kind === 'docstudio'
/** 卡片悬停提示；旧版出稿产物顺带说明为什么没有换模板 / 修改入口 */
function artTitle(a) {
  const base = canPreview(a) ? '预览' : '在产物区打开'
  if (a && !a.src && a.id && a.source_kind !== 'docstudio') return base + '（这份是旧版出的，重新生成后才能换模板 / 改内容）'
  return base
}
function openDocOp(action, m) {
  if (!m.artifact?.id) return
  dsTargetMsg = m
  dsOps.value?.open(action, m.artifact)
}
/** 动作提交成功：产物卡更新为新任务（排队 / 可下载走现有产物机制），对话区追加一条系统小字 */
function onDsSubmitted({ action, job }) {
  const label = DS_ACTION_TEXT[action] || action
  const m = dsTargetMsg
  dsTargetMsg = null
  if (m && m.artifact && job?.id != null) {
    m.artifact = { ...m.artifact, id: job.id, name: job.name || m.artifact.name,
      ext: (job.ext || m.artifact.ext || 'docx').toLowerCase(),
      label: job.label || '', style: job.style || m.artifact.style, wm: m.artifact.wm,
      queue: Number(job.queue_pos) || 0, source_kind: 'docstudio', note: '' }
    if (!disposed && msgs.value.includes(m)) openArt(m.artifact)
  }
  sysNotes.value.push(`已提交${label}（任务号 ${job?.id ?? '—'}），完成后可下载`)
  if (!disposed) nextTick(() => logEl.value?.scrollTo({ top: 1e9 }))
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
  localStorage.removeItem('hh_think')   // D155：深度模式开关已去掉，清掉旧版留下的状态
  await store.loadConvs()
  await loadSelectors()
  try { stylePacks.value = (await api('/api/styles', { silent: true })).styles || [] } catch (e) { /* 空目录=默认版式 */ }
  const qk = Number(route.query.kb)
  const cv = Number(route.query.conv)
  const rq = String(route.query.q || '')
  // 草稿恢复：无直达参数时，把上次未发送的输入/附件/上下文原样找回来
  // （此前写的是 cv <= 0：没带 conv 参数时 Number(undefined) 是 NaN，条件恒假，恢复从未触发——D125 实际没生效）
  // D153：先恢复草稿、再套路由参数——此前顺序反了，从「专家 / 技能」页点「用这个专家」进来（不带示例时），
  // 草稿里的旧选择会把刚选的技能 / 专家覆盖掉
  if (!(cv > 0) && !rq) restoreDraft()
  if (qk > 0 && kbOptions.value.some(k => k.id === qk)) kbSels.value = [qk]
  const a = route.query.assistant
  if (a && (store.expertOf(a) || String(a).startsWith('agent:'))) scene.value = a
  if (store.expertOf(scene.value)?.needKb && !kbSels.value.length) setKbs(kbOptions.value.map(k => k.id))
  // D156：从「专家」页点进来的是绑定了知识库的自建专家 → 预选它的库（看得见的那部分），省得再手选
  const bound = customAssistants.value.find(x => 'agent:' + x.id === scene.value)?.kb_ids || []
  const boundVisible = bound.filter(id => kbOptions.value.some(k => k.id === id))
  if (boundVisible.length && !kbSels.value.length) setKbs(boundVisible)
  if (route.query.skill) skillSel.value = String(route.query.skill)
  // 侧栏 / 工作台直达：带 conv 打开该任务本身
  if (cv > 0) { await openConv(cv); return }
  // 知识库页「总结本库」等入口：带 kb+q 直达即问（只带 q 则仅预填，不自动发送）
  if (rq) { q.value = rq; if (qk > 0) send(); else nextTick(() => heroBox.value?.focus()) }
})
</script>
<style scoped>
/* 容器查询锚点：产物区按对话区可用宽度决定「并排 / 压窄 / 浮层」三档。
   .wgrid 才是网格容器（D141）：容器查询选不中容器自身，所以 .work 只做 container-type，
   由内层 .wgrid 分列——新任务页 / 任务页共用根级的同一个产物区 <aside>，面板打开才分列 */
.work { height: 100%; container-type: inline-size; }
.wgrid { height: 100%; display: grid; grid-template-columns: minmax(0, 1fr) 0; }
.wgrid.panel { grid-template-columns: minmax(0, 1fr) minmax(380px, 44%); }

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
.task { height: 100%; min-width: 0; min-height: 0; }
.conv { display: flex; flex-direction: column; min-width: 0; min-height: 0; height: 100%; }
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
.ufile.link { cursor: pointer; }
.ufile.link:hover, .ufile.link:focus-visible { background: rgba(var(--hh-primary-rgb), .12); color: var(--hh-primary); outline: none; }
/* D153：这轮提问带的技能 / 专家 */
.ufile.role { margin-right: 4px; color: var(--hh-primary); background: rgba(var(--hh-primary-rgb), .08); }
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
.truncbox { display: flex; align-items: center; gap: 8px; margin-top: 10px; padding: 8px 12px; border: 1px solid var(--el-color-warning-light-5);
  border-radius: 10px; background: var(--el-color-warning-light-9); color: var(--el-color-warning-dark-2); font-size: 13px; }
.truncbox span { flex: 1; min-width: 0; }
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
.artnote { margin-top: 6px; font-size: 12px; line-height: 1.5; color: var(--hh-text2); }
/* D164 产物卡上的出稿操作（换模板 / 导出为… / 修改）与动作回执小字 */
.artops { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.artop { padding: 3px 12px; border: 1px solid var(--hh-border); border-radius: 999px; background: var(--hh-surface);
  color: var(--hh-text2); font-family: inherit; font-size: 12px; cursor: pointer;
  transition: border-color var(--hh-t) var(--hh-ease), color var(--hh-t) var(--hh-ease), background-color var(--hh-t) var(--hh-ease); }
.artop:hover, .artop:focus-visible { border-color: var(--hh-primary); color: var(--hh-primary); background: var(--hh-primary-tint); outline: none; }
.sysnote { font-size: 12px; line-height: 1.6; color: var(--hh-text2); }
.sysnote::before { content: "· "; color: var(--hh-text3); }
/* 操作行 */
.ops { display: flex; align-items: center; gap: 2px; margin-top: 6px; margin-left: -6px; }
.hh-iconbtn.is-set { color: var(--hh-primary); }   /* D141：已选非默认版式时画笔高亮 */
.suggest { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.suggest .hh-entry { font-size: 12.5px; }
/* 输入条 */
.composer { flex: none; padding: 4px 18px 0; }
/* D151 工作文件提示行：输入框上方一行小字，文件名可点开 */
.wfile { flex: none; display: flex; align-items: center; gap: 6px; padding: 6px 20px 0; font-size: 12px; color: var(--hh-text3);
  min-width: 0; }
.wfile .wf { flex: none; max-width: 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding: 0; border: 0; background: none;
  cursor: pointer; font: inherit; color: var(--hh-primary); }
.wfile .wf:hover, .wfile .wf:focus-visible { text-decoration: underline; }
.wfile .whint { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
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
/* 图片 / 文本类附件内联看；文本概览提示条（转换组件缺失时后端退到抽文本） */
.pimg { flex: 1; min-height: 0; max-width: 100%; object-fit: contain; margin: 12px auto; background: var(--hh-raised); }
.ptext { flex: 1; margin: 0; padding: 14px 18px; overflow: auto; white-space: pre-wrap; word-break: break-all;
  font: 12px/1.7 var(--hh-mono, Consolas, monospace); color: var(--hh-ink); background: var(--hh-raised); }
.rnote { padding: 6px 12px; font-size: 12px; line-height: 1.5; color: var(--hh-warning, #b7791f); background: rgba(183, 121, 31, .08); border-bottom: 1px solid var(--hh-border); }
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
  .wgrid.panel { grid-template-columns: minmax(0, 1fr) minmax(320px, 46%); }
  .log { padding: 6px 28px 12px; }
}
@container (max-width: 780px) {
  .wgrid { display: block; position: relative; }   /* 脱离 grid：产物区改为浮层（新任务页 / 任务页同一套） */
  .res { position: absolute; top: 0; right: 0; bottom: 0; z-index: 5; width: min(520px, calc(100% - 56px));
    border-left: 1px solid var(--hh-border-strong); box-shadow: var(--hh-shadow-md); }
  .log { padding: 6px 18px 12px; }
  .greet { font-size: 26px; }
}
</style>
