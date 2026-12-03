<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { api } from "../api";

const props = defineProps<{ runId: string; nodeId: string }>();
type Question = { id: string; created_at: string; data: {
  node_id: string; target_id: string; question: string; status: string;
  answer?: { status: string; answer: string; source_refs: string[] };
  call_id?: string; call_ids?: string[]; invalid_reason?: string; evidence?: string[];
} };
const items = ref<Question[]>([]);
const expanded = ref(false), loading = ref(false), truncated = ref(false);
const error = ref("");
let generation = 0;
let controller: AbortController | undefined;
watch(() => [props.runId, props.nodeId], () => {
  generation++; controller?.abort(); expanded.value = false;
  loading.value = false; items.value = []; error.value = ""; truncated.value = false;
});
onBeforeUnmount(() => { generation++; controller?.abort(); });
const statuses: Record<string, string> = {
  queued: "等待答复", answering: "上游答复中", answered: "已收到答复",
  unknown: "调用结果待核查，未自动重试", invalid_output: "答复已收到但格式无效", stale: "依据已变化，答复失效", cancelled: "已取消",
};
const answers: Record<string, string> = {
  answered: "有据答复", unknown: "证据不足", upstream_error: "上游报告原成果有误，需重新验证",
};
async function load() {
  if (loading.value) return;
  const current = generation;
  controller = new AbortController(); loading.value = true; error.value = "";
  try {
    const result = await api<{ items: Question[]; truncated: boolean }>(
      `/runs/${encodeURIComponent(props.runId)}/nodes/${encodeURIComponent(props.nodeId)}/clarifications`,
      { signal: controller.signal },
    );
    if (current !== generation) return;
    items.value = result.items; truncated.value = result.truncated;
  } catch (cause) {
    if (current === generation) error.value = cause instanceof Error ? cause.message : "澄清记录加载失败";
  } finally { if (current === generation) loading.value = false; }
}
function toggle() { expanded.value = !expanded.value; if (expanded.value) void load(); }
</script>

<template>
  <section aria-label="节点间澄清" class="clarifications">
    <button class="small" :aria-expanded="expanded" @click="toggle">{{ expanded ? "收起内部澄清" : "查看内部澄清" }}</button>
    <div v-if="expanded">
      <p class="field-hint">内部问答是参考证据，不是用户授权，也不替代独立验收。</p>
      <article v-for="item in items" :key="item.id">
        <strong>{{ item.data.node_id === nodeId ? "向上游提问" : "收到下游提问" }}</strong>
        <p>{{ item.data.node_id }} → {{ item.data.target_id }}</p>
        <p>{{ statuses[item.data.status] || item.data.status }} · {{ item.created_at }}</p>
        <p class="text">{{ item.data.question }}</p>
        <template v-if="item.data.answer">
          <strong>{{ answers[item.data.answer.status] || item.data.answer.status }}</strong>
          <p class="text">{{ item.data.answer.answer }}</p>
          <p v-for="ref in item.data.answer.source_refs" :key="ref">来源：{{ ref }}</p>
        </template>
        <p v-if="item.data.invalid_reason">{{ item.data.invalid_reason }}</p>
        <p v-for="callId in (item.data.call_ids?.length ? item.data.call_ids : item.data.call_id ? [item.data.call_id] : [])" :key="callId">模型调用：{{ callId }}</p>
      </article>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="loading" role="status">正在加载澄清记录…</p>
      <p v-else-if="!items.length" class="field-hint">此节点暂无内部澄清记录。</p>
      <p v-if="truncated" class="field-hint">仅显示最近 100 条，其他记录仍保留在运行证据中。</p>
      <button class="small" :disabled="loading" @click="load">{{ error ? "重试加载" : "刷新澄清记录" }}</button>
    </div>
  </section>
</template>

<style scoped>
.clarifications { margin: 12px 0; min-width: 0; }
article { border-left: 2px solid #818cf8; margin: 12px 0; padding: 8px 12px; background: #f6f8fb; overflow-wrap: anywhere; }
p { font-size: 12px; line-height: 1.6; }
.text { white-space: pre-wrap; }
</style>
