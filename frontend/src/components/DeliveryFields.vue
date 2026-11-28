<script setup lang="ts">
import { ref, watch } from "vue";
import type { ExecutionConfig } from "../types";
defineProps<{ disabled?: boolean }>();
const entry = defineModel<string>("entry", { default: "" });
const outputs = defineModel<string[]>("outputs", { default: () => [] });
const config = defineModel<ExecutionConfig | null>("config");
const emit = defineEmits<{ valid: [value: boolean] }>();
const configText = ref("");
const configError = ref("");
watch(config, (value) => {
  configText.value = value ? JSON.stringify(value, null, 2) : "";
  configError.value = "";
  emit("valid", true);
}, { immediate: true });
function changeConfig(event: Event) {
  configText.value = (event.target as HTMLTextAreaElement).value;
  try {
    const parsed = configText.value.trim() ? JSON.parse(configText.value) : null;
    if (parsed !== null && (Array.isArray(parsed) || typeof parsed !== "object")) throw Error();
    config.value = parsed;
    configError.value = "";
    emit("valid", true);
  } catch {
    configError.value = "请输入有效的配置对象。";
    emit("valid", false);
  }
}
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
    <details>
      <summary>运行环境、批次和成果校验</summary>
      <label>运行配置 JSON
        <textarea :value="configText" @change="changeConfig" :disabled="disabled" rows="8"
          placeholder='{"cwd":"experiments","args":["--seed","1"],"short_args":["--smoke"],"batch_timeout":300}' />
      </label>
      <p v-if="configError" role="alert">{{ configError }}</p>
      <p>支持 <code>dependencies</code>、<code>batches</code>、<code>output_checks</code>、<code>max_seconds</code> 和 <code>max_evaluations</code>。留空沿用默认配置。</p>
    </details>
  </details>
</template>
