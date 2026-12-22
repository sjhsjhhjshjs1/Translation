<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { fetchHealth, fetchKbStatus, fetchOllamaModels, fetchPullStatus, pullOllamaModel, toggleKb } from './api'
import ZhEnPanel from './components/ZhEnPanel.vue'
import AnyPairPanel from './components/AnyPairPanel.vue'
import DictPanel from './components/DictPanel.vue'

const tab = ref('zh-en')
const health = ref(null)

// 聚合所有未就绪原因
const statusMsg = computed(() => {
  const h = health.value
  if (!h) return '检查状态中…'
  if (h.backend_down) return '后端未启动'
  if (h.ready) {
    return h.vector_enabled
      ? '服务就绪 · 向量库已挂载'
      : '服务就绪 · 规则词典模式'
  }
  const issues = []
  if (h.ollama?.error) issues.push(h.ollama.error)
  if (h.chroma?.error) issues.push(h.chroma.error)
  if (h.bge_m3 && !h.bge_m3.ok && h.bge_m3.detail !== 'disabled') issues.push(`嵌入模型: ${h.bge_m3.detail}`)
  return issues.join('；') || '未就绪'
})

// ---------------- Ollama 模型管理 ----------------
const ollama = ref({ installed: [], required: [], error: '' })
const pullState = ref({ running: false, model: '', log: [], error: '' })
let healthTimer = null
let pullTimer = null

// ---------------- 向量库手动开关（省内存） ----------------
const kbStatus = ref({ enabled: false, chromadb_installed: false, collections: {} })
const kbBusy = ref(false)
const kbMsg = ref('')

async function refreshKb() {
  kbStatus.value = await fetchKbStatus()
}

async function switchKb(on) {
  kbBusy.value = true
  kbMsg.value = ''
  try {
    kbStatus.value = await toggleKb(on)
    const h = await fetchHealth()
    health.value = h
  } catch (e) {
    kbMsg.value = e.message
  } finally {
    kbBusy.value = false
  }
}

async function refreshModels() {
  ollama.value = await fetchOllamaModels()
}

async function doPull(name) {
  try {
    await pullOllamaModel(name)
    pullState.value = { running: true, model: name, log: [], error: '' }
    startPullPolling()
  } catch (e) {
    pullState.value = { ...pullState.value, error: e.message }
  }
}

function startPullPolling() {
  if (pullTimer) return
  pullTimer = setInterval(async () => {
    const st = await fetchPullStatus()
    pullState.value = st
    if (!st.running) {
      clearInterval(pullTimer)
      pullTimer = null
      refreshModels()
      fetchHealth().then((h) => (health.value = h))
    }
  }, 1500)
}

onMounted(() => {
  const refresh = async () => (health.value = await fetchHealth())
  refresh()
  healthTimer = setInterval(refresh, 15000)
  refreshModels()
  refreshKb()
})

onUnmounted(() => {
  clearInterval(healthTimer)
  clearInterval(pullTimer)
})
</script>

<template>
  <div class="page">
    <header class="hero">
      <div class="hero-title">
        <span class="logo">译</span>
        <div>
          <h1>本地翻译工具</h1>
          <p>规则词典解析 · HY-MT1.5 段落翻译 · Markdown / DOCX 文档翻译 · Alt+D 划词翻译</p>
        </div>
      </div>
      <div class="header-side">
        <div class="status-pill" :class="health?.ready ? 'ok' : 'bad'">
          <span class="dot"></span>
          <span class="pill-text">{{ statusMsg }}</span>
        </div>
        <button
          class="kb-toggle"
          :class="{ on: kbStatus.enabled }"
          :disabled="kbBusy || !kbStatus.chromadb_installed"
          :title="kbStatus.chromadb_installed
            ? (kbStatus.enabled ? '点击卸载向量库，释放内存' : '点击挂载向量库（字词查询可向量兜底）')
            : '未安装 chromadb，无法挂载向量库'"
          @click="switchKb(!kbStatus.enabled)"
        >
          <span class="kb-dot"></span>
          <span class="pill-text">
          {{ kbBusy ? '切换中…' : kbStatus.enabled ? '向量库：已挂载' : '向量库：已关闭' }}
          </span>
        </button>
        <div v-if="kbMsg" class="kb-msg">{{ kbMsg }}</div>
      </div>
    </header>

    <nav class="tabs">
      <button :class="{ active: tab === 'zh-en' }" @click="tab = 'zh-en'">
        <span class="tab-icon">中</span>中英互译
      </button>
      <button :class="{ active: tab === 'dict' }" @click="tab = 'dict'">
        <span class="tab-icon">📖</span>字词词典
      </button>
      <button :class="{ active: tab === 'any' }" @click="tab = 'any'">
        <span class="tab-icon">🌐</span>其他语种互译
      </button>
    </nav>

    <Transition name="fade" mode="out-in">
      <ZhEnPanel v-if="tab === 'zh-en'" key="zh" />
      <DictPanel v-else-if="tab === 'dict'" key="dict" />
      <AnyPairPanel v-else key="any" />
    </Transition>

    <section class="card model-card">
      <div class="card-head">
        <div>
          <h2>Ollama 模型管理</h2>
          <p class="sub">Ollama 为系统级服务（不随本应用退出）；模型目录可用环境变量 <code>OLLAMA_MODELS</code> 自定义</p>
        </div>
        <button class="ghost" @click="refreshModels">刷新</button>
      </div>
      <div v-if="ollama.error" class="err" style="margin: 6px 0">⚠ {{ ollama.error }} —— 请先安装并启动 Ollama</div>
      <div class="model-list">
        <div v-for="m in ollama.required" :key="m.name" class="model-item">
          <div class="model-info">
            <span class="model-name">{{ m.name }}</span>
            <span class="model-tag" :class="m.installed ? 'ok' : 'miss'">
              {{ m.installed ? '✓ 已安装' : '未安装' }}
            </span>
          </div>
          <button class="ghost small" :disabled="m.installed || pullState.running" @click="doPull(m.name)">
            {{ pullState.running && pullState.model === m.name ? '拉取中…' : '下载模型' }}
          </button>
        </div>
      </div>
      <div v-if="pullState.running || pullState.error" class="pull-box">
        <div class="pull-line">
          <span v-if="pullState.running" class="spinner dark"></span>
          <span>{{ pullState.running ? `正在拉取 ${pullState.model}…` : '' }}</span>
          <span v-if="pullState.error" class="err">{{ pullState.error }}</span>
        </div>
        <pre v-if="pullState.log?.length" class="pull-log">{{ pullState.log.slice(-4).join('\n') }}</pre>
      </div>
    </section>

    <section class="card tips-card">
      <div class="card-head">
        <div>
          <h2>划词翻译（客户端）</h2>
          <p class="sub">
            使用 Electron 客户端时：在任意应用中<b>选中文字</b>，按
            <kbd>Alt</kbd>+<kbd>D</kbd> 即弹出译文窗口；文档翻译支持批量上传，译文保存在
            <code>outputs/</code>（或源文件旁边）。
          </p>
        </div>
      </div>
    </section>

    <footer>模型：HY-MT1.5-1.8B · 词典：ECDICT / CC-CEDICT</footer>
  </div>
</template>

<style>
/* ============================================================
   「柔和轻雾」主题 · Soft Mist
   低对比 / 低饱和 / 弥散阴影，长时间使用不刺眼
   ============================================================ */
:root {
  /* 主色：灰调雾蓝（比原 #586280 更淡、更灰） */
  --primary: #6e7d95;
  --primary-dark: #5f6d84;
  --primary-light: #eef1f6;
  /* 背景与卡片：偏暖的白灰，避免纯白刺眼 */
  --bg: #f2f1ee;
  --card: #fdfdfc;
  --text: #4a4f58;          /* 正文不再用近黑 */
  --muted: #8b9098;         /* 次要文字进一步淡化 */
  --border: #e4e2dc;        /* 暖灰描边 */
  --danger: #b5736a;        /* 低饱和砖红 */
  --ok: #7a9c86;            /* 低饱和灰绿 */
  --radius: 12px;
  --shadow-sm: 0 1px 3px rgba(70, 70, 75, .04), 0 2px 8px rgba(70, 70, 75, .03);
  --shadow-md: 0 1px 3px rgba(70, 70, 75, .04), 0 8px 24px rgba(70, 70, 75, .05);
  --shadow-lg: 0 2px 6px rgba(70, 70, 75, .05), 0 16px 40px rgba(70, 70, 75, .07);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  color: var(--text);
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  /* 多层极淡渐变，接近纸张质感，没有硬边 */
  background:
    radial-gradient(1000px 500px at 85% -10%, rgba(185, 196, 214, .18) 0%, rgba(185, 196, 214, 0) 60%),
    radial-gradient(900px 500px at 10% 0%, rgba(200, 205, 190, .12) 0%, rgba(200, 205, 190, 0) 55%),
    linear-gradient(180deg, #f4f3f0 0%, #edecE9 100%);
  background-attachment: fixed;
}
.page { max-width: 900px; margin: 0 auto; padding: 32px 18px 64px; }

/* ---------- Hero：由深色块改为「晨雾」浅色渐变 ---------- */
.hero {
  display: flex; justify-content: space-between; align-items: center;
  gap: 16px; flex-wrap: wrap;
  background:
    radial-gradient(120% 160% at 0% 0%, rgba(255, 255, 255, .8) 0%, rgba(255, 255, 255, 0) 55%),
    linear-gradient(135deg, #e9edf3 0%, #dde4ec 55%, #d3dce7 100%);
  border: 1px solid rgba(110, 125, 149, .14);
  border-radius: var(--radius); padding: 24px 26px; color: #4d576a;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, .9), var(--shadow-lg);
}
.hero-title { display: flex; align-items: center; gap: 14px; }
.logo {
  width: 46px; height: 46px; border-radius: 11px; flex: none;
  background: linear-gradient(145deg, #8b99b0, #6e7d95);
  display: flex; align-items: center; justify-content: center;
  font-size: 19px; font-weight: 600; letter-spacing: .5px;
  border: 1px solid rgba(255, 255, 255, .5);
  color: rgba(255, 255, 255, .95);
  box-shadow: 0 2px 8px rgba(110, 125, 149, .28), inset 0 1px 0 rgba(255, 255, 255, .25);
}
.hero h1 { font-size: 18px; margin: 0; letter-spacing: .4px; font-weight: 600; color: #465064; }
.hero p { font-size: 12.5px; margin: 5px 0 0; color: #7d8698; letter-spacing: .2px; }
.status-pill {
  display: flex; align-items: center; gap: 8px;
  background: rgba(255, 255, 255, .55);
  border: 1px solid rgba(110, 125, 149, .16);
  padding: 7px 14px; border-radius: 999px; font-size: 12.5px;
  color: #667085;
  max-width: 340px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  backdrop-filter: blur(4px);
}
.status-pill .dot { width: 7px; height: 7px; border-radius: 50%; background: #c9b283; flex: none; }
.status-pill.ok .dot { background: var(--ok); box-shadow: 0 0 0 3px rgba(122, 156, 134, .16); }
.status-pill.bad .dot { background: var(--danger); box-shadow: 0 0 0 3px rgba(181, 115, 106, .14); }

/* ---------- 向量库开关 ---------- */
.header-side { display: flex; flex-direction: column; align-items: flex-end; gap: 8px; }
.kb-toggle {
  display: inline-flex; align-items: center; gap: 7px;
  background: rgba(255, 255, 255, .5);
  border: 1px solid rgba(110, 125, 149, .18);
  color: #7d8698; padding: 6px 14px; border-radius: 999px;
  font-size: 12.5px; cursor: pointer; transition: all .2s ease;
}
.kb-toggle:hover:not(:disabled) { background: rgba(255, 255, 255, .85); color: #5f6d84; border-color: rgba(110, 125, 149, .3); }
.kb-toggle:disabled { opacity: .5; cursor: not-allowed; }
.kb-toggle.on {
  background: linear-gradient(180deg, rgba(122, 156, 134, .16), rgba(122, 156, 134, .07));
  border-color: rgba(122, 156, 134, .35);
  color: #5d8069;
}
.kb-dot { width: 6px; height: 6px; border-radius: 50%; background: #a9adb5; flex: none; }
.kb-toggle.on .kb-dot { background: var(--ok); box-shadow: 0 0 6px rgba(122, 156, 134, .55); }
.kb-msg { font-size: 11.5px; color: #b5736a; max-width: 340px; text-align: right; }

/* ---------- Tabs：胶囊式，激活态柔和填充 ---------- */
.tabs { display: flex; gap: 8px; margin: 24px 0 18px; flex-wrap: wrap; }
.tabs button {
  display: flex; align-items: center; gap: 8px;
  padding: 9px 18px; border-radius: 999px;
  border: 1px solid var(--border);
  background: rgba(255, 255, 255, .6);
  cursor: pointer; font-size: 14px; color: var(--muted);
  transition: all .2s ease;
  box-shadow: var(--shadow-sm);
}
.tabs button:hover { border-color: #cfd3da; color: var(--text); background: rgba(255, 255, 255, .9); }
.tabs button.active {
  background: linear-gradient(180deg, #8291a8 0%, #6e7d95 100%);
  border-color: #6e7d95; color: #f6f8fa;
  box-shadow: 0 2px 10px rgba(110, 125, 149, .3), inset 0 1px 0 rgba(255, 255, 255, .2);
}
.tab-icon {
  width: 20px; height: 20px; border-radius: 6px; font-size: 11px;
  background: var(--primary-light); color: var(--primary);
  display: inline-flex; align-items: center; justify-content: center; font-weight: 600;
}
.tabs button.active .tab-icon {
  background: rgba(255, 255, 255, .18); color: rgba(255, 255, 255, .92);
}

/* ---------- Cards / fields ---------- */
.card {
  background: rgba(255, 255, 255, .78);
  border: 1px solid var(--border);
  border-radius: var(--radius); padding: 22px;
  box-shadow: var(--shadow-md);
  backdrop-filter: blur(6px);
}
.card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; flex-wrap: wrap; margin-bottom: 4px; }
.card-head h2 { font-size: 14.5px; margin: 0; font-weight: 600; letter-spacing: .2px; color: #4a4f58; }
.card-head .sub { font-size: 12px; color: var(--muted); margin: 5px 0 0; line-height: 1.7; }
.card-head .sub code, .card-head .sub kbd { margin: 0 1px; }
kbd {
  background: var(--primary-light); color: #66748c; border-radius: 5px;
  padding: 1px 6px; font-size: 11px; font-family: inherit; border: 1px solid #dde3ec;
}
code {
  background: var(--primary-light); color: #5f6d84; border-radius: 4px;
  padding: 1px 5px; font-size: 12px;
}

.field { margin-bottom: 14px; }
.field label { display: block; font-size: 12.5px; color: var(--muted); margin-bottom: 6px; font-weight: 500; letter-spacing: .2px; }
.field input, .field textarea, .field select {
  width: 100%; padding: 10px 12px; border: 1px solid var(--border); border-radius: 9px;
  font-size: 14px; font-family: inherit; color: var(--text);
  background: rgba(255, 255, 255, .85);
  transition: border-color .2s ease, box-shadow .2s ease, background .2s ease;
}
.field input:hover, .field textarea:hover, .field select:hover { border-color: #d3d6dc; }
.field input:focus, .field textarea:focus, .field select:focus {
  outline: none; border-color: #aab6c9; background: #fff;
  box-shadow: 0 0 0 4px rgba(110, 125, 149, .09);
}
.field textarea { min-height: 150px; resize: vertical; line-height: 1.75; white-space: pre-wrap; }
.field-row { display: flex; gap: 12px; flex-wrap: wrap; }
.field-row .field { flex: 1; min-width: 140px; }
.hint { font-size: 12px; margin-top: 5px; }
.hint.warn { color: var(--danger); font-weight: 500; }
.hint.ok { color: var(--muted); }
.hint.ok b { color: var(--primary); font-weight: 600; }

.actions { display: flex; gap: 10px; align-items: center; margin: 6px 0 16px; flex-wrap: wrap; }
button.primary {
  padding: 10px 28px;
  background: linear-gradient(180deg, #8b99b0 0%, #6e7d95 55%, #63738b 100%);
  color: #f7f9fb; border: 1px solid #63738b; border-radius: 9px;
  font-size: 14px; cursor: pointer; letter-spacing: .3px;
  transition: all .2s ease;
  box-shadow: 0 2px 8px rgba(110, 125, 149, .25), inset 0 1px 0 rgba(255, 255, 255, .18);
  display: inline-flex; align-items: center; gap: 8px;
}
button.primary:hover:not(:disabled) {
  background: linear-gradient(180deg, #8090a8 0%, #667690 55%, #5b6b83 100%);
  box-shadow: 0 4px 14px rgba(110, 125, 149, .32), inset 0 1px 0 rgba(255, 255, 255, .16);
  transform: translateY(-1px);
}
button.primary:disabled { opacity: .5; cursor: not-allowed; box-shadow: none; }
button.ghost {
  padding: 9px 16px; border: 1px solid var(--border);
  background: rgba(255, 255, 255, .7);
  border-radius: 9px; cursor: pointer; font-size: 13.5px; color: var(--muted);
  transition: all .2s ease;
}
button.ghost:hover:not(:disabled) { border-color: #cfd3da; color: var(--text); background: #fff; }
button.ghost:disabled { opacity: .45; cursor: not-allowed; }
button.ghost.small { padding: 5px 12px; font-size: 12.5px; }
.meta { font-size: 12.5px; color: var(--muted); }
.err { color: var(--danger); font-size: 13px; }

.spinner {
  width: 14px; height: 14px; border: 2px solid rgba(255, 255, 255, .4);
  border-top-color: #fff; border-radius: 50%; animation: spin .75s linear infinite;
  flex: none; display: inline-block;
}
.spinner.dark { border-color: rgba(110, 125, 149, .2); border-top-color: var(--primary); }
@keyframes spin { to { transform: rotate(360deg); } }

/* ---------- Output ---------- */
.output {
  background: linear-gradient(180deg, #f3f4f6 0%, #f6f6f4 100%);
  border: 1px solid var(--border); border-radius: 10px;
  padding: 12px 14px; min-height: 130px;
  position: relative; /* 让复制按钮相对它定位 */
}
.output pre {
  margin: 0; white-space: pre-wrap; word-break: break-word;
  font-family: inherit; line-height: 1.75; font-size: 14px;
}
.output .placeholder { color: #a8abb2; }

/* ---------- Terms (检索结果) ---------- */
.terms { margin-bottom: 14px; }
.term-item {
  background: var(--primary-light);
  border: 1px solid #e2e7ef;
  border-radius: 8px; padding: 8px 12px; font-size: 13px; line-height: 1.65;
  color: #585e68; word-break: break-word;
}

/* ---------- 文件翻译警告：由黄改为柔和的米杏 ---------- */
.warnings {
  background: linear-gradient(180deg, #faf6ef 0%, #f7f2e9 100%);
  border: 1px solid #eadfcd; border-radius: 10px;
  padding: 10px 14px; margin-bottom: 14px;
}
.warn-title { font-size: 12.5px; font-weight: 600; color: #94805c; margin-bottom: 4px; letter-spacing: .2px; }
.warn-item { font-size: 12px; color: #9a8a6d; line-height: 1.65; }

/* ---------- 模型管理 ---------- */
.model-card { margin-top: 24px; }
.model-list { display: flex; flex-direction: column; gap: 8px; margin-top: 10px; }
.model-item {
  display: flex; justify-content: space-between; align-items: center; gap: 10px;
  border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px;
  background: rgba(255, 255, 255, .7);
  transition: border-color .2s ease;
}
.model-item:hover { border-color: #d3d6dc; }
.model-info { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.model-name { font-size: 13.5px; font-weight: 600; font-family: Consolas, monospace; letter-spacing: -.1px; color: #4a4f58; }
.model-tag { font-size: 12px; padding: 2px 10px; border-radius: 999px; }
.model-tag.ok {
  background: rgba(122, 156, 134, .13); color: #5d8069;
}
.model-tag.miss {
  background: rgba(181, 115, 106, .11); color: #a26057;
}
.pull-box {
  margin-top: 12px; border: 1px dashed #d8d5cd; border-radius: 10px; padding: 10px 14px;
  background: rgba(255, 255, 255, .55);
}
.pull-line { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--muted); }
.pull-log {
  margin: 8px 0 0; font-size: 11.5px; color: #9a9ea7; white-space: pre-wrap;
  max-height: 90px; overflow-y: auto;
}

.tips-card {
  margin-top: 16px;
  background: rgba(255, 255, 255, .6);
  box-shadow: var(--shadow-sm);
}
footer { text-align: center; color: #a5a9b0; font-size: 12px; margin-top: 30px; letter-spacing: .2px; }

.fade-enter-active, .fade-leave-active { transition: opacity .18s ease, transform .18s ease; }
.fade-enter-from, .fade-leave-to { opacity: 0; transform: translateY(4px); }

.header-side .pill-text {
  flex: 1 1 auto;
  min-width: 0;            /* 关键：允许被压缩，省略号才会出现 */
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 圆点不参与收缩 */
.header-side .status-pill .dot,
.header-side .kb-toggle .kb-dot {
  flex: 0 0 auto;
}

/* 关键：给两个胶囊固定宽度，约 9 个汉字文本区 */
.header-side .status-pill,
.header-side .kb-toggle {
  width: 12em;
  min-width: 12em;
  max-width: 12em;   /* 覆盖 .status-pill 原有的 max-width: 340px */
  flex: 0 0 auto;
  box-sizing: border-box;
  display: inline-flex;   /* 统一为 inline-flex，避免 .status-pill 的 flex 行为差异 */
  align-items: center;
  gap: .5em;
  overflow: hidden;
}

.header-side .kb-msg {
  max-width: 12em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 右上角悬浮小按钮 */
.copy-fab {
  position: absolute;
  top: 8px;
  right: 8px;
  z-index: 1;

  padding: 4px 9px;
  font-size: 11.5px;
  line-height: 1.4;
  font-family: inherit;
  color: var(--muted, #6b7280);

  background: rgba(255, 255, 255, .72);
  border: 1px solid rgba(0, 0, 0, .08);
  border-radius: 7px;
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);

  cursor: pointer;
  opacity: .55;
  transition: opacity .18s ease, background .18s ease, color .18s ease,
              border-color .18s ease, transform .12s ease;
}
.copy-fab:hover {
  opacity: 1;
  background: rgba(255, 255, 255, .95);
  border-color: rgba(0, 0, 0, .14);
  color: var(--text, #1f2937);
}
.copy-fab:active { transform: scale(.96); }
.copy-fab:disabled { opacity: .3; cursor: not-allowed; }

/* 复制成功态：淡绿提示 */
.copy-fab.copied {
  opacity: 1;
  color: #1a7f37;
  border-color: rgba(26, 127, 55, .3);
  background: rgba(26, 127, 55, .08);
}
</style>
