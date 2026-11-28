<script setup lang="ts">
defineProps<{ disabled?: boolean; legacy?: boolean }>();
const mode = defineModel<"deny" | "ask" | "allow" | null>();
</script>

<template>
  <label>
    运行权限 · 公开检索
    <select :value="mode ?? (legacy ? 'allow' : 'deny')" :disabled="disabled"
      @change="mode = ($event.target as HTMLSelectElement).value as 'deny' | 'ask' | 'allow'">
      <option value="deny">仅用本地资料</option>
      <option value="ask">每次检索前请求批准</option>
      <option value="allow">自动允许公开检索</option>
    </select>
    <small class="field-hint">查询词会发送至 Tavily。文件访问和代码执行继续由工作区和执行方式限制。</small>
  </label>
</template>
