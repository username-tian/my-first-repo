const TOKEN_KEY = 'hanhai_token'

export const getToken = () => localStorage.getItem(TOKEN_KEY) || ''
export const setToken = t => localStorage.setItem(TOKEN_KEY, t)
export const clearToken = () => localStorage.removeItem(TOKEN_KEY)

export async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || 'GET',
    headers: {
      'Content-Type': 'application/json',
      Authorization: 'Bearer ' + getToken()
    },
    body: opts.body ? JSON.stringify(opts.body) : undefined
  })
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
  const res = await fetch('/api/files', {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + getToken() },
    body: fd
  })
  if (!res.ok) {
    let msg = '上传失败'
    try { msg = (await res.json()).detail || msg } catch (e) { /* */ }
    throw new Error(String(msg))
  }
  return res.json()
}

/** 把一条回答转成文档（不传 fileId=生成新档；传 docx 附件=在其副本上追加修订） */
export async function toDoc(msgId, fileId = null) {
  return api('/api/chat/todoc', { method: 'POST', body: { msg_id: msgId, file_id: fileId } })
}

/** 下载沙箱任务产物（对话转文档 / 文档任务页共用） */
export async function downloadArtifact(jobId, fallbackName = '产物.docx') {
  const res = await fetch('/api/jobs/' + jobId + '/artifact', {
    headers: { Authorization: 'Bearer ' + getToken() }
  })
  if (!res.ok) throw new Error('下载失败：' + res.status)
  const blob = await res.blob()
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = fallbackName
  a.click()
  URL.revokeObjectURL(a.href)
}

/**
 * 消费 /api/chat/stream 的 SSE（fetch 流式读取）
 * opts: { convId, signal, kbIds, skill, scene, asDoc, fileId, docTitle }
 */
export async function chatStream(query, onEvent, opts = {}) {
  const res = await fetch('/api/chat/stream', {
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
      scene: opts.scene || '',
      as_doc: false,
      file_id: opts.fileId ?? null,
      doc_title: opts.docTitle || '',
      model: opts.model || '',
      regen: !!opts.regen
    }),
    signal: opts.signal
  })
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
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += dec.decode(value, { stream: true })
    const parts = buf.split('\n\n')
    buf = parts.pop()
    for (const p of parts) {
      const line = p.split('\n').find(l => l.startsWith('data: '))
      if (line) onEvent(JSON.parse(line.slice(6)))
    }
  }
}
