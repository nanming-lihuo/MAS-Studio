<script setup lang="ts">
import { computed, ref } from "vue";

const props = defineProps<{ label: string; disabled?: boolean; placeholder?: string }>();
const value = defineModel<number | null>();
const scale = { Token: 1, K: 1_000, M: 1_000_000 };
type Unit = keyof typeof scale;
const unit = ref<Unit>((value.value ?? 0) >= scale.M ? "M" : "K");
const amount = computed(() => value.value == null ? "" : String(value.value / scale[unit.value]));

function changeAmount(event: Event) {
  const input = event.target as HTMLInputElement;
  if (input.validity.badInput) return;
  if (input.value === "") {
    value.value = null;
    return;
  }
  const total = input.valueAsNumber * scale[unit.value];
  const rounded = Math.round(total);
  value.value = Math.abs(total - rounded) < 1e-7 ? rounded : total;
}
</script>

<template>
  <div class="token-amount">
    <label>
      {{ props.label }}
      <input type="number" :value="amount" :step="1 / scale[unit]" :min="4096 / scale[unit]" :max="2_000_000 / scale[unit]" :placeholder="props.placeholder" :disabled="props.disabled" @input="changeAmount" />
    </label>
    <select v-model="unit" aria-label="Token 单位" :disabled="props.disabled">
      <option>Token</option>
      <option>K</option>
      <option>M</option>
    </select>
    <button type="button" :disabled="props.disabled" @click="unit = 'M'; value = scale.M">设为 1M</button>
  </div>
</template>

<style scoped>
.token-amount { display: flex; align-items: end; gap: 8px; flex-wrap: wrap; }
.token-amount label { flex: 1 1 150px; }
.token-amount select { width: auto; }
</style>
