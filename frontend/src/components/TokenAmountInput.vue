<script setup lang="ts">
import { computed, ref } from "vue";

const props = withDefaults(defineProps<{
  label: string;
  disabled?: boolean;
  placeholder?: string;
  min?: number;
  max?: number;
}>(), { min: 4096, max: 2_000_000 });
const value = defineModel<number | null>();
const scale = { Token: 1, K: 1_000, M: 1_000_000 };
type Unit = keyof typeof scale;
const unit = ref<Unit>((value.value ?? 0) >= scale.M ? "M" : "K");
const amount = computed(() => value.value == null || value.value === 0 ? "" : String(value.value / scale[unit.value]));

function changeAmount(event: Event) {
  const input = event.target as HTMLInputElement;
  if (input.validity.badInput) return;
  if (input.value === "") {
    value.value = null;
    return;
  }
  const total = input.valueAsNumber * scale[unit.value];
  if (!Number.isFinite(total) || total === 0) return;
  const rounded = Math.round(total);
  value.value = Math.abs(total - rounded) < 1e-7 ? rounded : total;
}
</script>

<template>
  <div class="token-amount">
    <label>
      {{ props.label }}
      <input type="number" :value="amount" :step="1 / scale[unit]" :min="props.min / scale[unit]" :max="props.max / scale[unit]" :placeholder="props.placeholder" :disabled="props.disabled" @input="changeAmount" />
    </label>
    <select v-model="unit" :aria-label="props.label + '单位'" :disabled="props.disabled">
      <option>Token</option>
      <option>K</option>
      <option>M</option>
    </select>
    <button v-if="props.min <= scale.M && props.max >= scale.M" type="button" :disabled="props.disabled" @click="unit = 'M'; value = scale.M">设为 1M</button>
  </div>
</template>

<style scoped>
.token-amount { display: flex; align-items: end; gap: 8px; flex-wrap: wrap; }
.token-amount label { flex: 1 1 150px; }
.token-amount select { width: auto; }
</style>
