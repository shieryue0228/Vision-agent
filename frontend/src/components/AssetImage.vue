<script setup>
import { onUnmounted, ref, watch } from 'vue'
import { Picture } from '@element-plus/icons-vue'
import { api } from '../api/client.js'

const props = defineProps({ imageId: { type: String, required: true }, alt: { type: String, default: '图片预览' } })
const url = ref('')
const error = ref(false)

function reset() {
  if (url.value) URL.revokeObjectURL(url.value)
  url.value = ''
  error.value = false
}

watch(() => props.imageId, async (id, _, onCleanup) => {
  reset()
  const abort = new AbortController()
  onCleanup(() => abort.abort())
  try {
    const blob = await api.blob(`/api/assets/${id}/content`, abort.signal)
    if (!abort.signal.aborted) url.value = URL.createObjectURL(blob)
  } catch {
    if (!abort.signal.aborted) error.value = true
  }
}, { immediate: true })
onUnmounted(reset)
</script>

<template>
  <img v-if="url" class="asset-image" :src="url" :alt="alt">
  <div v-else class="image-placeholder" :aria-label="error ? '图片无法预览' : '图片加载中'">
    <Picture aria-hidden="true" /><span v-if="error">无法预览</span>
  </div>
</template>
