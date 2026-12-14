<script setup>
import { onMounted, ref } from 'vue'
import { Delete, Picture, Upload } from '@element-plus/icons-vue'
import { api, assetRelations } from '../api/client.js'
import AssetImage from '../components/AssetImage.vue'

const images = ref([])
const selected = ref(null)
const related = ref({})
const confirmation = ref(null)
const file = ref(null)
const loading = ref(false)
const uploading = ref(false)
const error = ref('')
const detailError = ref('')
const offset = ref(0)
const limit = 24
const kinds = { original: '原图', derained: '去雨', detection: '目标检测' }
let detailRequest = 0

async function refresh(next = offset.value) {
  try {
    loading.value = true
    const page = await api.assets({ limit, offset: next })
    if (!page.length && next) {
      if (next <= offset.value) await refresh(Math.max(0, next - limit))
      return
    }
    offset.value = next
    images.value = page
  } catch (failure) { error.value = failure.message }
  finally { loading.value = false }
}

async function upload(event) {
  const chosen = event.target.files[0]
  event.target.value = ''
  if (!chosen) return
  uploading.value = true
  error.value = ''
  try { await api.uploadAsset(chosen); await refresh(0) }
  catch (failure) { error.value = failure.message }
  finally { uploading.value = false }
}

async function inspect(image) {
  const request = ++detailRequest
  selected.value = image
  related.value = {}
  detailError.value = ''
  try {
    const result = await assetRelations(image.image_id)
    if (request === detailRequest) related.value = result
  } catch (failure) {
    if (request === detailRequest) detailError.value = failure.message
  }
}

async function remove() {
  const image = confirmation.value
  confirmation.value = null
  try {
    await api.deleteAsset(image.image_id)
    if (selected.value?.image_id === image.image_id) selected.value = null
    await refresh()
  } catch (failure) { error.value = failure.message }
}
onMounted(refresh)
</script>

<template>
  <main class="library-page">
    <header class="library-header">
      <div><h1>图片资源</h1><p>管理上传图片，以及去雨和目标检测生成的结果。</p></div>
      <input ref="file" type="file" hidden accept=".jpg,.jpeg,.png,.webp" @change="upload">
      <el-button type="primary" :icon="Upload" :loading="uploading" @click="file.click()">上传图片</el-button>
    </header>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="loading && !images.length" class="muted">正在加载图片…</p>
    <div v-else-if="!images.length" class="library-empty">
      <Picture aria-hidden="true" /><h2>暂无图片</h2><p>支持 JPG、PNG 和 WEBP 格式。</p>
    </div>
    <div v-else class="asset-grid">
      <article v-for="image in images" :key="image.image_id" class="asset-card">
        <button class="asset-preview" type="button" :aria-label="`预览 ${image.original_filename}`" @click="inspect(image)">
          <AssetImage :image-id="image.image_id" :alt="image.original_filename" />
        </button>
        <div class="asset-card-title">
          <strong :title="image.original_filename">{{ image.original_filename }}</strong>
          <button class="icon-button" type="button" :aria-label="`删除 ${image.original_filename}`"
            @click="confirmation = image"><Delete /></button>
        </div>
        <div class="asset-meta"><span>{{ kinds[image.kind] }}</span><span>{{ image.width }} × {{ image.height }}</span><span>{{ image.format }}</span></div>
      </article>
    </div>
    <div v-if="offset || images.length === limit" class="pager">
      <el-button :disabled="!offset || loading" @click="refresh(offset - limit)">上一页</el-button>
      <el-button :disabled="images.length < limit || loading" @click="refresh(offset + limit)">下一页</el-button>
    </div>
    <el-dialog v-if="selected" :model-value="true" :title="selected.original_filename" width="min(900px, 94vw)"
      @close="selected = null; detailRequest += 1">
      <div class="asset-detail-images" :class="{ comparison: related.parent }">
        <figure v-if="related.parent">
          <AssetImage class="preview-image" :image-id="related.parent.image_id" :alt="related.parent.original_filename" />
          <figcaption>源图片 <button type="button" class="text-button" @click="inspect(related.parent)">查看</button></figcaption>
        </figure>
        <figure>
          <AssetImage class="preview-image" :image-id="selected.image_id" :alt="selected.original_filename" />
          <figcaption>{{ kinds[selected.kind] }} · {{ selected.width }} × {{ selected.height }}
            · {{ (selected.file_size / 1024).toFixed(1) }} KB · {{ selected.format }}</figcaption>
        </figure>
      </div>
      <p v-if="detailError" class="error">{{ detailError }}</p>
      <div v-if="related.children?.length" class="relation-links">
        <button v-for="child in related.children" :key="child.image_id" class="text-button" type="button"
          @click="inspect(child)">查看{{ kinds[child.kind] }}</button>
      </div>
      <table v-if="selected.details?.detections?.length">
        <thead><tr><th>类别</th><th>置信度</th><th>边界框</th></tr></thead>
        <tbody><tr v-for="(hit, index) in selected.details.detections" :key="index">
          <td>{{ hit.class_name }}</td><td>{{ (hit.confidence * 100).toFixed(1) }}%</td>
          <td>{{ hit.bbox_xyxy.map((coordinate) => coordinate.toFixed(1)).join(', ') }}</td>
        </tr></tbody>
      </table>
    </el-dialog>
    <el-dialog v-if="confirmation" :model-value="true" title="删除图片" width="min(430px, 90vw)"
      @close="confirmation = null">
      <p>将删除此图片及从它生成的所有派生图片。</p>
      <template #footer><el-button @click="confirmation = null">取消</el-button>
        <el-button type="danger" @click="remove">删除图片</el-button></template>
    </el-dialog>
  </main>
</template>
