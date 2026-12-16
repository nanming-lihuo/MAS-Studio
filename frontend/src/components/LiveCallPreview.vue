<script setup lang="ts">
import type { CallProgress } from "../liveCallProgress";
defineProps<{ progress: CallProgress; compact?: boolean }>();
const at = (value: number) => new Date(value).toLocaleTimeString();
</script>

<template>
  <section class="live-call-preview" aria-label="模型响应进度" :data-phase="progress.phase">
    <p class="live-call-label">
      <span v-if="progress.retry">格式重试 · </span>{{ progress.label }}
      <span v-if="progress.elapsed !== undefined"> · {{ progress.elapsed }} 秒</span>
    </p>
    <p v-if="!compact || progress.firstAt !== undefined || progress.chunks" class="field-hint">
      <template v-if="progress.firstAt !== undefined">
        首个响应 {{ at(progress.firstAt) }}<template v-if="progress.firstElapsed !== undefined">（{{ progress.firstElapsed }} 秒）</template>
      </template>
      <template v-if="progress.chunks"> · {{ progress.chunks.toLocaleString() }} 个响应块</template>
      <template v-if="!compact && progress.active"> · 响应块可能包含协议状态，不代表正文已经可展示。</template>
    </p>
  </section>
</template>
