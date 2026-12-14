<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { Collection, Delete, Document, Download, Upload } from '@element-plus/icons-vue'
import { api } from '../api/client.js'

const file = ref(null)
const docs = ref([])
const error = ref('')
const uploadStatus = ref('')
const confirmation = ref(null)
const offset = ref(0)
const limit = 25
const labels = { parsing: '解析中', indexing: '入库中', ready: '已入库', failed: '处理失败', deleting: '删除中' }
const failureReasons = {
  INVALID_PDF: 'PDF 损坏或无法解析',
  NO_PDF_TEXT: 'PDF 没有可读取的文本，请先进行 OCR',
  PDF_TOO_LONG: 'PDF 页数超过限制',
  PDF_TEXT_LIMIT: 'PDF 文本超过可提取长度',
  ENCRYPTED_PDF: 'PDF 有密码保护',
  INDEX_FAILED: '向量入库失败',
  INDEX_DELETE_FAILED: '索引删除失败，请重试',
}
let timer

async function refresh(next = offset.value) {
  try {
    const items = await api.documents({ limit, offset: next })
    if (!items.length && next) {
      if (next <= offset.value) await refresh(Math.max(0, next - limit))
      return
    }
    docs.value = items
    offset.value = next
  } catch (failure) { error.value = failure.message }
}

async function upload(event) {
  const chosen = event.target.files[0]
  event.target.value = ''
  if (!chosen) return
  uploadStatus.value = '上传中'
  error.value = ''
  try {
    const result = await api.uploadDocument(chosen, (progress) => {
      if (progress.total && progress.loaded === progress.total) uploadStatus.value = '处理中'
    })
    if (result.status === 'failed') error.value = failureReasons[result.error_code] || result.error_code
    await refresh(0)
  } catch (failure) { error.value = failure.message }
  finally { uploadStatus.value = '' }
}

async function download(document) {
  try {
    const blob = await api.blob(document.content_url)
    const url = URL.createObjectURL(blob)
    const link = window.document.createElement('a')
    link.href = url
    link.download = document.original_filename
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (failure) { error.value = failure.message }
}

async function remove() {
  const item = confirmation.value
  confirmation.value = null
  try { await api.deleteDocument(item.document_id); await refresh() }
  catch (failure) { error.value = failure.message }
}
onMounted(() => {
  refresh()
  timer = setInterval(() => {
    if (uploadStatus.value || docs.value.some((item) => ['parsing', 'indexing', 'deleting'].includes(item.status))) refresh()
  }, 2500)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <main class="library-page">
    <header class="library-header">
      <div><h1>知识库</h1><p>上传论文和实验资料，供视觉助手检索与引用。</p></div>
      <input ref="file" type="file" hidden accept=".pdf" @change="upload">
      <el-button type="primary" :icon="Upload" :loading="Boolean(uploadStatus)" @click="file.click()">
        {{ uploadStatus || '上传 PDF' }}
      </el-button>
    </header>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-if="!docs.length" class="library-empty">
      <Collection aria-hidden="true" /><h2>暂无文档</h2><p>添加可提取文本的 PDF 后，助手可以引用原文和页码。</p>
    </div>
    <div v-else class="document-list">
      <table>
        <thead><tr><th>文档</th><th>状态</th><th>页数</th><th>分块数</th><th>操作</th></tr></thead>
        <tbody><tr v-for="item in docs" :key="item.document_id">
          <td><div class="doc-name"><Document aria-hidden="true" /><div><strong>{{ item.original_filename }}</strong>
            <small>{{ new Date(item.created_at).toLocaleDateString('zh-CN') }} · {{ (item.file_size / 1024).toFixed(1) }} KB</small>
          </div></div></td>
          <td><span class="document-status" :class="item.status" :title="failureReasons[item.error_code]">
            {{ labels[item.status] || item.status }}</span></td>
          <td>{{ item.page_count ?? '—' }}</td><td>{{ item.chunk_count ?? '—' }}</td>
          <td><div class="doc-actions">
            <button type="button" class="icon-button" aria-label="下载源文件" title="下载源文件" @click="download(item)"><Download /></button>
            <button type="button" class="icon-button" aria-label="删除文档" title="删除文档"
              :disabled="['parsing', 'indexing', 'deleting'].includes(item.status)" @click="confirmation = item"><Delete /></button>
          </div></td>
        </tr></tbody>
      </table>
    </div>
    <div v-if="offset || docs.length === limit" class="pager">
      <el-button :disabled="!offset" @click="refresh(offset - limit)">上一页</el-button>
      <el-button :disabled="docs.length < limit" @click="refresh(offset + limit)">下一页</el-button>
    </div>
    <el-dialog v-if="confirmation" :model-value="true" title="删除文档" width="min(430px, 90vw)" @close="confirmation = null">
      <p>将删除该 PDF 及其知识库索引。</p>
      <template #footer><el-button @click="confirmation = null">取消</el-button>
        <el-button type="danger" @click="remove">删除文档</el-button></template>
    </el-dialog>
  </main>
</template>
