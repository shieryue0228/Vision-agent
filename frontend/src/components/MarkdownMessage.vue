<script setup>
import { computed } from "vue";
import { renderMarkdown } from "../utils/markdown.js";

// 接收父组件传递的大模型回答
const props = defineProps({
  content: {
    type: String,
    default: "",
  },
});

// 当 content 发生变化时，自动重新解析 Markdown
const renderedContent = computed(() => {
  return renderMarkdown(props.content);
});
</script>

<template>
  <div class="markdown-body" v-html="renderedContent"></div>
</template>
