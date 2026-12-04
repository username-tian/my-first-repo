import { pendingStart, pendingEnd } from './pending'
import { pwdGate } from './pwdgate'

const TOKEN_KEY = 'hanhai_token'

export const getToken = () => localStorage.getItem(TOKEN_KEY) || ''
export const setToken = t => localStorage.setItem(TOKEN_KEY, t)
export const clearToken = () => localStorage.removeItem(TOKEN_KEY)

/**
 * 带超时的 fetch（D36）：后端卡死 / 重启窗口 / 连接挂起时，按钮 loading 永远不复位
 * —— 表现就是"点了没反应"。所有请求统一走这里，超时必抛错，界面必定恢复。
 * timeoutMs=0 关闭超时；signal 为外部中止（如对话"停止"），与超时内部信号联动。
 */
export async function fetchT(url, opts = {}, timeoutMs = 120_000, signal = null) {
  const ac = new AbortController()
  let timedOut = false
  const timer = timeoutMs > 0
    ? setTimeout(() => { timedOut = true; ac.abort() }, timeoutMs) : null
  const relay = () => ac.abort()
  if (signal) {
    if (signal.aborted) ac.abort()
    else signal.addEventListener('abort', relay)
  }
  // 全局请求进度条：在途计数（silent=轮询类不计数）；silent 不是 fetch 的参数，取出来不往下传
  const { silent, ...init } = opts
  if (!silent) pendingStart()
  try {
    return await fetch(url, { ...init, signal: ac.signal })
  } catch (e) {
    if (timedOut) throw new Error(`请求超时（${Math.round(timeoutMs / 1000)}s），请重试`)
    throw e
  } finally {
    if (!silent) pendingEnd()
    if (timer) clearTimeout(timer)
    if (signal) signal.removeEventListener('abort', relay)
  }
}

/** 失败响应 → 用户看得懂的一句话（api / chatStream 共用）：detail 是数组（FastAPI 422 校验错）时
 *  逐条取 msg 用「；」拼接（此前显示的是「[object Object]」或裸状态码）；是非空字符串直接用；
 *  都没有退回 fallback（状态码）。429 带 Retry-After（排队已满）时补一句多久后重试。
 *  parsed：调用方已经读过响应体时把 detail 传进来（响应体只能读一次），不传则这里自己读 */
async function failText(res, fallback, parsed) {
  let d = parsed
  if (d === undefined) { try { d = (await res.json()).detail } catch (e) { /* 非 JSON */ } }
  let msg = Array.isArray(d) ? d.map(x => (typeof x === 'string' ? x : x?.msg) || '').filter(Boolean).join('；')
    : (typeof d === 'string' ? d.trim() : '')
  if (!msg) msg = fallback
  const ra = res.status === 429 ? Number(res.headers.get('Retry-After')) : NaN
  if (ra > 0) msg += `（约 ${Math.round(ra)} 秒后可重试）`
  return msg
}

/** 管理员重置了口令的账号拿着受限令牌：除改口令 / 登出 / 本人信息外，接口一律 403 且
 *  detail = { code: 'PWD_MUST_CHANGE', msg }。是这种响应 → 打开全站「请设置新口令」对话框（pwdgate.js），
 *  返回带 code 的错误；不是 → null */
function mustChange(res, d) {
  if (res.status === 403 && d && d.code === 'PWD_MUST_CHANGE') {
    pwdGate.on = true
    return Object.assign(new Error(d.msg || '请先设置新口令'), { code: 'PWD_MUST_CHANGE' })
  }
  return null
}

export async function api(path, opts = {}) {
  const res = await fetchT(path, {
    method: opts.method || 'GET',
    headers: {
      'Content-Type': 'application/json',
      Authorization: 'Bearer ' + getToken()
    },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
    silent: opts.silent
  }, opts.timeoutMs ?? 120_000)
  // 401 = 会话过期 → 踢回登录页；但登录接口本身的 401（密码错误）要走下面的报错分支
  if (res.status === 401 && path !== '/api/auth/login') {
    clearToken()
    pwdGate.on = false       // 令牌已失效，「请设置新口令」也无从设置
    location.href = '/login'
    throw new Error('未登录')
  }
  if (!res.ok) {
    let d
    try { d = (await res.json()).detail } catch (e) { /* 非 JSON */ }
    throw mustChange(res, d) || new Error(await failText(res, String(res.status), d))
  }
  return res.json()
}

/** 改口令（任何登录账号）：{ old_password, new_password } → { ok, msg }。改完旧会话全部失效，须重新登录。
 *  管理员重置口令后的受限令牌只放行这一个写接口（其余接口 403 + PWD_MUST_CHANGE）。 */
export const changePwd = ({ old_password, new_password }) =>
  api('/api/me/password', { method: 'POST', body: { old_password, new_password } })

/** 上传对话附件（沙箱改文件的输入原件），返回 {id, filename}。
 *  opts.warm：对话页传 true——图片上传完即后台预跑视觉理解，首轮提问少等 2 分钟（D134） */
export async function uploadFile(file, opts = {}) {
  const fd = new FormData()
  fd.append('file', file)
  const res = await fetchT('/api/files' + (opts.warm ? '?warm=1' : ''), {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + getToken() },
    body: fd
  }, 300_000)
  if (!res.ok) {
    let msg = '上传失败'
    try { msg = (await res.json()).detail || msg } catch (e) { /* */ }
    throw new Error(String(msg))
  }
  return res.json()
}

/** 把一条回答转成新文档（fmt=docx/pdf/xlsx；style=F-A 样式包 id，空=默认公文版式；
 *  wm=产物水印（D139），仅系统策略为「允许用户选择」时生效，null=交给策略） */
export async function toDoc(msgId, fmt = 'docx', style = '', wm = null) {
  return api('/api/chat/todoc', { method: 'POST', body: { msg_id: msgId, fmt, style, wm } })
}

/** D81 能力面板接真：回答转 PPT / 生成任务 / 导航目录（style/wm 同 toDoc） */
export async function toPpt(msgId, style = '', wm = null) {
  return api('/api/chat/toppt', { method: 'POST', body: { msg_id: msgId, style, wm } })
}

/** D139 文档水印策略（sys）：always=始终附加 / optional=允许用户在对话框选择 / off=全部不附加 */
export async function setDocWm(mode) {
  return api('/api/admin/docwm', { method: 'POST', body: { mode } })
}

/** D146 内置提示词（sys）：拼在每个对话系统提示词的最前面。GET → { text, custom, default, max_chars }，
 *  text=生效文本（custom 为空＝未配置，用内置默认 default） */
export const getBuiltinPrompt = () => api('/api/admin/builtin-prompt')
/** 改内置提示词：{ ok, text, custom }；空 / 全空白＝恢复默认；超 max_chars 后端 400 */
export const setBuiltinPrompt = text => api('/api/admin/builtin-prompt', { method: 'POST', body: { text } })

/** D149 选库口径（sys）：选了知识库、库内却没有相关内容时强档模型怎么答。GET → { mode, default, options:[{value,label}] } */
export const getKbScopeMode = () => api('/api/admin/kb-scope-mode')
/** 改选库口径：mode ∈ answer / strict；空＝恢复默认 */
export const setKbScopeMode = mode => api('/api/admin/kb-scope-mode', { method: 'POST', body: { mode } })

/** D159 出稿分工（sys）：演示流水线开关 + 复杂 / 快速任务模型。GET → { enabled, complex, fast, options:[模型名], defaults:{complex,fast} } */
export const getDocgenSettings = () => api('/api/admin/docgen-settings')
/** 改出稿分工：{ complex, fast, enabled }；模型名空＝恢复默认，须在对话名单内（否则 400） */
export const setDocgenSettings = ({ complex, fast, enabled }) =>
  api('/api/admin/docgen-settings', { method: 'POST', body: { complex: complex || '', fast: fast || '', enabled } })

/** D150 沙箱占用（任何登录用户）：{ running, queued, users, by_kind, total_cap, queue_max, wait_s, per_user, my } */
export const getSandboxUsage = () => api('/api/sandbox/usage')
/** D150 沙箱全貌（sys）：在占用之上多出谁在用、磁盘占用、上次清扫、隔离等级、限额全貌 */
export const getSysSandbox = () => api('/api/sys/sandbox')
/** 改沙箱限额（sys）：patch 是完整的一份（与默认值合并、夹到合法范围） */
export const setSandboxLimits = patch => api('/api/sys/sandbox-limits', { method: 'POST', body: { patch } })
/** 立即清扫一次（sys）：孤儿工作目录 / 代码工坊过期临时目录 / 超容量预览缓存 / 30 天前的登记行；产物与附件不动 */
export const sweepSandbox = () => api('/api/sys/sandbox/sweep', { method: 'POST' })

/** F-B 我的记忆（D98）：列表/增删改/自动蒸馏开关（记忆随账号走，仅本人可见） */
export async function memList() { return api('/api/memory') }
export async function memAdd(content, kind = 'fact') {
  return api('/api/memory', { method: 'POST', body: { content, kind } })
}
export async function memPatch(id, body) {
  return api(`/api/memory/${id}`, { method: 'PATCH', body })
}
export async function memDel(id) { return api(`/api/memory/${id}`, { method: 'DELETE' }) }
export async function memAuto(on) {
  return api('/api/memory/auto', { method: 'POST', body: { on } })
}
export async function genSubmit(kind, body) {
  return api(`/api/gen/${kind}`, { method: 'POST', body })
}
export async function genJobs(kind = '') {
  return api('/api/gen/jobs' + (kind ? `?kind=${kind}` : ''))
}
export async function genDownload(jobId, fallbackName) {
  for (let i = 0; ; i++) {
    const res = await fetchT(`/api/gen/jobs/${jobId}/artifact`, {
      headers: { Authorization: 'Bearer ' + getToken() }
    })
    if (res.ok) {
      const blob = await res.blob()
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob)
      const cd = res.headers.get('content-disposition') || ''
      a.download = decodeURIComponent((cd.match(/filename="?([^";]+)"?/) || [])[1] || fallbackName || '产物')
      a.click()
      setTimeout(() => URL.revokeObjectURL(a.href), 60000)   // D70：延迟 revoke
      return true
    }
    if (res.status === 409 && i < 60) { await new Promise(r => setTimeout(r, 2000)); continue }  // 生成中：视频任务分钟级
    const msg = await res.json().catch(() => ({}))
    throw new Error(msg.detail || `下载失败（${res.status}）`)
  }
}
// D91 下线：navSites（导航视窗）——前端入口与面板开关已随用户反馈移除

/** 409「生成中 / 沙箱排队中」的等待时长：服务端给了 Retry-After 就按它（D150 起排队中的产物会给出位置与建议间隔，
 *  封顶 15 秒），没给按 1.2 秒。默认重试 8 次，最长约 2 分钟——正好覆盖沙箱的排队等待上限 */
function wait409(res) {
  const ra = Number(res.headers.get('Retry-After'))
  return Number.isFinite(ra) && ra > 0 ? Math.min(ra, 15) * 1000 : 1200
}

/** 取沙箱任务产物的字节（产物区内联预览用）。沙箱是异步渲染的：任务刚建好会回 409「生成中」，
 *  按 1.2s 间隔重试（默认 ≤8 次），其余错误码直接抛——否则一键导出会误报"下载失败"。 */
export async function artifactBlob(jobId, tries = 8) {
  for (let i = 0; ; i++) {
    const res = await fetchT('/api/jobs/' + jobId + '/artifact', {
      headers: { Authorization: 'Bearer ' + getToken() }
    })
    if (res.ok) return await res.blob()
    if (res.status === 409 && i < tries) { await new Promise(r => setTimeout(r, wait409(res))); continue }
    let msg = '下载失败：' + res.status
    try { msg = (await res.json()).detail || msg } catch (e) { /* 非 JSON */ }
    throw new Error(String(msg))
  }
}

/** 下载沙箱任务产物（对话转文档共用）。字节获取与重试见 artifactBlob */
export async function downloadArtifact(jobId, fallbackName = '产物.docx', tries = 8) {
  const blob = await artifactBlob(jobId, tries)
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = fallbackName
  a.click()
  // revoke 必须延迟：部分浏览器/内嵌 webview 下载是异步启动的，同步回收 blob 会把下载掐掉
  setTimeout(() => URL.revokeObjectURL(a.href), 60_000)
}

/** 取预览字节（产物区与对话附件共用）：后端按类型给 PDF（Word / PPT / Excel / 老格式经 LibreOffice 转换）、
 *  图片或纯文本。返回 { blob, kind, mode }：kind = pdf | img | text；mode = text 表示「文本概览」
 *  （服务器未装转换组件或转换失败，版式不保真）。409「生成中」同 artifactBlob 节奏重试。 */
export async function previewBlob(url, tries = 8) {
  for (let i = 0; ; i++) {
    const res = await fetchT(url, { headers: { Authorization: 'Bearer ' + getToken() } })
    if (res.ok) {
      return { blob: await res.blob(),
        kind: res.headers.get('X-Preview-Kind') || 'pdf',
        mode: res.headers.get('X-Preview-Mode') || 'native' }
    }
    if (res.status === 409 && i < tries) { await new Promise(r => setTimeout(r, wait409(res))); continue }
    let msg = '预览失败：' + res.status
    try { msg = (await res.json()).detail || msg } catch (e) { /* 非 JSON */ }
    throw new Error(String(msg))
  }
}
export const previewUrl = (src, id) => (src === 'file' ? '/api/files/' + id + '/preview' : '/api/jobs/' + id + '/preview')

/** 取对话附件原件字节（仅上传者与保密员） */
export async function fileBlob(fileId, tries = 8) {
  for (let i = 0; ; i++) {
    const res = await fetchT('/api/files/' + fileId, { headers: { Authorization: 'Bearer ' + getToken() } })
    if (res.ok) return await res.blob()
    if (res.status === 409 && i < tries) { await new Promise(r => setTimeout(r, wait409(res))); continue }
    let msg = '下载失败：' + res.status
    try { msg = (await res.json()).detail || msg } catch (e) { /* 非 JSON */ }
    throw new Error(String(msg))
  }
}

/** 下载对话附件原件 */
export async function downloadFile(fileId, name) {
  const blob = await fileBlob(fileId)
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = name || '附件'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 60_000)
}

/**
 * 消费 /api/chat/stream 的 SSE（fetch 流式读取）
 * opts: { convId, signal, kbIds, skill, scene, asDoc, fileId, fileIds, docTitle, wm }
 */
export async function chatStream(query, onEvent, opts = {}) {
  const res = await fetchT('/api/chat/stream', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: 'Bearer ' + getToken()
    },
    body: JSON.stringify({
      query,
      conv_id: opts.convId ?? null,
      kb_ids: opts.kbIds ?? null,         // null = 检索全部可见库（API 直调默认）；[] = 自由对话（GUI 默认，D66）；[id...] = 指定库
      skill: opts.skill || '',
      scene: opts.scene || '',
      as_doc: !!opts.asDoc,
      file_id: opts.fileId ?? null,
      file_ids: opts.fileIds ?? null,     // D135 一轮多份附件（后端与 file_id 合并去重）
      doc_title: opts.docTitle || '',
      model: opts.model || '',
      model_auto: !!opts.modelAuto,     // D159：停在「自动」位（没手选模型）——出稿类请求这一轮改用出稿分工里的快速模型
      regen: !!opts.regen,
      regen_query: opts.regenQuery || '',  // D86 修复：此前误发 camelCase「regenQuery」，
                                           // ChatIn 无别名配置被 Pydantic 静默丢弃 →
                                           // 编辑重发从未替换旧问题（模型一直答旧文本）
      think: opts.think === true,        // D159：只有调用方明确要思考段才上送。此前写的是 `opts.think !== false`——网页端
                                           // 从不传 think，于是每一轮都在开思考（D155 去掉「深度模式」开关时漏改）。
                                           // 12-03 隔离实例实测：普通问题开思考 9 秒 / 关 4.3 秒，首字 5 秒 / 1.1 秒；
                                           // 长文稿的思考段会吃掉输出预算，正文只写了 1100 token 就被按上限截断
      style: opts.style || '',             // D141 产物版式：任务内选定的样式包 id；''=未选（服务端按点名/继承/文档类型自动判）。
                                            // 别发 null：后端 ChatIn.style 是字符串字段，Pydantic 拒收 null 会 422（D141 回归）
      wm: opts.wm ?? null,                // D139 产物水印：策略 optional 时才由用户决定；其余 null=按策略
      client_pending_id: opts.pendingId || '',   // D140 幂等键：同会话同键的重发不重跑，后端回放既有回答
      caps: opts.caps || null            // D81 能力开关随流上送（后端消费 ctx/i2t）；
                                        // D82 增 agent（强档智能体开关）
    })
  }, 0, opts.signal)   // 连接阶段不设总超时：首包前有检索+思考段（实测 45s+），由空闲看门狗兜底
  // 流式端点出错时返回的是普通 JSON（非 SSE）：不检查会把错误静默吞成"永无回答"
  if (!res.ok) {
    let d
    try { d = (await res.json()).detail } catch (e) { /* 非 JSON */ }
    if (res.status === 401) { clearToken(); pwdGate.on = false; location.href = '/login' }
    throw mustChange(res, d) || new Error(await failText(res, '请求失败（' + res.status + '）', d))
  }
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  // 空闲看门狗（D36）：流静默 N 秒（无任何字节）视为连接挂死，自动断开报错，
  // 否则发送按钮永久禁用只能刷新。默认 120s（> 实测最长首包 45s）；opts.idleMs=0 关闭。
  // D137 起服务端在等待期（读附件 / 自动整理 / 模型排队与预填）持续发 progress / wait 心跳，
  // 正常情况下不会再触发；它只兜「连接真的挂死」这一种情况。
  const idleMs = opts.idleMs ?? 120_000
  let idleTimer = null, idleOut = false
  const arm = () => {
    if (idleMs <= 0) return
    clearTimeout(idleTimer)
    idleTimer = setTimeout(() => { idleOut = true; reader.cancel().catch(() => {}) }, idleMs)
  }
  arm()
  // 「停止生成」（D49）：fetchT 的 signal 中继只覆盖连接阶段（响应头一到就移除监听），
  // 流读取阶段的打断必须在这里自己接——abort 时 cancel reader，读循环立即终止。
  const onAbort = () => reader.cancel().catch(() => {})
  if (opts.signal) {
    if (opts.signal.aborted) onAbort()
    else opts.signal.addEventListener('abort', onAbort)
  }
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      arm()
      buf += dec.decode(value, { stream: true })
      const parts = buf.split('\n\n')
      buf = parts.pop()
      for (const p of parts) {
        const line = p.split('\n').find(l => l.startsWith('data: '))
        if (line) onEvent(JSON.parse(line.slice(6)))
      }
    }
  } catch (e) {
    // 用户主动停止：cancel 后 read() 抛错——归一为 AbortError，前端按「已停止」处理（不追加出错文案）
    if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
    throw e
  } finally {
    if (idleTimer) clearTimeout(idleTimer)
    if (opts.signal) opts.signal.removeEventListener('abort', onAbort)
  }
  if (idleOut) throw new Error('连接空闲超时，回答可能不完整，请重试')
}

/** D140 停止生成（服务端）：置取消位——流在下一个 token / 工具边界停下，半截正文落盘 status=cancelled，
 *  回 answered(cancelled)+done 后释放引擎槽。不在途的会话返回 active=false（幂等）。 */
export const chatCancel = (convId) => api('/api/chat/cancel', { method: 'POST', body: { conv_id: convId } })

// ---------- 出稿子系统 docstudio（D164）：产物卡上的三个明确操作 + 新出稿开关 ----------
// 接口契约见 docs/docstudio-design.md §3.6：三个动作都返回一个出稿任务 { job: { id, name, ext, label, style, queue_pos } }，
// 前端按现有产物机制呈现（排队 / 可下载，轮询 /api/jobs/{id}/artifact）；旧产物（source_kind=legacy）不支持这三个动作。
/** 某格式的内置模板清单：{ templates: [{ id, name, note }] }；format 不认识时 400 */
export const docTemplates = format => api('/api/docstudio/templates?format=' + encodeURIComponent(format))
/** 产物详情（能否换模板 / 改内容 / 导出，权威口径）：{ job_id, format, title, template, source_kind,
 *  can_restyle, can_revise, can_export, export_formats }；404 = 不是你的产物（不泄露存在性） */
export const docInfo = jobId => api('/api/docs/' + encodeURIComponent(jobId))
/** 换模板（不调模型，同一份源换版式重渲染） */
export const docRestyle = (jobId, template) =>
  api('/api/docstudio/restyle', { method: 'POST', body: { job_id: jobId, template } })
/** 换格式导出（同一份源换格式渲染） */
export const docExport = (jobId, format) =>
  api('/api/docstudio/export', { method: 'POST', body: { job_id: jobId, format } })
/** 按意见改内容（调模型，同步等待，首个版本不做流式进度——可能要等几分钟，放宽超时） */
export const docRevise = (jobId, feedback) =>
  api('/api/docstudio/revise', { method: 'POST', body: { job_id: jobId, feedback }, timeoutMs: 600_000 })

/** D164 新出稿开关（sys）：对话出稿走 Markdown 源 + 模板渲染。GET → { enabled }；默认关（关＝行为与现在一致） */
export const getDocstudioSettings = () => api('/api/admin/docstudio-settings')
/** 改新出稿开关：{ enabled } → 同回 */
export const setDocstudioSettings = enabled =>
  api('/api/admin/docstudio-settings', { method: 'POST', body: { enabled: !!enabled } })

// ---------- 标书工作台（D71：审查偏离表 / 制作成稿；D132：一侧可传多份文件） ----------
export const bidReview = (tenderFids, bidFids, model = '') =>
  api('/api/bid/review', { method: 'POST', body: { tender_fids: tenderFids, bid_fids: bidFids, model } })

export const bidDraft = (payload) =>
  api('/api/bid/draft', { method: 'POST', body: payload })

export const bidTasks = () => api('/api/bid/tasks')

export const bidTask = (id) => api('/api/bid/tasks/' + id)

export const bidExport = (id) => api(`/api/bid/tasks/${id}/export`, { method: 'POST' })

// ---------- 科研工作台（D123：立项审查 / 结题审查 / 申报成册，四方蓝图第一批） ----------
export const researchReview = (payload) =>
  api('/api/research/review', { method: 'POST', body: payload })

export const researchCompile = (payload) =>
  api('/api/research/compile', { method: 'POST', body: payload })

export const researchTasks = () => api('/api/research/tasks')

export const researchTask = (id) => api('/api/research/tasks/' + id)

export const researchExport = (id) => api(`/api/research/tasks/${id}/export`, { method: 'POST' })

// ---------- 智能任务与站内通知（D118） ----------
/** 长程智能体任务：丢一个目标，后台自主跑（轮询进度，完成有站内通知）
 *  opts（D158）：{model: 指定模型（空 = 账号默认）, kbIds: 限定知识库 id 列表（空 = 不限）} */
export const agentRun = (goal, opts = {}) => api('/api/agent/run', {
  method: 'POST', body: { goal, model: opts.model || '', kb_ids: opts.kbIds || [] } })
export const agentTasks = (limit = 20) => api(`/api/agent/tasks?limit=${limit}`)
export const agentTask = (id) => api('/api/agent/tasks/' + id)
/** 站内通知：{unread, items:[{id,title,body,ts,read}]}；ids 空 = 全部标已读。
 *  silent=不计入全局进度条（30s 轮询，计入会一直闪） */
export const notifList = () => api('/api/notifications', { silent: true })
export const notifRead = (ids = []) => api('/api/notifications/read', { method: 'POST', body: { ids } })
