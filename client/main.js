/**
 * 译 · 本地化翻译工具 —— Electron 主进程
 *
 * 职责：
 *   1. 启动后端：spawn PyInstaller 产物 translator-backend.exe（--port 0 动态端口），
 *      解析 stdout 中的 TRANSLATOR_PORT / "Uvicorn running on" 获取实际端口；
 *      开发环境未找到 exe 时回退到 `uv run python backend/run.py`。
 *   2. 主窗口：加载 http://127.0.0.1:<port>/（后端托管的前端，同源免 CORS），
 *      webSecurity 保持默认开启。
 *   3. 划词翻译：selection-hook（被动模式）+ 全局快捷键 Alt+D 主动触发，
 *      取当前选中文本 -> 调用本地后端 /api/translate -> 弹出迷你结果窗，
 *      译文自动写入剪贴板。
 *   4. 进程生命周期：退出时仅终止自己 spawn 的后端子进程；
 *      Ollama 是系统级服务，绝不 kill（可能被其他应用共用）。
 */
const { app, BrowserWindow, globalShortcut, ipcMain, screen, clipboard, shell } = require('electron')
const { spawn } = require('child_process')
const path = require('path')
const fs = require('fs')

const isDev = !app.isPackaged
let backendProc = null
let backendPort = null
let mainWindow = null
let popupWindow = null
let selectionHook = null
let pendingSelection = ''   // 待翻译的选中文本（弹窗加载完成后由其主动请求翻译）

// ---------------------------------------------------------------
// 单实例锁
// ---------------------------------------------------------------
const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.focus()
    }
  })
}

// ---------------------------------------------------------------
// 后端进程管理（只管理自己的子进程，绝不触碰 Ollama）
// ---------------------------------------------------------------
function resolveBackend() {
  const candidates = [
    process.env.TRANSLATOR_BACKEND_EXE,
    isDev && path.join(__dirname, '..', 'backend-dist', 'translator-backend', 'translator-backend.exe'),
    app.isPackaged && path.join(process.resourcesPath, 'backend', 'translator-backend.exe'),
  ].filter(Boolean)
  for (const exe of candidates) {
    try {
      if (fs.existsSync(exe)) return { cmd: exe, args: ['--port', '0'], cwd: path.dirname(exe) }
    } catch { /* ignore */ }
  }
  // 开发回退：项目内直接跑 Python 源码
  return {
    cmd: 'uv',
    args: ['run', 'python', 'backend/run.py', '--port', '0'],
    cwd: path.resolve(__dirname, '..'),
  }
}

function startBackend() {
  return new Promise((resolve, reject) => {
    const { cmd, args, cwd } = resolveBackend()
    console.log(`[backend] spawn: ${cmd} ${args.join(' ')} (cwd=${cwd})`)
    const child = spawn(cmd, args, { cwd, windowsHide: true })
    backendProc = child

    let settled = false
    const settle = (fn, val) => { if (!settled) { settled = true; fn(val) } }

    const onData = (buf) => {
      const s = buf.toString()
      if (isDev) process.stdout.write(`[backend] ${s}`)
      const m = s.match(/TRANSLATOR_PORT=(\d+)/) ||
                s.match(/Uvicorn running on http:\/\/127\.0\.0\.1:(\d+)/)
      if (m) {
        backendPort = parseInt(m[1], 10)
        settle(resolve, backendPort)
      }
    }
    child.stdout.on('data', onData)
    child.stderr.on('data', onData)
    child.on('error', (err) => settle(reject, err))
    child.on('exit', (code) => {
      backendProc = null
      settle(reject, new Error(`后端进程退出（code=${code}），请查看日志`))
    })
    setTimeout(() => settle(reject, new Error('后端启动超时（60s）')), 60000)
  })
}

function stopBackend() {
  if (backendProc) {
    try { backendProc.kill() } catch { /* ignore */ }
    backendProc = null
  }
}

// ---------------------------------------------------------------
// 后端 API 调用（主进程代发，避免 file:// 渲染进程的 CORS 问题）
// ---------------------------------------------------------------
async function apiTranslate(text) {
  const resp = await fetch(`http://127.0.0.1:${backendPort}/api/translate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`)
  return data
}

ipcMain.handle('translate-text', async (_e, text) => {
  try {
    const data = await apiTranslate(text)
    return { ok: true, result: data.result, direction: data.direction }
  } catch (err) {
    return { ok: false, error: String(err.message || err) }
  }
})

ipcMain.handle('copy-text', (_e, text) => { clipboard.writeText(text) })

// ---------------------------------------------------------------
// 窗口
// ---------------------------------------------------------------
function createMainWindow() {
  mainWindow = new BrowserWindow({
    width: 1060,
    height: 780,
    minWidth: 880,
    minHeight: 620,
    title: '译 · 本地化翻译工具',
    backgroundColor: '#f4f5fb',
    autoHideMenuBar: true,
    show: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      // 主窗口加载后端托管页面（http://127.0.0.1:port），不需要 preload 暴露能力
    },
  })
  mainWindow.once('ready-to-show', () => mainWindow.show())
  mainWindow.loadURL(`http://127.0.0.1:${backendPort}/`)
  // 外部链接交给系统浏览器
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (!url.startsWith(`http://127.0.0.1:${backendPort}`)) {
      shell.openExternal(url)
      return { action: 'deny' }
    }
    return { action: 'allow' }
  })
  mainWindow.on('closed', () => { mainWindow = null })
}

function popupBounds() {
  const point = screen.getCursorScreenPoint()
  const display = screen.getDisplayNearestPoint(point)
  const workArea = display.workArea // 包含 { x, y, width, height }

  const width = 440, height = 340, margin = 12

  // 鼠标右下方
  let x = point.x + margin
  let y = point.y + margin

  // 右侧边界检测
  if (x + width > workArea.x + workArea.width) {
    x = point.x - width - margin
  }
  // 左侧边界兜底
  if (x < workArea.x) {
    x = workArea.x
  }

  // 下方边界检测
  if (y + height > workArea.y + workArea.height) {
    y = point.y - height - margin
  }
  // 上方边界兜底
  if (y < workArea.y) {
    y = workArea.y
  }

  return { x, y, width, height }
}

function showPopup(notice = '') {
  if (popupWindow && !popupWindow.isDestroyed()) {
    const b = popupBounds()
    popupWindow.setBounds(b)
    popupWindow.webContents.send('selection', { text: pendingSelection, notice })
    popupWindow.showInactive()
    return
  }
  popupWindow = new BrowserWindow({
    ...popupBounds(),
    frame: false,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    backgroundColor: '#ffffff',
    title: '划词翻译',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  })
  popupWindow.loadFile(path.join(__dirname, 'popup', 'popup.html'))
  popupWindow.webContents.on('did-finish-load', () => {
    popupWindow.webContents.send('selection', { text: pendingSelection, notice })
  })
  popupWindow.on('blur', () => {
    // 失焦自动收起，保持轻量
    if (popupWindow && !popupWindow.isDestroyed()) popupWindow.hide()
  })
  popupWindow.on('closed', () => { popupWindow = null })
}

// ---------------------------------------------------------------
// 划词翻译：selection-hook（被动模式）+ Alt+D 主动触发
// ---------------------------------------------------------------
function setupSelectionHook() {
  try {
    const SelectionHook = require('selection-hook')
    selectionHook = new SelectionHook()
    selectionHook.start({
      selectionPassiveMode: true,   // 不实时监听，仅在 getCurrentSelection 时取
      enableClipboard: true,        // 剪贴板兜底（少数不支持辅助功能 API 的程序）
      enableMouseMoveEvent: false,
    })
    console.log('[selection-hook] 已启动（被动模式）')
  } catch (err) {
    console.warn('[selection-hook] 启动失败，划词翻译不可用:', err.message)
  }
}

function getSelectedText() {
  try {
    const sel = selectionHook?.getCurrentSelection?.()
    return (sel?.text || '').trim()
  } catch { return '' }
}

function setupGlobalShortcut() {
  const ok = globalShortcut.register('Alt+D', () => {
    const text = getSelectedText()
    if (!text) {
      pendingSelection = ''
      showPopup('未检测到选中文本 —— 请先用鼠标选中文字，再按 Alt+D')
      return
    }
    pendingSelection = text
    showPopup()
  })
  console.log(`[hotkey] Alt+D ${ok ? '注册成功' : '注册失败（可能被其他应用占用）'}`)
}

// ---------------------------------------------------------------
// 生命周期
// ---------------------------------------------------------------
app.whenReady().then(async () => {
  setupSelectionHook()
  try {
    await startBackend()
    console.log(`[backend] 就绪: http://127.0.0.1:${backendPort}`)
  } catch (err) {
    console.error('[backend] 启动失败:', err.message)
    app.quit()
    return
  }
  createMainWindow()
  setupGlobalShortcut()

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createMainWindow()
  })
})

app.on('will-quit', () => {
  // 只清理自己的资源；Ollama 是系统服务，绝不在此 kill
  try { selectionHook?.cleanup?.() } catch { /* ignore */ }
  globalShortcut.unregisterAll()
  stopBackend()
})

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit()
})
