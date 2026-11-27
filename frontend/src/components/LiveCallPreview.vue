<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { api } from "../api";
import { renderMarkdown } from "../markdown";
import { readStreamOutput } from "../modelOutput";

const props = defineProps<{ callId: string; compact?: boolean }>();
const raw = ref("");
const received = ref(0);
const total = ref(0);
const status = ref("running");
const error = ref("");
const output = computed(() => readStreamOutput(raw.value));
const summaryHtml = computed(() => renderMarkdown(output.value.summary));
const visibleFiles = computed(() =>
  props.compact ? output.value.files.slice(-4) : output.value.files,
);
let generation = 0;
let timer: ReturnType<typeof setTimeout> | undefined;

watch(
  () => props.callId,
  (id) => {
    const current = ++generation;
    clearTimeout(timer);
    raw.value = "";
    received.value = 0;
    total.value = 0;
    status.value = "running";
    error.value = "";
    async function refresh() {
      try {
        // The API pages by Unicode code point. Count those instead of UTF-16 units.
        for (let page = 0; page < 8; page++) {
          const chunk = await api(
            `/calls/${encodeURIComponent(id)}?part=output&offset=${received.value}&limit=40000`,
          );
          if (current !== generation) return;
          raw.value += chunk.content;
          received.value += Array.from(chunk.content).length;
          total.value = chunk.total;
          status.value = chunk.status;
          error.value = "";
          if (!chunk.content || received.value >= total.value) break;
        }
      } catch {
        if (current !== generation) return;
        error.value = "预览暂时无法更新，正在重连。";
      }
      if (
        status.value === "running" ||
        received.value < total.value ||
        error.value
      ) {
        timer = setTimeout(refresh, 1500);
      }
    }
    refresh();
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  generation++;
  clearTimeout(timer);
});
</script>

<template>
  <section
    class="live-call-preview"
    :aria-label="compact ? '节点实时输出' : '模型实时输出'"
  >
    <p class="live-call-label">
      {{ status === "running" ? "正在接收模型输出" : "输出接收结束" }}
      <span v-if="received">{{ received.toLocaleString() }} 字符</span>
    </p>
    <p v-if="error" class="field-hint">{{ error }}</p>
    <div
      v-if="output.summary"
      class="assistant-markdown live-call-summary"
      v-html="summaryHtml"
    />
    <template v-if="output.files.length">
      <p class="field-hint">
        模型提出 {{ output.files.length }} 个候选文件，实际写入结果见阶段产物。
      </p>
      <p v-if="visibleFiles.length < output.files.length" class="field-hint">
        侧栏显示最新 {{ visibleFiles.length }} 个，点击“可见输出”查看其余文件。
      </p>
      <details v-for="file in visibleFiles" :key="file.path">
        <summary>
          <span>{{ file.path }}</span>
          <small>{{ file.complete ? "正文已接收" : "正在生成正文" }}</small>
        </summary>
        <p v-if="file.length > file.content.length" class="field-hint">
          显示正文末尾片段
        </p>
        <pre v-if="file.content">{{ file.content }}</pre>
        <p v-else class="field-hint">等待正文</p>
      </details>
    </template>
    <p v-else-if="!output.summary" class="field-hint">
      {{
        received
          ? "已收到输出，等待可展示的摘要或文件正文。"
          : "等待模型返回第一段输出。"
      }}
    </p>
  </section>
</template>
