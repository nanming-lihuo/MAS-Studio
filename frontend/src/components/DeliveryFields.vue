<script setup lang="ts">
import { ref, watch } from "vue";
import type { ExecutionConfig } from "../types";
defineProps<{ disabled?: boolean; open?: boolean }>();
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
function lines(event: Event) {
  const value = (event.target as HTMLTextAreaElement).value;
  return value.split(/\r?\n/).filter((line) => line.length > 0);
}
function patchConfig(patch: Partial<ExecutionConfig>) {
  config.value = { ...config.value, ...patch };
}
function changeLimit(key: "batch_timeout" | "max_seconds" | "max_evaluations", event: Event) {
  const input = event.target as HTMLInputElement;
  if (!input.reportValidity()) {
    input.value = String(config.value?.[key] ?? "");
    return;
  }
  if (input.value) {
    patchConfig({ [key]: input.valueAsNumber });
    return;
  }
  const next = { ...config.value };
  delete next[key];
  config.value = next;
}
</script>

<template>
  <details :open="open || undefined">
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
      <fieldset class="execution-fields" :disabled="disabled || !!configError">
        <label>工作目录
          <input :value="config?.cwd ?? ''" @change="patchConfig({ cwd: ($event.target as HTMLInputElement).value.trim() })" placeholder="留空使用项目根目录" />
        </label>
        <label>正式运行参数（每行一个）
          <textarea :value="config?.args?.join('\n') ?? ''" @change="patchConfig({ args: lines($event) })" rows="3" />
        </label>
        <label>短测参数（每行一个）
          <textarea :value="config?.short_args?.join('\n') ?? ''" @change="patchConfig({ short_args: lines($event).length ? lines($event) : null })" placeholder="留空使用默认自检" rows="3" />
        </label>
        <label>依赖文件（每行一个相对路径）
          <textarea :value="config?.dependencies?.join('\n') ?? ''" @change="patchConfig({ dependencies: lines($event).map(path => path.trim()).filter(Boolean) })" rows="3" />
        </label>
        <label>单批超时（秒）
          <input type="number" min="5" max="86400" :value="config?.batch_timeout ?? ''" @change="changeLimit('batch_timeout', $event)" placeholder="默认 300" />
        </label>
        <label>实验总时长（秒）
          <input type="number" min="1" max="604800" :value="config?.max_seconds ?? ''" @change="changeLimit('max_seconds', $event)" placeholder="不限" />
        </label>
        <label>实验求值上限
          <input type="number" min="1" :value="config?.max_evaluations ?? ''" @change="changeLimit('max_evaluations', $event)" placeholder="不限" />
        </label>
      </fieldset>
      <details>
        <summary>高级 JSON（批次与成果校验）</summary>
        <label>运行配置 JSON
          <textarea :value="configText" @change="changeConfig" :disabled="disabled" rows="8"
            placeholder='{"cwd":"experiments","args":["--seed","1"],"short_args":["--smoke"],"batch_timeout":300}' />
        </label>
        <p v-if="configError" role="alert">{{ configError }}</p>
        <p>使用 <code>batches</code> 配置各批命令与成果，使用 <code>output_checks</code> 配置成果校验。</p>
      </details>
    </details>
  </details>
</template>

<style scoped>
.execution-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
  gap: 0.75rem 1rem;
  min-width: 0;
  padding: 0.75rem 0;
  margin: 0;
  border: 0;
}
</style>
