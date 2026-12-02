<script setup lang="ts">
import { onBeforeUnmount, ref } from "vue";
import { api } from "../api";
import type { HistoryPage } from "../runHistory";

const props = defineProps<{ projectId: string; cursor: string }>();
const emit = defineEmits<{ (event: "loaded", value: { projectId: string; page: HistoryPage }): void }>();
const loading = ref(false), error = ref("");
let request: AbortController | undefined;
onBeforeUnmount(() => request?.abort());
async function load() {
  if (loading.value) return;
  const id = props.projectId, cursor = props.cursor;
  request = new AbortController();
  loading.value = true;
  error.value = "";
  try {
    const page = await api<HistoryPage>(`/projects/${encodeURIComponent(id)}/runs/page?cursor=${encodeURIComponent(cursor)}`, { signal: request.signal });
    if (!request.signal.aborted && props.projectId === id && props.cursor === cursor) emit("loaded", { projectId: id, page });
  } catch (cause) { if (!request.signal.aborted) error.value = String(cause); }
  finally { loading.value = false; }
}
</script>

<template>
  <span class="history-pager">
    <button class="small" :disabled="loading" @click="load">{{ loading ? "加载历史中…" : "加载更早运行" }}</button>
    <small v-if="error" role="alert">{{ error }}</small>
  </span>
</template>

<style scoped>
.history-pager { display: inline-flex; align-items: center; gap: 6px; }
.history-pager small { color: #b24545; }
</style>
