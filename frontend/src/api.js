// 与后端交互：HTTP 翻译 + WebSocket 接收剪贴板翻译结果
export async function translate(payload) {
  const resp = await fetch('/api/translate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) throw new Error(data.detail || `请求失败 (HTTP ${resp.status})`)
  return data
}

export async function dictLookup(text, termMode = '') {
  const resp = await fetch('/api/dict/lookup', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, term_mode: termMode }),
  })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) throw new Error(data.detail || `请求失败 (HTTP ${resp.status})`)
  return data
}

// 批量文件翻译：传入 File[]，返回 { results: [{filename, status, saved_as, ...}] }
// 译文由后端保存到磁盘（上传到 outputs/，local_paths 模式保存到源文件旁边）
export async function translateFiles(files, extra = {}) {
  const form = new FormData()
  for (const f of files) form.append('files', f)
  for (const [k, v] of Object.entries(extra)) {
    if (v) form.append(k, v)
  }
  const resp = await fetch('/api/translate/file', { method: 'POST', body: form })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) throw new Error(data.detail || `请求失败 (HTTP ${resp.status})`)
  return data
}

export async function fetchHealth() {
  try {
    const resp = await fetch('/api/health')
    if (!resp.ok) return { ready: false, backend_down: false, http_status: resp.status }
    return await resp.json()
  } catch {
    return { ready: false, backend_down: true }
  }
}

// ---------- 向量库手动开关 ----------

export async function fetchKbStatus() {
  try {
    const resp = await fetch('/api/kb/status')
    if (!resp.ok) return { enabled: false, chromadb_installed: false, collections: {} }
    return await resp.json()
  } catch {
    return { enabled: false, chromadb_installed: false, collections: {} }
  }
}

export async function toggleKb(enabled) {
  const resp = await fetch('/api/kb/toggle', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) throw new Error(data.detail || `请求失败 (HTTP ${resp.status})`)
  return data
}

// ---------- Ollama 模型管理 ----------

export async function fetchOllamaModels() {
  try {
    const resp = await fetch('/api/ollama/models')
    if (!resp.ok) return { installed: [], required: [], error: `HTTP ${resp.status}` }
    return await resp.json()
  } catch (e) {
    return { installed: [], required: [], error: String(e) }
  }
}

export async function pullOllamaModel(model) {
  const resp = await fetch('/api/ollama/pull', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model }),
  })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) throw new Error(data.detail || `请求失败 (HTTP ${resp.status})`)
  return data
}

export async function fetchPullStatus() {
  try {
    const resp = await fetch('/api/ollama/pull-status')
    return await resp.json()
  } catch {
    return { running: false, model: '', log: [], error: '' }
  }
}
