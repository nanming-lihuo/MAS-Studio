<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { api } from "../api";
import type { NodeSessionMessage, NodeSessionPage } from "../types";
import NodeClarifications from "./NodeClarifications.vue";

const props = defineProps<{
  projectId: string;
  runId: string;
  nodeId: string;
  sessionId: string;
}>();
const expanded = ref(false);
const messages = ref<NodeSessionMessage[]>([]);
const loading = ref(false);
const loaded = ref(false);
const more = ref(false);
const error = ref("");
const pageSize = 50;
let after = 0;
let generation = 0;
let controller: AbortController | undefined;

watch(
  () => [props.projectId, props.runId, props.nodeId, props.sessionId],
  () => {
    generation++;
    controller?.abort();
    expanded.value = false;
    messages.value = [];
    loading.value = false;
    loaded.value = false;
    more.value = false;
    error.value = "";
    after = 0;
  },
  { flush: "sync" },
);
onBeforeUnmount(() => {
  generation++;
  controller?.abort();
});

async function loadMore() {
  if (loading.value) return;
  const current = generation;
  const sessionId = props.sessionId;
  controller = new AbortController();
  loading.value = true;
  error.value = "";
  try {
    const page = await api<NodeSessionPage>(
      `/runs/${encodeURIComponent(props.runId)}/nodes/${encodeURIComponent(props.nodeId)}/session?after=${after}&limit=${pageSize}`,
      { signal: controller.signal },
    );
    if (current !== generation) return;
    if (page.session_id !== sessionId) {
      throw Error("节点会话已变化，请重新选择节点后查看。");
    }
    const seen = new Set(messages.value.map((message) => message.seq));
    messages.value.push(
      ...page.messages.filter((message) => !seen.has(message.seq)),
    );
    after = page.next_after ?? after;
    more.value = page.messages.length === pageSize && page.next_after !== null;
    loaded.value = true;
  } catch (cause) {
    if (current !== generation) return;
    error.value =
      cause instanceof Error ? cause.message : "会话加载失败，请重试。";
  } finally {
    if (current === generation) loading.value = false;
  }
}
function toggle() {
  expanded.value = !expanded.value;
  if (expanded.value && !loaded.value) void loadMore();
}
function messageLabel(message: NodeSessionMessage) {
  if (message.kind === "human_reply") return "用户答复";
  if (message.kind === "tool_result") return "平台工具结果";
  if (message.role === "assistant") return "模型消息";
  if (message.kind === "recovery") return "平台恢复记录";
  if (message.kind === "task") return "原始任务";
  if (message.kind === "image") return "图像资料";
  return "用户消息";
}
</script>

<template>
  <section class="node-conversation" aria-label="节点会话">
    <button class="small" :aria-expanded="expanded" @click="toggle">
      {{ expanded ? "收起节点会话" : "展开节点会话" }}
    </button>
    <template v-if="expanded">
      <NodeClarifications :run-id="runId" :node-id="nodeId" />
      <p class="session-id">
        会话 ID：<code>{{ sessionId }}</code>
      </p>
      <p class="field-hint">
        按时间顺序显示，每次最多加载 50 条，不自动加载后续消息。
      </p>
      <ol class="session-messages">
        <li
          v-for="message in messages"
          :key="message.seq"
          :data-seq="message.seq"
        >
          <header>
            <strong>{{ messageLabel(message) }}</strong>
            <time :datetime="message.at">{{ message.at }}</time>
          </header>
          <small v-if="message.decision_id"
            >确认事项：{{ message.decision_id }}</small
          >
          <pre>{{ message.content }}</pre>
        </li>
      </ol>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="loading" role="status">正在加载会话…</p>
      <p v-else-if="loaded && !messages.length" class="field-hint">
        此会话暂无消息。
      </p>
      <p v-if="loaded" class="field-hint">
        已加载 {{ messages.length }} 条消息
      </p>
      <button class="small" :disabled="loading" @click="loadMore">
        {{
          error
            ? "重试加载会话"
            : !loaded
              ? "加载会话"
              : more
                ? "加载更多"
                : "检查新消息"
        }}
      </button>
    </template>
  </section>
</template>

<style scoped>
.node-conversation {
  margin: 12px 0;
  min-width: 0;
}
.session-id {
  overflow-wrap: anywhere;
}
.session-messages {
  list-style: none;
  padding: 0;
  margin: 12px 0;
}
.session-messages li {
  border-left: 2px solid #cbd5e1;
  padding: 0 0 8px 10px;
  margin: 0 0 16px;
}
.session-messages header {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  align-items: baseline;
}
.session-messages time,
.session-messages small {
  color: #526079;
  font-size: 11px;
}
.session-messages pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font: inherit;
  line-height: 1.6;
  color: #263752;
  background: #f6f8fb;
  padding: 10px;
  max-height: 360px;
  overflow: auto;
}
</style>
