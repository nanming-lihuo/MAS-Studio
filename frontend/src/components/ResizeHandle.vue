<script setup lang="ts">
import { onBeforeUnmount } from "vue";
const props = withDefaults(
  defineProps<{
    modelValue: number;
    min: number;
    max: number;
    label: string;
    storageKey: string;
    reverse?: boolean;
    horizontal?: boolean;
  }>(),
  { reverse: false, horizontal: false },
);
const emit = defineEmits<{ (e: "update:modelValue", value: number): void }>();
let stop = () => {};
function update(value: number) {
  value = Math.round(Math.max(props.min, Math.min(props.max, value)));
  emit("update:modelValue", value);
  try {
    localStorage.setItem(props.storageKey, String(value));
  } catch {}
}
function begin(e: PointerEvent) {
  if (e.button !== 0) return;
  e.preventDefault();
  stop();
  const coordinate = (event: PointerEvent) =>
    props.horizontal ? event.clientY : event.clientX;
  const start = coordinate(e),
    size = props.modelValue;
  const cursor = props.horizontal ? "resizing-rows" : "resizing-panels";
  const move = (ev: PointerEvent) =>
    update(size + (coordinate(ev) - start) * (props.reverse ? -1 : 1));
  stop = () => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", stop);
    window.removeEventListener("pointercancel", stop);
    document.body.classList.remove(cursor);
  };
  document.body.classList.add(cursor);
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", stop);
  window.addEventListener("pointercancel", stop);
}
function key(e: KeyboardEvent) {
  const [previous, next] = props.horizontal
    ? ["ArrowUp", "ArrowDown"]
    : ["ArrowLeft", "ArrowRight"];
  if ([previous, next].includes(e.key)) {
    e.preventDefault();
    update(
      props.modelValue + (e.key === next ? 20 : -20) * (props.reverse ? -1 : 1),
    );
  }
}
onBeforeUnmount(() => stop());
</script>
<template>
  <div
    class="panel-resizer"
    :class="{ 'panel-resizer-horizontal': horizontal }"
    role="separator"
    tabindex="0"
    :aria-orientation="horizontal ? 'horizontal' : 'vertical'"
    :aria-label="label"
    :aria-valuenow="modelValue"
    :aria-valuemin="min"
    :aria-valuemax="max"
    :title="
      label +
      (horizontal ? '（拖动或使用上下方向键）' : '（拖动或使用左右方向键）')
    "
    @pointerdown="begin"
    @keydown="key"
  >
    <i></i>
  </div>
</template>
