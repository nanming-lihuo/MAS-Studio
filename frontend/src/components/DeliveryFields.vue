<script setup lang="ts">
defineProps<{ disabled?: boolean }>();
const entry = defineModel<string>("entry", { default: "" });
const outputs = defineModel<string[]>("outputs", { default: () => [] });
function saveOutputs(event: Event) {
  outputs.value = (event.target as HTMLTextAreaElement).value
    .split(/\r?\n/).map((path) => path.trim()).filter(Boolean);
}
</script>

<template>
  <details>
    <summary>交付实跑与必交产物</summary>
    <p>适用于需要实际生成数据、图表或报告的任务。填写两个字段后，平台会在评审和测试通过后运行冻结候选的入口，归档本次生成的文件。</p>
    <label>运行入口
      <input v-model.trim="entry" placeholder="例如 scripts/run_experiment.py" :disabled="disabled" />
    </label>
    <label>必交产物（每行一个相对路径）
      <textarea :value="outputs.join('\n')" @change="saveOutputs" placeholder="例如 results/metrics.csv" :disabled="disabled" rows="3" />
    </label>
  </details>
</template>
