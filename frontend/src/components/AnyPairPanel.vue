<script setup>
import { computed, ref } from 'vue'
import { translate, translateFiles } from '../api'
import FileResultModal from './FileResultModal.vue'

const CJK_RE = /[\u4e00-\u9fff\u3400-\u4dbf]/g
const WORD_RE = /[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*/g
const TRIGGER = 810
const countUnits = (t) => (t.match(CJK_RE) || []).length + (t.match(WORD_RE) || []).length

const srcLang = ref('')
const dstLang = ref('')
const input = ref('')
const output = ref('')
const loading = ref(false)
const error = ref('')
const chunks = ref(0)
const copied = ref(false)
const warnings = ref([])
const fileMsg = ref('')
const uploading = ref(false)
const fileInput = ref(null)
const fileResults = ref(null)

async function doUpload(ev) {
  const files = Array.from(ev.target.files || [])
  ev.target.value = ''
  if (!files.length || uploading.value) return
  uploading.value = true
  fileMsg.value = ''
  error.value = ''
  try {
    const data = await translateFiles(files, { src_lang: srcLang.value, dst_lang: dstLang.value })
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
  warnings.value = []
  fileMsg.value = ''
  try {
    const data = await translate({
      text: input.value,
      src_lang: srcLang.value || '原文语种',
      dst_lang: dstLang.value || '目标语种',
    })
    output.value = data.result
    chunks.value = data.chunks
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
        <label>源语种</label>
        <input v-model="srcLang" placeholder="如：日语 / 法语 / 德语…" />
      </div>
      <div class="field">
        <label>目标语种</label>
        <input v-model="dstLang" placeholder="如：中文 / English…" />
      </div>
    </div>
    <p class="hint ok" style="margin: -6px 0 12px">其他语种互译仅提供文段翻译（无字词级检索改写，同一长文本分块规则仍然生效）。</p>

    <div class="field">
      <label>翻译内容</label>
      <textarea v-model="input" placeholder="输入或粘贴待翻译文本…"></textarea>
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
