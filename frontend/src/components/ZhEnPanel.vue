<script setup>
import { computed, ref } from 'vue'
import { translate, translateFiles } from '../api'
import FileResultModal from './FileResultModal.vue'

// 与后端一致的计数口径：中文字符 + 英文单词
const CJK_RE = /[\u4e00-\u9fff\u3400-\u4dbf]/g
const WORD_RE = /[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*/g
const TRIGGER = 810

function countUnits(text) {
  return (text.match(CJK_RE) || []).length + (text.match(WORD_RE) || []).length
}

const domain = ref('')
const direction = ref('auto')
// 字词模式：exact=仅精确匹配 / exact_vector=精确+向量兜底
const termMode = ref(localStorage.getItem('term_mode') || 'exact')
function setTermMode(m) {
  termMode.value = m
  localStorage.setItem('term_mode', m)
}
const input = ref('')
const output = ref('')
const terms = ref([])          // 字词翻译时的检索结果（词典原始条目）
const isWordMode = ref(false)  // 本次是否为字词查询
const loading = ref(false)
const error = ref('')
const chunks = ref(0)
const copied = ref(false)
const warnings = ref([])
const fileMsg = ref('')
const uploading = ref(false)
const fileInput = ref(null)
const fileResults = ref(null)   // 批量翻译结果（非空时弹出结果弹窗）

async function doUpload(ev) {
  const files = Array.from(ev.target.files || [])
  ev.target.value = ''
  if (!files.length || uploading.value) return
  uploading.value = true
  fileMsg.value = ''
  error.value = ''
  try {
    const data = await translateFiles(files, { domain: domain.value, direction: direction.value })
    fileResults.value = data.results || []
  } catch (e) {
    error.value = e.message
  } finally {
    uploading.value = false
  }
}

const units = computed(() => countUnits(input.value))
const nearLimit = computed(() => units.value > TRIGGER * 0.9)

async function doTranslate() {
  if (!input.value.trim() || loading.value) return
  loading.value = true
  error.value = ''
  output.value = ''
  terms.value = []
  warnings.value = []
  fileMsg.value = ''
  isWordMode.value = countUnits(input.value.trim()) < 5 && !/[。？！，；.?!,;]/.test(input.value)
  try {
    const data = await translate({ text: input.value, domain: domain.value, direction: direction.value, term_mode: termMode.value })
    output.value = data.result
    chunks.value = data.chunks
    terms.value = data.terms || []
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

async function copyOutput() {
  if (!output.value) return
  await navigator.clipboard.writeText(output.value)
  copied.value = true
  setTimeout(() => (copied.value = false), 1500)
}
</script>

<template>
  <div class="card panel">
    <div class="field-row">
      <div class="field">
        <label>领域（可留空；非空时注入"这是{领域}领域的内容"前缀）</label>
        <input v-model="domain" placeholder="如：医学、法律、计算机…" />
      </div>
      <div class="field" style="max-width: 160px">
        <label>翻译方向</label>
        <select v-model="direction">
          <option value="auto">自动检测</option>
          <option value="zh2en">中 → 英</option>
          <option value="en2zh">英 → 中</option>
        </select>
      </div>
      <div class="field" style="max-width: 190px">
        <label>字词查询模式</label>
        <select v-model="termMode" @change="localStorage.setItem('term_mode', termMode)">
          <option value="exact">精确匹配（无则无）</option>
          <option value="exact_vector">精确 + 向量兜底</option>
        </select>
      </div>
    </div>

    <div class="field">
      <label>翻译内容</label>
      <textarea v-model="input" placeholder="输入或粘贴待翻译文本，查询单词时会同时展示词典检索结果…（注：长文本翻译或文件翻译推荐手动切换翻译方向）"></textarea>
      <div class="hint" :class="nearLimit ? 'warn' : 'ok'">
        <b>{{ units }}</b> 字/词
        <template v-if="units > TRIGGER">（超过 {{ TRIGGER }}，将自动分块翻译）</template>
        <template v-else-if="nearLimit">（接近 {{ TRIGGER }} 阈值，即将分块）</template>
      </div>
    </div>

    <div class="actions">
      <button class="primary" :disabled="loading || !input.trim()" @click="doTranslate">
        <span v-if="loading" class="spinner"></span>
        {{ loading ? '翻译中…' : '翻译' }}
      </button>
      <button class="ghost" :disabled="uploading" @click="fileInput.click()">
        {{ uploading ? '翻译文件中…' : '📄 上传 .md / .docx 翻译（可多选）' }}
      </button>
      <input ref="fileInput" type="file" accept=".md,.markdown,.txt,.docx" multiple style="display:none" @change="doUpload" />
      <span v-if="chunks > 1" class="meta">已分 {{ chunks }} 块翻译并自动合并</span>
      <span v-if="fileMsg" class="meta">{{ fileMsg }}</span>
      <span v-if="error" class="err">{{ error }}</span>
    </div>
    <div v-if="warnings.length" class="warnings">
      <div class="warn-title">⚠️ 排版校验警告（{{ warnings.length }} 条）</div>
      <div v-for="(w, i) in warnings" :key="i" class="warn-item">{{ w }}</div>
    </div>
    <FileResultModal v-if="fileResults" :results="fileResults" @close="fileResults = null" />

    <!-- 字词翻译：检索结果展示 -->
    <div v-if="terms.length" class="terms">
      <div class="terms-title">📖 词典检索结果（{{ terms.length }} 条）</div>
      <div class="term-list">
        <div v-for="(t, i) in terms" :key="i" class="term-item">{{ t }}</div>
      </div>
    </div>

    <div class="field">
      <label>{{ isWordMode ? '词典查询结果（规则解析）' : '模型输出' }}</label>
      <div class="output">
        <button
          v-if="output"
          class="copy-fab"
          :class="{ copied }"
          type="button"
          @click="copyOutput"
        >
          {{ copied ? '已复制 ✓' : '复制' }}
        </button>
        <pre v-if="output">{{ output }}</pre>
        <pre v-else class="placeholder">（译文将显示在这里，保留换行排版）</pre>
      </div>
    </div>
  </div>
</template>
