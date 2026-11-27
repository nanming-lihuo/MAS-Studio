<script setup lang="ts">
import { ref, watch, computed } from "vue";
import { RefreshCw, Search } from "lucide-vue-next";
import { api, post } from "../api";
const props = withDefaults(
  defineProps<{
    providerId: string;
    modelValue?: string;
    disabled?: boolean;
    placeholder?: string;
    beforeRefresh?: () => Promise<boolean>;
  }>(),
  { modelValue: "", placeholder: "跟随供应商默认模型" },
);
const emit = defineEmits<{
  (e: "update:modelValue", value: string): void;
  (e: "catalog", value: any): void;
}>();
const models = ref<string[]>([]),
  search = ref(""),
  busy = ref(false),
  error = ref(""),
  manual = ref(false),
  ready = ref(false);
let generation = 0;
const visible = computed(() =>
  models.value.filter((m) =>
    m.toLowerCase().includes(search.value.toLowerCase()),
  ),
);
async function refresh(force = true) {
  const id = props.providerId,
    token = generation;
  if (!id || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    if (props.beforeRefresh && !(await props.beforeRefresh())) return;
    const result = await post("/providers/" + id + "/models", {
      refresh: force,
    });
    if (token !== generation || id !== props.providerId) return;
    models.value = result.models;
    emit("catalog", result.provider);
    ready.value = true;
  } catch (e: any) {
    if (token === generation) error.value = e.message;
  } finally {
    if (token === generation) busy.value = false;
  }
}
watch(
  () => props.providerId,
  async (id) => {
    const token = ++generation;
    models.value = [];
    search.value = "";
    error.value = "";
    busy.value = false;
    ready.value = false;
    if (!id) return;
    try {
      const result = await api("/providers/" + id + "/catalog");
      if (token !== generation) return;
      models.value = result.models;
      ready.value = true;
      emit("catalog", result.provider);
      if (
        !models.value.length &&
        result.provider.data.has_key &&
        !props.beforeRefresh
      )
        await refresh(false);
    } catch {}
  },
  { immediate: true },
);
defineExpose({ refresh });
</script>
<template>
  <div class="model-picker">
    <div class="model-search">
      <Search :size="14" /><input
        v-model="search"
        :disabled="disabled || manual"
        aria-label="搜索模型"
        placeholder="搜索可用模型…"
      /><button
        type="button"
        :disabled="disabled || busy || !providerId"
        @click="refresh()"
        title="获取模型列表"
        aria-label="获取模型列表"
      >
        <RefreshCw :size="14" :class="{ spin: busy }" />
      </button>
    </div>
    <select
      v-if="!manual"
      :value="modelValue"
      :disabled="disabled || busy"
      aria-label="所用模型"
      @change="
        emit('update:modelValue', ($event.target as HTMLSelectElement).value)
      "
    >
      <option value="">{{ placeholder }}</option>
      <option
        v-if="modelValue && !visible.includes(modelValue)"
        :value="modelValue"
      >
        {{ modelValue }}（当前）
      </option>
      <option v-for="m in visible" :key="m" :value="m">{{ m }}</option></select
    ><input
      v-else
      :value="modelValue"
      :disabled="disabled"
      aria-label="手动填写模型"
      placeholder="填写完整模型 ID"
      @input="
        emit('update:modelValue', ($event.target as HTMLInputElement).value)
      "
    />
    <div class="model-picker-meta">
      <span>{{
        busy
          ? "正在获取…"
          : models.length
            ? `${visible.length} / ${models.length} 个模型`
            : ready
              ? "暂无模型列表"
              : "先保存连接配置"
      }}</span><button
        type="button"
        :disabled="disabled"
        @click="manual = !manual"
      >
        {{ manual ? "返回列表" : "手动填写" }}
      </button>
    </div>
    <p v-if="error" class="model-picker-error">
      {{ error }}，也可以手动填写模型 ID。
    </p>
  </div>
</template>
