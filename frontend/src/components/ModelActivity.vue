<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from "vue";
import { api } from "../api";
import { renderMarkdown } from "../markdown";
import type { CallProgress } from "../liveCallProgress";
import LiveCallPreview from "./LiveCallPreview.vue";
const props = defineProps<{ callId: string; progress: CallProgress; parsed?: boolean }>();
const emit = defineEmits<{ (e: "open-file", path: string): void }>();
const data = ref<any>(), error = ref("");
let generation = 0;
let loadedFor = "";
// Only reload when the identity or completion state changes; elapsed-second
// ticks recreate `progress` every second and must not wipe the parsed view.
const loadKey = computed(
  () => `${props.callId}\u0000${props.progress.active ? 1 : 0}\u0000${props.parsed ? 1 : 0}`,
);
watch(
  loadKey,
  async () => {
    const id = props.callId;
    const request = ++generation;
    error.value = "";
    if (props.progress.active) {
      data.value = undefined;
      loadedFor = "";
      return;
    }
    if (loadedFor !== id) {
      data.value = undefined;
      loadedFor = "";
    }
    try {
      const result = await api("/calls/" + encodeURIComponent(id) + "/presentation");
      if (request === generation) {
        data.value = result;
        loadedFor = id;
      }
    } catch (exception: any) {
      if (request === generation) error.value = exception.message;
    }
  },
  { immediate: true },
);
onBeforeUnmount(() => { generation++; });
</script>
<template>
  <div class="model-activity">
    <p v-if="error" class="error-text">{{ error }}</p>
    <LiveCallPreview :progress="progress" />
    <div v-if="data && !progress.active">
      <div
        class="assistant-markdown"
        v-if="data.summary"
        v-html="renderMarkdown(data.summary)"
      ></div>
      <p v-else>
        {{
          data.error ||
          (data.status === "running"
            ? "等待可读总结…"
            : "本次调用没有可展示的已解析正文。")
        }}
      </p>
      <p class="field-hint">
        {{ data.status }} ·
        {{ data.usage_known ? "供应商已报告用量" : "用量尚未确认" }}
        {{ data.usage.total_tokens ?? "" }}
      </p>
      <details v-if="data.requirements?.length">
        <summary>需求与验收条件 · {{ data.requirements.length }} 项</summary>
        <article v-for="r in data.requirements">
          <strong>{{ r.id }}</strong>
          <p>{{ r.text }}</p>
          <p>{{ r.acceptance }}</p>
        </article>
      </details>
      <details v-for="f in data.files" :key="f.path">
        <summary>文件输出 · {{ f.path }} · {{ f.total }} 字符</summary>
        <div
          v-if="f.path.endsWith('.md')"
          class="assistant-markdown"
          v-html="renderMarkdown(f.content)"
        ></div>
        <pre v-else>{{ f.content }}</pre>
        <p v-if="f.total > f.content.length">
          此预览已截断，请到文件区查看完整产物。
        </p>
      </details>
      <p v-if="data.files.length" class="field-hint">
        以上为模型提出的文件；是否实际写入，以节点产物和真实变更记录为准。
      </p>
      <details v-if="data.node?.skill_refs?.length">
        <summary>实际加载的 Skill</summary>
        <p v-for="s in data.node.skill_refs">{{ s.name }} @{{ s.version }}</p>
      </details>
      <details v-if="data.node?.context_documents?.length">
        <summary>实际读取的过程文档</summary>
        <p v-for="d in data.node.context_documents">
          <button class="quiet small" @click="emit('open-file', d.path)">
            {{ d.path }}
          </button>
          · {{ d.characters }} 字符
          {{ d.truncated ? "（截取内容）" : "" }}
        </p>
      </details>
      <div v-if="data.node?.file_changes?.length">
        <h3>节点实际写入的文件差异</h3>
        <details v-for="c in data.node.file_changes">
          <summary>{{ c.status }} · {{ c.path }}</summary>
          <pre>{{ c.diff }}</pre>
        </details>
      </div>
      <details v-if="data.node?.test_result">
        <summary>实际测试命令与结果</summary>
        <pre>{{ data.node.test_result.commands }}</pre>
        <p v-if="data.node.test_result.infrastructure_failure">
          测试未能执行（环境）：{{
            data.node.test_result.error || "源码未被评估"
          }}
        </p>
        <p v-else>
          通过：{{ data.node.test_result.passed }} · 测试
          {{ data.node.test_result.total }} 项
        </p>
        <button
          v-for="path in (data.node.artifacts || []).filter((p: string) =>
            p.includes('/logs/'),
          )"
          class="quiet small"
          @click="emit('open-file', path)"
        >
          查看 {{ path.split("/").at(-1) }}
        </button>
      </details>
    </div>
  </div>
</template>
