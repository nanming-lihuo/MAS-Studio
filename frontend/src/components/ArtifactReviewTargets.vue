<script setup lang="ts">
import { computed } from "vue";
import type { Stage } from "../types";

const props = defineProps<{ node: Stage; nodes: Stage[] }>();
const emit = defineEmits<{ (event: "change", value: Pick<Stage, "review_of" | "depends_on">): void }>();
const candidates = computed(() => props.nodes.filter((item) =>
  item.id !== props.node.id && ["document", "report"].includes(item.kind),
));
function toggle(id: string, checked: boolean) {
  const selected = props.node.review_of || [];
  const targets = checked ? [...new Set([...selected, id])] : selected.filter((item) => item !== id);
  if (targets.length > 8) return;
  emit("change", {
    review_of: targets,
    depends_on: [...new Set([...props.node.depends_on, ...targets])],
  });
}
</script>

<template>
  <fieldset class="artifact-targets">
    <legend>审阅的上游产物</legend>
    <p>选择 1–8 个文档或报告节点，选择后自动补充依赖。审阅者须使用独立智能体，结论只适用于实际读取的产物版本。</p>
    <p v-if="!candidates.length">请先添加文档或报告生产节点。</p>
    <label v-for="item in candidates" :key="item.id">
      <input type="checkbox" :checked="node.review_of?.includes(item.id)"
        :disabled="item.agent_id === node.agent_id || (!node.review_of?.includes(item.id) && (node.review_of?.length || 0) >= 8)"
        @change="toggle(item.id, ($event.target as HTMLInputElement).checked)" />
      {{ item.title }} <small v-if="item.agent_id === node.agent_id">请使用不同智能体</small>
    </label>
  </fieldset>
</template>

<style scoped>
.artifact-targets { border: 1px solid #dce2f1; border-radius: 8px; padding: 12px; margin: 12px 0; }
.artifact-targets p { font-size: 12px; line-height: 1.6; color: #67748e; }
.artifact-targets label { display: flex; align-items: center; gap: 8px; margin: 8px 0; }
.artifact-targets input { width: auto; }
.artifact-targets small { color: #67748e; }
</style>
