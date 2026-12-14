<script setup>
import { ref, watch } from 'vue'

const props = defineProps({
  progress: { type: Object, required: true },
  busy: Boolean,
  referenceId: { type: String, default: null },
  uploading: Boolean,
})
const emit = defineEmits(['resume', 'cancel', 'upload-reference'])
const editing = ref(false)
const draft = ref('')
const parseError = ref('')
const labels = {
  pending: '待执行', running: '执行中', succeeded: '已完成',
  failed: '执行失败', blocked: '受阻', skipped: '已跳过', retrying: '重试中',
  cancelled: '已取消',
}
watch(() => props.progress.waiting?.interrupt_id, () => {
  editing.value = false
  parseError.value = ''
})
function edit() {
  draft.value = JSON.stringify(props.progress.plan, null, 2)
  editing.value = true
}
function submitEdit() {
  try {
    const plan = JSON.parse(draft.value)
    emit('resume', 'edit', { plan })
    parseError.value = ''
  } catch {
    parseError.value = '请检查计划的 JSON 格式。'
  }
}
</script>

<template>
  <section v-if="progress.plan?.tasks.length" class="task-plan" aria-label="任务计划">
    <div class="task-plan-heading">
      <strong>{{ progress.plan.goal }}</strong>
      <small>计划 v{{ progress.version }}</small>
    </div>
    <p v-if="progress.reason" class="muted">{{ progress.reason }}</p>
    <ol class="task-plan-list">
      <li v-for="task in progress.plan.tasks" :key="task.task_id">
        <span>
          <code>{{ task.task_id }}</code> {{ task.description }}
          <small>{{ task.tool_name }}<template v-if="task.depends_on.length"> · 依赖 {{ task.depends_on.join('、') }}</template></small>
        </span>
        <el-tag size="small" effect="plain">{{ labels[progress.statuses?.[task.task_id]] ?? '待执行' }}</el-tag>
      </li>
    </ol>
    <template v-if="progress.waiting">
      <p role="status">{{ progress.waiting.message }}</p>
      <div class="task-plan-actions">
        <template v-if="progress.waiting.interrupt_type === 'plan_confirmation'">
          <el-button v-if="!editing" type="primary" :disabled="busy" @click="emit('resume', 'approve')">确认执行</el-button>
          <el-button v-if="!editing" :disabled="busy" @click="edit">修改计划</el-button>
          <el-button v-else type="primary" :disabled="busy" @click="submitEdit">验证并执行</el-button>
        </template>
        <template v-else>
          <input type="file" accept=".jpg,.jpeg,.png,.webp" aria-label="上传干净参考图"
            :disabled="busy || uploading" @change="emit('upload-reference', $event)">
          <el-button type="primary" :disabled="busy || uploading || !referenceId"
            @click="emit('resume', 'provide_reference', { reference_image_id: referenceId })">使用参考图继续</el-button>
          <el-button :disabled="busy || uploading" @click="emit('resume', 'use_blind_metrics')">改用 BRISQUE、PIQE</el-button>
        </template>
        <el-button :disabled="busy || uploading" @click="emit('cancel')">取消任务</el-button>
      </div>
      <textarea v-if="editing" v-model="draft" class="plan-editor" rows="10" aria-label="编辑计划 JSON"></textarea>
      <p v-if="parseError" class="error" role="alert">{{ parseError }}</p>
    </template>
  </section>
</template>

<style scoped>
.task-plan { margin: 1rem 0; padding: .9rem 1rem; border: 1px solid var(--el-border-color); border-radius: 12px; }
.task-plan-heading, .task-plan-list li { display: flex; justify-content: space-between; align-items: start; gap: .75rem; }
.task-plan-list { padding: 0; list-style: none; }
.task-plan-list li { padding: .55rem 0; border-top: 1px solid var(--el-border-color-light); }
.task-plan-list small { display: block; color: var(--el-text-color-secondary); margin-top: .25rem; }
.task-plan-actions { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; }
.task-plan-actions :deep(.el-button) { margin-left: 0; }
.plan-editor { width: 100%; margin-top: .6rem; font-family: monospace; }
</style>
