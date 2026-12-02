<script setup lang="ts">
import { computed, ref } from "vue";
import type { Graph, FeedbackLoopState } from "../types";
import { addFeedbackLoop, eligibleLoops, loopDeclarations } from "../feedbackLoops";
import TokenAmountInput from "./TokenAmountInput.vue";

const props = defineProps<{ graph: Graph; states?: Record<string, FeedbackLoopState>; readonly?: boolean }>();
const emit = defineEmits<{ (event: "change", value: Graph): void }>();
const choices = computed(() => eligibleLoops(props.graph));
const loops = computed(() => loopDeclarations(props.graph));
const malformed = computed(() => props.graph.loops != null && (!Array.isArray(props.graph.loops) || loops.value.length !== props.graph.loops.length));
const selected = ref("");
const error = ref("");
const labels: Record<string, string> = { running: "修订中", passed: "已通过", needs_input: "已停止，待处理", waiting_provider: "等待模型恢复", interrupted: "已中断", paused: "已暂停" };
const name = (id: string) => props.graph.nodes.find((node) => node.id === id)?.title || id;
function add() {
  try { emit("change", addFeedbackLoop(props.graph, selected.value || choices.value[0]?.driver.id || "")); error.value = ""; }
  catch (cause) { error.value = String(cause); }
}
function update(id: string, key: "max_rounds" | "max_tokens", value: number | null) {
  const maximum = key === "max_rounds" ? 20 : 50_000_000;
  if ((value == null && key === "max_rounds") || (value != null && (!Number.isInteger(value) || value < 1 || value > maximum))) {
    error.value = key === "max_rounds" ? "轮次须为 1–20 的整数" : "Token 预算须为 1–50000000 的整数";
    return;
  }
  error.value = "";
  emit("change", { ...props.graph, loops: props.graph.loops?.map((loop) => loop.id === id ? { ...loop, [key]: value ?? undefined } : loop) });
}
function remove(id: string) { emit("change", { ...props.graph, loops: props.graph.loops?.filter((loop) => loop.id !== id) }); }
</script>

<template>
  <section v-if="malformed || loops.length || (!readonly && choices.length)" class="feedback-loops">
    <p v-if="malformed" role="alert">循环配置格式有误，请检查拓扑 JSON；原配置未被覆盖。</p>
    <div v-for="loop in loops" :key="loop.id" class="feedback-loop">
      <div><strong>{{ name(loop.driver) }}</strong> ↔ {{ loop.reviewers.map(name).join("、") }}</div>
      <div v-if="readonly" class="progress">
        {{ labels[states?.[loop.id]?.status || ""] || "等待初轮完成" }} · 第 {{ states?.[loop.id]?.round || 1 }}/{{ states?.[loop.id]?.max_rounds || loop.max_rounds }} 轮
        <span v-if="states?.[loop.id]?.open_issues != null"> · {{ states?.[loop.id]?.open_issues }} 项待核对</span>
        <p v-if="states?.[loop.id]?.reason">{{ states?.[loop.id]?.reason }}</p>
      </div>
      <div v-else-if="!malformed" class="settings">
        <label>最多轮次（含初轮）<input type="number" min="1" max="20" :value="loop.max_rounds" @change="update(loop.id, 'max_rounds', Number(($event.target as HTMLInputElement).value))" /></label>
        <TokenAmountInput label="本循环 Token 预算（可选）" :model-value="loop.max_tokens ?? null" :min="1" :max="50_000_000" placeholder="沿用运行总预算" @update:model-value="update(loop.id, 'max_tokens', $event ?? null)" />
        <button class="small" @click="remove(loop.id)">移除循环</button>
      </div>
    </div>
    <div v-if="!readonly && !malformed && choices.length" class="add-loop">
      <select v-model="selected" aria-label="选择循环生产节点"><option value="">选择文档生产者</option><option v-for="item in choices" :key="item.driver.id" :value="item.driver.id">{{ item.driver.title }}</option></select>
      <button class="small" @click="add">添加文档复核循环</button>
    </div>
    <p v-if="!readonly" class="hint">实际轮次同时受运行总预算限制；全部审阅通过后才向下游交接。达到上限或连续无变化会停止并保留各版产物。</p>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.feedback-loops { padding: 12px 18px; border-bottom: 1px solid #e3e8f3; font-size: 13px; background: #fbfcff; }
.feedback-loop + .feedback-loop { margin-top: 12px; }
.progress, .hint { color: #67748e; line-height: 1.5; }
.progress p, .hint { margin: 5px 0; }
.settings, .add-loop { display: flex; flex-wrap: wrap; gap: 10px; align-items: end; margin-top: 8px; }
.settings input { max-width: 100px; }
.settings label { font-size: 12px; }
</style>
