<script setup>
import { computed, ref } from 'vue'
import { Aim, ArrowRight, Collection, Picture } from '@element-plus/icons-vue'
import AssetImage from './AssetImage.vue'

const props = defineProps({
  report: { type: Object, default: null },
  inputs: { type: Array, default: () => [] },
  status: { type: String, default: '' },
})
const tab = ref('visual')
const preview = ref(null)
const images = computed(() => {
  const input = props.report?.inputs ?? props.inputs
  const derived = (props.report?.steps ?? []).filter((step) => step.success && step.data.asset)
    .map((step) => step.data.asset)
  return [...new Map([...input, ...derived].map((image) => [image.image_id, image])).values()]
})
const detections = computed(() => props.report?.steps.filter((step) => step.success && step.name === 'detect_objects') ?? [])
const quality = computed(() => props.report?.steps.filter((step) => step.success && step.name === 'assess_image_quality') ?? [])
const failures = computed(() => props.report?.steps.filter((step) => !step.success) ?? [])
const kinds = { original: '原始图片', derained: '去雨图片', detection: '检测可视化' }
</script>

<template>
  <aside class="result-panel" aria-label="分析结果">
    <header class="pane-heading">
      <span class="pane-icon"><Aim aria-hidden="true" /></span>
      <div><h2>分析结果</h2><p v-if="status">{{ status }}</p></div>
    </header>
    <div class="result-tabs" aria-label="结果类型">
      <button type="button" :class="{ active: tab === 'visual' }" @click="tab = 'visual'">视觉结果</button>
      <button type="button" :class="{ active: tab === 'sources' }" @click="tab = 'sources'">
        文档引用 <span v-if="report?.citations.length" class="count">{{ report.citations.length }}</span>
      </button>
    </div>
    <div class="result-body">
      <template v-if="tab === 'visual'">
        <div v-if="!images.length && !detections.length && !quality.length && !failures.length" class="results-empty">
          <span><Picture aria-hidden="true" /></span>
          <h3>暂无视觉结果</h3>
          <p>上传图片并发起分析后，可在这里查看原图、处理结果和指标。</p>
        </div>
        <div v-if="images.length" class="result-images">
          <button v-for="image in images" :key="image.image_id" class="result-image-card"
            type="button" @click="preview = image">
            <AssetImage :image-id="image.image_id" :alt="image.original_filename" />
            <span>{{ kinds[image.kind] || image.kind }} <small>{{ image.width }} × {{ image.height }}</small>
            <ArrowRight aria-hidden="true" /></span>
          </button>
        </div>
        <p v-for="(failure, index) in failures" :key="index" class="error">{{ failure.message }}</p>
        <section v-for="item in detections" :key="item.data.visualized_image_id" class="result-detail">
          <h3>目标检测 <small>{{ item.data.detections.length }} 个目标</small></h3>
          <p v-if="!item.data.detections.length" class="muted">当前置信度阈值下没有检测到目标。</p>
          <table v-else>
            <thead><tr><th>类别</th><th>置信度</th></tr></thead>
            <tbody><tr v-for="(hit, index) in item.data.detections" :key="index">
              <td>{{ hit.class_name }}</td><td>{{ (hit.confidence * 100).toFixed(1) }}%</td>
            </tr></tbody>
          </table>
        </section>
        <section v-for="(item, index) in quality" :key="index" class="result-detail">
          <h3>图像质量</h3>
          <table>
            <thead><tr><th>图像</th><th v-for="name in Object.keys(item.data.metric_help)" :key="name"
              :title="item.data.metric_help[name]">{{ name.toUpperCase() }}</th></tr></thead>
            <tbody><tr v-for="image in item.data.images" :key="image.image_id">
              <td :title="image.image_id">{{ kinds[images.find((entry) => entry.image_id === image.image_id)?.kind] || image.image_id.slice(0, 7) }}</td>
              <td v-for="name in Object.keys(item.data.metric_help)" :key="name">
                {{ image.metrics[name] === 'inf' ? '∞' : image.metrics[name]?.toFixed(3) }}
              </td>
            </tr></tbody>
          </table>
          <details><summary>指标说明</summary><p v-for="(help, name) in item.data.metric_help" :key="name">
            {{ name.toUpperCase() }} · {{ help }}</p></details>
        </section>
      </template>
      <template v-else>
        <div v-if="!report?.citations.length" class="results-empty">
          <span><Collection aria-hidden="true" /></span><h3>暂无文档引用</h3><p>检索到的片段和页码会出现在这里。</p>
        </div>
        <details v-for="item in report?.citations" :key="item.chunk_id" class="citation">
          <summary>[{{ item.citation_index }}] {{ item.source }} · 第 {{ item.page }} 页</summary>
          <p v-if="item.section" class="muted">{{ item.section }}</p>
          <p class="citation-text">{{ item.content }}</p>
          <small>余弦相似度 {{ item.score.toFixed(3) }}</small>
        </details>
      </template>
    </div>
    <el-dialog v-if="preview" :model-value="true" :title="preview.original_filename"
      width="min(820px, 90vw)" @close="preview = null">
      <AssetImage class="preview-image" :image-id="preview.image_id" :alt="preview.original_filename" />
    </el-dialog>
  </aside>
</template>
