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

      <!-- D146 内置提示词：拼在每个对话系统提示词的最前面（身份 / 口径 / 禁忌），留空保存＝恢复默认 -->
      <div class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>内置提示词</h3>
          <span class="hh-hint" style="margin-top:0;flex:1;min-width:0">拼在每个对话的系统提示词最前面；身份说明放这里，例如用户问「你是谁」时按它回答</span>
          <el-button size="small" :disabled="!bp.custom" :loading="bpSaving" @click="resetBuiltinPrompt">恢复默认</el-button>
          <el-button type="primary" size="small" :loading="bpSaving" :disabled="bp.text === bp.loaded" @click="saveBuiltinPrompt">保存</el-button>
        </div>
        <div class="hh-hint" style="margin-bottom:10px">
          对所有对话生效，下一轮提问立即生效；写明身份、口径与禁忌；留空保存＝恢复默认；过长会占用模型的上下文。
        </div>
        <el-input v-model="bp.text" type="textarea" :rows="7" :maxlength="bp.max_chars || 2000" show-word-limit :placeholder="bp.default" />
      </div>

      <!-- D149 选库口径：选了知识库、库内却没检索到相关内容时，强档模型怎么答（下一轮即生效） -->
      <div class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>选库口径</h3>
          <span class="hh-hint" style="margin-top:0;flex:1;min-width:0">用户选定了知识库、其中却没有检索到相关内容时，强档模型怎么回答</span>
        </div>
        <el-radio-group v-model="scopeMode" size="small" :disabled="!scopeOpts.length" @change="setScopeMode">
          <el-radio-button v-for="o in scopeOpts" :key="o.value" :value="o.value"
                           :title="o.value === scopeDefault ? '默认' : ''">{{ o.value === 'answer' ? '说明库内无依据后可简答' : '只说明库内没有' }}{{ o.value === scopeDefault ? '（默认）' : '' }}</el-radio-button>
        </el-radio-group>
        <div class="hh-hint" style="margin-top:8px">
          {{ scopeDesc }}
        </div>
      </div>

      <!-- D159 出稿分工：做 PPT / 写文稿走「规划 → 按章撰写 → 审校 → 排版」流水线——复杂模型规划与审校、快速模型按章撰写；
           「自动」位上的出稿类请求也改用快速模型。简单任务用快模型、复杂任务用强模型（用户 12-03 口径） -->
      <div class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>出稿分工</h3>
          <span class="hh-hint" style="margin-top:0;flex:1;min-width:0">做 PPT / 写文稿不再是一次生成：复杂模型规划与审校、快速模型按章撰写、平台排版校对</span>
          <el-button type="primary" size="small" :loading="dgSaving" :disabled="!dgDirty" @click="saveDocgen">保存</el-button>
        </div>
        <div class="frow2">
          <el-form-item label="复杂任务模型（规划 / 审校）">
            <el-select v-model="dg.complex" clearable placeholder="默认（账号默认模型）" style="width:100%" :disabled="!dg.loaded">
              <el-option v-for="m in dg.options" :key="'c' + m" :value="m" :label="m" />
            </el-select>
          </el-form-item>
          <el-form-item label="快速任务模型（按章撰写）">
            <el-select v-model="dg.fast" clearable placeholder="默认（注册表首项）" style="width:100%" :disabled="!dg.loaded">
              <el-option v-for="m in dg.options" :key="'f' + m" :value="m" :label="m" />
            </el-select>
          </el-form-item>
        </div>
        <div class="hh-hint" style="display:flex;align-items:center;gap:12px;margin-top:2px;flex-wrap:wrap">
          <el-switch v-model="dg.enabled" :disabled="!dg.loaded" /><span>演示流水线（关＝退回「一次生成 Markdown 再排版」）</span>
          <span>停在「自动」位做 PPT / 写文稿时，也改用快速任务模型。</span>
          <span v-if="dg.loaded">不设时的默认：复杂 = {{ dg.defaults.complex || '（无可用模型）' }} · 快速 = {{ dg.defaults.fast || '（无可用模型）' }}</span>
        </div>
        <div class="hh-hint" style="margin-top:4px">出稿时按这里的分工选模型（规划与审校用复杂任务模型、撰写用快速任务模型）；对话里手选的模型只在上面两项都不可用时兜底。</div>
        <!-- D163：库里存着、但已不在对话名单里的分工模型（离线部署整库迁移带来的外联模型 / 已停用 / 未对该账号开放）——
             这种值不生效，下拉里却还挂着这个名字；据实说清「实际用谁」，并提示保存后这一项恢复默认 -->
        <el-alert v-if="dgMissingText" type="warning" :closable="false" show-icon :title="dgMissingText" style="margin-top:6px" />
      </div>

      <!-- D164 新出稿：对话出稿走「先判意图 → 写 Markdown 源 → 内置模板渲染」，默认关（关＝行为与现在完全一致）。
           仅系统管理员；403 / 接口未上线时整卡置灰并提示「接口未就绪」，不报红 -->
      <div class="hh-card hh-card--roomy panel" :class="{ off: !ds.ready }">
        <div class="phd">
          <h3>新出稿（对话出稿走 Markdown 源 + 模板渲染）</h3>
          <span class="hh-hint" style="margin-top:0;flex:1;min-width:0">打开后新出稿的产物卡上有「换模板 / 导出为… / 修改」三个明确操作</span>
          <el-switch v-model="ds.enabled" :loading="dsSaving" :disabled="!ds.ready || dsSaving" @change="setDsEnabled" />
        </div>
        <div class="hh-hint" style="margin-bottom:6px">打开后，对话里点名出文件的话先判意图，写稿只写 Markdown 内容，版式由内置模板决定。</div>
        <div class="hh-hint" style="margin:0">
          关闭时出稿行为与现在完全一致（默认关）。<template v-if="!ds.ready">接口未就绪：新版出稿服务未上线或当前账号无权管理，开关暂不可用。</template>
        </div>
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
        <!-- 对话负载（D137）：服务重启以来在内存里累计，重启清零 -->
        <div v-if="st.chat" class="hh-card card" :class="st.chat.inflight ? 'warn' : 'ok'"><div class="lb">对话负载</div>
          <div class="v">{{ st.chat.inflight }} 在答 · {{ st.chat.queue }} 排队</div>
          <div class="z" :title="finishTip(st.chat.finished)">首字中位 {{ fmtMs(st.chat.ttft_ms?.p50) }} · P95 {{ fmtMs(st.chat.ttft_ms?.p95) }} · 空答 {{ fmtPct(st.chat.empty_rate) }}</div>
        </div>
        <!-- 知识库检索（D161）：库里现有向量是真是伪、有没有配重排、无专用模型的强化是否生效——只看配置与现有向量，不探测端点 -->
        <div v-if="st.retrieval" class="hh-card card" :class="st.retrieval.vectors === 'pseudo' ? 'warn' : 'ok'">
          <div class="lb">知识库检索</div>
          <div class="v">{{ RETR_MODE[st.retrieval.mode] || st.retrieval.mode }}</div>
          <div class="z">{{ RETR_VEC[st.retrieval.vectors] || st.retrieval.vectors }} · {{ st.retrieval.rerank ? '有重排' : '无重排' }} · {{ st.retrieval.boost ? '无模型强化已生效' : '原路径' }}<template v-if="st.retrieval.policy !== 'auto'">（{{ st.retrieval.policy }}）</template></div>
        </div>
      </div>
      <!-- 登录来源探测（2026-12-04，打分 5-7）：最近 100 次成功登录的来源 IP 去重数为 1 且
           登录条数达到门槛（后端 login_ips.hint_min，防单人单机误报）时提示——所有来源相同
           多半是前置了反向代理但没配 HANHAI_TRUSTED_PROXY，登录锁定会退化成按用户名计 -->
      <el-alert v-if="st.login_ips && st.login_ips.logins >= st.login_ips.hint_min && st.login_ips.distinct === 1"
                type="warning" :closable="false" show-icon style="margin-bottom:10px"
                title="所有登录来源相同：可能前置了反向代理但没配 HANHAI_TRUSTED_PROXY，登录锁定会退化成按用户名计。" />
      <!-- D150 沙箱：出文件 / 格式转换 / 运行代码共用的执行池——几人在用、谁在用、限额、清扫、隔离等级 -->
      <div v-if="sb" class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>沙箱</h3>
          <span class="hh-hint" style="margin-top:0;flex:1;min-width:0">出文件、转换格式、运行代码共用的执行池：到上限的任务先排队（排队中看得到位置），队列满了明确拒绝</span>
          <el-button size="small" :loading="sbBusy" @click="sweepNow">立即清扫</el-button>
          <el-button size="small" @click="loadSandbox">刷新</el-button>
        </div>
        <div class="cards" style="margin-bottom:10px">
          <div class="hh-card card" :class="sb.running >= sb.total_cap ? 'warn' : 'ok'">
            <div class="lb">正在使用</div>
            <div class="v">{{ sb.users }} 人 · {{ sb.running }}/{{ sb.total_cap }} 在跑</div>
            <div class="z">{{ sb.queued }} 个在排队（队列上限 {{ sb.queue_max }}，最多等 {{ sb.wait_s }} 秒）</div>
          </div>
          <div class="hh-card card">
            <div class="lb">各类在跑 / 上限</div>
            <div class="v sbv">{{ kindLine }}</div>
            <div class="z">每人同时 {{ sb.per_user.running }} 个在跑、最多 {{ sb.per_user.queued }} 个排队</div>
          </div>
          <div class="hh-card card">
            <div class="lb">隔离等级</div>
            <div class="v sbv">{{ sb.isolation?.label || '—' }}</div>
            <div class="z" :title="sb.isolation?.detail">{{ sb.isolation?.detail || '' }}{{ sb.converters?.libreoffice ? ' · 已装 LibreOffice' : ' · 未装 LibreOffice（预览退文本概览）' }}</div>
          </div>
        </div>
        <div v-if="sb.running_jobs?.length || sb.waiting_jobs?.length" class="sbjobs">
          <div v-for="j in sb.running_jobs" :key="'r' + j.id" class="sbjob"><b>{{ j.owner }}</b><span>{{ j.kind_label }}</span><span class="hh-hint sblabel">{{ j.label }}</span><span class="z">已跑 {{ j.since_s }} 秒</span></div>
          <div v-for="j in sb.waiting_jobs" :key="'w' + j.id" class="sbjob"><b>{{ j.owner }}</b><span>{{ j.kind_label }}</span><span class="hh-hint sblabel">{{ j.label }}</span><span class="z">排队第 {{ j.position }} 位 · 已等 {{ j.since_s }} 秒</span></div>
        </div>
        <div v-else class="hh-hint" style="margin-bottom:10px">此刻没有任务在使用沙箱（服务重启以来：完成 {{ sb.recent_done }} · 失败 {{ sb.recent_failed }}）。</div>
        <div class="sec">限额（按这台机器调，保存后下一轮生效）</div>
        <div class="sblimits">
          <label>同时在跑总数<el-input-number v-model="sbForm.total" :min="1" :max="64" size="small" controls-position="right" /></label>
          <label v-for="k in SB_KINDS" :key="k[0]">{{ k[1] }}并发<el-input-number v-model="sbForm.caps[k[0]]" :min="1" :max="64" size="small" controls-position="right" /></label>
          <label v-for="k in SB_KINDS" :key="'m' + k[0]">{{ k[1] }}内存 (MB)<el-input-number v-model="sbForm.mem_mb[k[0]]" :min="64" :max="16384" :step="64" size="small" controls-position="right" /></label>
          <label>队列上限<el-input-number v-model="sbForm.queue_max" :min="0" :max="512" size="small" controls-position="right" /></label>
          <label>最多等（秒）<el-input-number v-model="sbForm.wait_s" :min="5" :max="3600" size="small" controls-position="right" /></label>
          <label>每人同时在跑<el-input-number v-model="sbForm.per_user_running" :min="1" :max="8" size="small" controls-position="right" /></label>
          <label>每人最多排队<el-input-number v-model="sbForm.per_user_queued" :min="0" :max="32" size="small" controls-position="right" /></label>
          <label>孤儿目录保留（分）<el-input-number v-model="sbForm.workdir_ttl_min" :min="5" :max="1440" size="small" controls-position="right" /></label>
          <label>代码工坊临时（时）<el-input-number v-model="sbForm.codelab_tmp_hours" :min="1" :max="720" size="small" controls-position="right" /></label>
          <label>预览缓存上限 (GB)<el-input-number v-model="sbForm.preview_cache_gb" :min="0" :max="1024" size="small" controls-position="right" /></label>
        </div>
        <div class="sbact">
          <el-button type="primary" size="small" :loading="sbSaving" @click="saveSandboxLimits(false)">保存限额</el-button>
          <el-button size="small" :loading="sbSaving" @click="saveSandboxLimits(true)">恢复默认</el-button>
          <span class="hh-hint" style="margin:0">产物与附件不参与清扫</span>
        </div>
        <div class="hh-hint" style="margin:0">
          磁盘：预览缓存 {{ fmtKB(sb.disk?.preview) }} · 代码工坊工作区 {{ fmtKB(sb.disk?.codelab) }} · 对话附件 {{ fmtKB(sb.disk?.chat) }} · 产物 {{ fmtKB(sb.disk?.artifacts) }}
          <template v-if="sb.last_sweep?.at">；上次清扫 {{ sb.last_sweep.at }}（工作目录 {{ sb.last_sweep.workdirs }} · 临时文件 {{ sb.last_sweep.codelab_tmp }} · 预览缓存 {{ sb.last_sweep.preview_files }} 个 · 登记行 {{ sb.last_sweep.rows }}）</template>
          <template v-else>；本进程还没清扫过（启动后首个调度周期跑一次，之后约每 10 分钟一次）</template>
        </div>
      </div>
      <!-- D116：坐席授权面板下线（用户拍板不启用）；后端 F9 机制保留 -->
      <div class="hh-card hh-card--roomy panel">
        <div class="phd">
          <h3>备份与恢复</h3>
          <div class="wmrow" title="导出 Word / PDF / PPT / Excel 时附加操作人水印（D139）：始终附加＝涉密基线；用户可选＝对话框出现「水印」开关；不附加＝全部不带（审计仍记录）">
            <span class="wmlb">文档水印</span>
            <el-radio-group v-model="docWm" size="small" @change="setDocWm">
              <el-radio-button value="always">始终附加</el-radio-button>
              <el-radio-button value="optional">用户可选</el-radio-button>
              <el-radio-button value="off">不附加</el-radio-button>
            </el-radio-group>
          </div>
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
 *  D110 生产化：开箱引导三步检查（推理/建库/授权）；模拟话术改商用话术；DB 引擎如实显示。
 *  D146：内置提示词面板（拼在每个对话系统提示词最前面，sys 可改，留空＝恢复默认）。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { RefreshRight } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { confirmDanger } from '../ui'
const restoring = ref(false), delBusy = ref(-1)   // 恢复数据库 / 删除模型 的进行中标志
import { api, setDocWm as setDocWmApi, getBuiltinPrompt, setBuiltinPrompt,
  getKbScopeMode, setKbScopeMode, getSysSandbox, setSandboxLimits, sweepSandbox,
  getDocgenSettings, setDocgenSettings, getDocstudioSettings, setDocstudioSettings } from '../api'
import store from '../store'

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
const RETR_MODE = { 'hybrid+rerank': '语义 + 词面 + 重排', hybrid: '语义 + 词面', lexical: '仅词面（伪向量）' }   // D161 知识库检索档位
const RETR_VEC = { true: '真向量', pseudo: '伪向量（没配向量模型）', mixed: '真伪向量混存（待重建向量）', none: '库里还没有切片' }
const isExternalUrl = computed(() => {
  const u = (mdl.value.base_url || '').trim()
  return !!u && !u.includes('127.0.0.1') && !u.includes('localhost')
    && !/^http:\/\/10\./.test(u) && !/^http:\/\/192\.168\./.test(u)
})
const mdl = ref({ name: '', type: 'chat', enabled: true, is_default: false, note: '', allowed_users: [],
                  base_url: '', api_key_env: '', context_len: 0, max_tokens: 0, fallback: '', tier: '' })
const userOptions = ref([]), keyStatus = ref({})
const offlineMode = ref(false), wmOn = ref(true), docWm = ref('always')   // D39 离线基线 / 全局水印；D139 文档水印策略
let wmSet = true, docWmSet = 'always'   // 服务端确认过的水印值：保存失败时把开关 / 单选拨回去（v-model 在 change 之前就已改成新值，届时读不到旧值）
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

const fmtMs = ms => ms == null ? '—' : ms >= 10000 ? (ms / 1000).toFixed(0) + ' 秒' : (ms / 1000).toFixed(1) + ' 秒'
const fmtPct = r => r == null ? '—' : (r * 100).toFixed(1) + '%'
/** 结束原因的悬停明细：答完 / 取消 / 空输出 / 出错 / 平台直接作答 */
function finishTip(f) {
  const names = { completed: '答完', cancelled: '取消', empty: '空输出', error: '出错', canned: '平台直接作答' }
  return Object.keys(f || {}).map(k => `${names[k] || k} ${f[k]}`).join(' · ') || '本次运行以来还没有对话'
}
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
  loadSandbox()                                       // D150：沙箱面板（非 sys 时接口 403，面板不显示）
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
  loadBuiltinPrompt()                          // D146：内置提示词（接口自己吞错：非 sys / 旧后端时面板留空）
  loadDocgen()                                 // D159：出稿分工（同上，整卡不可点）
  loadDocstudio()                              // D164：新出稿开关（403 / 未上线时整卡置灰提示「接口未就绪」）
  loadScopeMode()                              // D149：选库口径（同上，非 sys 时单选不可点）
  sbTimer = setInterval(() => { if (tab.value === 'ops' && sb.value) loadSandbox() }, 10000)   // D150：运维页签上每 10 秒刷新沙箱占用
  try {
    const me = await api('/api/me')           // D39：全局水印开关回显（只在切换时写）；D139 文档水印策略同
    wmOn.value = wmSet = me.wm !== false
    docWm.value = docWmSet = me.doc_wm || 'always'
  } catch (e) { /* */ }
})

/** D39 全局水印开关：涉密防截屏溯源；改动写审计、全员即时生效（下次 /api/me 后）。
 *  保存失败拨回已生效的值：el-switch 的 v-model 先变、change 后到，旧值得另记 */
async function setWm(on) {
  try { await api('/api/admin/wm', { method: 'POST', body: { on } }); wmSet = on }
  catch (e) { ElMessage.error(String(e.message || e)); wmOn.value = wmSet }
}

/** D139 文档水印策略（always / optional / off）：改审计 + 写 Setting；对话内的「水印」胶囊按 /api/me 的 doc_wm 显示。
 *  保存失败把单选拨回已生效的值（原写法 docWm.value = docWm.value 是空操作，界面停在没生效的那一档上） */
async function setDocWm(mode) {
  try {
    const r = await setDocWmApi(mode)
    docWm.value = r.doc_wm || mode
    docWmSet = docWm.value
    store.loadMe().catch(() => {})             // 对话框里的「水印」胶囊按 /api/me 的 doc_wm 显示，刷新一下让 Chat 页立即跟上
    ElMessage.success('文档水印：' + ({ always: '始终附加', optional: '用户可选', off: '不附加' }[docWm.value] || docWm.value))
  } catch (e) { ElMessage.error(String(e.message || e)); docWm.value = docWmSet }
}

// D146 内置提示词：text=输入框内容；loaded=已生效的文本（与 text 相同时「保存」不可点）；
// custom=已保存的自定义文本（空＝未配置，「恢复默认」不可点）；default=内置默认（输入框占位 / 恢复的目标）
const bp = reactive({ text: '', loaded: '', custom: '', default: '', max_chars: 2000 })
const bpSaving = ref(false)
async function loadBuiltinPrompt() {
  try {
    const r = await getBuiltinPrompt()
    bp.text = bp.loaded = r.text || ''
    bp.custom = r.custom || ''
    bp.default = r.default || ''
    bp.max_chars = r.max_chars || 2000
  } catch (e) { /* 非 sys / 旧后端：面板留空，两个按钮都不可点 */ }
}
async function saveBuiltinPrompt() {
  bpSaving.value = true
  try {
    const r = await setBuiltinPrompt(bp.text)
    bp.text = bp.loaded = r.text || ''
    bp.custom = r.custom || ''
    ElMessage.success('内置提示词已保存，下一轮提问起生效')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { bpSaving.value = false }
}
async function resetBuiltinPrompt() {
  bpSaving.value = true
  try {
    const r = await setBuiltinPrompt('')
    bp.text = bp.loaded = r.text || r.default
    bp.custom = r.custom || ''
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { bpSaving.value = false }
}

// D149 选库口径：mode=单选当前值；loaded=已生效的值（保存失败拨回）；opts=可选项（label 是后端给的完整说明）
const scopeMode = ref(''), scopeLoaded = ref(''), scopeOpts = ref([]), scopeDefault = ref('')
const scopeBusy = ref(false)
const scopeDesc = computed(() => scopeOpts.value.find(o => o.value === scopeLoaded.value)?.label
  ? `当前生效（${scopeLoaded.value === scopeDefault.value ? '默认' : '自定义'}）：${scopeOpts.value.find(o => o.value === scopeLoaded.value).label}。`
    + (scopeLoaded.value === 'answer' ? '先说明所选知识库里没有相关内容；稳定常识可按库外知识简答并标注，实时信息与本单位的制度、数字、条款不答不编。'
                                       : '只说明所选知识库里没有相关内容，不按常识作答；一般性问题请用户清空知识库范围后再问。')
    : '')
async function loadScopeMode() {
  try {
    const r = await getKbScopeMode()
    scopeMode.value = scopeLoaded.value = r.mode || 'answer'
    scopeDefault.value = r.default || 'answer'
    scopeOpts.value = r.options || []
  } catch (e) { /* 非 sys / 旧后端：单选不可点 */ }
}
async function setScopeMode(mode) {
  scopeBusy.value = true
  try {
    const r = await setKbScopeMode(mode)
    scopeMode.value = scopeLoaded.value = r.mode || mode
    ElMessage.success('选库口径已保存，下一轮提问起生效')
  } catch (e) { ElMessage.error(String(e.message || e)); scopeMode.value = scopeLoaded.value } finally { scopeBusy.value = false }
}

// D159 出稿分工：complex / fast = 两个下拉的当前值；enabled = 演示流水线开关；loaded 标志 = 后端给了数据（非 sys / 旧后端时整卡不可点）；
// snap = 已生效的那一份（与当前选择不同时「保存」可点）
// D163：effective = 按存着的值此刻实际会用的模型；missing = 哪一项存着但已不在对话名单（不生效）——旧后端不回这两项时按空算
const dg = ref({ loaded: false, enabled: true, complex: '', fast: '', options: [], defaults: {}, effective: {}, missing: {} })
const dgSnap = ref(''), dgSaving = ref(false)
const dgKey = v => JSON.stringify([v.complex || '', v.fast || '', v.enabled !== false])
const dgDirty = computed(() => dg.value.loaded && dgKey(dg.value) !== dgSnap.value)
const DG_ROLE_LABEL = { complex: '规划 / 审校', fast: '按章撰写' }
const dgMissingText = computed(() => ['complex', 'fast']
  .filter(r => dg.value.loaded && dg.value.missing && dg.value.missing[r] && dg.value[r])
  .map(r => `「${dg.value[r]}」当前不在对话模型名单里（未注册、已停用或离线被阻断），${DG_ROLE_LABEL[r]}实际用 ${(dg.value.effective || {})[r] || '（无可用模型）'}；点「保存」后这一项恢复为默认`)
  .join(' '))
function dgTake(r) {
  dg.value = { loaded: true, enabled: r.enabled !== false, complex: r.complex || '', fast: r.fast || '',
    options: r.options || dg.value.options || [], defaults: r.defaults || dg.value.defaults || {},
    effective: r.effective || {}, missing: r.missing || {} }
  dgSnap.value = dgKey(dg.value)
}
async function loadDocgen() {
  try {
    dgTake(await getDocgenSettings())
  } catch (e) { /* 非 sys / 旧后端：整卡不可点 */ }
}
async function saveDocgen() {
  dgSaving.value = true
  try {
    dgTake(await setDocgenSettings({ complex: dg.value.complex, fast: dg.value.fast, enabled: dg.value.enabled }))
    ElMessage.success('出稿分工已保存，下一轮提问起生效')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { dgSaving.value = false }
}

// D164 新出稿开关：enabled = 开关当前值；ready = 接口给过数据（403 / 未上线时整卡置灰提示「接口未就绪」，不报红）
const ds = ref({ ready: false, enabled: false })
const dsSaving = ref(false)
async function loadDocstudio() {
  try {
    const r = await getDocstudioSettings()
    ds.value = { ready: true, enabled: !!r.enabled }
  } catch (e) { ds.value = { ready: false, enabled: false } }
}
async function setDsEnabled(on) {
  dsSaving.value = true
  try {
    const r = await setDocstudioSettings(on)
    ds.value = { ready: true, enabled: !!r.enabled }
    ElMessage.success(`新出稿已${r.enabled ? '打开' : '关闭'}，下一轮出稿起生效`)
  } catch (e) {
    ElMessage.error(String(e.message || e))
    ds.value.enabled = !ds.value.enabled   // 保存失败把开关拨回
  } finally { dsSaving.value = false }
}

// D150 沙箱面板：sb=接口全貌；sbForm=限额表单（与 sb.limits 同步）；SB_KINDS=四类任务的 (值, 中文名)
const sb = ref(null), sbBusy = ref(false), sbSaving = ref(false)
let sbTimer = null
onBeforeUnmount(() => { if (sbTimer) { clearInterval(sbTimer); sbTimer = null } })
const SB_KINDS = [['render', '文档渲染'], ['convert', '格式转换'], ['script', '模型脚本'], ['codelab', '代码运行']]
const sbForm = reactive({ caps: {}, mem_mb: {}, total: 5, queue_max: 32, wait_s: 120, per_user_running: 1, per_user_queued: 3,
  workdir_ttl_min: 60, codelab_tmp_hours: 72, preview_cache_gb: 5 })
function fillSbForm(l) {
  if (!l) return
  for (const k of ['total', 'queue_max', 'wait_s', 'per_user_running', 'per_user_queued', 'workdir_ttl_min', 'codelab_tmp_hours', 'preview_cache_gb']) sbForm[k] = l[k]
  for (const [k] of SB_KINDS) { sbForm.caps[k] = l.caps?.[k] ?? 1; sbForm.mem_mb[k] = l.mem_mb?.[k] ?? 256 }
}
const sbPatch = () => ({ total: sbForm.total, queue_max: sbForm.queue_max, wait_s: sbForm.wait_s,
  per_user_running: sbForm.per_user_running, per_user_queued: sbForm.per_user_queued,
  workdir_ttl_min: sbForm.workdir_ttl_min, codelab_tmp_hours: sbForm.codelab_tmp_hours, preview_cache_gb: sbForm.preview_cache_gb,
  caps: { ...sbForm.caps }, mem_mb: { ...sbForm.mem_mb } })
const kindLine = computed(() => SB_KINDS.map(([k, n]) =>
  `${n} ${sb.value?.by_kind?.running?.[k] ?? 0}/${sb.value?.by_kind?.cap?.[k] ?? 0}`).join(' · '))
async function loadSandbox() {
  try { sb.value = await getSysSandbox(); fillSbForm(sb.value.limits) } catch (e) { sb.value = null }
}
async function saveSandboxLimits(reset) {
  sbSaving.value = true
  try {
    const r = await setSandboxLimits(reset ? {} : sbPatch())     // 空 patch＝全部回落默认
    fillSbForm(r.limits)
    // 概览卡上的「x/上限」取自占用快照：保存后立刻重取一次，不等下一个 10 秒轮询（走查时存了 6/3、卡片还显示 5/2）
    if (sb.value) { sb.value.limits = r.limits; await loadSandbox() }
    ElMessage.success(reset ? '沙箱限额已恢复默认，下一轮生效' : '沙箱限额已保存，下一轮生效')
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { sbSaving.value = false }
}
async function sweepNow() {
  sbBusy.value = true
  try {
    const r = await sweepSandbox()
    if (r.view) { sb.value = r.view }
    const p = r.report || {}
    ElMessage.success(`已清扫：工作目录 ${p.workdirs || 0} 个、临时文件 ${p.codelab_tmp || 0} 个、预览缓存 ${p.preview_files || 0} 个、登记行 ${p.rows || 0} 条`)
  } catch (e) { ElMessage.error(String(e.message || e)) } finally { sbBusy.value = false }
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
.panel.off { opacity: .68; }          /* D164：接口未就绪时新出稿卡置灰 */
.panel.off .phd h3 { color: var(--hh-text3); }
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
/* D150 沙箱面板 */
.card .v.sbv { font-size: 15px; line-height: 1.5; }
.sbjobs { display: flex; flex-direction: column; gap: 4px; margin-bottom: 10px; }
.sbjob { display: flex; align-items: center; gap: 10px; font-size: 12.5px; padding: 4px 8px; border-radius: 8px; background: var(--hh-hover); }
.sbjob b { min-width: 72px; }
.sblabel { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin: 0; }
.sblimits { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 8px 14px; margin: 4px 0 10px; }
.sblimits label { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 12.5px; color: var(--hh-text2); }
.sblimits .el-input-number { width: 118px; }
.sbact { display: flex; align-items: center; gap: 6px; margin: 2px 0 8px; }
</style>
