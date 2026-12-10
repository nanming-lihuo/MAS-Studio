<script setup lang="ts">
import { ref, onMounted } from "vue";
import { api, post } from "../api";
import { stageNames } from "../types";
import { Trash2 } from "lucide-vue-next";
const rolesByName: Record<string, string> = { ...stageNames, plan: "拓扑规划" };
const emit = defineEmits<{ (e: "changed"): void }>();
const items = ref<any[]>([]),
  name = ref(""),
  content = ref(""),
  roles = ref<string[]>(["implementation"]),
  error = ref(""),
  busy = ref(false),
  deleting = ref("");
async function load() {
  items.value = await api("/skills");
}
onMounted(() => load().catch((e) => (error.value = e.message)));
async function remove(s: any) {
  if (s.builtin || deleting.value) return;
  const accepted = window.confirm(
    `删除自定义 Skill「${s.name}」？它将不再用于新运行；已存在运行的 Skill 快照会保留。`,
  );
  if (!accepted) return;
  deleting.value = s.id;
  error.value = "";
  try {
    await api(`/skills/${encodeURIComponent(s.id)}`, {
      method: "DELETE",
      body: JSON.stringify({ confirm: true, version: s.record_version }),
    });
    await load();
    emit("changed");
  } catch (e: any) {
    error.value = e.message;
  } finally {
    deleting.value = "";
  }
}
async function save() {
  busy.value = true;
  error.value = "";
  try {
    await post("/skills", {
      name: name.value,
      content: content.value,
      roles: roles.value,
    });
    name.value = "";
    content.value = "";
    await load();
    emit("changed");
  } catch (e: any) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <section class="content-card skill-manager">
    <h2>工作 Skill</h2>
    <p>
      按节点角色加载，固定版本随新运行保存；旧运行保持原规则。Skill
      不授予额外执行权限，正文仍计入 Token。
    </p>
    <details v-for="s in items">
      <summary>
        {{ s.name }} · {{ s.on_demand ? "按需调用" : s.builtin ? "预设" : "自定义" }} · {{ s.version }}
      </summary>
      <small
        >适用于
        {{ s.roles.map((r: string) => r === "*" ? "所有节点" : rolesByName[r] || r).join("、") }}</small
      >
      <pre>{{ s.content }}</pre>
      <button
        v-if="!s.builtin"
        class="danger-button"
        :disabled="!!deleting"
        @click="remove(s)"
      >
        <Trash2 :size="15" />{{ deleting === s.id ? "删除中…" : "删除 Skill" }}
      </button>
    </details>
    <h3>新增自定义 Skill</h3>
    <label>名称<input v-model="name" /></label
    ><label
      >导入 Markdown<input
        type="file"
        accept=".md,.txt"
        @change="
          async (e: any) => {
            const f = e.target.files?.[0];
            if (f) content = await f.text();
          }
        " /></label
    ><textarea
      v-model="content"
      rows="5"
      maxlength="12000"
      placeholder="具体工作步骤、输入、输出与验收要求"
    ></textarea>
    <div class="skill-roles">
      <label v-for="(label, key) in rolesByName"
        ><input type="checkbox" v-model="roles" :value="key" />{{
          label
        }}</label
      >
    </div>
    <p v-if="error" class="error-text">{{ error }}</p>
    <button
      :disabled="busy || !name || !content || !roles.length"
      @click="save"
    >
      保存为新 Skill
    </button>
  </section>
</template>
