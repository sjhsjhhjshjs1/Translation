// 划词翻译弹窗渲染逻辑
const $ = (id) => document.getElementById(id)
const srcEl = $('src'), resultEl = $('result')
const btnCopy = $('btnCopy'), btnAgain = $('btnAgain')

let currentText = ''
let currentResult = ''

window.client.onSelection(({ text, notice }) => {
  if (notice) {
    srcEl.style.display = 'none'
    resultEl.className = 'result error'
    resultEl.textContent = notice
    btnCopy.disabled = true
    btnAgain.disabled = true
    return
  }
  if (!text) return
  currentText = text
  srcEl.style.display = ''
  srcEl.textContent = text
  resultEl.className = 'result loading'
  resultEl.innerHTML = '<span class="spinner"></span><span>翻译中…</span>'
  btnCopy.disabled = true
  btnAgain.disabled = true
  window.client.translate(text).then((data) => {
    if (data.ok) {
      currentResult = data.result
      resultEl.className = 'result'
      resultEl.textContent = data.result
      btnCopy.disabled = false
      btnAgain.disabled = false
      window.client.copy(data.result)   // 译文自动写回剪贴板
    } else {
      resultEl.className = 'result error'
      resultEl.textContent = '翻译失败：' + data.error
    }
  })
})

btnCopy.addEventListener('click', () => {
  if (currentResult) window.client.copy(currentResult)
  btnCopy.textContent = '已复制 ✓'
  setTimeout(() => (btnCopy.textContent = '复制'), 1200)
})

// “再查词典”：把当前选中文本送入主窗口的字词词典（简单提示即可）
btnAgain.addEventListener('click', () => {
  btnAgain.textContent = '已复制原文 ✓'
  window.client.copy(currentText)
  setTimeout(() => (btnAgain.textContent = '再查词典'), 1200)
})

$('btnClose').addEventListener('click', () => window.close())
