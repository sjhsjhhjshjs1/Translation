/**
 * 译 · 本地化翻译工具 —— Electron 主进程（支持后台运行 / 系统托盘常驻）
 *
 * 职责：
 *   1. 后台运行：点窗口 ✕ 不退出，缩到系统托盘；托盘可显隐窗口 / 退出。
 *   2. 启动后端：spawn PyInstaller 产物 translator-backend.exe（--port 0 动态端口）。
 *      端口获取采用【双通道】：stdout 命中 TRANSLATOR_PORT 标记（快），或轮询
 *      ~/.trans-app/backend.port 端口文件（兜底，--noconsole 打包后 stdout 不可靠时生效）。
 *      开发环境未找到 exe 时回退到 `uv run python backend/run.py`。
 *   3. 主窗口：加载 http://127.0.0.1:<port>/（后端托管的前端，同源免 CORS）。
 *   4. 划词翻译：selection-hook（被动模式）+ 全局快捷键 Alt+D，取选中文本
 *      -> 调用本地后端 /api/translate -> 弹出迷你结果窗，译文写入剪贴板。
 *   5. 进程生命周期：真正退出时整树 kill 自己 spawn 的后端子进程（Windows 用
 *      taskkill /T /F），并等待其退出后再走，避免端口残留 / 僵尸进程；
 *      Ollama 是系统级服务，绝不 kill。
 *   6. 崩溃自愈：后端运行期意外退出时自动重启（有限次数），重启后刷新主窗口。
 */
const { app, BrowserWindow, globalShortcut, ipcMain, screen, clipboard, shell,
        Tray, Menu, nativeImage } = require('electron')
const { spawn } = require('child_process')
const path = require('path')
const fs = require('fs')

const isDev = !app.isPackaged
let backendProc = null
let backendPort = null
let mainWindow = null
let popupWindow = null
let tray = null                 // 必须挂全局引用，否则被 GC 回收后托盘图标消失
let selectionHook = null
let pendingSelection = ''       // 待翻译的选中文本（弹窗加载完成后由其主动请求翻译）
let restartCount = 0            // 后端崩溃自愈计数

// app.isQuitting：区分「用户点 ✕（应隐藏）」与「真正退出（应放行 close 并清理子进程）」
app.isQuitting = false

// 端口文件路径必须与后端 run.py 的 ~/.trans-app/backend.port 保持一致
const PORT_FILE = () => path.join(app.getPath('home'), '.trans-app', 'backend.port')

// 冷启动是否直接进托盘（配合开机自启：app.setLoginItemSettings({ args:['--hidden'] })）
const startHidden = process.argv.includes('--hidden') || process.argv.includes('--minimized')

// ---------------------------------------------------------------
// 单实例锁
// ---------------------------------------------------------------
const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
} else {
  app.on('second-instance', () => {
    // 后台运行中再次启动：唤起已有窗口，而不是起第二个实例
    showMainWindow()
  })
}

function showMainWindow() {
  if (!mainWindow || mainWindow.isDestroyed()) {
    createMainWindow()
    return
  }
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.setBackgroundThrottling(false)   // 唤醒时关闭后台节流
  mainWindow.show()
  mainWindow.focus()
}

function hideMainWindow() {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.setBackgroundThrottling(true)   // 隐藏时开启节流，长驻后台省内存
    mainWindow.hide()
  }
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

function readPortFile(childPid) {
  try {
    const raw = fs.readFileSync(PORT_FILE(), 'utf-8')
    const data = JSON.parse(raw)
    // 必须校验 pid：只认当前这次启动写入的端口，杜绝读到上一进程的残留文件
    if (data && Number.isInteger(data.port) && (!childPid || data.pid === childPid)) {
      return data.port
    }
  } catch { /* 还没写出来 / 半截 JSON，忽略，继续轮询 */ }
  return null
}

function startBackend() {
  return new Promise((resolve, reject) => {
    // 先清掉旧端口文件，确保后续读到的一定是新进程写的
    try { if (fs.existsSync(PORT_FILE())) fs.unlinkSync(PORT_FILE()) } catch { /* ignore */ }

    const { cmd, args, cwd } = resolveBackend()
    console.log(`[backend] spawn: ${cmd} ${args.join(' ')} (cwd=${cwd})`)
    const child = spawn(cmd, args, {
      cwd,
      windowsHide: true,                       // 双保险，防 --noconsole 在个别场景失效仍弹黑框
      env: { ...process.env, PYTHONUNBUFFERED: '1' },  // 保证后端 print 立即 flush
    })
    backendProc = child

    let settled = false
    const settle = (fn, val) => { if (!settled) { settled = true; clearInterval(poll); fn(val) } }

    // 通道①：解析 stdout 标记（开发 / 有控制台时最快）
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
    child.stdout?.on('data', onData)
    child.stderr?.on('data', onData)

    // 通道②：轮询端口文件兜底（--noconsole 打包后 stdout 为 None，全靠此通道）
    const poll = setInterval(() => {
      if (settled) return
      const p = readPortFile(child.pid)
      if (p) {
        backendPort = p
        console.log(`[backend] 由端口文件解析到端口 ${p}`)
        settle(resolve, p)
      }
    }, 300)

    child.on('error', (err) => settle(reject, err))
    child.on('exit', (code) => {
      if (!settled) {
        // 启动阶段就挂了：直接 reject
        backendProc = null
        settle(reject, new Error(`后端进程退出（code=${code}），请查看 ~/.trans-app/logs/backend.log`))
      } else {
        // 运行期意外退出（非主动 quit）：崩溃自愈
        onBackendUnexpectedExit(child, code)
      }
    })

    // 启动超时：stdout + 端口文件都没命中则报错
    setTimeout(() => settle(reject, new Error('后端启动超时（60s）')), 60000)
  })
}

function onBackendUnexpectedExit(child, code) {
  if (app.isQuitting) return
  if (backendProc !== child) return   // 已是新进程，忽略旧监听
  backendProc = null
  if (restartCount >= 3) {
    console.error(`[backend] 连续 ${restartCount} 次意外退出，放弃自愈（code=${code}）`)
    return
  }
  restartCount++
  console.error(`[backend] 运行期意外退出 code=${code}，第 ${restartCount} 次重启…`)
  setTimeout(async () => {
    try {
      await startBackend()
      restartCount = 0   // 重启成功，清零计数
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.loadURL(`http://127.0.0.1:${backendPort}/`)
      }
      console.log(`[backend] 自愈成功: http://127.0.0.1:${backendPort}`)
    } catch (err) {
      console.error('[backend] 自愈失败:', err.message)
    }
  }, 1500)
}

/**
 * 体面停止后端：返回 Promise，等子进程真正退出再 resolve。
 * Windows 的 Node child.kill() 只发 TerminateProcess 且仅杀父进程，uvicorn 的
 * reload / worker 子进程会变成孤儿占着端口 —— 必须 taskkill /T /F 整棵进程树。
 */
function stopBackend() {
  return new Promise((resolve) => {
    const child = backendProc
    if (!child) return resolve()
    const pid = child.pid
    let done = false
    const finish = () => { if (!done) { done = true; backendProc = null; resolve() } }
    child.once('exit', finish)

    if (process.platform === 'win32') {
      try { spawn('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true }) }
      catch { /* ignore */ }
    } else {
      try { child.kill('SIGTERM') } catch { /* ignore */ }        // 先礼貌请求，给它 flush 的机会
      setTimeout(() => { try { child.kill('SIGKILL') } catch {} }, 5000)  // 超时强杀
    }
    setTimeout(finish, 8000)  // 兜底，防止 exit 事件因异常始终不触发把退出流程卡死
  })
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
  mainWindow.once('ready-to-show', () => { if (!startHidden) showMainWindow() })
  mainWindow.loadURL(`http://127.0.0.1:${backendPort}/`)

  // 外部链接交给系统浏览器
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (!url.startsWith(`http://127.0.0.1:${backendPort}`)) {
      shell.openExternal(url)
      return { action: 'deny' }
    }
    return { action: 'allow' }
  })

  // 关键①：拦截关闭 —— 非真正退出时只隐藏，不销毁，进程继续活在托盘
  mainWindow.on('close', (e) => {
    if (!app.isQuitting) {
      e.preventDefault()
      hideMainWindow()
    }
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
// 系统托盘（后台运行的可见入口）
// ---------------------------------------------------------------
function resolveTrayIcon() {
  const candidates = [
    // 打包后：extraResources 复制到 resources 根目录
    app.isPackaged && path.join(process.resourcesPath, 'icon.ico'),
    app.isPackaged && path.join(process.resourcesPath, 'icon.png'),

    // 开发时：client/build/icon.ico
    path.join(__dirname, 'build', 'icon.ico'),
    path.join(__dirname, 'build', 'icon.png'),
    path.join(__dirname, 'build', 'icon-256.png'),

    // 兜底：当前目录
    path.join(__dirname, 'icon.ico'),
    path.join(__dirname, 'icon.png'),
  ].filter(Boolean)

  for (const p of candidates) {
    try {
      if (fs.existsSync(p)) {
        const img = nativeImage.createFromPath(p)
        if (!img.isEmpty()) {
          console.log('[tray] icon loaded:', p)
          return img
        }
        console.warn('[tray] icon empty:', p)
      }
    } catch (e) {
      console.warn('[tray] load failed:', p, e.message)
    }
  }

  console.error('[tray] no icon found, candidates:', candidates)
  return null
}

function createTray() {
  let icon = resolveTrayIcon()
  if (!icon) {
    // 没找到托盘图标资源：给个 1x1 透明兜底，保证 Tray 不崩；请尽快在 build/ 放 tray.ico / tray.png
    console.warn('[tray] 未找到托盘图标，使用占位图。请在 build/tray.ico（Win）或 build/tray.png 放置图标。')
    icon = nativeImage.createEmpty()
  }
  tray = new Tray(icon)
  tray.setToolTip('译 · 后台运行中')
  const menu = Menu.buildFromTemplate([
    { label: '显示主窗口', click: () => showMainWindow() },
    { label: '划词翻译（Alt+D）', click: () => { showMainWindow() } },
    { type: 'separator' },
    { label: '退出', click: () => app.quit() },   // 走 before-quit，触发子进程整树清理
  ])
  tray.setContextMenu(menu)
  tray.on('click', () => {   // 单击切换显隐，符合国内用户习惯
    if (mainWindow && mainWindow.isVisible() && !mainWindow.isMinimized()) hideMainWindow()
    else showMainWindow()
  })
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
  if (globalShortcut.isRegistered('Alt+D')) {
    console.warn('[hotkey] Alt+D 已被占用')
    return
  }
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
  // 防系统代理把 localhost 请求也送进代理，导致前端调不通自己的后端
  try { await sessionDirect() } catch { /* ignore */ }

  setupSelectionHook()
  try {
    await startBackend()
    console.log(`[backend] 就绪: http://127.0.0.1:${backendPort}`)
  } catch (err) {
    console.error('[backend] 启动失败:', err.message)
    app.isQuitting = true
    app.quit()
    return
  }
  createMainWindow()
  createTray()            // 关键：先建托盘，再决定窗口显隐
  setupGlobalShortcut()

  app.on('activate', () => {
    // macOS 点 Dock 图标时唤起窗口
    if (!mainWindow || mainWindow.isDestroyed()) createMainWindow()
    else showMainWindow()
  })
})

async function sessionDirect() {
  const { session } = require('electron')
  await session.defaultSession.setProxy({ mode: 'direct' })
}

// 关键：真正退出前，先把后端子进程整树收干净，再放行退出（避免端口残留 / 孤儿进程）
app.on('before-quit', (e) => {
  if (app.isQuitting) return
  app.isQuitting = true
  e.preventDefault()
  stopBackend().finally(() => app.exit(0))
})

app.on('will-quit', () => {
  // 只清理自己的资源；Ollama 是系统服务，绝不在此 kill
  try { selectionHook?.cleanup?.() } catch { /* ignore */ }
  globalShortcut.unregisterAll()
  stopBackend()   // 幂等，兜底
})

// 关键②：默认模板里 window-all-closed 会 app.quit()，留空才能「无窗口仍存活」
app.on('window-all-closed', () => {
  /* 保持活跃：主窗口只是被隐藏，后台运行不退出 */
})
