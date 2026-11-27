<script setup lang="ts">
import { ref, watch } from "vue";
import { api } from "../api";
const props = withDefaults(
  defineProps<{
    providerId: string;
    model?: string;
    modelValue?: string;
    disabled?: boolean;
    inherit?: boolean;
    inheritLabel?: string;
  }>(),
  { modelValue: "", model: "", inherit: true, inheritLabel: "跟随上级配置" },
);
const emit = defineEmits<{ (e: "update:modelValue", value: string): void }>();
const info = ref<any>({ options: [], note: "" });
let version = 0;
watch(
  () => [props.providerId, props.model],
  async () => {
    const token = ++version;
    info.value = { options: [], note: "" };
    if (!props.providerId) return;
    try {
      const data = await api(
        "/providers/" +
          props.providerId +
          "/model-options?model=" +
          encodeURIComponent(props.model || ""),
      );
      if (token === version) info.value = data;
    } catch {}
  },
  { immediate: true },
);
</script>
<template>
  <div class="reasoning-picker">
    <select
      :value="modelValue || (inherit ? '' : 'auto')"
      :disabled="disabled"
      aria-label="思考强度"
      @change="
        emit('update:modelValue', ($event.target as HTMLSelectElement).value)
      "
    >
      <option v-if="inherit" value="">{{ inheritLabel }}</option>
      <option value="auto">服务默认（不发送思考参数）</option>
      <option
        v-for="option in info.options"
        :key="option.value"
        :value="option.value"
      >
        {{ option.label }}
      </option>
      <option
        v-if="
          modelValue &&
          modelValue !== 'auto' &&
          !info.options.some((o: any) => o.value === modelValue)
        "
        :value="modelValue"
      >
        {{ modelValue }}（当前模型不支持，请调整）
      </option>
    </select>
    <p v-if="info.note" class="field-hint">{{ info.note }}</p>
  </div>
</template>
