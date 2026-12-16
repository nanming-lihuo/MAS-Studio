<script setup lang="ts">
import { computed, ref, watch, nextTick, onBeforeUnmount } from "vue";
import {
  Send,
  Compass,
  Check,
  X,
  FileText,
  Play,
  Sparkles,
  Paperclip,
  ChevronDown,
} from "lucide-vue-next";
import { renderMarkdown } from "../markdown";
import { api, post } from "../api";
import OperationProgress from "./OperationProgress.vue";
const props = withDefaults(
  defineProps<{
    projectId?: string;
    runId?: string;
    nodeId?: string;
    conversationId?: string;
    deliveryPlanAvailable?: boolean;
    autoReanalysis?: AutoReanalysisState;
  }>(),
  { projectId: "", runId: "", nodeId: "", conversationId: "" },
);
import { matchesNavigatorRecovery, canOpenNavigatorRecovery } from "../navigatorRecovery";
import type { NavigatorRecoveryCard, NavigatorRecoveryOption, AutoReanalysisState } from "../navigatorRecovery";

const recoveryLabels: Record<NavigatorRecoveryOption, string> = {
  resume_preview: "\u6253\u5f00\u6062\u590d\u786e\u8ba4",
  budget_preview: "\u67e5\u770b\u9650\u989d\u8bbe\u7f6e",
  revision_preview: "\u51c6\u5907\u65b0\u5f00\u53d1\u7248\u672c",
  versions_review: "\u67e5\u770b\u5386\u53f2\u7248\u672c",
  reanalysis_preview: "\u91cd\u65b0\u5206\u6790\u5f53\u524d\u72b6\u6001",
  task_review: "\u6838\u5bf9\u539f\u4efb\u52a1",
};

const emit = defineEmits<{  (e: "applied", result: any): void;
  (e: "reanalysis-detail"): void;
  (e: "recovery-preview", card: NavigatorRecoveryCard, option: NavigatorRecoveryOption): void;
  (e: "proposal", proposal: any): void;
  (e: "open-file", path: string): void;
  (e: "notice", message: string): void;
  (e: "new-conversation"): void;
  (e: "delivery-plan"): void;
}>();
const messages = ref<any[]>([]),
  text = ref(""),
  jobId = ref(""),
  busy = ref(false),
  error = ref(""),
  preview = ref<any>(),
  selectedAction = ref<any>(),
  applying = ref(false),
  list = ref<HTMLElement>();
const continueAnalysis = ref(true);
const reanalysisOpen = ref(false);
const attached = ref<any[]>([]),
  uploading = ref(false);
async function addFiles(files: File[]) {
  if (uploading.value || busy.value || jobId.value) return;
  uploading.value = true;
  error.value = "";
  const projectId = props.projectId;
  try {
    for (const file of files) {
      if (attached.value.length >= 6) throw Error("每条消息最多6份附件");
      if (file.size > 10_000_000) throw Error(file.name + "：每份最多10 MB");
      if (
        attached.value.reduce((n, a) => n + a.size, 0) + file.size >
        20_000_000
      )
        throw Error("附件总大小最多20 MB");
      const form = new FormData();
      form.append("file", file, file.name || "clipboard.png");
      const item = await api(
        "/assistant/attachments?project_id=" +
          encodeURIComponent(projectId) +
          "&conversation_id=" +
          encodeURIComponent(props.conversationId),
        { method: "POST", body: form },
      );
      if (projectId !== props.projectId) return;
      attached.value.push(item);
    }
  } catch (e: any) {
    error.value = e.message;
  } finally {
    uploading.value = false;
  }
}
function paste(e: ClipboardEvent) {
  const files = Array.from(e.clipboardData?.files || []);
  if (files.length) {
    e.preventDefault();
    addFiles(files);
  }
}
function drop(e: DragEvent) {
  e.preventDefault();
  addFiles(Array.from(e.dataTransfer?.files || []));
}
let generation = 0;
const labels: Record<string, string> = {
  name: "项目名称",
  task: "任务需求",
  standards: "统一规范",
  executor: "技术环境",
  profile: "文档模式",
  provider_id: "模型供应商",
  model: "模型",
  reasoning_effort: "思考强度",
  context_input_tokens: "上下文预算",
  context_source: "上下文预算来源",
  output_tokens: "单次输出上限",
  execution_mode: "执行方式",
  delivery_required: "要求实跑成果",
  delivery_mode: "交付验收方式",
  delivery_entry: "交付运行入口",
  delivery_outputs: "必交产物",
  execution_config: "交付执行配置",
  development_only: "先开发并验收代码",
  public_search_permission: "联网权限",
  builtin_skills: "内置技能",
  skill_ids: "项目技能",
  budget: "运行预算",
  test_timeout: "测试超时（秒）",
  max_resource_chars: "单节点资料字符数",
  max_resource_rounds: "单节点资料检索轮数",
  max_node_steps: "单节点工具轮数",
  max_node_checks: "单节点草稿自检次数",
  cwd: "工作目录",
  args: "正式运行参数",
  dependencies: "依赖文件",
  short_args: "短测参数",
  batch_timeout: "单批超时（秒）",
  max_seconds: "实验总时限（秒）",
  max_evaluations: "实验求值上限",
  batches: "实验批次",
  output_checks: "成果校验",
  after: "建议设为",
  before: "当前",
  questions: "需要决定",
  concurrency: "并发角色数",
  max_calls: "请求总上限",
  max_tokens: "Token 总上限",
  max_rounds: "开发轮次",
  feedback: "修改要求",
  question: "规划要求",
  run_id: "目标运行",
  candidate_version: "冻结候选版本",
  instruction: "续办说明",
  document_paths: "导入资料目录",
  paths: "本地文件/目录",
  source_directory: "源代码目录",
  output_directory: "输出目录",
  resume: "追加后继续",
};
function html(value: string) {
  return renderMarkdown(value);
}
function fields(args: any, prefix = ""): any[] {
  const output: any[] = [];
  for (const [key, value] of Object.entries(args || {})) {
    if (Array.isArray(value) && value.some(item => item && typeof item === "object"))
      value.forEach((item, index) => output.push(...fields(item, `${prefix}${labels[key] || key} ${index + 1} · `)));
    else if (value && typeof value === "object" && !Array.isArray(value))
      output.push(...fields(value, prefix + (labels[key] || key) + " · "));
    else
      output.push({
        label: prefix + (labels[key] || key),
        value: Array.isArray(value)
          ? value.join("\n") || "未设置"
          : value === true
            ? "是"
            : value === false
              ? "否"
              : value === ""
                ? "沿用默认"
                : key === "delivery_mode" ? ({ auto: "按需求判断", code: "仅验收代码", required: "必须实跑" } as Record<string, string>)[String(value)]
                : key === "profile" ? ({ adaptive: "按任务规划", light: "轻量", standard: "完整工程文档", patch: "小修复" } as Record<string, string>)[String(value)]
                : key === "execution_mode" ? (value === "trusted_local" ? "可信本地" : "隔离环境")
                : key === "public_search_permission" ? ({ allow: "允许", deny: "禁止", ask: "每次询问" } as Record<string, string>)[String(value)]
                : String(value ?? "未设置"),
      });
  }
  return output;
}
async function load() {
  const token = generation;
  const data = await api(
    "/assistant/history?project_id=" +
      encodeURIComponent(props.projectId) +
      "&conversation_id=" +
      encodeURIComponent(props.conversationId),
  );
  if (token !== generation) return;
  messages.value = data;
  await nextTick();
  if (list.value) list.value.scrollTop = list.value.scrollHeight;
  const last = data.at(-1);
  if (["user", "tool"].includes(last?.data.role) && last.data.operation_id) {
    const op = await api("/assistant/jobs/" + last.data.operation_id);
    if (["queued", "running"].includes(op.data.status)) jobId.value = op.id;
  }
}
watch(
  () => [props.projectId, props.conversationId],
  () => {
    ++generation;
    jobId.value = "";
    error.value = "";
    messages.value = [];
    text.value = "";
    attached.value = [];
    load().catch((e) => (error.value = e.message));
  },
  { immediate: true },
);
const reanalysisRun = ref("");
const recoveryDraftStale = computed(() =>
  Boolean(reanalysisRun.value && text.value.trim() && reanalysisRun.value !== props.runId));
function prefillReanalysis(instruction: string, runId: string) {
  if (!instruction.trim() || runId !== props.runId || text.value.trim() || attached.value.length || busy.value || uploading.value || jobId.value) return false;
  reanalysisRun.value = runId;
  text.value = instruction;
  return true;
}

async function send(input?: string | Event) {
  const preset = typeof input === "string" ? input : "";
  if (
    busy.value ||
    uploading.value ||
    jobId.value ||
    (!preset && recoveryDraftStale.value) ||
    (!preset && !text.value.trim() && !attached.value.length)
  )
    return;
  const message =
    preset || text.value.trim() || "请阅读本条消息的附件，分析需求并给出建议。";
  busy.value = true;
  error.value = "";
  try {
    const job = await post("/assistant/jobs", {
      kind: "chat",
      ...(!preset && reanalysisRun.value && text.value.trim() ? { max_calls: 1, allow_fallback: false } : {}),
      project_id: props.projectId || null,
      payload: {
        conversation_id: props.conversationId,
        message,
        run_id: props.runId || null,
        node_id: props.nodeId || null,
        attachment_ids: preset ? [] : attached.value.map((a) => a.id),
      },
    });
    if (!preset) {
      text.value = "";
      reanalysisRun.value = "";
      attached.value = [];
    }
    jobId.value = job.id;
    await load();
  } catch (e: any) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
defineExpose({
  prefillReanalysis,
  reviewConfiguration: () => send("请根据当前需求、资料、源码和拓扑，检查所有项目运行设置，说明有效值、建议调整和需要我决定的事项。把能确定的调整汇总成一张项目配置确认卡。"),
  draftDeliveryConfiguration: () => send("请根据已保存的需求、资料和源码，生成启动前的交付配置确认卡。明确是否需要实跑，并拟定入口、正式和短测参数、预算、必交文件与验收规则。若脚本尚待实现，把它和输出契约写进方案。只提配置供我确认。"),
});
async function completed(result: any) {
  jobId.value = "";
  await load();
  if (result?.proposal) emit("proposal", result.proposal);
}
async function failed(message: string) {
  jobId.value = "";
  error.value = message;
  await load();
}
async function inspect(action: any) {
  continueAnalysis.value = true;
  selectedAction.value = action;
  preview.value = await api("/assistant/actions/" + action.id + "/preview");
}
async function confirmAction() {
  applying.value = true;
  error.value = "";
  try {
    const result = await post(
      "/assistant/actions/" + selectedAction.value.id + "/confirm",
      { confirm: true, continue_analysis: continueAnalysis.value },
    );
    preview.value = null;
    emit("applied", result);
    await load();
    if (result.job_id || result.follow_up_job_id)
      jobId.value = result.job_id || result.follow_up_job_id;
    if (result.warning) emit("notice", result.warning);
    else emit("notice", result.message || "确认操作已完成");
  } catch (e: any) {
    error.value = e.message;
  } finally {
    applying.value = false;
  }
}
async function dismiss(action: any) {
  await post("/assistant/actions/" + action.id + "/dismiss");
  await load();
}
async function showPlan(id: string) {
  const result = await api("/assistant/jobs/" + id);
  if (result.data.result?.proposal)
    emit("proposal", result.data.result.proposal);
  else if (["running", "queued"].includes(result.data.status)) jobId.value = id;
  else error.value = result.data.error || "规划尚未完成";
}
function openLink(e: MouseEvent) {
  const anchor = (e.target as HTMLElement).closest("a");
  const href = anchor?.getAttribute("href");
  if (href && !/^[a-z]+:|^\/\//i.test(href)) {
    e.preventDefault();
    emit("open-file", href.replace(/^\//, ""));
  }
}
function locked(m: any, a: any) {
  return m.actions.some(
    (other: any) =>
      other.id !== a.id &&
      ["pending", "applying"].includes(other.data.status) &&
      m.actions.indexOf(other) < m.actions.indexOf(a),
  );
}
onBeforeUnmount(() => ++generation);
</script>
<template>
  <div class="assistant-panel">
    <div class="assistant-intro">
      <button
        v-if="!projectId"
        class="quiet small"
        :disabled="busy || !!jobId || uploading"
        @click="emit('new-conversation')"
      >
        开始新的创建对话
      </button>
      <span class="assistant-avatar"><Compass :size="19" /></span>
      <div>
        <strong>领航 · 协作指挥官</strong
        ><small>{{
          projectId ? "当前项目独立上下文" : "工作区对话 · 帮你创建项目"
        }}</small>
      </div>
      <span class="live-dot"></span>
    </div>
    <div ref="list" class="chat-messages">
      <div v-if="!messages.length" class="assistant-welcome">
        <h3>{{ projectId ? "告诉我下一步想做什么" : "直接描述你的项目吧" }}</h3>
        <p>
          我可以导入本机资料、设置参数、设计拓扑和启动运行。每个实际操作都会先请你确认。
        </p>
        <button
          @click="
            text = projectId
              ? '请检查当前需求与配置，建议合适的角色分工。'
              : '帮我创建一个项目，我会告诉你目标和本机资料目录。'
          "
        >
          {{ projectId ? "检查需求和配置" : "通过对话新建项目" }}
        </button>
      </div>
      <article
        v-for="m in messages"
        :key="m.id"
        class="chat-bubble"
        :class="m.data.role"
      >
        <small>{{ m.data.role === "user" ? "你" : "领航" }}</small>
        <div
          v-if="m.data.role === 'assistant'"
          class="assistant-markdown"
          v-html="html(m.data.content)"
          @click="openLink"
        ></div>
        <div v-else>{{ m.data.content }}</div>
        <div class="chat-attachments" v-if="m.data.attachments?.length">
          <a
            v-for="a in m.data.attachments"
            :key="a.id"
            :href="a.url"
            target="_blank"
            rel="noopener"
            ><img v-if="a.image" :src="a.url" :alt="a.name" /><span>{{
              a.name
            }}</span></a
          >
        </div>
        <section
          v-if="m.data.role === 'assistant' && matchesNavigatorRecovery(m.data.recovery_card, projectId, runId)"
          class="assistant-action-card navigator-recovery-card"
          aria-label="运行恢复建议"
        >
          <strong>{{ m.data.recovery_card.blocker }}</strong>
          <p>{{ m.data.recovery_card.next_step }}</p>
          <div class="button-row">
            <template v-for="option in (m.data.recovery_card.options as NavigatorRecoveryOption[])" :key="option">
              <button
                v-if="option !== 'reanalysis_preview' && recoveryLabels[option] && canOpenNavigatorRecovery(m.data.recovery_card, projectId, runId, option)"
                type="button"
                class="small"
                :class="{ primary: option === 'resume_preview' }"
                @click="emit('recovery-preview', m.data.recovery_card, option)"
              >{{ recoveryLabels[option] }}</button>
            </template>
          </div>
        </section>
        <div
          v-for="action in m.actions"
          :key="action.id"
          class="assistant-action-card"
        >
          <strong>{{ action.data.title }}</strong>
          <p>{{ action.data.summary }}</p>
          <div class="button-row" v-if="action.data.status === 'pending'">
            <button
              class="primary small"
              :disabled="locked(m, action) || applying || !!jobId"
              @click="inspect(action)"
            >
              检查并确认</button
            ><button
              class="quiet small"
              :disabled="applying"
              @click="dismiss(action)"
            >
              不执行
            </button>
          </div>
          <span v-else class="action-result">{{
            action.data.status === "completed"
              ? "已执行"
              : action.data.status === "dismissed"
                ? "已取消"
                : "正在执行"
          }}</span>
          <p v-if="action.data.result?.message">
            {{ action.data.result.message }}
          </p>
          <button
            v-if="action.data.result?.job_id"
            class="quiet small"
            @click="showPlan(action.data.result.job_id)"
          >
            查看规划进度/结果
          </button>
          <p v-if="action.data.error" class="error-text">
            {{ action.data.error }}
          </p>
        </div>
      </article>
      <OperationProgress
        v-if="jobId"
        :key="jobId"
        :job-id="jobId"
        @completed="completed"
        @failed="failed"
      />
      <p v-if="error" class="error-text">{{ error }}</p>
    </div>
    <section v-if="autoReanalysis" class="assistant-action-card navigator-auto-reanalysis" :class="{ collapsed: !reanalysisOpen }" aria-label="当前运行自动分析">
      <button
        type="button"
        class="reanalysis-head"
        :aria-expanded="reanalysisOpen"
        @click="reanalysisOpen = !reanalysisOpen"
      >
        <strong>当前运行自动分析</strong>
        <small v-if="autoReanalysis.status === 'loading'">核对中…</small>
        <small v-else-if="autoReanalysis.status === 'unavailable'">不可用或已过期</small>
        <small v-else-if="autoReanalysis.preview.snapshot.state === 'verified_delivery'">已核对参考快照</small>
        <small v-else>未核实快照，仅按记录分析</small>
        <ChevronDown :size="14" />
      </button>
      <template v-if="reanalysisOpen">
        <p v-if="autoReanalysis.status === 'loading'">正在核对选中运行的版本和回执。</p>
        <p v-else-if="autoReanalysis.status === 'unavailable'">当前版本的分析不可用或已过期。没有恢复或重试任务。</p>
        <template v-else>
          <p>运行 {{ autoReanalysis.preview.run_id.slice(0, 8) }} · 记录版本 {{ autoReanalysis.preview.run_version }}</p>
          <p v-if="autoReanalysis.preview.snapshot.state === 'verified_delivery'">已核对可供参考的交付快照，但它不代表当前草稿。</p>
          <p v-else>未核实可复用快照，只能从已确认的原任务和可核对记录分析。</p>
          <p v-if="autoReanalysis.preview.receipts">
            草稿版本 {{ autoReanalysis.preview.receipts.saved_revision ?? '未知' }} ·
            编辑回执 {{ autoReanalysis.preview.receipts.edit_receipt.state === 'matches_saved_revision' ? '已匹配' : '缺失或未核实' }} ·
            检查回执 {{ autoReanalysis.preview.receipts.check_receipt.state === 'matches_saved_revision' ? '仅适用于记录版本' : '缺失或未核实' }}
          </p>
          <p v-if="autoReanalysis.preview.unknown_effects">有操作结果未知，先核对平台记录，不重放。</p>
          <p v-else>先对照原任务、草稿和检查回执找出缺口，不猜测旧操作。不会自动执行。</p>
          <button type="button" class="small" @click="emit('reanalysis-detail')">查看分析详情</button>
        </template>
      </template>
    </section>
    <div class="chat-composer" @dragover.prevent @drop="drop">
      <div v-if="attached.length" class="chat-attachments">
        <span v-for="a in attached" :key="a.id"
          ><img v-if="a.image" :src="a.url" :alt="a.name" />{{ a.name
          }}<button
            :disabled="busy || !!jobId"
            @click="attached = attached.filter((x) => x.id !== a.id)"
            :aria-label="'移除附件 ' + a.name"
          >
            ×
          </button></span
        >
      </div>
      <p v-if="uploading" class="field-hint">正在上传并解析附件…</p>
      <button v-if="deliveryPlanAvailable" class="quiet small" :disabled="busy || uploading || !!jobId" @click="emit('delivery-plan')">生成交付方案</button>
      <small v-if="recoveryDraftStale" class="field-hint">
        这条草稿与另一条运行绑定。请切回原运行或清空文字后再发送。
      </small>
      <small v-if="nodeId">附带当前选中节点的真实上下文</small
      ><textarea
        v-model="text"
        rows="3"
        placeholder="例如：导入 E:\资料，帮我设置参数并设计拓扑…"
        @keydown.ctrl.enter="send"
        @paste="paste"
        @input="!text.trim() && (reanalysisRun = '')"
      />
      <div>
        <label
          class="chat-attach-button"
          title="上传文件或图片，也可粘贴截图或拖入"
          ><Paperclip :size="16" />附件<input
            type="file"
            multiple
            accept=".png,.jpg,.jpeg,.webp,.docx,.pptx,.pdf,.md,.txt,.html,.json,.yaml,.yml"
            :disabled="uploading || busy || !!jobId"
            @change="
              (e: any) => {
                addFiles(Array.from(e.target.files || []));
                e.target.value = '';
              }
            " /></label
        ><span>可粘贴截图 · 操作前确认</span
        ><button
          class="primary icon-button"
          :disabled="
            busy || uploading || !!jobId || recoveryDraftStale || (!text.trim() && !attached.length)
          "
          @click="send"
          aria-label="发送给领航"
        >
          <Send :size="16" />
        </button>
      </div>
    </div>
    <div
      v-if="preview"
      class="modal-backdrop action-confirm-backdrop"
      @click.self="!applying && (preview = null)"
    >
      <section class="modal wide">
        <header>
          <div>
            <span class="section-eyebrow">确认领航的操作</span>
            <h2>{{ preview.title }}</h2>
          </div>
          <button
            class="icon-button"
            :disabled="applying"
            @click="preview = null"
          >
            <X :size="20" />
          </button>
        </header>
        <div class="modal-body">
          <p>{{ preview.summary }}</p>
          <dl v-if="preview.changes || preview.kind !== 'start_run'" class="action-fields">
            <template v-for="field in fields(preview.changes ? { ...preview.changes, ...(preview.args?.questions?.length ? { questions: preview.args.questions } : {}) } : preview.args)"
              ><dt>{{ field.label }}</dt>
              <dd>{{ field.value }}</dd></template
            >
          </dl>
          <div v-if="preview.documents">
            <h3>将导入 {{ preview.documents.files.length }} 份资料</h3>
            <p v-for="f in preview.documents.files">
              {{ f.path }} · {{ Math.ceil(f.size / 1024) }} KB
            </p>
            <p v-for="f in preview.documents.skipped" class="field-hint">
              跳过 {{ f.name }}：{{ f.reason }}
            </p>
          </div>
          <div v-if="preview.graph">
            <h3>当前执行拓扑 · {{ preview.graph.nodes.length }} 个阶段</h3>
            <p v-for="n in preview.graph.nodes">
              {{ n.title }} · {{ n.role }} · 依赖
              {{ n.depends_on.join("、") || "无" }} · {{ n.model }} · {{ n.context_input_tokens?.toLocaleString() }} Token
            </p>
          </div>
          <details v-if="preview.configuration" :open="preview.kind === 'start_run' || undefined">
            <summary>完整运行配置</summary>
            <dl class="action-fields">
              <template v-for="f in fields(preview.configuration)"
                ><dt>{{ f.label }}</dt>
                <dd>{{ f.value }}</dd></template
              >
            </dl>
            <p
              v-if="['start_run', 'run_delivery'].includes(preview.kind) && preview.configuration.execution_mode === 'trusted_local'"
              class="risk-note"
            >
              确认后将以当前用户权限在本机执行生成项目。
            </p>
          </details>
          <p v-if="preview.kind === 'start_run' && preview.args?.development_only" class="field-hint">本次验收代码，必交成果等待后续实跑。</p>
          <p v-if="preview.delivery_gap && !preview.error" class="field-hint">{{ preview.delivery_gap }}</p>
          <p v-if="preview.readiness_error && !preview.error" class="field-hint">{{ preview.readiness_error }}</p>
          <p v-if="preview.error" class="error-text">{{ preview.error }}</p>
        </div>
        <footer>
          <label
            v-if="['create_project', 'import_documents'].includes(preview.kind)"
            class="field-hint"
            ><input
              type="checkbox"
              v-model="continueAnalysis"
            />导入后让领航继续分析资料（会调用模型）</label
          ><button :disabled="applying" @click="preview = null">返回</button
          ><button
            class="primary"
            :disabled="applying || !!preview.error"
            @click="confirmAction"
          >
            <Check :size="15" />{{ applying ? "正在执行…" : "确认执行" }}
          </button>
        </footer>
      </section>
    </div>
  </div>
</template>
