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
  try {
    return await fetch(url, { ...opts, signal: ac.signal })
  } catch (e) {
    if (timedOut) throw new Error(`请求超时（${Math.round(timeoutMs / 1000)}s），请重试`)
    throw e
  } finally {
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
    body: opts.body ? JSON.stringify(opts.body) : undefined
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

/** 上传对话附件（沙箱改文件的输入原件），返回 {id, filename} */
export async function uploadFile(file) {
  const fd = new FormData()
  fd.append('file', file)
  const res = await fetchT('/api/files', {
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

/** 把一条回答转成文档（不传 fileId=生成新档；传 docx 附件=在其副本上追加修订；fmt=docx/pdf） */
export async function toDoc(msgId, fileId = null, fmt = 'docx') {
  return api('/api/chat/todoc', { method: 'POST', body: { msg_id: msgId, file_id: fileId, fmt } })
}

/** 下载沙箱任务产物（对话转文档共用）。沙箱是异步渲染的：任务刚建好会回 409「生成中」，
 *  按 1.2s 间隔重试（≤8 次），其余错误码直接抛——否则一键导出会误报"下载失败"。 */
export async function downloadArtifact(jobId, fallbackName = '产物.docx', tries = 8) {
  for (let i = 0; ; i++) {
    const res = await fetchT('/api/jobs/' + jobId + '/artifact', {
      headers: { Authorization: 'Bearer ' + getToken() }
    })
    if (res.ok) {
      const blob = await res.blob()
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob)
      a.download = fallbackName
      a.click()
      URL.revokeObjectURL(a.href)
      return
    }
    if (res.status === 409 && i < tries) { await new Promise(r => setTimeout(r, 1200)); continue }
    let msg = '下载失败：' + res.status
    try { msg = (await res.json()).detail || msg } catch (e) { /* 非 JSON */ }
    throw new Error(String(msg))
  }
}

/**
 * 消费 /api/chat/stream 的 SSE（fetch 流式读取）
 * opts: { convId, signal, kbIds, skill, scene, asDoc, fileId, docTitle }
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
      kb_ids: opts.kbIds ?? [],           // [] = 不检索（自由对话）；[id] = 指定库
      skill: opts.skill || '',
    think: opts.think !== false,
      scene: opts.scene || '',
      as_doc: !!opts.asDoc,
      file_id: opts.fileId ?? null,
      doc_title: opts.docTitle || '',
      model: opts.model || '',
      regen: !!opts.regen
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
