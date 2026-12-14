<script setup>
import { computed, inject, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  Aim,
  ArrowLeft,
  ArrowRight,
  ChatDotRound,
  Collection,
  Delete,
  FolderOpened,
  MagicStick,
  Picture,
  Plus,
  Promotion,
  VideoPause,
} from "@element-plus/icons-vue";
import { api } from "../api/client.js";
import { chatStream, resumeStream } from "../api/ai.js";
import { reduceRunProgress } from "../utils/runProgress.js";
import TaskPlanPanel from "../components/TaskPlanPanel.vue";
import AssetImage from "../components/AssetImage.vue";
import ResultPanel from "../components/ResultPanel.vue";
import MarkdownMessage from "../components/MarkdownMessage.vue";
const route = useRoute();
const router = useRouter();
const refreshConversations = inject("refreshConversations", async () => {});
const message = ref("");
const attachments = ref([]);
const referenceId = ref(null);
const messages = ref([]);
const messagePageSize = 100;
const historyCount = ref(0);
const hasOlder = ref(false);
const loadingOlder = ref(false);
const loadingHistory = ref(false);
const transcript = ref(null);
const input = ref(null);
const uploadInput = ref(null);
const picker = ref(false);
const library = ref([]);
const libraryOffset = ref(0);
const libraryError = ref("");
const deleteDialog = ref(false);
const busy = ref(false);
const uploading = ref(false);
const error = ref("");
const status = ref("");
const tools = ref([]);
const report = ref(null);
const runInputs = ref([]);
const resultVisible = ref(true);
const pendingId = ref("");
const progress = ref({});
const waiting = computed(() => progress.value.waiting);
const pausedReference = ref(null);
const uploadReferenceBusy = ref(false);
const partialReport = computed(() => {
  if (!waiting.value?.steps.length) return null;
  const pause = waiting.value;
  return { inputs: pause.inputs, steps: pause.steps, citations: [] };
});
let controller;
let generation = 0;
const examples = [
  { icon: Aim, title: "目标检测", text: "检测这张图片里的车辆和行人。" },
  {
    icon: MagicStick,
    title: "去雨后检测",
    text: "先对这张雨天图片去雨，然后检测其中的车辆。",
  },
  {
    icon: Collection,
    title: "查询专业资料",
    text: "在知识库里查找 MVDR-Net 的 LRCL 模块设计，标出文档和页码。",
  },
];
const empty = computed(() => !messages.value.length && !busy.value);

function scroll(force = false) {
  const area = transcript.value;
  if (
    area &&
    (force || area.scrollHeight - area.scrollTop - area.clientHeight < 160)
  ) {
    nextTick(() => {
      area.scrollTop = area.scrollHeight;
    });
  }
}

watch(
  () => [route.params.id, route.query.draft],
  async ([id]) => {
    if (id && id === pendingId.value) {
      pendingId.value = "";
      return;
    }
    generation += 1;
    const turn = generation;
    controller?.abort();
    message.value = "";
    attachments.value = [];
    referenceId.value = null;
    messages.value = [];
    historyCount.value = 0;
    hasOlder.value = false;
    loadingOlder.value = false;
    report.value = null;
    error.value = "";
    status.value = "";
    tools.value = [];
    runInputs.value = [];
    progress.value = {};
    pausedReference.value = null;
    busy.value = false;
    loadingHistory.value = Boolean(id);
    if (!id) return;
    try {
      const [rows, active] = await Promise.all([
        api.messages(id),
        api.activeRun(id),
      ]);
      if (turn !== generation) return;
      messages.value = rows;
      historyCount.value = rows.length;
      hasOlder.value = rows.length === messagePageSize;
      report.value =
        [...messages.value].reverse().find((item) => item.report)?.report ||
        null;
      if (active?.interrupt) {
        applyRunEvent({
          ...active.interrupt,
          type: "interrupt",
          status: active.status,
          run_id: active.run_id,
          conversation_id: id,
        });
      }
      scroll(true);
    } catch (failure) {
      if (turn === generation) error.value = failure.message;
    } finally {
      if (turn === generation) loadingHistory.value = false;
    }
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  generation += 1;
  controller?.abort();
});

async function loadOlder() {
  const id = route.params.id;
  if (!id || busy.value || loadingOlder.value) return;
  const turn = generation;
  const area = transcript.value;
  const previousHeight = area?.scrollHeight || 0;
  loadingOlder.value = true;
  try {
    const rows = await api.messages(id, {
      offset: historyCount.value,
      limit: messagePageSize,
    });
    if (turn !== generation) return;
    historyCount.value += rows.length;
    hasOlder.value = rows.length === messagePageSize;
    messages.value.unshift(...rows);
    await nextTick();
    if (area) area.scrollTop += area.scrollHeight - previousHeight;
  } catch (failure) {
    if (turn === generation) error.value = failure.message;
  } finally {
    if (turn === generation) loadingOlder.value = false;
  }
}

function addAsset(asset) {
  if (
    !attachments.value.some((item) => item.image_id === asset.image_id) &&
    attachments.value.length < 8
  ) {
    attachments.value.push(asset);
  }
}

async function upload(event) {
  const files = Array.from(event.target.files).slice(
    0,
    8 - attachments.value.length,
  );
  event.target.value = "";
  if (!files.length) return;
  const turn = generation;
  uploading.value = true;
  error.value = "";
  try {
    for (const file of files) {
      const asset = await api.uploadAsset(file);
      if (turn !== generation) break;
      addAsset(asset);
    }
  } catch (failure) {
    if (turn === generation) error.value = failure.message;
  } finally {
    uploading.value = false;
  }
}

async function openLibrary(offset = 0) {
  picker.value = true;
  libraryError.value = "";
  try {
    const items = await api.assets({ limit: 24, offset });
    if (!items.length && offset) return;
    library.value = items;
    libraryOffset.value = offset;
  } catch (failure) {
    libraryError.value = failure.message;
  }
}

function chooseExample(text) {
  message.value = text;
  nextTick(() => input.value?.focus());
}

function onEnter(event) {
  if (event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  send();
}

async function send() {
  if (
    !message.value.trim() ||
    busy.value ||
    waiting.value ||
    uploading.value ||
    loadingOlder.value ||
    loadingHistory.value
  )
    return;
  const turn = generation;
  const text = message.value.trim();
  const images = attachments.value;
  const reference = referenceId.value;
  const id = route.params.id ?? null;
  const request = new AbortController();
  controller = request;
  const userRow = {
    id: crypto.randomUUID(),
    content: text,
    role: "user",
    image_ids: images.map((item) => item.image_id),
  };
  const assistantRow = {
    id: crypto.randomUUID(),
    content: "",
    role: "assistant",
    report: null,
  };
  const position = messages.value.length + 1;
  messages.value.push(userRow, assistantRow);
  busy.value = true;
  status.value = "正在连接";
  error.value = "";
  report.value = null;
  runInputs.value = images;
  tools.value = [];
  progress.value = {};
  message.value = "";
  attachments.value = [];
  referenceId.value = null;
  scroll(true);
  let assignedId = id;
  let accepted = false;
  let savedAssistant = false;
  try {
    await chatStream(
      {
        message: text,
        conversation_id: id,
        image_ids: userRow.image_ids,
        reference_image_id: reference,
      },
      request.signal,
      (event) => {
        if (turn !== generation) return;
        const row = messages.value[position];
        assignedId = event.conversation_id || assignedId;
        accepted = true;
        row.run_id = event.run_id;
        savedAssistant = event.type === "done";
        applyRunEvent(event, row);
      },
    );
  } catch (failure) {
    if (turn !== generation) return;
    status.value = request.signal.aborted ? "已停止" : "连接失败";
    if (!request.signal.aborted) error.value = failure.message;
    if (!accepted && status.value === "连接失败") {
      messages.value.splice(position - 1, 2);
      message.value = text;
      attachments.value = images;
      referenceId.value = reference;
    }
  } finally {
    if (turn === generation) {
      busy.value = false;
      controller = null;
      if (accepted) historyCount.value += savedAssistant ? 2 : 1;
      if (!savedAssistant && waiting.value) messages.value.splice(position, 1);
      if (assignedId && !id) {
        pendingId.value = assignedId;
        await router.replace({
          name: "conversation",
          params: { id: assignedId },
        });
      }
      await refreshConversations();
    }
  }
}

function applyRunEvent(event, row) {
  progress.value = reduceRunProgress(progress.value, event);
  if (event.type === "status") status.value = event.message;
  else if (event.type === "inputs") runInputs.value = event.assets;
  else if (event.type === "token" && row) row.content += event.content;
  else if (event.type === "tool_start")
    tools.value.push({ ...event, running: true });
  else if (event.type === "tool_end") {
    const tool = tools.value.find(
      (item) => item.call_id === event.call_id && item.running,
    );
    if (tool) Object.assign(tool, event, { running: false });
  } else if (event.type === "interrupt") {
    report.value = null;
    runInputs.value = event.inputs;
    pausedReference.value = null;
    status.value =
      event.interrupt_type === "plan_confirmation"
        ? "等待确认计划"
        : "等待补充参考图";
  } else if (event.type === "done") {
    status.value =
      event.report.execution_status === "partial" ? "部分完成" : "执行完成";
    row.content = event.report.answer;
    row.report = event.report;
    report.value = event.report;
  } else if (event.type === "error") {
    error.value = event.message;
    status.value = "执行失败";
  }
  scroll();
}

async function uploadReference(event) {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file || !waiting.value) return;
  const turn = generation;
  const interruptId = waiting.value.interrupt_id;
  uploadReferenceBusy.value = true;
  error.value = "";
  try {
    const image = await api.uploadAsset(file);
    if (turn === generation && waiting.value?.interrupt_id === interruptId) {
      pausedReference.value = image.image_id;
    }
  } catch (failure) {
    if (turn === generation) error.value = failure.message;
  } finally {
    uploadReferenceBusy.value = false;
  }
}

async function continueRun(action, fields = {}) {
  const pause = waiting.value;
  if (!pause || busy.value) return;
  const turn = generation;
  const request = new AbortController();
  controller = request;
  busy.value = true;
  error.value = "";
  const position = messages.value.length;
  messages.value.push({
    id: crypto.randomUUID(),
    run_id: pause.run_id,
    content: "",
    role: "assistant",
    report: null,
  });
  let started = false;
  let finished = false;
  try {
    await resumeStream(
      pause.run_id,
      { interrupt_id: pause.interrupt_id, action, ...fields },
      request.signal,
      (event) => {
        if (turn !== generation) return;
        if (!started) progress.value = { ...progress.value, waiting: null };
        started = true;
        finished = event.type === "done";
        applyRunEvent(event, messages.value[position]);
      },
    );
  } catch (failure) {
    if (turn === generation && !request.signal.aborted)
      error.value = failure.message;
    if (turn === generation && request.signal.aborted) status.value = "已停止";
  } finally {
    if (turn === generation) {
      if (finished) historyCount.value += 1;
      else messages.value.splice(position, 1);
      busy.value = false;
      controller = null;
      await refreshConversations();
    }
  }
}

async function cancelRun() {
  if (!waiting.value || busy.value) return;
  const turn = generation;
  busy.value = true;
  error.value = "";
  try {
    await api.cancelRun(waiting.value.run_id);
    if (turn !== generation) return;
    progress.value = {
      ...progress.value,
      waiting: null,
      statuses: Object.fromEntries(
        Object.entries(progress.value.statuses || {}).map(([key, value]) => [
          key,
          value === "succeeded" || value === "failed" ? value : "cancelled",
        ]),
      ),
    };
    status.value = "已取消";
  } catch (failure) {
    if (turn === generation) error.value = failure.message;
  } finally {
    if (turn === generation) busy.value = false;
  }
}

async function removeConversation() {
  try {
    await api.deleteConversation(route.params.id);
    deleteDialog.value = false;
    await refreshConversations();
    await router.replace({ name: "workbench" });
  } catch (failure) {
    error.value = failure.message;
    deleteDialog.value = false;
  }
}
</script>
<style scoped>
.markdown-body {
  min-width: 0;
  max-width: 100%;
  font-size: 14px;
  line-height: 1.8;
  overflow-wrap: anywhere;
  overflow-x: auto;
}

/* 标题样式 */
.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3) {
  margin: 20px 0 12px;
  font-weight: 600;
  line-height: 1.5;
}

.markdown-body :deep(h1) {
  font-size: 22px;
}

.markdown-body :deep(h2) {
  font-size: 18px;
}

.markdown-body :deep(h3) {
  font-size: 16px;
}

/* 段落样式 */
.markdown-body :deep(p) {
  margin: 10px 0;
  white-space: normal;
}

/* 加粗文字 */
.markdown-body :deep(strong) {
  font-weight: 600;
}

/* 表格样式 */
.markdown-body :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 16px 0;
  font-size: 13px;
}

.markdown-body :deep(th),
.markdown-body :deep(td) {
  padding: 10px 12px;
  border: 1px solid #e5e7eb;
  text-align: left;
}

.markdown-body :deep(th) {
  background-color: #f3f4f6;
  font-weight: 600;
}

/* 有序列表和无序列表 */
.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  padding-left: 24px;
  margin: 10px 0;
}

.markdown-body :deep(li) {
  margin: 5px 0;
}

/* 行内代码，例如图片 ID */
.markdown-body :deep(code) {
  padding: 2px 5px;
  border-radius: 4px;
  background-color: #f3f4f6;
  font-size: 12px;
}

/* 多行代码块 */
.markdown-body :deep(pre) {
  padding: 14px;
  border-radius: 8px;
  background-color: #f3f4f6;
  overflow-x: auto;
}

.markdown-body :deep(pre code) {
  padding: 0;
  background: none;
}

/* 引用内容 */
.markdown-body :deep(blockquote) {
  margin: 12px 0;
  padding: 4px 12px;
  border-left: 4px solid #d1d5db;
  color: #64748b;
}

/* 分割线 */
.markdown-body :deep(hr) {
  margin: 20px 0;
  border: none;
  border-top: 1px solid #e5e7eb;
}

.markdown-body :deep(a) {
  color: #2563eb;
  text-decoration: underline;
}
</style>
<template>
  <main class="workbench" :class="{ 'result-hidden': !resultVisible }">
    <section class="chat-pane">
      <header class="chat-header">
        <div><h1>视觉分析工作台</h1></div>
        <div class="chat-actions">
          <button
            v-if="route.params.id"
            type="button"
            title="删除会话"
            aria-label="删除会话"
            class="icon-button"
            :disabled="busy"
            @click="deleteDialog = true"
          >
            <Delete />
          </button>
          <button
            type="button"
            title="切换结果面板"
            class="text-button"
            :aria-expanded="resultVisible"
            @click="resultVisible = !resultVisible"
          >
            <Picture />结果
          </button>
        </div>
      </header>
      <div ref="transcript" class="transcript">
        <div v-if="empty" class="chat-intro">
          <div class="intro-mark"><Aim aria-hidden="true" /></div>
          <h2>今天想分析些什么？</h2>
          <p>上传图片进行检测、去雨和质量评估，或查询你的视觉算法资料。</p>
          <div class="examples">
            <button
              v-for="example in examples"
              :key="example.title"
              type="button"
              @click="chooseExample(example.text)"
            >
              <component :is="example.icon" aria-hidden="true" />
              <span>{{ example.title }}</span
              ><ArrowRight class="example-arrow" aria-hidden="true" />
            </button>
          </div>
        </div>
        <div v-else class="message-list">
          <button
            v-if="hasOlder"
            type="button"
            class="text-button"
            :disabled="loadingOlder || busy"
            @click="loadOlder"
          >
            {{ loadingOlder ? "正在加载…" : "加载更早的消息" }}
          </button>
          <article
            v-for="item in messages"
            :key="item.id"
            class="chat-message"
            :class="item.role"
            v-show="item.content || (item.role === 'assistant' && busy)"
          >
            <span class="message-mark">
              <Aim
                v-if="item.role === 'assistant'"
                aria-hidden="true"
              /><ChatDotRound v-else aria-hidden="true" />
            </span>
            <div class="message-content">
              <span class="message-role">{{
                item.role === "assistant" ? "VisionAgent" : "你"
              }}</span>
              <div
                v-if="item.role === 'user' && item.image_ids.length"
                class="message-images"
              >
                <AssetImage
                  v-for="id in item.image_ids"
                  :key="id"
                  :image-id="id"
                />
              </div>
              <!-- AI 回答使用 Markdown 格式渲染 -->
              <MarkdownMessage
                v-if="item.content && item.role === 'assistant'"
                :content="item.content"
              />

              <!-- 用户消息仍然按照普通文本展示 -->
              <p v-else-if="item.content">
                {{ item.content }}
              </p>

              <!-- 等待大模型生成回答 -->
              <p v-else-if="busy" class="muted">正在处理…</p>
              <button
                v-if="item.report"
                type="button"
                class="text-button result-link"
                @click="
                  report = item.report;
                  resultVisible = true;
                "
              >
                查看结果 <ArrowRight />
              </button>
            </div>
          </article>
        </div>
        <TaskPlanPanel
          :progress="progress"
          :busy="busy"
          :reference-id="pausedReference || referenceId"
          :uploading="uploadReferenceBusy"
          @resume="continueRun"
          @cancel="cancelRun"
          @upload-reference="uploadReference"
        />
        <div v-if="status" class="run-progress">
          <span class="status-dot" :class="{ running: busy }"></span
          ><span role="status">{{ status }}</span>
          <span
            v-for="(tool, index) in tools"
            :key="index"
            class="tool-pill"
            :class="{ 'tool-failed': tool.success === false }"
          >
            {{ tool.label }}<template v-if="tool.running">…</template
            ><template v-else-if="tool.success"> · 已完成</template>
            <template v-else> · {{ tool.error_code }}</template>
          </span>
        </div>
      </div>
      <div class="composer-wrap">
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <form class="composer" @submit.prevent="send">
          <div v-if="attachments.length" class="attachments">
            <span v-for="image in attachments" :key="image.image_id">
              {{ image.original_filename }}
              <button
                type="button"
                class="reference-button"
                :aria-pressed="referenceId === image.image_id"
                :aria-label="`将 ${image.original_filename} 设为干净参考图`"
                @click="
                  referenceId =
                    referenceId === image.image_id ? null : image.image_id
                "
              >
                {{ referenceId === image.image_id ? "参考图" : "设为参考" }}
              </button>
              <button
                type="button"
                :aria-label="`移除 ${image.original_filename}`"
                @click="
                  attachments = attachments.filter(
                    (entry) => entry.image_id !== image.image_id,
                  );
                  if (referenceId === image.image_id) referenceId = null;
                "
              >
                ×
              </button>
            </span>
          </div>
          <textarea
            ref="input"
            v-model="message"
            rows="2"
            maxlength="4000"
            aria-label="对话输入"
            placeholder="描述你的视觉分析任务…"
            @keydown.enter.exact="onEnter"
          ></textarea>
          <div class="composer-actions">
            <input
              ref="uploadInput"
              type="file"
              hidden
              multiple
              accept=".jpg,.jpeg,.png,.webp"
              @change="upload"
            />
            <button
              class="text-button"
              type="button"
              :disabled="uploading || busy || attachments.length >= 8"
              @click="uploadInput.click()"
            >
              <Plus />{{ uploading ? "上传中…" : "上传图片" }}
            </button>
            <button
              class="text-button"
              type="button"
              :disabled="busy || attachments.length >= 8"
              @click="openLibrary()"
            >
              <FolderOpened />选取资源
            </button>
            <span class="composer-spacer"></span>
            <button
              v-if="busy"
              class="send-button stop"
              type="button"
              title="停止生成"
              aria-label="停止生成"
              @click="controller?.abort()"
            >
              <VideoPause />
            </button>
            <button
              v-else
              type="submit"
              class="send-button"
              :disabled="
                !message.trim() ||
                uploading ||
                loadingOlder ||
                loadingHistory ||
                Boolean(waiting)
              "
              title="发送消息"
              aria-label="发送消息"
            >
              <Promotion />
            </button>
          </div>
        </form>
        <small class="composer-hint">Enter 发送 · Shift + Enter 换行</small>
      </div>
    </section>
    <ResultPanel
      v-show="resultVisible"
      :report="partialReport || report"
      :inputs="runInputs"
      :status="status"
    />
    <el-dialog v-model="picker" title="选取图片资源" width="min(720px, 90vw)">
      <p v-if="libraryError" role="alert" class="error">{{ libraryError }}</p>
      <p v-else-if="!library.length" class="muted">图片资源为空。</p>
      <div class="picker-grid">
        <button
          v-for="image in library"
          :key="image.image_id"
          type="button"
          :title="image.original_filename"
          :disabled="
            attachments.some((item) => item.image_id === image.image_id) ||
            attachments.length >= 8
          "
          @click="addAsset(image)"
        >
          <AssetImage
            :image-id="image.image_id"
            :alt="image.original_filename"
          />
          <span>{{ image.original_filename }}</span>
        </button>
      </div>
      <template #footer>
        <el-button
          :icon="ArrowLeft"
          :disabled="!libraryOffset"
          @click="openLibrary(libraryOffset - 24)"
          >上一页</el-button
        >
        <el-button
          :icon="ArrowRight"
          :disabled="library.length < 24"
          @click="openLibrary(libraryOffset + 24)"
          >下一页</el-button
        >
        <el-button type="primary" @click="picker = false">完成</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="deleteDialog" title="删除会话" width="min(430px, 90vw)">
      <p>
        会话中的消息、报告和执行记录将被删除。已保存的图片仍可在资源页查看。
      </p>
      <template #footer
        ><el-button @click="deleteDialog = false">取消</el-button>
        <el-button type="danger" @click="removeConversation"
          >删除会话</el-button
        ></template
      >
    </el-dialog>
  </main>
</template>
