<script setup lang="ts">
import { onBeforeUnmount, ref } from "vue";
import { Paperclip } from "lucide-vue-next";
import { api } from "../api";
import type { ReplyAttachment } from "../types";

const props = defineProps<{ projectId: string; disabled: boolean }>();
const files = defineModel<ReplyAttachment[]>({ required: true });
const emit = defineEmits<{ uploading: [boolean] }>();
const uploading = ref(false);
const error = ref("");
let mounted = true;
onBeforeUnmount(() => {
  mounted = false;
  if (uploading.value) emit("uploading", false);
});

async function addFiles(incoming: File[]) {
  if (!incoming.length || uploading.value || props.disabled) return;
  uploading.value = true;
  emit("uploading", true);
  error.value = "";
  try {
    for (const file of incoming) {
      if (files.value.length >= 6) throw Error("每条答复最多 6 份附件");
      if (file.size > 10_000_000) throw Error(`${file.name} 每份最多 10 MB`);
      if (
        files.value.reduce((sum, item) => sum + item.size, file.size) >
        20_000_000
      )
        throw Error("附件总大小最多 20 MB");
      const form = new FormData();
      form.append("file", file, file.name || "clipboard.png");
      const item = await api<ReplyAttachment>(
        "/assistant/attachments?project_id=" +
          encodeURIComponent(props.projectId),
        { method: "POST", body: form },
      );
      if (!mounted) return;
      files.value = [...files.value, item];
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "附件上传失败";
  } finally {
    uploading.value = false;
    if (mounted) emit("uploading", false);
  }
}

function paste(event: ClipboardEvent) {
  const incoming = Array.from(event.clipboardData?.files ?? []);
  if (incoming.length) {
    event.preventDefault();
    void addFiles(incoming);
  }
}

function selectFiles(event: Event) {
  const input = event.target as HTMLInputElement;
  void addFiles(Array.from(input.files ?? []));
  input.value = "";
}
</script>

<template>
  <div
    class="reply-attachments"
    @paste="paste"
    @dragover.prevent
    @drop.prevent="addFiles(Array.from($event.dataTransfer?.files ?? []))"
  >
    <slot />
    <div v-if="files.length" class="chat-attachments">
      <span v-for="file in files" :key="file.id">
        <img v-if="file.image" :src="file.url" :alt="file.name" />
        {{ file.name }}
        <button
          type="button"
          :disabled="props.disabled"
          :aria-label="'移除附件 ' + file.name"
          @click="files = files.filter((item) => item.id !== file.id)"
        >
          ×
        </button>
      </span>
    </div>
    <div class="reply-attachment-tools">
      <label class="chat-attach-button"
        ><Paperclip :size="16" />添加附件
        <input
          type="file"
          aria-label="添加答复附件"
          multiple
          accept=".png,.jpg,.jpeg,.webp,.docx,.pptx,.pdf,.md,.txt,.html,.json,.yaml,.yml"
          :disabled="props.disabled || uploading"
          @change="selectFiles"
        />
      </label>
      <small class="field-hint">支持粘贴截图或拖入文件</small>
    </div>
    <p v-if="uploading" role="status" class="field-hint">正在上传并解析附件…</p>
    <p v-if="error" role="alert" class="error-text">{{ error }}</p>
  </div>
</template>

<style scoped>
.reply-attachment-tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
  margin-top: 8px;
}
.chat-attach-button {
  position: relative;
}
.chat-attach-button input {
  display: block;
  position: absolute;
  inset: 0;
  opacity: 0;
  width: 100%;
  cursor: pointer;
}
.chat-attach-button:focus-within {
  outline: 2px solid #555ce7;
  outline-offset: 3px;
}
.chat-attach-button:has(input:disabled) {
  opacity: 0.6;
}
</style>
