// 划词翻译弹窗的 preload：仅暴露最小 API（contextIsolation 开启）
const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('client', {
  // 弹窗加载完成后收到待翻译文本 / 提示信息
  onSelection: (cb) => {
    ipcRenderer.on('selection', (_e, data) => cb(data))
  },
  // 请求翻译（由主进程代发 HTTP，避免 file:// 的 CORS 限制）
  translate: (text) => ipcRenderer.invoke('translate-text', text),
  copy: (text) => ipcRenderer.send('copy-text', text),
  // 译文写回剪贴板由主进程在翻译成功后自动完成；此处暴露手动复制入口
})
