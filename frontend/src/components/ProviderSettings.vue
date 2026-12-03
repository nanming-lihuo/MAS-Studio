<script setup lang="ts">
import { ref, onMounted } from "vue";
import {
  PlugZap,
  Plus,
  Check,
  KeyRound,
  RefreshCw,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-vue-next";
import { api, put, post } from "../api";
import type { RecordData } from "../types";
import ModelPicker from "./ModelPicker.vue";
import ReasoningPicker from "./ReasoningPicker.vue";
import TokenAmountInput from "./TokenAmountInput.vue";
const modelPicker = ref<any>();
const emit = defineEmits<{
  (e: "notice", text: string): void;
  (e: "changed"): void;
}>();
const items = ref<RecordData[]>([]),
  selected = ref(""),
  form = ref<any>({}),
  models = ref<string[]>([]),
  busy = ref(false),
  defaultId = ref("");
async function load() {
  const data = await api("/providers");
  items.value = data.providers;
  defaultId.value = data.default;
  if (!selected.value && items.value.length)
    select(items.value.find((p) => p.id === data.default) || items.value[0]);
}
function select(item: RecordData) {
  selected.value = item.id;
  form.value = {
    ...item.data,
    reasoning_effort: item.data.reasoning_effort || "auto",
    api_key: "",
    id: item.id,
    version: item.version,
  };
  models.value = [];
}
function add() {
  selected.value = "";
  form.value = {
    id: "provider_" + Date.now().toString().slice(-6),
    name: "新供应商",
    base_url: "",
    protocol: "responses",
    model: "",
    api_key: "",
    enabled: true,
    stream: true,
  };
  models.value = [];
}
async function save() {
  busy.value = true;
  try {
    const result = await put("/providers/" + form.value.id, {
      data: form.value,
      version: form.value.version,
    });
    selected.value = result.id;
    await load();
    select(result);
    emit("notice", "配置已加密保存，页面不返回完整密钥。");
    emit("changed");
    return true;
  } catch (e: any) {
    emit("notice", e.message);
    return false;
  } finally {
    busy.value = false;
  }
}
async function discover() {
  await modelPicker.value?.refresh();
}
function catalogUpdated(p: RecordData) {
  if (p.id === form.value.id) form.value.version = p.version;
}
async function test() {
  busy.value = true;
  try {
    if (!(await save())) return;
    busy.value = true;
    const result = await post("/providers/" + form.value.id + "/test");
    emit(
      "notice",
      result.ok
        ? "真实模型调用成功 · " + result.model
        : "模型已返回，但未通过检查",
    );
  } catch (e: any) {
    emit("notice", e.message);
  } finally {
    busy.value = false;
  }
}
async function makeDefault() {
  try {
    await put("/settings", { default_provider: form.value.id });
    await load();
    emit("changed");
    emit("notice", "已设为新项目的默认配置");
  } catch (e: any) {
    emit("notice", e.message);
  }
}
async function remove() {
  if (!selected.value) return;
  busy.value = true;
  try {
    const preview = await api(
      "/providers/" + selected.value + "/delete-preview",
    );
    const refs = preview.references.length;
    const text = `删除供应商“${form.value.name}”？这会清除本机保存的密钥配置，历史调用记录保留。${preview.is_default ? "系统将另选可用的默认供应商。" : ""}${refs ? "有 " + refs + " 个开发版本引用此配置，之后需重新选择供应商。" : ""}`;
    if (!confirm(text)) return;
    await api("/providers/" + selected.value, {
      method: "DELETE",
      body: JSON.stringify({
        confirm: true,
        version: preview.provider.version,
      }),
    });
    selected.value = "";
    form.value = {};
    await load();
    emit("changed");
    emit("notice", "供应商配置已删除，历史记录保留");
  } catch (e: any) {
    emit("notice", e.message);
  } finally {
    busy.value = false;
  }
}
function cancelNew() {
  selected.value = "";
  form.value = {};
  if (items.value.length)
    select(items.value.find((p) => p.id === defaultId.value) || items.value[0]);
}
onMounted(() => load().catch((e: any) => emit("notice", e.message)));
</script>
<template>
  <div class="settings-layout">
    <aside class="provider-list">
      <div class="section-eyebrow">MODEL CONNECTIONS</div>
      <h2>
        模型服务
        <button class="icon-button" @click="add" aria-label="新增供应商">
          <Plus :size="17" />
        </button>
      </h2>
      <button
        v-for="p in items"
        :key="p.id"
        class="provider-card"
        :class="{ active: selected === p.id }"
        @click="select(p)"
      >
        <span class="provider-avatar">{{ p.data.name?.slice(0, 1) }}</span><span
          ><strong>{{ p.data.name }}</strong
          ><small>{{ p.data.model || "尚未选择模型" }}</small></span
        ><span v-if="p.id === defaultId" class="tiny-tag">默认</span>
      </button>
      <div class="privacy-note">
        <ShieldCheck :size="17" />
        <p>
          密钥保存在本机服务端，使用系统保护加密。前端只接收配置状态与掩码。
        </p>
      </div>
    </aside>
    <section v-if="form.id" class="settings-form">
      <div class="page-heading">
        <div>
          <span class="section-eyebrow">PROVIDER CONFIGURATION</span>
          <h2>{{ form.name }}</h2>
          <p>连接你自己的模型，让合适的角色使用合适的服务。</p>
        </div>
        <span
          class="status-chip"
          :class="form.has_key ? 'passed' : 'pending'"
          >{{ form.has_key ? "密钥已保存" : "待配置" }}</span
        >
      </div>
      <div class="field-grid">
        <label
          >配置标识<input
            v-model="form.id"
            :disabled="Boolean(selected)" /></label
        ><label>显示名称<input v-model="form.name" /></label>
      </div>
      <label
        >服务地址<input
          v-model="form.base_url"
          placeholder="https://api.example.com/v1" /></label
      ><label
        >API 协议<select v-model="form.protocol">
          <option value="responses">OpenAI Responses（支持流式）</option>
          <option value="chat">OpenAI Chat Completions / 兼容网关</option>
          <option value="anthropic">Anthropic Messages / 兼容网关</option>
          <option value="gemini">Gemini 原生 API</option>
        </select></label
      >
      <label
        >API Key <span class="field-optional">留空保留已保存密钥</span
        ><input
          v-model="form.api_key"
          type="password"
          autocomplete="new-password"
          :placeholder="form.key_mask || '输入密钥'"
      /></label>
      <div class="field-grid">
        <label
          >默认模型<ModelPicker
            ref="modelPicker"
            v-model="form.model"
            :provider-id="form.id"
            :disabled="busy"
            :before-refresh="save"
            placeholder="请选择默认模型"
            @catalog="catalogUpdated" /></label
        ><label
          >备用供应商<select v-model="form.fallback_id">
            <option value="">不自动切换</option>
            <option
              v-for="p in items.filter((p) => p.id !== form.id)"
              :value="p.id"
            >
              {{ p.data.name }}
            </option>
          </select></label
        >
      </div>
      <label
        >默认思考强度<ReasoningPicker
          v-model="form.reasoning_effort"
          :provider-id="form.id"
          :model="form.model"
          :disabled="busy"
          :inherit="false"
      /></label>
      <p class="field-hint">
        优先级：节点单独配置 → 项目配置 →
        供应商默认。已单独指定模型的项目不会随默认模型切换；正在执行的运行保留开始时的配置。
      </p>
      <TokenAmountInput :key="form.id" v-model="form.context_input_tokens" label="默认上下文窗口" placeholder="默认 16K" :disabled="busy" />
      <p class="field-hint">K 为一千 Token，M 为一百万 Token。窗口包含输入和预留输出，请按模型和中转服务支持的大小设置。</p>
      <div class="check-row">
        <label><input v-model="form.enabled" type="checkbox" />启用此配置</label
        ><label
          ><input
            v-model="form.stream"
            type="checkbox"
          />请求流式可见输出</label
        >
      </div>
      <div class="button-row">
        <button v-if="selected" class="danger" :disabled="busy" @click="remove">
          <Trash2 :size="15" />删除供应商</button
        ><button v-else :disabled="busy" @click="cancelNew">
          <X :size="15" />取消新建
        </button>
        <button class="primary" :disabled="busy" @click="save">
          <Check :size="16" />保存配置</button
        ><button :disabled="busy" @click="discover">
          <RefreshCw :size="15" />获取模型列表</button
        ><button :disabled="busy || !form.model" @click="test">
          <PlugZap :size="15" />连接测试</button
        ><button
          class="quiet"
          :disabled="busy || !selected"
          @click="makeDefault"
        >
          设为默认
        </button>
      </div>
      <p class="field-hint">
        连接测试会发起一次小型真实请求。不同供应商的能力与配额以实际返回为准。
      </p>
    </section>
  </div>
</template>
