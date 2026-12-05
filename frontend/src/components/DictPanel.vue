<script setup>
import { ref } from 'vue'
import { dictLookup } from '../api'

// 字词词典：规则解析（不经过 LLM），中英文混输自动分词、多词并行查询
const input = ref('')
const rendered = ref('')
const terms = ref([])      // 逐条渲染的词典条目
const entries = ref([])    // 结构化词条
const loading = ref(false)
const error = ref('')
const lookedUp = ref(false)
// 字词模式：exact=仅精确匹配（无则无）/ exact_vector=精确+向量兜底（需后端挂载向量库）
const termMode = ref(localStorage.getItem('term_mode') || 'exact')

function setTermMode(m) {
  termMode.value = m
  localStorage.setItem('term_mode', m)
}

async function doLookup() {
  if (!input.value.trim() || loading.value) return
  loading.value = true
  error.value = ''
  rendered.value = ''
  terms.value = []
  entries.value = []
  try {
    const data = await dictLookup(input.value.trim(), termMode.value)
    rendered.value = data.rendered
    terms.value = data.terms || []
    entries.value = data.entries || []
    lookedUp.value = true
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="card panel">
    <div class="mode-row">
      <span class="mode-label">查询模式</span>
      <button class="mode-chip" :class="{ on: termMode === 'exact' }" @click="setTermMode('exact')">
        精确匹配
      </button>
      <button class="mode-chip" :class="{ on: termMode === 'exact_vector' }" @click="setTermMode('exact_vector')">
        精确 + 向量兜底
      </button>
    </div>
    <p class="hint ok" style="margin-top: 0">
      基于 ECDICT / CC-CEDICT 词典<b>规则解析</b>（不经过模型改写）。中文自动 jieba 分词、
      英文按单词拆分，<b>多个词并行查询</b>；未精确命中时给出英文前缀建议。
      <template v-if="termMode === 'exact_vector'">规则未命中时降级到向量检索近似条目。</template>
      <template v-else>当前为精确模式：词典没有的就是没有，不查向量库。</template>
    </p>
    <div class="field">
      <label>查词（可输入一句话或空格分隔的多个词）</label>
      <textarea v-model="input" style="min-height: 90px"
        placeholder="如：机器学习 integration 神经网络…"></textarea>
    </div>
    <div class="actions">
      <button class="primary" :disabled="loading || !input.trim()" @click="doLookup">
        <span v-if="loading" class="spinner"></span>
        {{ loading ? '查询中…' : '查词典' }}
      </button>
      <span v-if="terms.length" class="meta">命中 {{ terms.length }} 条</span>
      <span v-if="error" class="err">{{ error }}</span>
    </div>

    <template v-if="rendered">
      <div v-for="(t, i) in terms" :key="i" class="term-item dict-item">
        <pre>{{ t }}</pre>
      </div>
    </template>
    <div v-else-if="lookedUp && !error" class="empty" style="padding: 14px 0">
      词典未收录该词。
    </div>
  </div>
</template>

<style scoped>
.dict-item { margin-bottom: 10px; }
.dict-item pre { margin: 0; white-space: pre-wrap; word-break: break-word; font-family: inherit; line-height: 1.7; }
.mode-row { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.mode-label { font-size: 12.5px; color: #6b7280; font-weight: 500; }
.mode-chip {
  font-size: 12.5px; padding: 4px 14px; border-radius: 999px; cursor: pointer;
  border: 1.5px solid var(--border); background: var(--card); color: var(--muted);
  transition: all .15s;
}
.mode-chip:hover { border-color: var(--primary); color: var(--primary); }
.mode-chip.on { background: var(--primary); border-color: var(--primary); color: #fff; }
</style>
