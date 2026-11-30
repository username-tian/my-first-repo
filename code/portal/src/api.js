import { pendingStart, pendingEnd } from './pending'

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
    location.href = '/login'
    throw new Error('未登录')
  }
  if (!res.ok) {
    let msg = res.status
    try { msg = (await res.json()).detail || msg } catch (e) { /* 非 JSON */ }
    throw new Error(String(msg))
  }
  return res.json()
}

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

/** 把一条回答转成新文档（fmt=docx/pdf/xlsx；style=F-A 样式包 id，空=默认公文版式） */
export async function toDoc(msgId, fmt = 'docx', style = '') {
  return api('/api/chat/todoc', { method: 'POST', body: { msg_id: msgId, fmt, style } })
}

/** D81 能力面板接真：回答转 PPT / 生成任务 / 导航目录（style 同 toDoc） */
export async function toPpt(msgId, style = '') {
  return api('/api/chat/toppt', { method: 'POST', body: { msg_id: msgId, style } })
}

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

/** 取沙箱任务产物的字节（产物区内联预览用）。沙箱是异步渲染的：任务刚建好会回 409「生成中」，
 *  按 1.2s 间隔重试（默认 ≤8 次），其余错误码直接抛——否则一键导出会误报"下载失败"。 */
export async function artifactBlob(jobId, tries = 8) {
  for (let i = 0; ; i++) {
    const res = await fetchT('/api/jobs/' + jobId + '/artifact', {
      headers: { Authorization: 'Bearer ' + getToken() }
    })
    if (res.ok) return await res.blob()
    if (res.status === 409 && i < tries) { await new Promise(r => setTimeout(r, 1200)); continue }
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

/**
 * 消费 /api/chat/stream 的 SSE（fetch 流式读取）
 * opts: { convId, signal, kbIds, skill, scene, asDoc, fileId, fileIds, docTitle }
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
      regen: !!opts.regen,
      regen_query: opts.regenQuery || '',  // D86 修复：此前误发 camelCase「regenQuery」，
                                           // ChatIn 无别名配置被 Pydantic 静默丢弃 →
                                           // 编辑重发从未替换旧问题（模型一直答旧文本）
      think: opts.think !== false,
      caps: opts.caps || null            // D81 能力开关随流上送（后端消费 ctx/i2t）；
                                        // D82 增 agent（强档智能体开关）
    })
  }, 0, opts.signal)   // 连接阶段不设总超时：首包前有检索+思考段（实测 45s+），由空闲看门狗兜底
  // 流式端点出错时返回的是普通 JSON（非 SSE）：不检查会把错误静默吞成"永无回答"
  if (!res.ok) {
    let msg = '请求失败（' + res.status + '）'
    try { msg = (await res.json()).detail || msg } catch (e) { /* 非 JSON */ }
    if (res.status === 401) { clearToken(); location.href = '/login' }
    throw new Error(String(msg))
  }
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  // 空闲看门狗（D36）：流静默 N 秒（无任何字节）视为连接挂死，自动断开报错，
  // 否则发送按钮永久禁用只能刷新。默认 120s（> 实测最长首包 45s）；opts.idleMs=0 关闭。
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
/** 长程智能体任务：丢一个目标，后台自主跑（轮询进度，完成有站内通知） */
export const agentRun = (goal) => api('/api/agent/run', { method: 'POST', body: { goal } })
export const agentTasks = (limit = 20) => api(`/api/agent/tasks?limit=${limit}`)
export const agentTask = (id) => api('/api/agent/tasks/' + id)
/** 站内通知：{unread, items:[{id,title,body,ts,read}]}；ids 空 = 全部标已读。
 *  silent=不计入全局进度条（30s 轮询，计入会一直闪） */
export const notifList = () => api('/api/notifications', { silent: true })
export const notifRead = (ids = []) => api('/api/notifications/read', { method: 'POST', body: { ids } })
