<script setup>
// 批量文件翻译结果弹窗：逐文件展示保存路径与失败原因
import { ref } from 'vue'

const props = defineProps({
  results: { type: Array, default: () => [] }, // [{filename, status, saved_as, chunks, warnings, detail}]
})
const emit = defineEmits(['close'])
const copiedIdx = ref(-1)

const okCount = props.results.filter((r) => r.status === 'ok').length

async function copyPath(path, i) {
  await navigator.clipboard.writeText(path)
  copiedIdx.value = i
  setTimeout(() => (copiedIdx.value = -1), 1500)
}
</script>

<template>
  <div class="modal-mask" @click.self="emit('close')">
    <div class="modal">
      <div class="modal-head">
        <h3>文件翻译完成（{{ okCount }}/{{ results.length }} 成功）</h3>
        <button class="modal-close" @click="emit('close')">✕</button>
      </div>
      <div class="modal-body">
        <p class="modal-tip">译文已保存到本机，可在下方复制路径打开：</p>
        <div v-for="(r, i) in results" :key="i" class="file-item" :class="r.status">
          <div class="file-row">
            <span class="file-status">{{ r.status === 'ok' ? '✓' : '✗' }}</span>
            <span class="file-name">{{ r.filename }}</span>
            <span v-if="r.chunks > 1" class="file-meta">分 {{ r.chunks }} 块</span>
            <span v-if="r.warnings?.length" class="file-meta warn">{{ r.warnings.length }} 条警告</span>
          </div>
          <div v-if="r.status === 'ok'" class="file-path">
            <code>{{ r.saved_as }}</code>
            <button class="mini" @click="copyPath(r.saved_as, i)">
              {{ copiedIdx === i ? '已复制 ✓' : '复制路径' }}
            </button>
          </div>
          <div v-else class="file-err">{{ r.detail }}</div>
          <div v-if="r.warnings?.length" class="file-warn-list">
            <div v-for="(w, j) in r.warnings" :key="j">⚠ {{ w }}</div>
          </div>
        </div>
      </div>
      <div class="modal-foot">
        <button class="primary" @click="emit('close')">知道了</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.modal-mask {
  position: fixed; inset: 0; background: rgba(15, 18, 35, .45);
  display: flex; align-items: center; justify-content: center; z-index: 100;
}
.modal {
  background: #fff; border-radius: 14px; width: min(620px, 92vw);
  max-height: 80vh; display: flex; flex-direction: column;
  box-shadow: 0 20px 60px rgba(0, 0, 0, .25);
}
.modal-head { display: flex; justify-content: space-between; align-items: center; padding: 16px 20px 8px; }
.modal-head h3 { margin: 0; font-size: 16px; }
.modal-close { border: none; background: none; font-size: 15px; cursor: pointer; color: #6b7280; }
.modal-body { padding: 4px 20px; overflow-y: auto; }
.modal-tip { font-size: 12.5px; color: #6b7280; margin: 4px 0 12px; }
.file-item { border: 1px solid #e5e7f0; border-radius: 10px; padding: 10px 14px; margin-bottom: 10px; }
.file-item.error { border-color: #fecaca; background: #fef7f7; }
.file-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.file-status { font-weight: 700; }
.file-item.ok .file-status { color: #16a34a; }
.file-item.error .file-status { color: #dc2626; }
.file-name { font-size: 14px; font-weight: 600; word-break: break-all; }
.file-meta { font-size: 12px; color: #6b7280; }
.file-meta.warn { color: #b45309; }
.file-path { display: flex; align-items: center; gap: 8px; margin-top: 6px; flex-wrap: wrap; }
.file-path code {
  font-size: 12px; background: #f4f5fb; border: 1px solid #e5e7f0;
  border-radius: 6px; padding: 3px 8px; word-break: break-all;
}
.file-err { font-size: 12.5px; color: #b91c1c; margin-top: 4px; }
.file-warn-list { font-size: 12px; color: #92400e; margin-top: 6px; line-height: 1.6; }
button.mini {
  font-size: 12px; padding: 3px 10px; border-radius: 7px; cursor: pointer;
  border: 1px solid #dfe3ff; background: #eef2ff; color: #4338ca;
}
.modal-foot { padding: 12px 20px 16px; display: flex; justify-content: flex-end; }
</style>
