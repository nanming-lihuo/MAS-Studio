<script setup lang="ts">
import { ref, watch, onBeforeUnmount, computed } from "vue";
import { LoaderCircle, Square, CheckCircle2, Clock } from "lucide-vue-next";
import { renderMarkdown } from "../markdown";
import { api, post } from "../api";
const props = withDefaults(defineProps<{ jobId: string; showOutput?: boolean }>(), { showOutput: true });
const emit = defineEmits<{
  (e: "completed", result: any): void;
  (e: "failed", message: string): void;
}>();
const job = ref<any>(),
  error = ref(""),
  now = ref(Date.now());
let source: EventSource | undefined,
  timer: any,
  clock: any,
  fetchTimer: any,
  finished = false,
  generation = 0;
const active = computed(() =>
  ["queued", "running"].includes(job.value?.data.status),
);
const html = computed(() => renderMarkdown(job.value?.visible_text || ""));
const seconds = computed(() =>
  job.value
    ? Math.max(
        0,
        Math.floor(
          (now.value - new Date(job.value.created_at).getTime()) / 1000,
        ),
      )
    : 0,
);
async function refresh() {
  const id = props.jobId,
    token = generation;
  try {
    const data = await api("/assistant/jobs/" + id);
    if (token !== generation || id !== props.jobId) return;
    job.value = data;
    if (!active.value && !finished) {
      finished = true;
      if (data.data.status === "completed") emit("completed", data.data.result);
      else emit("failed", data.data.error || data.data.phase || "任务未完成");
    }
  } catch (e: any) {
    error.value = e.message;
  }
}
function close() {
  source?.close();
  clearInterval(timer);
  clearInterval(clock);
  clearTimeout(fetchTimer);
}
watch(
  () => props.jobId,
  (id) => {
    close();
    ++generation;
    finished = false;
    job.value = undefined;
    error.value = "";
    if (!id) return;
    refresh();
    source = new EventSource("/api/assistant/jobs/" + id + "/events");
    source.onmessage = () => {
      clearTimeout(fetchTimer);
      fetchTimer = setTimeout(refresh, 180);
    };
    timer = setInterval(() => {
      if (!finished) refresh();
    }, 2000);
    clock = setInterval(() => (now.value = Date.now()), 1000);
  },
  { immediate: true },
);
async function cancel() {
  await post("/assistant/jobs/" + props.jobId + "/cancel");
  await refresh();
}
onBeforeUnmount(close);
</script>
<template>
  <section class="operation-progress">
    <div class="operation-heading">
      <LoaderCircle
        v-if="active || !job"
        :size="18"
        class="spin"
      /><CheckCircle2
        v-else-if="job.data.status === 'completed'"
        :size="18"
      /><Clock v-else :size="18" /><strong>{{
        job?.data.phase || "正在连接后台任务"
      }}</strong
      ><small>{{ seconds }} 秒</small>
    </div>
    <p v-if="error" class="model-picker-error">{{ error }}</p>
    <article
      v-if="showOutput && job?.visible_text"
      class="assistant-markdown operation-text"
      v-html="html"
    ></article>
    <p v-else-if="active" class="field-hint">
      {{
        job?.data.status === "queued"
          ? "任务已入队，等待后台调度。"
          : "模型正在处理，尚未返回可见文字。这个页面会持续更新；可以停止本次生成。"
      }}
    </p>
    <p v-if="job?.data.error" class="error-text">{{ job.data.error }}</p>
    <div class="operation-footer">
      <span
        >请求 {{ job?.data.calls_reserved || 0 }} 次 · Token
        {{ (job?.data.tokens_charged || 0).toLocaleString() }}</span
      ><button v-if="active" class="quiet small danger" @click="cancel">
        <Square :size="12" />停止生成
      </button>
    </div>
    <details v-if="showOutput && job?.raw_output">
      <summary>模型原始输出与请求状态（技术详情）</summary>
      <div v-for="c in job.calls" class="field-hint">
        {{ c.data.model }} · {{ c.data.status }} ·
        {{ c.data.reasoning_effort || "auto" }}
      </div>
      <pre>{{ job.raw_output }}</pre>
    </details>
  </section>
</template>
