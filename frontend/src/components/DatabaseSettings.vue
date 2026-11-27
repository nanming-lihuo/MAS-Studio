<script setup lang="ts">
import { ref, onMounted } from "vue";
import { Database } from "lucide-vue-next";
import { api, put, post } from "../api";
const emit = defineEmits<{ (e: "notice", text: string): void }>();
const form = ref<any>(),
  version = ref(0),
  busy = ref(false);
async function load() {
  const r = await api("/database");
  form.value = { ...r.data, password: "" };
  version.value = r.version;
}
async function saveConfig() {
  const r = await put("/database", {
    data: form.value,
    version: version.value,
  });
  form.value = { ...r.data, password: "" };
  version.value = r.version;
}
async function save() {
  busy.value = true;
  try {
    await saveConfig();
    emit("notice", "MySQL 配置已加密保存");
  } catch (e: any) {
    emit("notice", e.message);
  } finally {
    busy.value = false;
  }
}
async function test() {
  busy.value = true;
  try {
    await saveConfig();
    const result = await post("/database/test");
    emit("notice", "MySQL 连接成功 · " + result.version);
  } catch (e: any) {
    emit("notice", e.message);
  } finally {
    busy.value = false;
  }
}
onMounted(() => load().catch((e: any) => emit("notice", e.message)));
</script>
<template>
  <section v-if="form" class="environment-card database-settings">
    <div>
      <span class="section-eyebrow">PROJECT DATABASE</span>
      <h3><Database :size="17" /> 本地 MySQL</h3>
      <p>
        需要数据库的任务使用独立库和专用账号。管理密码留在服务端，生成代码通过环境变量连接本轮数据库。
      </p>
      <div class="field-grid">
        <label>主机<input v-model="form.host" /></label
        ><label>端口<input v-model.number="form.port" type="number" /></label>
      </div>
      <div class="field-grid">
        <label>管理用户<input v-model="form.user" /></label
        ><label
          >密码<input
            v-model="form.password"
            type="password"
            autocomplete="new-password"
            :placeholder="
              form.has_password ? '留空保留已保存密码' : '输入密码'
            "
        /></label>
      </div>
      <label class="check-row"
        ><input
          v-model="form.enabled"
          type="checkbox"
        />允许为需要数据库的任务创建独立库和账号</label
      >
      <div class="button-row">
        <button :disabled="busy" @click="save">保存数据库配置</button
        ><button :disabled="busy" @click="test">连接测试</button>
      </div>
      <p class="field-hint">
        仅在拓扑 uses_database=true
        时准备数据库。各运行数据库保留以便复查，当前版本不自动删除。
      </p>
    </div>
  </section>
</template>
