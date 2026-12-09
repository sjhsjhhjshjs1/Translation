// 划词翻译弹窗渲染逻辑
const $ = (id) => document.getElementById(id);
const srcEl = $('src'), resultEl = $('result');
const btnCopy = $('btnCopy'), btnAgain = $('btnAgain');

let currentText = '';
let currentResult = '';

/**
 * 安全复制到剪贴板（兼容无 clipboard API 的环境）
 * @returns {Promise<boolean>}
 */
async function safeCopy(text) {
  if (!text) return false;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (e) {
    console.warn('clipboard API 失败，尝试 fallback:', e);
  }
  // Fallback: execCommand（必须在用户手势同步调用栈中才可靠）
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.cssText = 'position:fixed;left:-9999px;top:-9999px;opacity:0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch (e) {
    console.error('fallback 复制也失败:', e);
    return false;
  }
}

/**
 * 按钮点击后显示临时反馈文案
 */
function flashButton(btn, successText, failText, duration = 1200) {
  const original = btn.dataset.originalText || btn.textContent;
  btn.dataset.originalText = original;
  btn.textContent = successText;
  setTimeout(() => {
    btn.textContent = original;
  }, duration);
}

window.client.onSelection(({ text, notice }) => {
  if (notice) {
    srcEl.style.display = 'none';
    resultEl.className = 'result error';
    resultEl.textContent = notice;
    btnCopy.disabled = true;
    btnAgain.disabled = true;
    return;
  }
  if (!text) return;

  currentText = text;
  srcEl.style.display = '';
  srcEl.textContent = text;
  resultEl.className = 'result loading';
  resultEl.innerHTML = '<span class="spinner"></span><span>翻译中…</span>';
  btnCopy.disabled = true;
  btnAgain.disabled = true;

  window.client.translate(text).then((data) => {
    if (data.ok) {
      currentResult = data.result;
      resultEl.className = 'result';
      resultEl.textContent = data.result;
      btnCopy.disabled = false;
      btnAgain.disabled = false;
    } else {
      resultEl.className = 'result error';
      resultEl.textContent = '翻译失败：' + data.error;
    }
  });
});

// 复制译文
btnCopy.addEventListener('click', async () => {
  if (!currentResult) return;
  const ok = await safeCopy(currentResult);
  flashButton(btnCopy, ok ? '已复制 ✓' : '复制失败 ✗');
});

// 复制原文
btnAgain.addEventListener('click', async () => {
  if (!currentText) return;
  const ok = await safeCopy(currentText);
  flashButton(btnAgain, ok ? '已复制原文 ✓' : '复制失败 ✗');
});

$('btnClose').addEventListener('click', () => window.close());