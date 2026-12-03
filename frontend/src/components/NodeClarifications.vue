<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { api } from "../api";

const props = defineProps<{ runId: string; nodeId: string }>();
type Question = { id: string; created_at: string; data: {
  node_id: string; target_id: string; question: string; status: string;
  answer?: { status: string; answer: string; source_refs: string[] };
  call_id?: string; call_ids?: string[]; invalid_reason?: string; evidence?: string[];
}; audit?: { classification: string; node_id: string; current: boolean } | null };
const items = ref<Question[]>([]);
const expanded = ref(false), loading = ref(false), truncated = ref(false);
const error = ref("");
let generation = 0;
let controller: AbortController | undefined;
watch(() => [props.runId, props.nodeId], () => {
  generation++; controller?.abort(); expanded.value = false;
  loading.value = false; items.value = []; error.value = ""; truncated.value = false; inspection.value = {};
});
onBeforeUnmount(() => { generation++; controller?.abort(); });
const statuses: Record<string, string> = {
  queued: "等待答复", answering: "上游答复中", answered: "已收到答复",
  unknown: "调用结果待核查，未自动重试", invalid_output: "答复已收到但格式无效", stale: "依据已变化，答复失效", cancelled: "已取消",
};
const answers: Record<string, string> = {
  answered: "有据答复", unknown: "证据不足", upstream_error: "上游报告原成果有误，需重新验证",
};
const auditLabels: Record<string, string> = {
  confirmed_error: "认为原成果有误，须返工重验",
  no_error: "认为报告不成立，沿原候选继续验收",
  uncertain: "证据不足，交付暂停",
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
const inspection = ref<Record<string, any>>({});
async function inspectUnknown(item: Question) {
  const current = generation;
  error.value = "";
  try {
    const result = await api(
      `/runs/${encodeURIComponent(props.runId)}/nodes/${encodeURIComponent(props.nodeId)}/clarifications/${encodeURIComponent(item.id)}/inspection`,
    );
    if (current === generation) inspection.value[item.id] = result;
  } catch (cause) {
    if (current === generation) error.value = cause instanceof Error ? cause.message : "核查失败";
  }
}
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
          <p v-if="item.data.answer.status === 'upstream_error'" class="field-hint">上游报告可能存在错误；引用有效不代表错误已独立证实。</p>
          <p class="text">{{ item.data.answer.answer }}</p>
          <p v-for="ref in item.data.answer.source_refs" :key="ref">来源：{{ ref }}</p>
        </template>
        <p v-if="item.audit" class="field-hint">
          独立核查{{ item.audit.current ? '（当前范围）' : '（历史范围）' }}：{{ auditLabels[item.audit.classification] || item.audit.classification }} · 核查节点 {{ item.audit.node_id }}
        </p>
        <button v-if="item.data.status === 'unknown'" class="small" @click="inspectUnknown(item)">核查未知调用</button>
        <div v-if="inspection[item.id]">
          <p>{{ inspection[item.id].note }}</p>
          <p v-for="call in inspection[item.id].calls" :key="call.id">
            {{ call.id }} · {{ { complete: '完整响应', partial: '部分响应', none: '未收到响应' }[call.response as 'complete' | 'partial' | 'none'] }} · {{ call.usage_known ? '用量已确认' : '用量未知' }}
          </p>
          <p v-if="!inspection[item.id].calls.length">没有关联调用记录，无法判断是否收到响应。</p>
        </div>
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
