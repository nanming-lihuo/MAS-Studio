<script setup lang="ts">
import { runOutputs as collectRunOutputs } from "./runOutputs";
import { countWorkspaceFiles } from "./fileScopes";
import {
  ref,
  reactive,
  computed,
  onMounted,
  onBeforeUnmount,
  nextTick,
  watch,
  defineAsyncComponent,
} from "vue";
import {
  Boxes,
  Plus,
  GitBranch,
  Files,
  Settings2,
  Play,
  Pause,
  Square,
  ArrowUpRight,
  ChevronDown,
  Check,
  RefreshCw,
  Download,
  MessageSquare,
  Send,
  Sparkles,
  X,
  SlidersHorizontal,
  FolderOpen,
  Activity,
  Clock,
  ShieldCheck,
  FileText,
  ChevronRight,
  LayoutDashboard,
  Trash2,
} from "lucide-vue-next";
const GraphCanvas = defineAsyncComponent(() => import("./components/GraphCanvas.vue"));
const ArtifactReviewTargets = defineAsyncComponent(() => import("./components/ArtifactReviewTargets.vue"));
const FeedbackLoops = defineAsyncComponent(() => import("./components/FeedbackLoops.vue"));
const RunHistoryPager = defineAsyncComponent(() => import("./components/RunHistoryPager.vue"));
import { mergeRunHistory } from "./runHistory";
import { renderMarkdown } from "./markdown";
import ResizeHandle from "./components/ResizeHandle.vue";
import TodoList from "./components/TodoList.vue";
import { panelSize } from "./panelSizes";
const sidebarWidth = ref(panelSize("mas.sidebar.width", 224, 190, 460));
const inspectorWidth = ref(panelSize("mas.inspector.width", 350, 280, 760));
const inspectorTodoOpen = ref(
  localStorage.getItem("mas.inspector.todo-open") === "1",
);
watch(inspectorTodoOpen, (open) =>
  localStorage.setItem("mas.inspector.todo-open", open ? "1" : "0"),
);
const upperPanel = ref<HTMLElement>();
const upperPanelHeight = ref(
  panelSize("mas.workspace.upper-height", 0, 0, 720),
);
const measuredUpperHeight = ref(88);
const viewportHeight = ref(window.innerHeight);
const upperPanelLimit = computed(() =>
  Math.max(120, Math.min(720, viewportHeight.value - 390)),
);
const upperDividerHeight = computed(() =>
  Math.min(
    upperPanelLimit.value,
    Math.max(88, upperPanelHeight.value || measuredUpperHeight.value),
  ),
);
function measureViewport() {
  viewportHeight.value = window.innerHeight;
}
watch(upperPanel, (panel, _, onCleanup) => {
  if (!panel) return;
  measuredUpperHeight.value = panel.offsetHeight;
  const observer = new ResizeObserver(() => {
    measuredUpperHeight.value = panel.offsetHeight;
  });
  observer.observe(panel);
  onCleanup(() => observer.disconnect());
});
const developmentVersions = ref<any[]>([]);
const creationConversation = ref(
  localStorage.getItem("mas.creation.conversation") || crypto.randomUUID(),
);
localStorage.setItem("mas.creation.conversation", creationConversation.value);
function newCreationConversation() {
  creationConversation.value = crypto.randomUUID();
  localStorage.setItem("mas.creation.conversation", creationConversation.value);
}
const FileWorkspace = defineAsyncComponent(() => import("./components/FileWorkspace.vue"));
const KnowledgePanel = defineAsyncComponent(() => import("./components/KnowledgePanel.vue"));
import ProviderSettings from "./components/ProviderSettings.vue";
const ModelActivity = defineAsyncComponent(() => import("./components/ModelActivity.vue"));
import LiveCallPreview from "./components/LiveCallPreview.vue";
const NodeConversation = defineAsyncComponent(() => import("./components/NodeConversation.vue"));
import PublicSearchPermission from "./components/PublicSearchPermission.vue";
import ReplyAttachments from "./components/ReplyAttachments.vue";
const SkillManager = defineAsyncComponent(() => import("./components/SkillManager.vue"));
import { api, post, put, setCsrf } from "./api";
import { canOpenNavigatorRecovery, navigatorRecoveryPath, navigatorReanalysisPath, scopedReanalysis, makeReanalysisKey, reanalysisEligibleStates } from "./navigatorRecovery";
import type { NavigatorRecoveryCard, NavigatorRecoveryOption, NavigatorReanalysisPreview, AutoReanalysisState } from "./navigatorRecovery";
import { stageNames, statusNames, nodeRunStatus } from "./types";
import DeliveryFields from "./components/DeliveryFields.vue";
import { executionRoundByNode, latestRequest, projectDraft, rebaseProjectDraft, runtimeBudgetDraft, sameOrNewer } from "./workspaceState";
import { selectedRuntimeNode } from "./delegationViews";
import { delegationTimeline as buildDelegationTimeline } from "./delegationTimeline";
import { nodeActivityEntries } from "./nodeActivity";
import { callProgress, callRetryIds, liveCallProgress, nodeLiveCalls, sidebarProjectStatus } from "./liveCallProgress";
import {
  filterProjects,
  projectStatusOptions as projectStatusOptionsOf,
  statusFilterStillAvailable,
} from "./projectFilter";
import type {
  ReplyAttachment,
  DeliveryCheck,
  RuntimeBudgetDraft,
  ProjectDraft,
  ProjectDetail,
  RecordData,
  Graph,
  Stage,
  RunDetail,
  FileEntry,
} from "./types";
import { marked } from "marked";
import DOMPurify from "dompurify";
import DatabaseSettings from "./components/DatabaseSettings.vue";
import AssistantPanel from "./components/AssistantPanel.vue";
import OperationProgress from "./components/OperationProgress.vue";
import ModelPicker from "./components/ModelPicker.vue";
import ReasoningPicker from "./components/ReasoningPicker.vue";
import TokenAmountInput from "./components/TokenAmountInput.vue";
import { readDraft, writeDraft, clearDraft } from "./drafts";
const projects = ref<RecordData[]>([]),
  detail = ref<ProjectDetail>(),
  view = ref("overview"),
  boot = ref<any>({ providers: [], capabilities: {} }),
  busy = ref(""),
  notice = ref(""),
  error = ref("");
const presentationEnvironment = ref<any>(null);
const presentationChecking = ref(false);
const graph = ref<Graph>(),
  graphDirty = ref(false),
  selected = ref(""),
  run = ref<RunDetail>(),
  files = ref<FileEntry[]>([]),
  fileTotal = ref(0),
  workspaceFileTotal = ref(0),
  fileListTruncated = ref(false),
  filesNextCursor = ref(""),
  filesMoreLoading = ref(false),
  filesLoadedFor = ref(""),
  filesFullFor = ref(""),
  fileWorkspaceVisited = ref(false),
  openPath = ref(""),
  rightTab = ref("assistant"),
  proposal = ref<any>(),
  validation = ref<any>(),
  callView = ref<any>(),
  contextPart = ref("output");
const purgePreview = ref<any>(),
  runPurgePreview = ref<{ id: string; path: string; exists: boolean }>(),
  purgeMode = ref("records"),
  purgeName = ref("");
function duration(value: any) {
  if (value == null) return "尚未开始";
  const s = Math.round(value);
  return `${Math.floor(s / 3600)}时${Math.floor((s % 3600) / 60)}分${s % 60}秒`;
}
function timeLabel(value: any) {
  return value ? new Date(value).toLocaleString() : "尚无记录";
}
function clockLabel(value: any) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? ""
    : date.toLocaleTimeString("zh-CN", { hour12: false });
}
function durationLabel(value?: number) {
  if (value === undefined || !Number.isFinite(value) || value < 0) return "";
  if (value < 1) return `${Math.max(1, Math.round(value * 1000))}ms`;
  if (value < 60) return `${value.toFixed(1)}s`;
  const minutes = Math.floor(value / 60);
  return `${minutes}分${Math.round(value % 60)}秒`;
}
function tokenLabel(metrics: any) {
  if (!metrics.calls) return "尚无模型调用";
  if (metrics.unknown_calls === metrics.calls) return "实际 Token 待确认";
  return `已确认 ${metrics.actual_tokens.toLocaleString()} Token`;
}
async function previewPurge(id: string) {
  purgePreview.value = await api("/projects/" + id + "/purge-preview");
  purgeName.value = "";
  purgeMode.value = "records";
  modal.value = "purge";
}
async function confirmPurge() {
  await task("永久删除项目", async () => {
    await post("/projects/" + purgePreview.value.id + "/purge", {
      confirm: true,
      confirm_name: purgeName.value,
      mode: purgeMode.value,
      paths: purgePreview.value.paths,
      attachment_paths: purgePreview.value.attachment_paths,
    });
    purgePreview.value = null;
    await openTrash();
    projects.value = await api("/projects");
    tell("所选项目已永久删除");
  });
}
async function refreshSkills() {
  boot.value.skills = await api("/skills");
}
const modal = ref(""),
  draft = ref<ProjectDraft>(projectDraft()),
  creationDraft = ref<ProjectDraft>(projectDraft()),
  feedback = ref(""),
  instruction = ref(""),
  retryNodesOnly = ref(false),
  documentForm = ref<any>({ name: "团队规范.md", text: "" }),
  folder = ref<any>(),
  folderInput = ref(""),
  folderTarget = ref<"source_directory" | "output_directory">("source_directory");
const runtimeMode = ref(false),
  selectedRunRound = ref<number>(),
  graphJson = ref(""),
  versionView = ref<any>();
const filesDirty = ref(false);
const planningJobId = ref(""),
  trash = ref<any[]>([]),
  budgetDraft = ref<RuntimeBudgetDraft>({ max_calls: null, max_tokens: null, max_rounds: 2, resume: false });
const briefExecutionValid = ref(true), creationExecutionValid = ref(true);
const runningStages = computed(() =>
  (run.value?.nodes || []).filter(
    (n) => !n.data.member_of && n.data.status === "running",
  ),
);
const executionRounds = computed(() => executionRoundByNode(run.value?.nodes ?? []));
function visibleStageRound(node: RecordData) {
  return executionRounds.value.get(node.id) ?? (Number(node.data.round) || 1);
}
const runRounds = computed(() =>
  [
    ...new Set(
      (run.value?.nodes || [])
        .filter((n) => !n.data.member_of)
        .map(visibleStageRound),
    ),
  ].sort((a, b) => a - b),
);
const visibleRunRound = computed(
  () =>
    selectedRunRound.value ??
    (runningStages.value[0] ? visibleStageRound(runningStages.value[0]) : undefined) ??
    runRounds.value.at(-1) ??
    1,
);
const canvasGraph = computed(() => {
  if (!runtimeMode.value || !run.value) return graph.value;
  const g = clone(run.value.run.data.graph) as Graph;
  const stages = run.value.nodes.filter(
    (r) =>
      !r.data.member_of &&
      !r.data.delegated_by &&
      visibleStageRound(r) === visibleRunRound.value,
  );
  if (visibleRunRound.value > 1) {
    // Repair rounds run successive attempts. These arrows show execution order.
    g.nodes = stages.map(({ data }, index) => ({
      ...data.definition,
      id: data.stage_id,
      position: undefined,
      depends_on: index ? [stages[index - 1].data.stage_id] : [],
    }));
    return g;
  }
  const ids = new Set(g.nodes.map((n) => n.id));
  for (const r of stages) {
    const d = r.data;
    if (!d.member_of && !ids.has(d.stage_id)) {
      g.nodes.push({
        ...d.definition,
        depends_on: d.definition.depends_on || [],
      });
      ids.add(d.stage_id);
    }
  }
  return g;
});
const published = computed(() => Boolean(project.value?.data.current_version));
const editLocked = computed(() => projectActive.value || published.value);
// 按需调用架构的拓扑由平台固定，领航无需设计、用户无需改节点；
// 但仍保留「确认拓扑」入口，因为 start_run 需要 approved 签名。
const isOnDemand = computed(
  () => project.value?.data.orchestration === "on_demand",
);
const graphReadonly = computed(() =>
  Boolean(projectActive.value || runtimeMode.value || published.value || isOnDemand.value),
);
let events: EventSource | undefined,
  poll: any,
  refreshTimer: any,
  progressClock: ReturnType<typeof setInterval> | undefined,
  toastTimer: any;
const project = computed(() => detail.value?.project),
  node = computed(() =>
    selectedRuntimeNode(canvasGraph.value?.nodes ?? [], run.value?.nodes ?? [], selected.value),
  );
const projectQuery = ref("");
const projectStatusFilter = ref("all");
const projectStatusOptions = computed(() =>
  projectStatusOptionsOf(projects.value, run.value, statusNames),
);
const filteredProjects = computed(() =>
  filterProjects(projects.value, projectQuery.value, projectStatusFilter.value, run.value, statusNames),
);
const projectFilterActive = computed(
  () => !!projectQuery.value.trim() || projectStatusFilter.value !== "all",
);
watch(projectStatusOptions, (options) => {
  if (!statusFilterStillAvailable(options, projectStatusFilter.value))
    projectStatusFilter.value = "all";
});
const active = computed(() =>
  ["queued", "running", "paused"].includes(run.value?.run.data.status),
);
const progressNow = ref(Date.now());
const retryCallIds = computed(() => callRetryIds(run.value?.calls || [], run.value?.activity_feed || []));
const runningModelCalls = computed(() => active.value
  ? [...liveCallProgress((run.value?.calls || []).filter(c => !c.data.node_id), progressNow.value, retryCallIds.value),
     ...[...progressByNode.value.values()].flat()] : []);
const progressByNode = computed(() => nodeLiveCalls(run.value?.calls || [], run.value?.nodes || [], progressNow.value, retryCallIds.value));
const topologyCallProgress = computed(() => {
  const progress = new Map(progressByNode.value);
  for (const member of run.value?.nodes || []) {
    const parent = member.data.member_of, children = progressByNode.value.get(member.id);
    if (parent && children?.length) progress.set(parent, [...(progress.get(parent) || []), ...children]);
  }
  return progress;
});
const inspectionRecord = computed(() => run.value?.calls.find(c => c.id === callView.value?.id));
const inspectionProgress = computed(() => inspectionRecord.value ? progressForCall(inspectionRecord.value) : undefined);
// The provider can mark a call complete just before the node parser records its response.
// One event-driven terminal refetch covers that race without restarting a timer.
const inspectionParsed = computed(() => (run.value?.timeline || []).some(e =>
  e.type === "node.session_message" && e.data?.kind === "response" && e.data.call_id === inspectionRecord.value?.id));
function progressForCall(call: RunDetail["calls"][number]) {
  const node = run.value?.nodes.find(n => n.id === call.data.node_id);
  const stale = node && call.data.status === "running" && call.data.node_attempt != null && call.data.node_attempt !== (node.data.attempt ?? 0);
  const qualified = stale ? { ...call, data: { ...call.data, status: "interrupted" } } : call;
  // Inactive calls derive elapsed time from their own start/end records, so
  // they must not subscribe to the one-second clock and re-render consumers.
  const live = qualified.data.status === "running" || qualified.data.status === "queued";
  return callProgress(qualified, live ? progressNow.value : 0, retryCallIds.value.has(call.id));
}
const deliveryWaiting = computed(() => !!run.value?.delivery?.required && !!run.value.delivery.code_accepted && !run.value.delivery.delivery_passed);
const canRunDelivery = computed(() => !!run.value?.delivery?.can_run && !projectActive.value);
const canRepairDelivery = computed(() => !!run.value?.run.data.candidate_version && !projectActive.value
  && ["delivery_pending", "waiting_provider", "needs_input", "failed", "limit_reached"].includes(run.value.run.data.status)
  && !!run.value.run.data.delivery_check && !run.value.run.data.delivery_check.passed);
const deliveryRepairToolBudget = computed(() => {
  const detail = run.value;
  const round = detail?.delivery?.blocked_by_repair_round;
  const node = detail?.nodes.find(item => item.data.stage_id === `fix_${round}`);
  const limit = detail?.run.data.budget?.max_node_steps ?? 10;
  return node ? { used: node.data.tool_steps?.length ?? 0, limit } : undefined;
});
const continueSavedDeliveryDraft = ref(false);
const canPrepareDelivery = computed(() => !projectActive.value && (!published.value || canRunDelivery.value));
const deliveryDraft = ref<Pick<ProjectDraft, "delivery_entry" | "delivery_outputs" | "execution_config">>({});
const deliveryDraftValid = ref(true);
const deliveryPlanJob = ref("");
const deliveryPlanPending = ref(false);
const deliveryPlanError = ref("");
const deliveryPlanSummary = ref("");
const showDeliveryFields = ref(false);
let deliveryPlanAction: { id: string; configuration: string } | undefined;
let deliveryPlanGeneration = 0;
const projectAssistant = ref<InstanceType<typeof AssistantPanel>>();
const projectActive = computed(
  () =>
    active.value ||
    detail.value?.runs.some(
      (r) =>
        r.id !== run.value?.run.id &&
        ["queued", "running", "paused"].includes(r.data.status),
    ),
);
const canArchiveRun = computed(
  () =>
    !!run.value &&
    !active.value &&
    run.value.run.data.status !== "passed" &&
    !detail.value?.versions.some(
      (v) =>
        v.parent_id === run.value?.run.id ||
        v.data.run_id === run.value?.run.id,
    ),
);
const stageRun = computed(() =>
  run.value?.nodes.filter((n) => n.data.stage_id === selected.value).at(-1),
);
const deliveryCheck = computed<DeliveryCheck | undefined>(() => run.value?.run.data.delivery_check);
const finalWord = computed(() => detail.value?.versions.find(v =>
  v.data.delivery_snapshot_id && v.data.delivery_snapshot_id === project.value?.data.current_delivery_id
)?.data.word_output);
const deliveryEvidenceScope = computed(() => {
  const checked = deliveryCheck.value?.code_version;
  const current = run.value?.run.data.candidate_version;
  return !checked || !current ? "unknown" : checked === current ? "current" : "historical";
});
const deliveryBlockedByEnvironment = computed(() =>
  deliveryEvidenceScope.value === "current" && deliveryCheck.value?.blocking === "environment",
);
const projectRequest = latestRequest();
const runRequest = latestRequest();
const contextRequest = latestRequest();
const navigationRequest = latestRequest();
const navigating = ref(false);
const briefOwner = ref("");
let briefBase: ProjectDetail["project"] | undefined;
const nodeMembers = computed(
  () =>
    run.value?.nodes.filter((n) => n.data.member_of === stageRun.value?.id) ||
    [],
);
const nodeCalls = computed(() => {
  const ids = new Set([
    stageRun.value?.id,
    ...nodeMembers.value.map((n) => n.id),
  ]);
  return run.value?.calls.filter((c) => ids.has(c.data.node_id)) || [];
});
const nodeActivity = computed(() =>
  nodeActivityEntries(
    run.value?.activity_feed || [],
    [stageRun.value?.id, ...nodeMembers.value.map((n) => n.id)].filter(
      Boolean,
    ) as string[],
  ),
);
const activityList = ref<HTMLElement | null>(null);
const activityAtBottom = ref(true);
function trackActivityScroll() {
  const element = activityList.value;
  if (!element) return;
  activityAtBottom.value =
    element.scrollHeight - element.scrollTop - element.clientHeight < 80;
}
function scrollActivityToEnd() {
  const element = activityList.value;
  if (!element) return;
  element.scrollTop = element.scrollHeight;
  activityAtBottom.value = true;
}
watch(
  () => nodeActivity.value.at(-1)?.seq,
  async () => {
    await nextTick();
    if (activityAtBottom.value && activityList.value)
      activityList.value.scrollTop = activityList.value.scrollHeight;
  },
);
watch(
  () => stageRun.value?.id,
  async () => {
    activityAtBottom.value = true;
    await nextTick();
    scrollActivityToEnd();
  },
);
const completed = computed(
  () =>
    run.value?.nodes.filter(
      (n) => !n.data.member_of && n.data.status === "completed",
    ).length || 0,
);
const agentCount = computed(
  () => new Set(graph.value?.nodes.map((n) => n.agent_id)).size + 1,
);
type TodoItem = { content: string; status: "pending" | "in_progress" | "completed" };
type TodoGroup = {
  id: string;
  owner: string;
  items: TodoItem[];
  total: number;
  done: number;
  percent: number;
  chief: boolean;
  root: boolean;
};
const todoGroups = computed<TodoGroup[]>(() =>
  (run.value?.nodes || [])
    .map((node) => {
      const raw = node.data?.todos;
      if (!Array.isArray(raw)) return null;
      const items = raw.filter(
        (item: any) =>
          item &&
          typeof item.content === "string" &&
          ["pending", "in_progress", "completed"].includes(item.status),
      ) as TodoItem[];
      if (!items.length) return null;
      const total = items.length;
      const done = items.filter((item) => item.status === "completed").length;
      const definition = node.data.definition || {};
      return {
        id: node.id,
        owner:
          definition.title ||
          node.data.stage_id ||
          definition.agent_id ||
          node.id,
        items,
        total,
        done,
        percent: Math.round((done / total) * 100),
        chief:
          definition.id === "chief" || definition.agent_id === "chief",
        root:
          !node.data.delegated_by &&
          !node.data.member_of &&
          !(definition.depends_on || []).length,
      };
    })
    .filter((group): group is TodoGroup => Boolean(group)),
);
const mainTodoGroup = computed(
  () =>
    todoGroups.value.find((group) => group.chief) ||
    todoGroups.value.find((group) => group.root) ||
    (todoGroups.value.length === 1 ? todoGroups.value[0] : null),
);
const otherTodoGroups = computed(() =>
  todoGroups.value.filter((group) => group !== mainTodoGroup.value),
);
const stageTodos = computed<TodoItem[]>(() => {
  const raw = stageRun.value?.data?.todos;
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (item: any) =>
      item &&
      typeof item.content === "string" &&
      ["pending", "in_progress", "completed"].includes(item.status),
  ) as TodoItem[];
});
const stageTodoDone = computed(
  () => stageTodos.value.filter((item) => item.status === "completed").length,
);
const currentStatus = computed(
  () => run.value?.run.data.status || project.value?.data.status || "draft",
);
const unknownModelCalls = computed(() => {
  const detail = run.value;
  if (!detail) return [];
  const waiting = new Map(detail.nodes
    .filter((node) => node.data.status === "waiting_provider")
    .map((node) => [node.id, node.data.attempt] as const));
  return detail.calls.filter((call) =>
    call.data.error_category === "provider_outcome_unknown" &&
    waiting.has(call.data.node_id) &&
    waiting.get(call.data.node_id) === call.data.node_attempt
  );
});
const runModelDraft = ref({ provider_id: "", model: "", reasoning_effort: "", allow_fallback: false, context_input_tokens: null as number | null, output_tokens: null as number | null });
const runModelBinding = computed(() => run.value?.run.data.runtime_model_override ?? run.value?.run.data);
function providerName(id: string) {
  return boot.value?.providers?.find((item: RecordData) => item.id === id)?.data.name || id;
}
const evidence = computed(() => run.value?.evidence);
const runOutputs = computed(() => {
  const selected = run.value;
  if (!selected) return [];
  return collectRunOutputs(
    selected.nodes ?? [],
    selected.artifacts ?? [],
    selected.run.data.delivery_check?.outputs ?? [],
    currentStatus.value,
  );
});
const pendingDecisions = computed(() =>
  (run.value?.nodes ?? [])
    .filter((node) => node.data.status === "needs_input" && !node.data.member_of && node.data.decision_request)
    .map((node) => ({ nodeId: node.id, ...node.data.decision_request }) as {
      nodeId: string; id?: string; question: string; reason: string; requested_by: string; options: string[];
      sources?: { id: string; url: string; title: string; excerpt: string }[];
      permission?: { action: "public_search"; query: string };
    }),
);
const decisionReplies = ref<Record<string, string>>({});
const decisionFiles = ref<Record<string, ReplyAttachment[]>>({});
const legacyReplyFiles = ref<ReplyAttachment[]>([]);
const uploadingReply = ref(false);
const retryToolSteps = ref<string[]>([]);
const unknownTools = computed(() => (run.value?.nodes ?? []).flatMap((node) => {
  const step = node.data.interrupted_tool_step;
  return step?.id && (step.effects ?? step.operations)?.length ? [{ id: step.id as string, title: node.data.definition?.title ?? node.id, actions: (step.effects ?? step.operations).join("、") }] : [];
}));
const retryOnlyUnknownWaiters = computed(() => {
  if (currentStatus.value !== "needs_input" || !retryToolSteps.value.length) return false;
  const waiting = (run.value?.nodes ?? []).filter((node) => node.data.status === "needs_input" && !node.data.member_of);
  return waiting.length > 0 && waiting.every((node) =>
    !node.data.decision_request &&
    String(node.data.error ?? "").startsWith("需要用户确认：有副作用的工具结果仍未知") &&
    retryToolSteps.value.includes(node.data.interrupted_tool_step?.id),
  );
});
watch(() => run.value?.run.id, () => {
  instruction.value = "";
  retryNodesOnly.value = false;
  decisionReplies.value = {};
  decisionFiles.value = {};
  legacyReplyFiles.value = [];
  retryToolSteps.value = [];
});
const numberedDecisions = computed(() => pendingDecisions.value.filter((item) => item.id));
const awaitingInput = computed(() =>
  (currentStatus.value === "needs_input" && deliveryCheck.value?.blocking !== "experiment_budget") ||
  (currentStatus.value === "running" && numberedDecisions.value.length > 0),
);
const submittedReplies = computed(() => {
  const replies: Record<string, string | { answer: string; attachment_ids: string[] }> = {};
  for (const { id, permission } of numberedDecisions.value) {
    if (!id) continue;
    const answer = decisionReplies.value[id]?.trim() ?? "";
    const attachment_ids = permission ? [] : (decisionFiles.value[id] ?? []).map((file) => file.id);
    if (attachment_ids.length) replies[id] = { answer, attachment_ids };
    else if (answer) replies[id] = answer;
  }
  return replies;
});
const stageStatus = computed(() => nodeRunStatus(stageRun.value?.data));
watch(runningStages, (stages) => {
  const stage = stages.find(
    (item) => visibleStageRound(item) === visibleRunRound.value,
  );
  if (view.value === "graph" && runtimeMode.value && !selected.value && stage)
    selectNode(stage.data.stage_id);
});
watch(visibleRunRound, () => {
  if (runtimeMode.value && selected.value && !node.value) selected.value = "";
});
function tell(text: string) {
  notice.value = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (notice.value = ""), 6500);
}
async function task(name: string, fn: () => Promise<void>) {
  if (navigating.value) {
    tell("正在打开项目，请稍候");
    return;
  }
  if (busy.value) {
    tell("当前正在" + busy.value + "，请稍候");
    return;
  }
  busy.value = name;
  error.value = "";
  try {
    await fn();
  } catch (e: any) {
    error.value = e.message;
    tell(e.message);
  } finally {
    busy.value = "";
  }
}
async function bootstrap() {
  boot.value = await api("/bootstrap");
  setCsrf(boot.value.csrf);
  projects.value = await api("/projects");
}
async function refreshProviders() {
  const r = await api("/providers");
  boot.value.providers = r.providers;
  boot.value.default_provider = r.default;
}
async function checkPresentationEnvironment() {
  presentationChecking.value = true;
  try {
    presentationEnvironment.value = await api('/environment/presentation');
  } catch (e: any) {
    tell(e.message);
  } finally {
    presentationChecking.value = false;
  }
}
async function navigateProject(id: string) {
  if (busy.value) {
    tell("当前正在" + busy.value + "，请稍候");
    return;
  }
  const current = navigationRequest.begin();
  navigating.value = true;
  try {
    await choose(id);
  } catch (error: unknown) {
    if (current()) tell(error instanceof Error ? error.message : "项目打开失败");
  } finally {
    if (current()) navigating.value = false;
  }
}
const parentFileVersion = computed(() =>
  detail.value?.family?.revisions.find((revision) => revision.id === project.value?.data.parent_project_id),
);
async function choose(id: string) {
  if (
    (graphDirty.value || filesDirty.value) &&
    !confirm("有未保存的拓扑或文件修改，切换项目会丢失这些修改，继续？")
  )
    return;
  if (view.value === "settings") view.value = "overview";
  events?.close();
  clearTimeout(refreshTimer);
  const current = projectRequest.begin();
  runRequest.begin();
  contextRequest.begin();
  run.value = undefined;
  files.value = [];
  filesLoadedFor.value = "";
  filesFullFor.value = "";
  filesGeneration++;
  fileTotal.value = 0;
  workspaceFileTotal.value = 0;
  fileListTruncated.value = false;
  filesNextCursor.value = "";
  filesMoreLoading.value = false;
  runtimeMode.value = false;
  callView.value = undefined;
  selected.value = "";
  proposal.value = undefined;
  validation.value = undefined;
  openPath.value = "";
  planningJobId.value = readDraft("planning." + id) || "";
  const loaded = await api<ProjectDetail>("/projects/" + id);
  if (!current()) return;
  detail.value = loaded;
  loadBrief(loaded.project);
  const planJobs = (detail.value?.assistant_jobs || []).filter(
    (j) => j.data.task_kind === "plan",
  );
  const remembered = planJobs.find((j) => j.id === planningJobId.value);
  if (!remembered || !["queued", "running"].includes(remembered.data.status))
    planningJobId.value =
      (
        planJobs.find((j) => ["queued", "running"].includes(j.data.status)) ||
        planJobs.find((j) => j.data.status === "completed") ||
        planJobs[0]
      )?.id || "";
  graph.value = clone(detail.value!.graph.data.graph);
  graphDirty.value = false;
  if (detail.value!.runs.length)
    await chooseRun(detail.value!.runs[0].id);
  if (!current()) return;
  const cached = readDraft("graph." + id);
  if (cached?.version === detail.value!.graph.version && !active.value) {
    graph.value = cached.graph;
    graphDirty.value = true;
    tell(
      runtimeMode.value
        ? "本机拓扑草稿已保留，可切到设计拓扑查看。"
        : "已恢复本机拓扑草稿，尚未提交执行。",
    );
  }
  localStorage.setItem("mas.project", id);
}
function clone<T>(x: T): T {
  return JSON.parse(JSON.stringify(x));
}
async function reloadProject() {
  if (!project.value) return;
  const updated = await api<ProjectDetail>("/projects/" + project.value.id);
  detail.value = updated;
  graph.value = clone(updated.graph.data.graph);
  graphDirty.value = false;
  projects.value = await api("/projects");
}
let filesGeneration = 0;
let filesRequestId = "";
let filesRequestGeneration = -1;
let filesRequest: Promise<void> | undefined;
let workspaceRequest: Promise<void> | undefined;
let workspaceRequestId = "";
async function loadWorkspaceFiles() {
  const id = project.value?.id;
  if (!id || filesLoadedFor.value === id) return;
  if (workspaceRequestId === id && workspaceRequest) return workspaceRequest;
  const generation = filesGeneration;
  const request = (async () => {
    let workspaceTotal: number | undefined;
    const updated = await api<FileEntry[]>("/projects/" + id + "/files?scope=workspace", {}, (headers) => {
      const value = headers.get("X-MAS-Workspace-Total") || headers.get("X-MAS-Files-Total");
      if (value !== null && Number.isSafeInteger(Number(value))) workspaceTotal = Number(value);
    });
    if (filesGeneration === generation && project.value?.id === id && filesFullFor.value !== id) {
      files.value = updated;
      fileTotal.value = updated.length;
      workspaceFileTotal.value = workspaceTotal ?? updated.length;
      fileListTruncated.value = false;
      filesLoadedFor.value = id;
    }
  })();
  workspaceRequestId = id;
  workspaceRequest = request;
  try { await request; }
  finally { if (workspaceRequest === request) { workspaceRequest = undefined; workspaceRequestId = ""; } }
}
async function refreshFiles(force = true) {
  const id = project.value?.id;
  if (!id) return;
  if (!force && filesFullFor.value === id) return;
  if (filesRequestId === id && filesRequestGeneration === filesGeneration && filesRequest) return filesRequest;
  if (force) {
    filesGeneration++;
    filesNextCursor.value = "";
    fileListTruncated.value = false;
    filesMoreLoading.value = false;
  }
  const generation = filesGeneration;
  const request = (async () => {
    let total: number | undefined, workspaceTotal: number | undefined, nextCursor = "";
    const updated = await api<FileEntry[]>("/projects/" + id + "/files", {}, (headers) => {
      const value = headers.get("X-MAS-Files-Total");
      if (value !== null && Number.isSafeInteger(Number(value))) total = Number(value);
      const workspaceValue = headers.get("X-MAS-Workspace-Total");
      if (workspaceValue !== null && Number.isSafeInteger(Number(workspaceValue))) workspaceTotal = Number(workspaceValue);
      nextCursor = headers.get("X-MAS-Files-Next") || "";
    });
    if (filesGeneration === generation && project.value?.id === id) {
      files.value = updated;
      fileTotal.value = total ?? updated.length;
      workspaceFileTotal.value = workspaceTotal ?? updated.filter((entry) => entry.path.startsWith("workspace/")).length;
      filesNextCursor.value = nextCursor;
      fileListTruncated.value = Boolean(nextCursor);
      filesLoadedFor.value = id;
      filesFullFor.value = id;
    }
  })();
  filesRequestId = id;
  filesRequestGeneration = generation;
  filesRequest = request;
  try { await request; }
  finally {
    if (filesRequest === request) { filesRequest = undefined; filesRequestId = ""; }
  }
}
async function loadMoreFiles() {
  const id = project.value?.id;
  const cursor = filesNextCursor.value;
  if (!id || !cursor || filesMoreLoading.value) return;
  const generation = filesGeneration;
  filesMoreLoading.value = true;
  try {
    let nextCursor = "";
    let total: number | undefined, workspaceTotal: number | undefined;
    const page = await api<FileEntry[]>(
      "/projects/" + id + "/files?cursor=" + encodeURIComponent(cursor), {}, (headers) => {
        nextCursor = headers.get("X-MAS-Files-Next") || "";
        const value = headers.get("X-MAS-Files-Total");
        if (value !== null && Number.isSafeInteger(Number(value))) total = Number(value);
        const workspaceValue = headers.get("X-MAS-Workspace-Total");
        if (workspaceValue !== null && Number.isSafeInteger(Number(workspaceValue))) workspaceTotal = Number(workspaceValue);
      },
    );
    if (filesGeneration !== generation || project.value?.id !== id || filesNextCursor.value !== cursor) return;
    const known = new Set(files.value.map((entry) => entry.path));
    files.value = [...files.value, ...page.filter((entry) => !known.has(entry.path))];
    filesNextCursor.value = nextCursor;
    fileListTruncated.value = Boolean(nextCursor);
    fileTotal.value = total ?? files.value.length;
    if (workspaceTotal !== undefined) workspaceFileTotal.value = workspaceTotal;
  } catch (e: any) {
    if (filesGeneration !== generation || project.value?.id !== id) return;
    if (String(e.message).includes("游标") || String(e.message).includes("快照已过期")) {
      tell("文件列表已更新，正在重新载入首批文件。");
      await refreshFiles(true);
    } else tell(e.message);
  } finally {
    if (filesGeneration === generation && project.value?.id === id) filesMoreLoading.value = false;
  }
}
watch(() => [view.value, project.value?.id], () => {
  if (view.value === "files" && project.value?.id) {
    fileWorkspaceVisited.value = true;
    (async () => {
      try { await loadWorkspaceFiles(); }
      catch (e: any) { tell(e.message); }
      try { await refreshFiles(false); }
      catch (e: any) { tell(e.message); }
    })();
  }
});
async function chooseRun(id: string) {
  events?.close();
  clearTimeout(refreshTimer);
  const current = runRequest.begin();
  const projectId = project.value?.id;
  contextRequest.begin();
  callView.value = undefined;
  const loaded = await api<RunDetail>("/runs/" + id);
  if (!current() || !projectId || project.value?.id !== projectId || loaded.run.project_id !== projectId) return;
  run.value = loaded;
  selectedRunRound.value = undefined;
  selected.value = "";
  runtimeMode.value = true;
  events = new EventSource("/api/runs/" + id + "/events");
  const eventSource = events;
  let refreshScheduled = false;
  events.onmessage = () => {
    if (refreshScheduled) return;
    refreshScheduled = true;
    refreshTimer = setTimeout(() => {
      refreshScheduled = false;
      if (events === eventSource && run.value?.run.id === id) void refreshRun();
    }, 350);
  };
  events.onerror = () => {};
}
async function setRunArchived(id: string, archive: boolean) {
  const projectId = project.value?.id;
  if (!projectId) return;
  await task(archive ? "移除运行记录" : "恢复到运行列表", async () => {
    await post("/runs/" + id + "/archive", { archive, confirm: true });
    const updated = await api<ProjectDetail>("/projects/" + projectId);
    if (project.value?.id !== projectId) return;
    detail.value = updated;
    if (archive && run.value?.run.id === id) {
      const next = updated.runs[0]?.id;
      if (next) await chooseRun(next);
      else {
        events?.close();
        run.value = undefined;
        runtimeMode.value = false;
        selected.value = "";
      }
    } else if (!run.value) {
      await chooseRun(id);
    }
    projects.value = await api("/projects");
    if (archive) modal.value = "";
    tell(archive ? "运行已从列表移除" : "运行已恢复到列表");
  });
}
async function previewRunPurge(id: string) {
  await task("检查待删除运行", async () => {
    runPurgePreview.value = await api("/runs/" + id + "/purge-preview");
    modal.value = "purge-run";
  });
}
async function purgeArchivedRun() {
  const preview = runPurgePreview.value;
  const projectId = project.value?.id;
  if (!preview || !projectId) return;
  await task("永久删除运行", async () => {
    const result = await post("/runs/" + preview.id + "/purge", {
      confirm: true,
      path: preview.path,
    });
    runPurgePreview.value = undefined;
    if (project.value?.id !== projectId) return;
    modal.value = "archived-runs";
    detail.value = await api("/projects/" + projectId);
    await refreshFiles();
    tell(
      result.index_updated
        ? "已永久删除运行及本地文件"
        : "运行及文件已删除，报告总索引未能刷新",
    );
  });
}
async function refreshRun(syncProject = false) {
  if (!run.value) return;
  const id = run.value.run.id;
  const projectId = project.value?.id;
  try {
    const result = await api<RunDetail>("/runs/" + id);
    if (!sameOrNewer(run.value?.run, result.run) || !run.value || result.run.project_id !== project.value?.id)
      return;
    const changed = result.run.data.status !== run.value.run.data.status;
    const wasActive = active.value;
    run.value = result;
    if (!wasActive && active.value) runtimeMode.value = true;
    if ((changed || syncProject) && projectId) {
      await refreshFiles();
      const updated = await api<ProjectDetail>("/projects/" + projectId);
      if (project.value?.id !== projectId) return;
      detail.value = updated;
      projects.value = await api("/projects");
    }
  } catch (e: any) {
    error.value = e.message;
  }
}
function newProject() {
  creationExecutionValid.value = true;
  modal.value = "project";
  const cached = readDraft("new-project");
  creationDraft.value = cached || projectDraft(boot.value.default_provider);
  delete (creationDraft.value as any).on_demand_output;
}
async function create() {
  await task("创建项目", async () => {
    const p = await post("/projects", creationDraft.value);
    projects.value = await api("/projects");
    modal.value = "";
    clearDraft("new-project");
    await choose(p.id);
    view.value = "brief";
    tell("项目已创建。补充资料后，可让领航设计执行拓扑。");
  });
}
function loadBrief(target: ProjectDetail["project"], restore = true) {
  briefExecutionValid.value = true;
  briefOwner.value = target.id;
  briefBase = target;
  const cached = restore ? readDraft("brief." + target.id) : undefined;
  const scoped = cached?.projectId === target.id ? cached.value : undefined;
  const legacy = cached?.graph_id === target.data.graph_id && cached?.root === target.data.root ? cached : undefined;
  const matching = scoped ?? legacy;
  draft.value = matching?.version === target.version
    ? matching : { ...clone(target.data), version: target.version };
  delete (draft.value as any).on_demand_output;
  draft.value.delivery_mode ??= "auto";
  draft.value.auto_correct_added_tests ??= false;
}
function editBrief() {
  if (!project.value) return;
  if (briefOwner.value !== project.value.id || draft.value.version !== project.value.version)
    loadBrief(project.value);
  view.value = "brief";
}
async function saveBrief() {
  await task("保存需求", async () => {
    const target = project.value;
    if (!target || briefOwner.value !== target.id || draft.value.version !== target.version)
      throw Error("需求草稿与当前开发版本不一致，请重新打开需求页");
    await put("/projects/" + target.id, clone(draft.value));
    await reloadProject();
    if (project.value?.id === target.id) loadBrief(project.value, false);
    tell("需求已保存；执行前将重新确认拓扑版本。");
    clearDraft("brief." + target.id);
  });
}
function changeGraph(g: Graph) {
  if (
    !Array.isArray(g.nodes) ||
    g.nodes.some(
      (n) =>
        !n ||
        typeof n.id !== "string" ||
        !Array.isArray(n.depends_on) ||
        !Array.isArray(n.owned_files) ||
        typeof n.title !== "string" ||
        typeof n.role !== "string" ||
        typeof n.agent_id !== "string",
    )
  )
    throw Error(
      "每个节点需要字符串 id/title/role/agent_id，以及 depends_on、owned_files 数组",
    );
  graph.value = g;
  graphDirty.value = true;
  validation.value = undefined;
  if (
    project.value &&
    !writeDraft("graph." + project.value.id, {
      version: detail.value!.graph.version,
      graph: g,
    })
  )
    tell("本机草稿空间不足，请及时保存拓扑。");
}
function discardGraph() {
  if (!confirm("丢弃本机未保存的拓扑修改，恢复服务器版本？")) return;
  graph.value = clone(detail.value!.graph.data.graph);
  graphDirty.value = false;
  clearDraft("graph." + project.value!.id);
  selected.value = "";
}
function changeNode() {
  if (graph.value) changeGraph(clone(graph.value));
}
function addEdge(edge: { source: string; target: string }) {
  if (edge.source === edge.target) return;
  const g = clone(graph.value!);
  const n = g.nodes.find((n) => n.id === edge.target)!;
  if (!n.depends_on.includes(edge.source)) n.depends_on.push(edge.source);
  changeGraph(g);
}
function addNode() {
  const g = clone(graph.value!);
  const id = "stage_" + Date.now().toString().slice(-7);
  g.nodes.push({
    id,
    kind: "document",
    title: "专项设计",
    role: "说明本阶段的具体职责、输入和交付要求",
    agent_id: "specialist_" + id,
    depends_on: [],
    reason: "用户添加",
    mode: "single",
    owned_files: [],
  });
  changeGraph(g);
  selected.value = id;
  rightTab.value = "node";
}
function removeNode() {
  if (!node.value) return;
  const id = node.value.id;
  const g = clone(graph.value!);
  g.nodes = g.nodes.filter((n) => n.id !== id);
  g.nodes.forEach((n) => (n.depends_on = n.depends_on.filter((d) => d !== id)));
  changeGraph(g);
  selected.value = "";
}
function autoLayout() {
  const g = clone(graph.value!);
  g.nodes.forEach((n) => delete n.position);
  changeGraph(g);
}
async function saveGraph(sourceSignature?: string) {
  const saved = await put("/projects/" + project.value!.id + "/graph", {
    graph: graph.value,
    version: detail.value!.graph.version,
    source_signature: sourceSignature,
  });
  detail.value!.graph = saved;
  graphDirty.value = false;
  clearDraft("graph." + project.value!.id);
}
async function checkGraph() {
  await task("校验拓扑", async () => {
    validation.value = await post(
      "/projects/" + project.value!.id + "/graph/validate",
      { graph: graph.value },
    );
    tell(
      validation.value.valid
        ? "依赖、阶段和文件归属校验通过"
        : "拓扑有待修正的约束",
    );
  });
}
async function approve() {
  await task("确认拓扑", async () => {
    if (graphDirty.value) await saveGraph();
    detail.value!.graph = await post(
      "/projects/" + project.value!.id + "/graph/approve",
      { version: detail.value!.graph.version },
    );
    await reloadProject();
    tell("执行版本已确认，后续需求、资料或职责变化将要求重新确认。");
  });
}
const proposalFeedback = ref("");

async function adjustProposalWithFeedback() {
  const text = proposalFeedback.value.trim();
  if (!text) return;
  await plan("design", false, text);
}

async function plan(action: string, repair = false, feedback = "") {
  await task(
    action === "design" ? "领航正在规划" : "领航正在审查",
    async () => {
      if (repair && proposal.value && project.value?.data.profile !== "patch") {
        const checked = await post(
          "/proposals/" + proposal.value.id + "/revalidate",
        );
        proposal.value = checked;
        if (checked.data.check?.valid) {
          showProposal(checked);
          tell(
            "原方案已通过当前规则校验，没有调用模型，也没有改写拓扑。请检查后应用。",
          );
          return;
        }
      }
      if (graphDirty.value) await saveGraph();
      const job = await post("/assistant/jobs", {
        kind: "plan",
        project_id: project.value!.id,
        payload: {
          repair,
          action,
          graph: (repair || feedback)
            ? proposal.value?.data.value.graph ||
              proposal.value?.data.value.suggested_graph ||
              graph.value
            : graph.value,
          ...(feedback ? { feedback, proposal_id: proposal.value?.id } : {}),
          question: repair
            ? "请修复此候选方案的结构问题，保持任务要求。校验错误：" +
              (proposal.value?.data.check?.errors || []).join("；")
            : "",
        },
      });
      planningJobId.value = job.id;
      writeDraft("planning." + project.value!.id, job.id);
      modal.value = "planning";
      while (true) {
        const status = await api("/assistant/jobs/" + job.id);
        if (status.data.status === "completed") {
          if (feedback === proposalFeedback.value.trim()) proposalFeedback.value = "";
          showProposal(status.data.result.proposal);
          break;
        }
        if (!["queued", "running"].includes(status.data.status))
          throw Error(status.data.error || status.data.phase || "规划未完成");
        await new Promise((resolve) => setTimeout(resolve, 1200));
      }
    },
  );
}
function showProposal(p: any) {
  proposal.value = p;
  modal.value = "proposal";
  view.value = "graph";
}
async function recentPlan() {
  const data = await api("/assistant/jobs/" + planningJobId.value);
  if (data.data.result?.proposal) showProposal(data.data.result.proposal);
  else modal.value = "planning";
}
async function assistantApplied(result: any) {
  projects.value = await api("/projects");
  if (result.project_id) {
    if (project.value?.id === result.project_id) {
      const d = await api<ProjectDetail>("/projects/" + result.project_id);
      if (sameOrNewer(project.value, d.project)) {
        detail.value = d;
        if (!graphDirty.value) graph.value = clone(d.graph.data.graph);
        await refreshFiles();
      }
    } else await choose(result.project_id);
  }
  if (result.run_id) {
    await chooseRun(result.run_id);
    view.value = "graph";
  }
  if (result.job_id) {
    planningJobId.value = result.job_id;
    writeDraft("planning." + result.project_id, result.job_id);
  }
  if (result.created && modal.value === "assistant") {
    newCreationConversation();
    modal.value = "";
    view.value = "overview";
  }
}
function sameProjectGroup(p: any) {
  return (
    p.id === project.value?.id ||
    p.data.family_id === project.value?.data.family_id ||
    (p.revisions || []).some((r: any) => r.id === project.value?.id)
  );
}
async function removeProject() {
  if (!project.value) return;
  const name = detail.value?.family?.name || project.value.data.name;
  if (
    !confirm(
      "将项目“" +
        name +
        "”及其全部开发版本移入回收站？本机文件与历史报告保留，可恢复。",
    )
  )
    return;
  await task("删除项目", async () => {
    await api("/projects/" + project.value!.id, {
      method: "DELETE",
      body: JSON.stringify({ confirm: true }),
    });
    graphDirty.value = false;
    filesDirty.value = false;
    events?.close();
    detail.value = undefined;
    run.value = undefined;
    projects.value = await api("/projects");
    if (projects.value.length) await choose(projects.value[0].id);
    else view.value = "overview";
    tell("项目已移入回收站，本机文件保留");
  });
}
async function openTrash() {
  trash.value = await api("/projects/trash");
  modal.value = "trash";
}
async function restoreProject(id: string) {
  await post("/projects/" + id + "/restore");
  projects.value = await api("/projects");
  trash.value = await api("/projects/trash");
  tell("项目已恢复");
}
const navigatorResume = ref<NavigatorRecoveryCard>();
const navigatorReanalysis = ref<NavigatorReanalysisPreview>();
const navigatorReanalysisProject = ref("");
const newRunSource = ref<NavigatorRecoveryCard>();
const newRunTask = ref("");
const newRunNote = ref("");
const newRunMaxCalls = ref(60);
const newRunMaxTokens = ref(300000);
const newRunDocuments = computed(() => detail.value?.documents || []);
const newRunValid = computed(() =>
  newRunTask.value.trim().length >= 5 &&
  Number.isInteger(newRunMaxCalls.value) && newRunMaxCalls.value >= 1 && newRunMaxCalls.value <= 10000 &&
  Number.isInteger(newRunMaxTokens.value) && newRunMaxTokens.value >= 5000 && newRunMaxTokens.value <= 50000000,
);
async function confirmNewRun() {
  if (!newRunSource.value || !newRunValid.value || busy.value) return;
  await task("准备新运行", async () => {
    const source = newRunSource.value!;
    const p = await post("/projects/" + source.project_id + "/revise", {
      feedback: newRunNote.value.trim() || "从原任务准备新运行",
      keep_task: true,
      patch: {
        task: newRunTask.value.trim(),
        budget: {
          max_calls: newRunMaxCalls.value,
          max_tokens: newRunMaxTokens.value,
        },
      },
    });
    modal.value = "";
    projects.value = await api("/projects");
    await choose(p.id);
    editBrief();
    tell("已准备新运行草稿；请核对任务与有限预算后再确认启动，平台不会自动执行。");
  });
}
const autoReanalysisByVersion = reactive(new Map<string, AutoReanalysisState>());
const selectedReanalysisSource = computed(() => {
  const current = run.value?.run;
  const projectId = project.value?.id;
  if (!current || !projectId || current.project_id !== projectId || current.data.archived_at ||
      !reanalysisEligibleStates.has(current.data.status) || !Number.isSafeInteger(current.version)) return undefined;
  return { project_id: projectId, run_id: current.id, version: current.version,
    key: makeReanalysisKey(projectId, current.id, current.version) };
});
const autoReanalysis = computed<AutoReanalysisState | undefined>(() => {
  const source = selectedReanalysisSource.value;
  return source ? (autoReanalysisByVersion.get(source.key) || { status: "loading" }) : undefined;
});
watch(selectedReanalysisSource, (source) => {
  if (!source || autoReanalysisByVersion.has(source.key)) return;
  autoReanalysisByVersion.set(source.key, { status: "loading" });
  void api<NavigatorReanalysisPreview>(navigatorReanalysisPath(source, source.version), { signal: AbortSignal.timeout(12000) })
    .then(preview => autoReanalysisByVersion.set(source.key,
      scopedReanalysis(preview, source.run_id, source.version)
        ? { status: "ready", preview } : { status: "unavailable" }))
    .catch(() => autoReanalysisByVersion.set(source.key, { status: "unavailable" }));
}, { immediate: true });
watch(modal, (next) => {
  if (next !== "resume") navigatorResume.value = undefined;
  if (next !== "navigator-reanalysis") navigatorReanalysis.value = undefined;
  if (next !== "new-run") newRunSource.value = undefined;
});
const currentReanalysis = computed(() =>
  navigatorReanalysisProject.value === project.value?.id &&
  scopedReanalysis(navigatorReanalysis.value, run.value?.run.id, run.value?.run.version)
    ? navigatorReanalysis.value : undefined);
function showNavigatorReanalysisDetail() {
  const state = autoReanalysis.value;
  const source = selectedReanalysisSource.value;
  if (!source || state?.status !== "ready" || modal.value ||
      !scopedReanalysis(state.preview, source.run_id, source.version)) return;
  navigatorReanalysisProject.value = source.project_id;
  navigatorReanalysis.value = state.preview;
  modal.value = "navigator-reanalysis";
}
async function prepareNavigatorReanalysisQuestion() {
  const preview = currentReanalysis.value;
  if (!preview || modal.value !== "navigator-reanalysis") return;
  rightTab.value = "assistant";
  await nextTick();
  if (currentReanalysis.value !== preview || modal.value !== "navigator-reanalysis") return;
  if (!projectAssistant.value?.prefillReanalysis(preview.prepared_instruction, preview.run_id)) {
    tell("\u9886\u822a\u5df2\u6709\u8349\u7a3f\u3001\u9644\u4ef6\u6216\u6b63\u5728\u5904\u7406\u6d88\u606f\uff0c\u8bf7\u5148\u5904\u7406\u518d\u586b\u5165\u3002");
    return;
  }
  modal.value = "";
  tell("\u95ee\u9898\u5df2\u586b\u5165\u9886\u822a\uff0c\u5c1a\u672a\u53d1\u9001\u3002");
}

async function openNavigatorRecovery(card: NavigatorRecoveryCard, option: NavigatorRecoveryOption) {
  if (!canOpenNavigatorRecovery(card, project.value?.id, run.value?.run.id, option) || busy.value || modal.value) return;
  if (option === "reanalysis_preview") {
    showNavigatorReanalysisDetail();
    return;
  }
  await task("\u6838\u5bf9\u5f53\u524d\u8fd0\u884c", async () => {
    const fresh = await api<NavigatorRecoveryCard>(navigatorRecoveryPath(card));
    if (project.value?.id !== card.project_id || run.value?.run.id !== card.run_id || modal.value) return;
    if (!canOpenNavigatorRecovery(fresh, card.project_id, card.run_id, option)) {
      tell(fresh?.blocker || "\u8fd0\u884c\u72b6\u6001\u5df2\u53d8\u5316\u3002");
      return;
    }
    if (option === "resume_preview") {
      instruction.value = "";
      retryNodesOnly.value = false;
      retryToolSteps.value = [];
      navigatorResume.value = fresh;
      modal.value = "resume";
    } else if (option === "budget_preview") {
      await refreshRun();
      if (project.value?.id === card.project_id && run.value?.run.id === card.run_id && !modal.value) openBudget();
    } else if (option === "revision_preview") {
      const budget = project.value?.data.budget || {};
      newRunSource.value = fresh;
      newRunTask.value = project.value?.data.task || "";
      newRunNote.value = "";
      const calls = budget.max_calls;
      const tokens = budget.max_tokens;
      newRunMaxCalls.value =
        typeof calls === "number" && Number.isInteger(calls) && calls > 0
          ? calls
          : 60;
      newRunMaxTokens.value =
        typeof tokens === "number" && Number.isInteger(tokens) && tokens > 0
          ? tokens
          : 300000;
      modal.value = "new-run";
    } else if (option === "task_review") {
      view.value = "brief";
    } else if (option === "versions_review") {
      const versions = await api<typeof developmentVersions.value>("/projects/" + encodeURIComponent(card.project_id) + "/development-versions");
      if (project.value?.id === card.project_id && run.value?.run.id === card.run_id && !modal.value) {
        developmentVersions.value = versions;
        modal.value = "development-versions";
      }
    }
  });
}
function openBudget() {
  const data = run.value!.run.data;
  const execution = (data.delivery_supplement ?? data.project_snapshot)?.execution_config;
  budgetDraft.value = runtimeBudgetDraft(data.budget, false, execution, data);
  modal.value = "budget";
}
function useProjectModelForRun() {
  const config = project.value?.data;
  if (!config) return;
  runModelDraft.value = {
    provider_id: config.provider_id || "",
    model: config.model || "",
    reasoning_effort: config.reasoning_effort || "",
    allow_fallback: false,
    context_input_tokens: null,
    output_tokens: null,
  };
}
function openRunModel() {
  const existing = run.value?.run.data.runtime_model_override;
  if (existing) runModelDraft.value = { output_tokens: null, ...existing };
  else useProjectModelForRun();
  modal.value = "run-model";
}
async function saveRunModel() {
  const runId = run.value?.run.id;
  if (!runId) return;
  await task("切换本次运行模型", async () => {
    await put(`/runs/${runId}/model`, runModelDraft.value);
    if (run.value?.run.id !== runId) return;
    modal.value = "";
    await refreshRun();
    tell("模型设置已保存，从下一次模型请求生效。");
  });
}
async function extendBudget() {
  await task("追加预算", async () => {
    await post("/runs/" + run.value!.run.id + "/budget", {
      ...budgetDraft.value,
      confirm: true,
    });
    modal.value = "";
    await refreshRun();
    tell("运行上限已追加，已用额度和已完成阶段保留");
  });
}
async function adopt() {
  await task("应用建议", async () => {
    if (proposalBlockReason.value) throw Error(proposalBlockReason.value);
    const p = proposal.value;
    const g = p.data.value.graph || p.data.value.suggested_graph;
    if (!g) return;
    if (!p.data.check?.valid)
      throw Error("建议拓扑尚未通过校验，请先修正问题。");
    changeGraph(clone(g));
    await saveGraph(p.data.source_signature);
    modal.value = "";
    view.value = "graph";
    tell("建议已保存为未确认版本，请检查职责后确认执行。");
  });
}
const proposalBlockReason = computed(() => {
  const p = proposal.value;
  if (!p) return "尚无拓扑方案";
  if (p.project_id !== project.value?.id)
    return "此方案属于其他开发版本，请先切换至对应版本";
  if (p.data.status === "applied") return "此方案已经应用";
  if (p.data.action === "advise" && !p.data.check) return "";
  if (p.data.status === "dismissed")
    return "此方案已放弃，可修复后生成新的方案";
  if (!p.data.check?.valid)
    return (
      "无法应用：" + (p.data.check?.errors || ["未通过结构校验"]).join("；")
    );
  if (active.value) return "当前正在运行，请结束运行后修改拓扑";
  if (published.value) return "当前交付版本已冻结，请在修改草稿中重新规划";
  if (isOnDemand.value) return "主模型按需调用使用平台固定拓扑，不可应用改写";
  return "";
});
async function start(developmentOnly = false) {
  await task("开始运行", async () => {
    const restart = Boolean(
      detail.value?.runs.some(
        (r) =>
          !["passed", "queued", "running", "paused"].includes(r.data.status),
      ),
    );
    if (
      restart &&
      !confirm(
        "从头重新运行会创建新运行，并重新执行全部阶段、累计新的调用费用。旧进度仍保留，可在执行记录中选择并恢复。确定从头重新开始？",
      )
    )
      return;
    if (filesDirty.value)
      throw Error("请先保存工作区中的文件修改，再确认执行版本");
    if (graphDirty.value) throw Error("请先保存并确认拓扑");
    if (
      project.value!.data.execution_mode === "sandbox" &&
      !boot.value.capabilities.docker?.available
    )
      throw Error(
        "本机尚无 Docker 隔离环境；请在项目设置中明确选择可信本地执行。",
      );
    const r = await post("/projects/" + project.value!.id + "/runs", {
      request_id: crypto.randomUUID(),
      confirm_restart: restart,
      development_only: developmentOnly,
    });
    await chooseRun(r.id);
    detail.value = await api("/projects/" + project.value!.id);
    projects.value = await api("/projects");
    view.value = "graph";
    tell("后台任务已启动，关闭页面不会终止运行。");
  });
}
function openDeliveryRepair() {
  if (awaitingInput.value && numberedDecisions.value.length) {
    modal.value = "resume";
    return;
  }
  instruction.value = run.value?.run.data.instruction || "根据当前实跑日志修复交付问题，保留已确认的验收要求。";
  continueSavedDeliveryDraft.value = !!run.value?.delivery?.blocked_by_repair_round;
  modal.value = "repair-delivery";
}
function openDeliveryRun() {
  const config = run.value?.delivery?.config;
  if (!config) return;
  deliveryDraft.value = {
    delivery_entry: config.delivery_entry || "",
    delivery_outputs: [...(config.delivery_outputs || [])],
    execution_config: config.execution_config ? JSON.parse(JSON.stringify(config.execution_config)) : null,
  };
  deliveryDraftValid.value = true;
  ++deliveryPlanGeneration;
  deliveryPlanAction = undefined;
  deliveryPlanJob.value = "";
  deliveryPlanPending.value = false;
  deliveryPlanError.value = "";
  deliveryPlanSummary.value = "";
  showDeliveryFields.value = !!config.delivery_entry && !!config.delivery_outputs?.length;
  modal.value = "run-delivery";
  if (!showDeliveryFields.value) void prepareDeliveryPlan();
}
async function prepareDeliveryPlan(regenerate = false) {
  const record = run.value?.run;
  if (!record || deliveryPlanPending.value) return;
  const generation = ++deliveryPlanGeneration;
  deliveryPlanJob.value = "";
  deliveryPlanPending.value = true;
  deliveryPlanError.value = "";
  deliveryPlanSummary.value = "";
  try {
    const job = await post<{ id: string }>(`/runs/${record.id}/delivery-plan`, {
      candidate_version: record.data.candidate_version,
      regenerate,
    });
    if (generation === deliveryPlanGeneration && modal.value === "run-delivery" && run.value?.run.id === record.id)
      deliveryPlanJob.value = job.id;
  } catch (error: unknown) {
    if (generation === deliveryPlanGeneration)
      deliveryPlanFailed(error instanceof Error ? error.message : String(error));
  }
}
function deliveryPlanFailed(message: string) {
  deliveryPlanError.value = message;
  deliveryPlanJob.value = "";
  deliveryPlanPending.value = false;
}
async function completeDeliveryPlan(result: { message?: RecordData; actions?: RecordData[] }) {
  const record = run.value?.run;
  if (!record || modal.value !== "run-delivery") return;
  const generation = deliveryPlanGeneration;
  const action = result.actions?.find(item => item.data.kind === "run_delivery" && item.data.args?.run_id === record.id && item.data.args?.candidate_version === record.data.candidate_version);
  deliveryPlanSummary.value = result.message?.data.content || "";
  if (!action) {
    deliveryPlanFailed("领航未找到可提交的完整实跑方案。请查看源码核对结果。");
    return;
  }
  try {
    const preview = await api<{ error?: string; configuration?: typeof deliveryDraft.value }>(`/assistant/actions/${action.id}/preview`);
    if (generation !== deliveryPlanGeneration || modal.value !== "run-delivery" || run.value?.run.id !== record.id) return;
    if (preview.error || !preview.configuration) {
      deliveryPlanFailed(preview.error || "平台未能核对实跑配置。");
      return;
    }
    const config = preview.configuration;
    deliveryDraft.value = {
      delivery_entry: config.delivery_entry,
      delivery_outputs: config.delivery_outputs,
      execution_config: config.execution_config,
    };
    deliveryPlanAction = { id: action.id, configuration: JSON.stringify(deliveryDraft.value) };
    deliveryDraftValid.value = true;
    showDeliveryFields.value = true;
    deliveryPlanJob.value = "";
    deliveryPlanPending.value = false;
  } catch (error: unknown) {
    if (generation === deliveryPlanGeneration)
      deliveryPlanFailed(error instanceof Error ? error.message : String(error));
  }
}
async function reviewProjectConfiguration() {
  rightTab.value = "assistant";
  await nextTick();
  await projectAssistant.value?.reviewConfiguration();
}
async function openProjectDeliveryPlan() {
  if (!canPrepareDelivery.value) return;
  if (canRunDelivery.value) {
    openDeliveryRun();
    return;
  }
  rightTab.value = "assistant";
  await nextTick();
  await projectAssistant.value?.draftDeliveryConfiguration();
}
async function submitDeliveryRun() {
  const record = run.value?.run;
  if (!record) return;
  await task("提交冻结候选实跑", async () => {
    const proposal = deliveryPlanAction;
    if (proposal?.configuration === JSON.stringify(deliveryDraft.value)) {
      await post(`/assistant/actions/${proposal.id}/confirm`, { confirm: true });
    } else {
      const queued = await post<RecordData>(`/runs/${record.id}/run-delivery`, {
        ...deliveryDraft.value,
        confirm: true,
        candidate_version: record.data.candidate_version,
      });
      if (run.value?.run.id === record.id) run.value = { ...run.value, run: queued };
    }
    if (run.value?.run.id !== record.id) return;
    modal.value = "";
    await refreshRun(true);
    tell("实跑已排队，成果将归档到当前运行。");
  });
}
async function control(action: string) {
  if (action === "resume" && uploadingReply.value) return;
  await task("运行控制", async () => {
    const id = run.value!.run.id;
    const recovery = action === "resume" && navigatorResume.value;
    if (recovery) {
      if (recovery.run_id !== id || recovery.project_id !== project.value?.id) return;
      const fresh = await api<NavigatorRecoveryCard>(navigatorRecoveryPath(recovery));
      if (modal.value !== "resume" || run.value?.run.id !== id || project.value?.id !== recovery.project_id) return;
      if (!canOpenNavigatorRecovery(fresh, recovery.project_id, id, "resume_preview")) {
        modal.value = "";
        tell(fresh?.blocker || "\u8fd0\u884c\u72b6\u6001\u5df2\u53d8\u5316\u3002");
        return;
      }
    }
    const humanReply = action === "resume" && awaitingInput.value;
    const result = await post<RecordData>("/runs/" + id + "/control", {
      action,
      instruction: instruction.value,
      ...(action === "resume" && !humanReply && !active.value && retryNodesOnly.value
        ? { retry_nodes_only: true }
        : {}),
      node_id: stageRun.value?.id,
      ...(["correct_tests", "repair_delivery"].includes(action) ? { confirm: true } : {}),
      ...(action === "repair_delivery" ? { use_confirmed_fix_scope: continueSavedDeliveryDraft.value } : {}),
      ...(action === "resume" && numberedDecisions.value.length ? { answers: submittedReplies.value } : {}),
      ...(humanReply && !numberedDecisions.value.length && legacyReplyFiles.value.length
        ? { attachment_ids: legacyReplyFiles.value.map((file) => file.id) }
        : {}),
      ...(action === "resume" && retryToolSteps.value.length && !numberedDecisions.value.length ? { retry_unknown_tools: retryToolSteps.value } : {}),
    });
    if (run.value?.run.id !== id) return;
    modal.value = "";
    instruction.value = "";
    retryNodesOnly.value = false;
    decisionReplies.value = {};
    decisionFiles.value = {};
    legacyReplyFiles.value = [];
    retryToolSteps.value = [];
    if (["resume", "correct_tests", "repair_delivery"].includes(action)) {
      if (result.version >= run.value.run.version)
        run.value = { ...run.value, run: result };
      view.value = "graph";
      runtimeMode.value = true;
      selectedRunRound.value = undefined;
      selected.value = "";
      tell(action === "correct_tests" ? "测试纠正已提交，将复跑完整回归。" : humanReply ? "答复已提交，相关节点会继续处理。" : `已提交恢复 ${id.slice(0, 8)}，已完成的阶段会保留。`);
    }
    await refreshRun(["resume", "correct_tests", "repair_delivery"].includes(action));
    if (!["resume", "correct_tests", "repair_delivery"].includes(action))
      tell(action === "pause" ? "将在当前阶段结束后暂停" : "控制指令已提交");
  });
}
async function verifyCandidate() {
  const record = run.value?.run;
  if (!record) return;
  await task("提交冻结候选复验", async () => {
    const queued = await post<RecordData>(
      "/runs/" + record.id + "/verify-candidate",
      {
        confirm: true,
        candidate_version: record.data.candidate_version,
      },
    );
    if (run.value?.run.id !== record.id) return;
    run.value = { ...run.value, run: queued };
    view.value = "graph";
    runtimeMode.value = true;
    selectedRunRound.value = undefined;
    selected.value = "";
    modal.value = "";
    await refreshRun(true);
    tell("已提交冻结候选复验");
  });
}
function viewRunningStage(stageId: string) {
  view.value = "graph";
  runtimeMode.value = true;
  const stage = run.value?.nodes.find(
    (n) => n.data.stage_id === stageId,
  );
  selectedRunRound.value = stage ? visibleStageRound(stage) : undefined;
  selectNode(stageId);
}
async function revise() {
  await task("创建修改轮次", async () => {
    const p = await post("/projects/" + project.value!.id + "/revise", {
      feedback: feedback.value,
    });
    modal.value = "";
    projects.value = await api("/projects");
    await choose(p.id);
    editBrief();
    tell("已准备修改草稿；已有草稿会直接沿用，旧交付记录保留。");
  });
}
async function openDevelopmentVersions() {
  developmentVersions.value = await api(
    "/projects/" + project.value!.id + "/development-versions",
  );
  modal.value = "development-versions";
}
async function manageDevelopmentVersion(id: string, action: string) {
  const text =
    action === "archive"
      ? "将此开发版本移入版本回收站？代码、资料和运行记录保留，可恢复。"
      : action === "activate"
        ? "切回此交付版本作为项目基线？后续版本和文件保留，不会覆盖；之后的修改将以选定版本为起点。"
        : "恢复此开发版本？";
  if (!confirm(text)) return;
  await task("管理开发版本", async () => {
    const result = await post("/projects/" + id + "/development-version", {
      action,
      confirm: true,
    });
    projects.value = await api("/projects");
    if (
      action === "activate" ||
      (action === "archive" && project.value?.id === id)
    )
      await choose(result.project_id);
    else await reloadProject();
    developmentVersions.value = await api(
      "/projects/" + project.value!.id + "/development-versions",
    );
    tell(result.message);
  });
}
async function upload(e: Event) {
  const input = e.target as HTMLInputElement;
  if (!input.files) return;
  await task("导入资料", async () => {
    const failures: string[] = [];
    let imported = 0;
    for (const f of Array.from(input.files!)) {
      const data = new FormData();
      data.append("file", f);
      try {
        await api("/projects/" + project.value!.id + "/documents", {
          method: "POST",
          body: data,
        });
        imported++;
      } catch (e: any) {
        failures.push(f.name + "：" + e.message);
      }
    }
    await reloadProject();
    tell(
      failures.length
        ? `成功导入 ${imported} 份。导入失败：\n${failures.join("\n")}`
        : `已导入 ${imported} 份资料，原文件和正文已保留。`,
    );
  });
  input.value = "";
}
async function saveDocument() {
  await task("保存资料", async () => {
    await post(
      "/projects/" + project.value!.id + "/documents/text",
      documentForm.value,
    );
    modal.value = "";
    await reloadProject();
    tell("资料已保存为新版本。");
  });
}
function openDocument(d?: RecordData) {
  documentForm.value = d
    ? { name: d.data.name, text: d.data.text, expected_hash: d.data.hash }
    : { name: "团队规范.md", text: "" };
  documentVisual.value = "";
  documentPage.value = 1;
  documentPageCount.value = 0;
  documentTextMode.value = true;
  const sourceKind = d?.data.source_path?.toLowerCase().match(/\.(pdf|docx|pptx|png|jpe?g|webp)$/)?.[1];
  documentVisualKind.value = sourceKind ?? "";
  if (sourceKind && project.value) {
    const path = `/projects/${project.value.id}/documents/${d.id}/visual`;
    documentVisual.value = path;
    documentTextMode.value = false;
    api<{ pages: number }>(path).then((result) => {
      if (documentVisual.value === path) documentPageCount.value = result.pages;
    }).catch((error) => { if (documentVisual.value === path) tell(error.message); });
  }
  modal.value = "document";
}
const documentVisual = ref("");
const documentVisualKind = ref("");
const documentPageLabel = computed(() => documentVisualKind.value === "pptx" ? "幻灯片" : /^(png|jpe?g|webp)$/.test(documentVisualKind.value) ? "张" : "页");
const documentPage = ref(1);
const documentPageCount = ref(0);
const documentTextMode = ref(true);
const pdfTranscription = ref<{ key: string; markdown: string }>();
const pdfKey = computed(() => `${documentVisual.value}:${documentPage.value}`);
watch(pdfKey, async (key) => {
  if (!documentVisual.value) return;
  try {
    const result = await api<{ evidence: { markdown: string } | null }>(`${documentVisual.value}/evidence?page=${documentPage.value}`);
    if (key === pdfKey.value && result.evidence) pdfTranscription.value = { key, markdown: result.evidence.markdown };
  } catch { /* Original page remains available if the shared transcript cannot be loaded. */ }
});
const localDocumentQuestions = computed(() => Object.entries(run.value?.local_document_questions ?? {}));
async function readLocalDocument(nodeId: string) {
  const id = run.value?.run.id;
  if (!id) return;
  await task("让节点读取原页", async () => {
    await post(`/runs/${id}/nodes/${nodeId}/read-local-document`);
    if (run.value?.run.id === id) {
      modal.value = "";
      await refreshRun(true);
    }
    tell("节点将自行读取已导入的原页，已完成的阶段继续保留。");
  });
}
async function transcribeDocumentPage() {
  const key = pdfKey.value;
  await task("转写文档原页", async () => {
    const result = await post<{ markdown: string }>(`${documentVisual.value}/transcribe?page=${documentPage.value}`);
    if (key === pdfKey.value) pdfTranscription.value = { key, markdown: result.markdown };
  });
}
const experimentLog = ref<{ runId: string; id: string; text: string; offset: number; status: string }>();
const experimentJobs = computed(() => Object.values((run.value?.run.data.experiment_jobs ?? {}) as Record<string, { id: string; batch: string }>));
const experimentStatus: Record<string, string> = { prepared: "待启动", running: "在运行", completed: "通过", failed: "失败", cancelled: "已取消", unknown: "结果未知" };
async function readExperimentLog(id: string) {
  const runId = run.value?.run.id;
  if (!runId) return;
  await task("读取实验日志", async () => {
    const previous = experimentLog.value;
    const same = previous?.runId === runId && previous.id === id;
    const result = await api<{ text: string; next_offset: number; job: { status: string } }>(`/runs/${runId}/experiment-jobs/${id}/log?offset=${same ? previous.offset : 0}`);
    if (run.value?.run.id === runId) experimentLog.value = { runId, id, text: ((same ? previous.text : "") + result.text).slice(-24000), offset: result.next_offset, status: result.job.status };
  });
}
async function openRunOutput(output: { path: string }) {
  if (output.path.startsWith("workspace/") && project.value) {
    const id = project.value.id;
    const workspace = await api<FileEntry[]>(`/projects/${id}/files?scope=workspace`);
    files.value = [...workspace, ...files.value.filter((file) => !file.path.startsWith("workspace/"))];
    workspaceFileTotal.value = workspace.length;
    filesLoadedFor.value = id;
  }
  await openFile(output.path);
}
async function openFile(path: string) {
  openPath.value = "";
  view.value = "files";
  if (path.startsWith("workspace/")) await loadWorkspaceFiles();
  else await refreshFiles(false);
  await nextTick();
  openPath.value = path;
}
function openVersionDownload(projectId: string, versionId: string) {
  window.location.assign(`/api/projects/${projectId}/versions/${versionId}/download`);
}
async function showContext(id: string, part = contextPart.value) {
  const current = contextRequest.begin();
  if (part === "output") {
    const record = run.value?.calls.find(c => c.id === id);
    if (record && current()) {
      contextPart.value = part;
      callView.value = { ...record.data, id, total: record.data.characters || 0 };
    }
    return;
  }
  const response = await api("/calls/" + encodeURIComponent(id) + "?part=input&limit=40000");
  if (current()) {
    contextPart.value = part;
    callView.value = { ...response, id };
  }
}
async function moreContext() {
  const c = callView.value;
  if (!c || contextPart.value !== "input") return;
  const next = await api("/calls/" + encodeURIComponent(c.id)
    + "?part=input&offset=" + Array.from(c.content).length + "&limit=40000");
  if (callView.value === c && contextPart.value === "input") c.content += next.content;
}
async function browse(target: "source_directory" | "output_directory") {
  folderTarget.value = target;
  folderInput.value = creationDraft.value[target] || "";
  folder.value = await api(
    "/filesystem?path=" + encodeURIComponent(folderInput.value),
  );
  modal.value = modal.value === "project" ? "project-folder" : "folder";
}
async function listFolder(path: string) {
  folder.value = await api("/filesystem?path=" + encodeURIComponent(path));
  folderInput.value = folder.value.path;
}
function selectFolder() {
  creationDraft.value[folderTarget.value] = folder.value.path;
  modal.value = modal.value === "project-folder" ? "project" : "";
}
async function backup() {
  await task("备份", async () => tell((await post("/backup")).path));
}
function selectNode(id: string) {
  selected.value = id;
  rightTab.value = "node";
  callView.value = undefined;
}
function chatHtml(text: string) {
  return DOMPurify.sanitize(String(marked.parse(text || "")));
}
function chatLink(e: MouseEvent) {
  const a = (e.target as HTMLElement).closest("a");
  if (!a) return;
  const href = a.getAttribute("href") || "";
  if (/^[a-z]+:|^\/\//i.test(href)) return;
  e.preventDefault();
  const match = files.value.find(
    (f) => f.path === href.replace(/^\//, "") || f.path.endsWith("/" + href),
  );
  if (match) openFile(match.path);
  else tell("报告可从文档与代码工作区查看，助手给出的链接未匹配实际文件。");
}
onMounted(async () => {
  progressClock = setInterval(() => { progressNow.value = Date.now(); }, 1000);
  window.addEventListener("resize", measureViewport);
  window.addEventListener("beforeunload", warnUnsaved);
  await task("连接平台", async () => {
    await bootstrap();
    const id = localStorage.getItem("mas.project");
    if (projects.value.length)
      await choose(
        projects.value.some(
          (p: any) => p.id === id || p.revisions?.some((r: any) => r.id === id),
        )
          ? id!
          : projects.value[0].id,
      );
  });
  // Existing run-detail fallback; individual call views never poll.
  poll = setInterval(() => { if (active.value) void refreshRun(); }, 5000);
});
onBeforeUnmount(() => {
  window.removeEventListener("resize", measureViewport);
  window.removeEventListener("beforeunload", warnUnsaved);
  events?.close();
  clearInterval(poll);
  clearInterval(progressClock);
  clearTimeout(refreshTimer);
});
function warnUnsaved(e: BeforeUnloadEvent) {
  if (graphDirty.value || filesDirty.value) {
    e.preventDefault();
    e.returnValue = "";
  }
}
watch(project, (saved) => {
  if (!saved || saved.id !== briefOwner.value || briefBase?.id !== saved.id || saved.version <= briefBase.version) return;
  const updated = rebaseProjectDraft(draft.value, briefBase.data, saved.data, saved.version);
  briefBase = saved;
  draft.value = updated;
}, { flush: "sync" });
watch(
  draft,
  (value) => {
    if (briefOwner.value && view.value === "brief")
      writeDraft("brief." + briefOwner.value, { projectId: briefOwner.value, value });
  },
  { deep: true, flush: "sync" },
);
watch(creationDraft, (value) => writeDraft("new-project", value), { deep: true, flush: "sync" });
// 按需调用仅在按任务规划模式下有效，选择时自动切回 adaptive。
watch(() => draft.value.orchestration, (value) => {
  if (value === "on_demand") draft.value.profile = "adaptive";
  else {
    draft.value.require_delegation = false;
    draft.value.require_code_tests = false;
  }
});
watch(() => creationDraft.value.orchestration, (value) => {
  if (value === "on_demand") creationDraft.value.profile = "adaptive";
  else {
    creationDraft.value.require_delegation = false;
    creationDraft.value.require_code_tests = false;
  }
});
</script>

<template>
  <div
    class="studio-shell"
    :style="{
      '--sidebar-width': sidebarWidth + 'px',
      '--inspector-width': inspectorWidth + 'px',
    }"
  >
    <nav class="app-rail">
      <a class="brand-mark" href="#" aria-label="MAS Studio"
        ><Boxes :size="25" /></a
      ><button
        :class="{ active: view !== 'settings' }"
        @click="view = 'overview'"
        title="项目工作台"
      >
        <LayoutDashboard :size="21" /></button
      ><button
        :class="{ active: view === 'graph' }"
        @click="view = 'graph'"
        title="通信拓扑"
      >
        <GitBranch :size="21" /></button
      ><button
        :class="{ active: view === 'files' }"
        @click="view = 'files'"
        title="文档和代码"
      >
        <Files :size="21" />
      </button>
      <div class="rail-bottom">
        <button
          :class="{ active: view === 'settings' }"
          @click="view = 'settings'"
          title="设置"
        >
          <Settings2 :size="21" /></button
        ><span class="user-avatar">N</span>
      </div>
    </nav>
    <aside class="project-sidebar">
      <div class="workspace-brand">
        <strong>MAS Studio<span>LOCAL WORKSPACE</span></strong
        ><span class="version-tag">1.0</span>
      </div>
      <button class="new-project" @click="newProject">
        <Plus :size="16" />新建项目<span>↗</span>
      </button>
      <button class="quiet small dialogue-create" @click="modal = 'assistant'">
        <Sparkles :size="14" />和领航对话新建
      </button>
      <div class="sidebar-label">
        工作空间
        <span>{{
          projectFilterActive
            ? filteredProjects.length + " / " + projects.length
            : projects.length
        }}</span>
      </div>
      <div v-if="projects.length" class="project-filters">
        <input
          v-model="projectQuery"
          type="search"
          placeholder="按名称筛选项目"
          aria-label="按名称筛选项目"
        />
        <select v-model="projectStatusFilter" aria-label="按状态筛选项目">
          <option value="all">全部状态</option>
          <option v-for="option in projectStatusOptions" :key="option.value" :value="option.value">
            {{ option.label }}（{{ option.count }}）
          </option>
        </select>
      </div>
      <div class="project-list">
        <button
          v-for="p in filteredProjects"
          :key="p.id"
          class="project-link"
          :class="{ active: sameProjectGroup(p) }"
          @click="navigateProject(p.id)"
        >
          <span class="project-glyph"><Boxes :size="16" /></span
          ><span
            ><strong>{{ p.data.name }}</strong
            ><small
              >{{ p.data.executor?.toUpperCase() }} ·
              {{ statusNames[sidebarProjectStatus(p, run)] || sidebarProjectStatus(p, run) }}</small
            ></span
          ><ChevronRight v-if="sameProjectGroup(p)" :size="14" />
        </button>
        <p v-if="!projects.length" class="empty-small">
          从一个需求开始，建立你的第一个协作项目。
        </p>
        <p v-else-if="!filteredProjects.length" class="empty-small">
          没有匹配的项目。
          <button
            class="quiet small"
            type="button"
            @click="
              projectQuery = '';
              projectStatusFilter = 'all';
            "
          >
            清除筛选
          </button>
        </p>
      </div>
      <div class="sidebar-footer">
        <button class="quiet small" @click="openTrash">项目回收站</button>
        <span class="live-dot"></span>本地工作空间<small
          >文件与执行记录保存在你的电脑</small
        ><button class="quiet small" @click="view = 'settings'">
          管理模型连接 <ArrowUpRight :size="13" />
        </button>
      </div>
    </aside>
    <ResizeHandle
      v-model="sidebarWidth"
      :min="190"
      :max="460"
      label="调整项目栏宽度"
      storage-key="mas.sidebar.width"
    />
    <div class="main-shell">
      <header class="topbar">
        <div class="breadcrumb">
          工作空间 <ChevronRight :size="13" /><strong>{{
            view === "settings"
              ? "平台设置"
              : project?.data.name || "项目工作台"
          }}</strong>
          <select
            class="mobile-project-switch"
            aria-label="选择项目"
            :value="project?.id || ''"
            @change="navigateProject(($event.target as HTMLSelectElement).value)"
          >
            <option disabled value="">选择项目</option>
            <option v-for="p in projects" :value="p.id">
              {{ p.data.name }}
            </option>
          </select>
        </div>
        <div class="topbar-right">
          <button
            class="mobile-new-project icon-button"
            aria-label="新建项目"
            @click="newProject"
          >
            <Plus :size="17" />
          </button>
          <span v-if="busy" class="busy-label"
            ><span class="spinner"></span>{{ busy }}</span
          ><span class="local-badge"><span class="live-dot"></span>LOCAL</span>
        </div>
      </header>
      <div v-if="error" class="error-banner">
        {{ error
        }}<button @click="error = ''" aria-label="关闭">
          <X :size="16" />
        </button>
      </div>
      <template v-if="view === 'settings'"
        ><div class="settings-page">
          <ProviderSettings
            @notice="tell"
            @changed="refreshProviders"
          /><DatabaseSettings @notice="tell" /><SkillManager
            @changed="refreshSkills"
          />
          <section class="environment-card">
            <div>
              <span class="section-eyebrow">RUNTIME & RECOVERY</span>
              <h3>平台宿主机运行环境</h3>
              <p>Python：{{ boot.capabilities.python?.path }}</p>
              <div class="button-row">
                <span v-for="(cap, name) in boot.capabilities" class="tiny-tag"
                  >{{ name }} ·
                  {{ (cap as any).available ? "已发现" : "未检测到" }}</span
                >
              </div>
              <p class="field-hint">
                以下信息来自平台服务所在电脑，不代表浏览器所在电脑或容器内的环境。
                检测到程序位置不等于已验证运行可用；未检测到也可能是程序不在搜索路径中。
                可信本地模式直接执行生成项目；隔离模式需要配置容器环境。模型推理由所选
                API 提供。
              </p>
              <button type="button" class="quiet small" :disabled="presentationChecking" @click="checkPresentationEnvironment">
                {{ presentationChecking ? '正在检查…' : '检查演示文稿工具' }}
              </button>
              <div v-if="presentationEnvironment" class="field-hint">
                <p>平台后端 python-pptx：{{ presentationEnvironment.authoring.python_pptx_detected ? '已发现' : '未发现' }}；
                  LibreOffice：{{ presentationEnvironment.renderers.libreoffice.detected ? '已发现' : '未发现' }}；
                  PowerPoint：{{ presentationEnvironment.renderers.powerpoint.detected ? '已注册' : '未注册' }}。</p>
                <p>仅检测平台宿主机；软件存在不代表 PPTX 已制作或逐页渲染成功。缺少工具时应先选择复用或配置方案及安装目录，平台不会在这里自动安装。</p>
              </div>
            </div>
            <div class="button-row">
              <button @click="backup">备份元数据</button>
            </div>
          </section>
        </div></template
      >
      <template v-else-if="!project"
        ><main class="welcome-page">
          <span class="welcome-label"
            ><Sparkles :size="16" />从想法，到有据可查的交付</span
          >
          <h1>把需求交给<br /><span>一个会协作的团队。</span></h1>
          <p>
            领航
            规划角色与通信拓扑，团队留下需求、设计、评审与真实测试记录。你随时掌握过程。
          </p>
          <button class="primary" @click="newProject">
            <Plus :size="17" />创建第一个项目
          </button>
          <div class="welcome-cards">
            <article>
              <GitBranch />
              <h3>看得见的协作</h3>
              <p>手动编排或由领航建议，确认后按图执行。</p>
            </article>
            <article>
              <FileText />
              <h3>完整的工程过程</h3>
              <p>每一个阶段，都有文档、交接和报告。</p>
            </article>
            <article>
              <ShieldCheck />
              <h3>有证据的交付</h3>
              <p>真实执行测试，用快照绑定验收结果。</p>
            </article>
          </div>
        </main></template
      >
      <template v-else>
        <div
          ref="upperPanel"
          class="workspace-upper"
          :style="{
            height: upperPanelHeight ? upperDividerHeight + 'px' : undefined,
            maxHeight: upperPanelLimit + 'px',
          }"
        >
          <div class="project-top">
            <div>
              <div class="section-eyebrow">
                PROJECT WORKSPACE
                <span>/ {{ project.data.executor.toUpperCase() }}</span>
              </div>
              <h1>
                {{ project.data.name
                }}<span class="status-chip" :class="currentStatus">{{
                  statusNames[currentStatus] || currentStatus
                }}</span>
              </h1>
              <select
                v-if="detail?.family"
                class="revision-switch"
                aria-label="开发版本"
                :value="project.id"
                @change="navigateProject(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="r in detail.family.revisions" :value="r.id">
                  开发版本 v{{ r.number }} ·
                  {{ statusNames[r.status] || r.status }}
                </option>
              </select>
              <button class="quiet small" @click="openDevelopmentVersions">
                管理版本 / 回退
              </button>
            </div>
            <div class="button-row">
              <button
                :disabled="
                  (!project.data.current_version &&
                    !project.data.parent_project_id) ||
                  projectActive ||
                  !!busy
                "
                :title="
                  !project.data.current_version
                    ? '完成首个交付后可建立下一版本；当前请编辑需求'
                    : ''
                "
                @click="
                  feedback = '';
                  modal = 'revision';
                "
              >
                <MessageSquare :size="15" />{{
                  project.data.current_version
                    ? "下一开发版本"
                    : project.data.parent_project_id
                      ? "追加修改意见"
                      : "下一开发版本"
                }}</button
              ><button
                v-if="run && currentStatus !== 'passed'"
                @click="openBudget"
              >
                追加运行预算</button
              ><button
                v-if="run && currentStatus !== 'passed'"
                :disabled="!!busy || !run.can_switch_model"
                :title="run.can_switch_model ? '从下一次模型请求生效' : '当前运行状态不允许修改模型'"
                @click="openRunModel"
              >切换本次运行模型</button
              ><button
                class="quiet danger"
                :disabled="projectActive"
                @click="removeProject"
              >
                删除项目</button
              ><button
                v-if="!projectActive && !awaitingInput && !deliveryWaiting"
                :class="run && currentStatus !== 'passed' ? 'quiet' : 'primary'"
                :disabled="published || !!busy || !detail?.graph.data.approved || graphDirty || !!detail?.delivery_gap"
                :title="published ? '此项目版本已交付并冻结，请创建或切换到下一开发版本后运行' : detail?.delivery_gap || ''"
                @click="start()"
              >
                <Play :size="15" />{{
                  run && currentStatus !== "passed"
                    ? "从头重新运行"
                    : "开始运行"
                }}</button
              ><button
                v-if="detail?.delivery_gap && !projectActive && !awaitingInput && !deliveryWaiting"
                :disabled="!!busy || !detail?.graph.data.approved || graphDirty"
                @click="modal = 'development-only'"
              >先开发并验收代码</button>
              <button v-if="!projectActive && !published && !deliveryWaiting" :disabled="!!busy" @click="reviewProjectConfiguration">
                <Sparkles :size="15" />让领航检查配置
              </button>
              <template v-if="active"
                ><button
                  v-if="currentStatus === 'paused'"
                  class="primary"
                  @click="modal = 'resume'"
                >
                  <Play :size="15" />继续</button
                ><button v-else-if="!run?.run.data.delivery_supplement" @click="control('pause')">
                  <Pause :size="15" />暂停</button
                ><button class="danger quiet" @click="modal = 'cancel'">
                  <Square :size="14" />终止
                </button></template
              ><button v-if="awaitingInput && numberedDecisions.length" class="primary" :disabled="!!busy" @click="modal = 'resume'">
                <RefreshCw :size="15" />回答待确认事项
              </button><button v-else-if="canRepairDelivery" class="primary" :disabled="!!busy" @click="openDeliveryRepair">
                <RefreshCw :size="15" />继续修复交付
              </button><button
                v-else-if="run && !deliveryWaiting && ((!projectActive && currentStatus !== 'passed') || (currentStatus === 'running' && awaitingInput))"
                class="primary"
                @click="modal = 'resume'"
              >
                <RefreshCw :size="15" />{{
                  awaitingInput
                    ? "回答待确认事项"
                    : "恢复运行 " + run.run.id.slice(0, 8)
                }}
              </button>
            </div>
          </div>
          <p v-if="detail?.delivery_gap && !deliveryWaiting && !active" class="field-hint">{{ detail.delivery_gap }}</p>
          <div
            v-if="run || detail?.archived_runs?.length || detail?.runs?.length || detail?.runs_page?.has_more"
            class="selected-run-banner"
          >
            <label v-if="detail?.runs?.length"
              >当前查看的运行<select
                aria-label="选择运行记录"
                :value="run?.run.id || ''"
                @change="
                  (e: any) => task('切换运行', () => chooseRun(e.target.value))
                "
              >
                <option v-if="!run" value="" disabled>选择要查看的运行</option>
                <option v-for="r in detail!.runs" :key="r.id" :value="r.id">
                  {{ r.id.slice(0, 8) }} ·
                  {{ statusNames[r.data.status] || r.data.status }} ·
                  {{ timeLabel(r.telemetry?.started_at || r.created_at) }}
                </option>
              </select></label
            >
            <RunHistoryPager v-if="detail?.runs_page?.has_more && detail.runs_page.next_cursor"
              :key="project!.id" :project-id="project!.id" :cursor="detail.runs_page.next_cursor"
              @loaded="(value) => detail = mergeRunHistory(detail, value.projectId, value.page)" />
            <span v-if="run">已执行 {{ completed }} 个节点</span>
            <span v-if="runModelBinding?.provider_id" :title="run?.run.data.runtime_model_override ? '本次后续调用统一使用此配置' : '运行启动时的默认配置，节点可单独指定'">运行模型 · {{ providerName(runModelBinding.provider_id) }} / {{ runModelBinding.model }}</span>
            <div v-if="active" class="run-live-status" aria-live="polite">
              <span v-if="currentStatus === 'queued'"
                >已提交，等待后台调度</span
              >
              <span v-else-if="currentStatus === 'paused'"
                >已暂停，可继续执行</span
              >
              <template v-else-if="runningStages.length">
                <button
                  v-for="stage in runningStages"
                  :key="stage.id"
                  class="small quiet"
                  @click="viewRunningStage(stage.data.stage_id)"
                >
                  <Activity :size="14" />第 {{ visibleStageRound(stage) }} 轮 ·
                  {{ stage.data.definition.title }}
                </button>
              </template>
              <span v-else>执行中 · 正在调度下一阶段</span>
            </div>
            <button
              v-if="evidence?.overall"
              class="small"
              @click="openFile(evidence.overall!)"
            >
              <FileText :size="15" />查看运行总报告
            </button>
            <button v-if="evidence?.delivery_overview" class="small" @click="openFile(evidence.delivery_overview!)">
              项目交付总览
            </button>
            <a v-if="finalWord && project" :href="'/api/projects/' + project.id + '/delivery-file?path=' + encodeURIComponent(finalWord.artifact)">
              下载 v{{ project.data.revision_number }} 最终 Word · {{ finalWord.path }}
            </a>
            <button
              v-if="projectActive && !active && detail?.recommended_run_id"
              class="small"
              @click="
                task('查看活动运行', () =>
                  chooseRun(detail!.recommended_run_id!),
                )
              "
            >
              查看活动运行
            </button>
            <button
              v-if="canArchiveRun"
              class="quiet small"
              :disabled="!!busy"
              @click="modal = 'archive-run'"
            >
              <Trash2 :size="14" />移除当前运行
            </button>
            <button v-if="active && experimentJobs.length" class="small" @click="modal = 'run-diagnostics'">实验任务日志</button>
            <button
              v-if="detail?.archived_runs?.length"
              class="quiet small"
              @click="modal = 'archived-runs'"
            >
              已移除的运行（{{ detail.archived_runs.length }}）
            </button>
          </div>
          <section v-if="run && !active" class="run-outcome">
            <div class="run-outcome-heading">
              <strong>{{
                deliveryWaiting
                  ? "代码验收通过 · 实跑成果待交付"
                  : currentStatus === "passed"
                  ? "验收通过 · 已交付"
                  : (statusNames[currentStatus] || currentStatus) +
                    " · 尚未交付"
              }}</strong>
              <span
                v-if="evidence?.review"
                class="status-chip"
                :class="
                  evidence.review === 'pass' ? 'passed' : 'review_changes'
                "
              >
                {{ evidence.review === "pass" ? "评审通过" : "评审需修改" }}
              </span>
              <span
                v-if="evidence?.tests"
                class="status-chip"
                :class="evidence.tests.passed ? 'passed' : evidence.tests.infrastructure_failure ? '' : 'tests_failed'"
              >
                {{ evidence.tests.passed ? "测试通过" : evidence.tests.infrastructure_failure ? "测试未能执行（环境）" : "测试未通过" }}
              </span>
              <span v-if="deliveryCheck" class="status-chip" :class="deliveryEvidenceScope !== 'current' || deliveryBlockedByEnvironment ? '' : deliveryCheck.passed ? 'passed' : 'tests_failed'">
                {{ deliveryCheck.review_version ? 'Word 已独立审阅并归档' : deliveryEvidenceScope === 'historical' ? '历史候选实跑记录' : deliveryEvidenceScope === 'unknown' ? '实跑记录归属未知' : deliveryBlockedByEnvironment ? '成果实跑未能执行（环境）' : deliveryCheck.passed ? '成果实跑通过' : '成果实跑未通过' }}
              </span>
              <span v-if="run.delivery?.blocked_by_repair_round" class="status-chip">
                第 {{ run.delivery.blocked_by_repair_round }} 轮修复草稿待验收
              </span>
            </div>
            <div v-if="runOutputs.length" class="run-output-list">
              <strong>本次运行产物 <span>（{{ runOutputs.length }}）</span></strong>
              <div v-for="output in runOutputs" :key="output.path" class="run-output-item">
                <button v-if="output.available" class="quiet small" @click="openRunOutput(output)">
                  <FileText :size="14" />{{ output.title }}
                </button>
                <span v-else class="run-output-name"><FileText :size="14" />{{ output.title }}</span>
                <span class="run-output-type">{{ output.type }}</span>
              </div>
              <p class="field-hint">这里只列出本次运行实际记录的文件；候选代码未通过交付前不可作为当前项目文件打开。</p>
            </div>
            <div class="button-row">
              <button v-if="canRunDelivery && run.delivery?.required" class="primary small" :disabled="!!busy" @click="openDeliveryRun">补跑交付成果</button>
              <button
                v-if="
                  run.has_acceptance_entry &&
                  currentStatus !== 'passed' &&
                  !projectActive
                "
                class="small"
                :disabled="!!busy"
                @click="modal = 'verify-candidate'"
              >
                复验冻结候选
              </button>
              <button class="small" @click="modal = 'run-diagnostics'">
                查看运行诊断
              </button>
            </div>
          </section>
        </div>
        <ResizeHandle
          horizontal
          :model-value="upperDividerHeight"
          :min="88"
          :max="upperPanelLimit"
          label="调整上下工作区高度"
          storage-key="mas.workspace.upper-height"
          @update:model-value="upperPanelHeight = $event"
        />
        <div class="workspace-tabs">
          <button
            v-for="tab in [
              { id: 'overview', label: '项目概览' },
              { id: 'brief', label: '需求与资料' },
              { id: 'graph', label: '协作拓扑' },
              { id: 'files', label: '文档与代码' },
              { id: 'knowledge', label: '项目知识' },
            ]"
            :class="{ active: view === tab.id }"
            @click="tab.id === 'brief' ? editBrief() : (view = tab.id)"
          >
            {{ tab.label
            }}<span v-if="tab.id === 'files'" title="当前项目工作区中的文件总数（不含运行归档产物）">{{ filesLoadedFor === project?.id ? countWorkspaceFiles(files, workspaceFileTotal) : '…' }}</span></button
          ><a
            :href="'/api/projects/' + project.id + '/export'"
            class="export-link"
            ><Download :size="14" />导出项目</a
          >
        </div>
        <div class="workspace-body">
          <main class="workspace-content">
            <section v-if="view === 'overview'" class="overview-page">
              <div class="overview-hero">
                <div>
                  <span class="section-eyebrow">YOUR TEAM, IN SYNC</span>
                  <h2>每一步协作，都有迹可循。</h2>
                  <p>
                    {{
                      run
                        ? run.run.data.message
                        : "先整理需求与团队规范，再确认适合这个任务的协作拓扑。"
                    }}
                  </p>
                  <div class="button-row">
                    <button class="dark-button" @click="view = 'graph'">
                      查看协作拓扑 <ArrowUpRight :size="15" /></button
                    ><button
                      v-if="run?.run.data.report"
                      @click="openFile(run!.run.data.report)"
                    >
                      <FileText :size="15" />查看运行报告
                    </button>
                  </div>
                </div>
                <div class="hero-orbit">
                  <span class="orbit-node n1"><FileText /></span
                  ><span class="orbit-node n2"><ShieldCheck /></span
                  ><span class="orbit-center">航</span
                  ><span class="orbit-node n3"><GitBranch /></span>
                </div>
              </div>
              <div class="stats-grid">
                <article>
                  <span>规划阶段</span
                  ><strong
                    >{{ graph?.nodes.length || 0
                    }}<small> 个节点</small></strong
                  >
                  <p>{{ agentCount }} 个角色（含领航）</p>
                </article>
                <article>
                  <span>阶段已完成</span
                  ><strong
                    >{{ completed
                    }}<small>
                      /
                      {{
                        run?.nodes.filter((n) => !n.data.member_of).length ||
                        graph?.nodes.length
                      }}</small
                    ></strong
                  >
                  <p>{{ run ? "基于实际执行记录" : "等待开始执行" }}</p>
                </article>
                <article>
                  <span>模型调用</span
                  ><strong
                    >{{ run?.run.data.calls_reserved || 0
                    }}<small>
                      /
                      {{
                        (run
                          ? run.run.data.budget.max_calls
                          : project.data.budget.max_calls) ?? "不限"
                      }}</small
                    ></strong
                  >
                  <p>
                    预算占用（含预留）
                    {{ (run?.run.data.tokens_charged || 0).toLocaleString() }}
                  </p>
                </article>
              </div>
              <section class="content-card run-todo-card" v-if="todoGroups.length">
                <div class="run-todo-heading">
                  <div>
                    <h3>任务待办</h3>
                    <p class="field-hint">
                      由智能体按任务自行规划并按实际进展勾选；仅用于展示进度，不作为验收依据。
                    </p>
                  </div>
                  <div v-if="mainTodoGroup" class="run-todo-progress">
                    <div class="run-todo-bar">
                      <i :style="{ width: mainTodoGroup.percent + '%' }"></i>
                    </div>
                    <strong>{{ mainTodoGroup.done }}/{{ mainTodoGroup.total }}</strong>
                  </div>
                </div>
                <div v-if="mainTodoGroup" class="run-todo-main">
                  <span class="run-todo-owner">{{ mainTodoGroup.owner }}</span>
                  <ol class="run-todo-list">
                    <li
                      v-for="item in mainTodoGroup.items"
                      :key="item.content"
                      :class="'todo-' + item.status"
                    >
                      <span class="todo-mark" aria-hidden="true"></span>
                      <span>{{ item.content }}</span>
                    </li>
                  </ol>
                </div>
                <div v-if="otherTodoGroups.length" class="run-todo-others">
                  <details v-for="group in otherTodoGroups" :key="group.id">
                    <summary>
                      <span>{{ group.owner }}</span>
                      <small>{{ group.done }}/{{ group.total }} 已完成</small>
                    </summary>
                    <ol class="run-todo-list">
                      <li
                        v-for="item in group.items"
                        :key="item.content"
                        :class="'todo-' + item.status"
                      >
                        <span class="todo-mark" aria-hidden="true"></span>
                        <span>{{ item.content }}</span>
                      </li>
                    </ol>
                  </details>
                </div>
              </section>
              <div class="overview-columns">
                <section
                  class="content-card delegation-timeline"
                  v-if="buildDelegationTimeline(run?.timeline || [], run?.nodes || []).length"
                >
                  <h3>动态智能体调用时间线</h3>
                  <p class="field-hint">
                    显示每次只读专家调用的开始与终态时间；相同批次标记可识别并行调用。时间按本机时区显示。
                  </p>
                  <ol>
                    <li
                      v-for="event in buildDelegationTimeline(run?.timeline || [], run?.nodes || [])"
                      :key="event.seq"
                      :class="'delegate-event-' + event.action"
                    >
                      <strong>{{ timeLabel(event.at) }} · {{ event.label }}</strong>
                      <span>{{ event.role }} <code>({{ event.agentId }})</code></span>
                      <small>专家节点 {{ event.expertId }} · 主节点
                        {{ (run?.nodes || []).find((n) => n.id === event.ownerId)?.data.definition?.title || event.ownerId }}
                      </small>
                      <small v-if="event.batchSize && event.batchSize > 1">
                        并行批次 {{ event.batchId?.slice(0, 6) }} · {{ event.batchIndex }}/{{ event.batchSize }}
                      </small>
                    </li>
                  </ol>
                </section>
                <section class="content-card" v-if="runningModelCalls.length" aria-label="Model call progress">
                  <h3>{{ "\u6a21\u578b\u56de\u5e94\u8fdb\u5ea6" }}</h3>
                  <div v-for="call in runningModelCalls" :key="call.id">
                    <strong>{{ call.model }}</strong><LiveCallPreview :progress="call" compact />
                  </div>
                </section>
                <section class="content-card" v-if="run?.timeline?.length">
                  <h3>执行时间线</h3>
                  <details
                    v-for="e in run.timeline
                      .filter(
                        (e) => ![
                          'test.output', 'call.delta',
                          'orchestration.delegate_started', 'orchestration.delegated',
                          'orchestration.delegate_failed', 'orchestration.delegate_cancelled',
                        ].includes(e.type),
                      )
                      .slice(-24)
                      .reverse()"
                    :key="e.seq"
                  >
                    <summary>
                      {{ timeLabel(e.at) }} ·
                      {{
                        e.data.message ||
                        (
                          {
                            "call.started": "发起模型请求",
                            "call.completed": "模型返回",
                            "call.failed": "模型调用失败",
                            "files.written": "写入文件",
                            "node.completed": "节点完成",
                          } as any
                        )[e.type] ||
                        e.type
                      }}
                    </summary>
                    <p v-if="e.node_id">
                      节点
                      {{
                        run.nodes.find((n) => n.id === e.node_id)?.data
                          .definition.title || e.node_id
                      }}
                    </p>
                    <button v-if="e.data.artifact" class="text-button" @click="openFile(e.data.artifact)">查看工具结果</button>
                    <ul v-if="e.type === 'files.written' && e.data.changes?.length">
                      <li v-for="change in e.data.changes" :key="change.path">{{ change.path }} · {{ change.status }}</li>
                    </ul>
                    <details><summary>技术详情</summary><pre>{{ e.data }}</pre></details>
                  </details>
                </section>
                <section class="content-card" v-if="run?.telemetry">
                  <h3>运行用量与时间</h3>
                  <p>
                    已确认用量（平台口径）
                    {{ run.telemetry.actual_tokens.toLocaleString() }} Token ·
                    预算占用（含预留）
                    {{ (run.run.data.tokens_charged ?? run.telemetry.budget_tokens ?? 0).toLocaleString() }} ·
                    未确认用量 {{ run.telemetry.unknown_calls }} 次
                    <br />其中预留 {{ run.telemetry.reserved_tokens.toLocaleString() }} Token。平台统计不能替代供应商账单。
                    <template v-if="run.telemetry.separate_cache_read_tokens || run.telemetry.cache_write_tokens">
                      <br />Anthropic 缓存另计，读取 {{ run.telemetry.separate_cache_read_tokens?.toLocaleString() }}，写入 {{ run.telemetry.cache_write_tokens?.toLocaleString() }}，不重复加入合计。
                    </template>
                  </p>
                  <p>
                    开始：{{ timeLabel(run.telemetry.started_at)
                    }}<br />结束：{{ timeLabel(run.telemetry.ended_at)
                    }}<br />本次耗时：{{
                      duration(run.telemetry.elapsed_seconds)
                    }}（含暂停与等待的墙钟时间）
                  </p>
                  <small v-if="run.telemetry.estimated_timing"
                    >历史运行的起止时间根据调用记录估算</small
                  >
                  <p v-if="detail?.project_telemetry">
                    项目累计预算计入
                    {{
                      detail.project_telemetry.budget_tokens.toLocaleString()
                    }}
                    Token · {{ detail.project_telemetry.runs }} 次运行 ·
                    项目时间跨度
                    {{ duration(detail.project_telemetry.elapsed_seconds) }}
                  </p>
                </section>
                <section class="content-card">
                  <div class="card-heading">
                    <h3>任务简报</h3>
                    <button class="quiet small" @click="editBrief">
                      编辑需求 <ArrowUpRight :size="13" />
                    </button>
                  </div>
                  <p class="task-preview">{{ project.data.task }}</p>
                  <div class="brief-meta">
                    <span>{{
                      project.data.profile === "standard"
                        ? "完整工程文档"
                        : project.data.profile === "direct" ? "直达实跑" : project.data.profile === "patch" ? "小修复" : project.data.profile === "adaptive" ? "按任务规划" : "轻量文档"
                    }}</span><span v-if="project.data.orchestration === 'on_demand'">主模型按需调用</span><span>{{
                      project.data.execution_mode === "trusted_local"
                        ? "可信本地执行"
                        : "隔离执行"
                    }}</span
                    ><span>最多 {{ project.data.budget.max_rounds }} 轮</span>
                  </div>
                </section>
                <section class="content-card">
                  <div class="card-heading">
                    <h3>执行记录</h3>
                    <Clock :size="17" />
                  </div>
                  <button
                    v-for="r in detail!.runs"
                    class="history-item"
                    :aria-pressed="run?.run.id === r.id"
                    @click="
                      chooseRun(r.id);
                      view = 'graph';
                    "
                  >
                    <span class="node-dot" :class="r.data.status"></span
                    ><span
                      ><strong>{{
                        r.id.slice(0, 8) +
                        " · " +
                        (statusNames[r.data.status] || r.data.status)
                      }}</strong
                      ><small>{{
                        timeLabel(r.telemetry?.started_at || r.created_at)
                      }}</small></span
                    ><small v-if="run?.run.id === r.id">当前查看</small
                    ><ChevronRight :size="14" />
                  </button>
                  <p v-if="!detail!.runs.length" class="empty-small">
                    暂无运行。确认拓扑后开始第一次协作。
                  </p>
                </section>
              </div>
              <section v-if="detail!.versions.length" class="content-card">
                <div class="card-heading">
                  <h3>交付版本</h3>
                  <span class="field-hint">验收证据绑定不可变快照</span>
                </div>
                <button
                  v-for="v in detail!.versions"
                  class="history-item"
                  @click="
                    versionView = v;
                    modal = 'version';
                  "
                >
                  <ShieldCheck :size="16" /><span
                    ><strong>{{ v.data.hash.slice(0, 12) }}</strong
                    ><small
                      >{{ new Date(v.created_at).toLocaleString() }} ·
                      {{ v.data.changes.length }} 个变更文件</small
                    ></span
                  ><ChevronRight :size="15" />
                </button>
              </section>
              <section class="content-card">
                <div class="card-heading">
                  <h3>工程过程</h3>
                  <span class="field-hint">默认完整，简单任务可选轻量</span>
                </div>
                <div class="stage-timeline">
                  <div
                    v-for="n in graph?.nodes"
                    :key="n.id"
                    @click="
                      selectNode(n.id);
                      view = 'graph';
                    "
                  >
                    <span>{{ graph!.nodes.indexOf(n) + 1 }}</span><strong>{{
                      n.title
                    }}</strong
                    ><small>{{ n.agent_id }}</small>
                  </div>
                </div>
              </section>
            </section>
            <section v-if="view === 'brief'" class="brief-page">
              <div class="page-heading">
                <div>
                  <span class="section-eyebrow">PROJECT BRIEF</span>
                  <h2>先让团队理解你的任务</h2>
                  <p>
                    你描述目标与约束，领航补充工程约定，团队负责产出中间文档。
                  </p>
                </div>
                <button
                  class="primary"
                  :disabled="!!busy || navigating || editLocked || briefOwner !== project.id || !briefExecutionValid"
                  @click="saveBrief"
                >
                  <Check :size="16" />保存需求
                </button>
              </div>
              <p v-if="published" class="risk-note">
                {{ project.data.status === 'delivery_pending' ? '代码快照已冻结，待从运行记录补跑交付成果。' : '该开发版本已交付，需求、资料和拓扑配置已冻结。点击“下一开发版本”即可继承配置继续完善。' }}
              </p>
              <section class="content-card">
                <label
                  >项目名称<input
                    v-model="draft.name"
                    :disabled="editLocked" /></label
                ><label
                  >任务需求<textarea
                    v-model="draft.task"
                    rows="7"
                    :disabled="editLocked"
                    placeholder="希望完成什么？有哪些行为、边界和验收要求？"
                  /></label
                ><label
                  >用户提供的统一规范
                  <span class="field-optional"
                    >可选 · 领航将在规划时补充工程约定</span
                  ><textarea
                    v-model="draft.standards"
                    rows="4"
                    :disabled="editLocked"
                  />
                </label>
                <div class="field-grid">
                  <label
                    >项目语言<select
                      v-model="draft.executor"
                      :disabled="editLocked"
                    >
                      <option value="python">Python / unittest</option>
                      <option value="node">Node.js / 前端项目</option>
                      <option value="java">Java / Maven</option>
                    </select></label
                  ><label
                    >文档模式<select
                      v-model="draft.profile"
                      :disabled="editLocked"
                    >
                      <option value="adaptive">按任务规划</option>
                      <option value="standard">完整 · 分阶段工程文档</option>
                      <option value="light">
                        轻量 · 合并设计，保留评审与测试
                      </option>
                      <option value="patch">小修复 · 复用已有契约，保留评审和回归</option>
                    </select></label
                  >
                </div>
                <label>协作架构<select v-model="draft.orchestration" :disabled="editLocked">
                  <option value="preplanned">预编排 · 领航规划、用户确认后按依赖调度</option>
                  <option value="on_demand">主模型按需调用 · 主智能体全程，遇到难点委派只读专家（仅按任务规划）</option>
                </select></label>
                <template v-if="draft.orchestration === 'on_demand'">
              <label class="budget-toggle"><input type="checkbox" v-model="draft.require_delegation" :disabled="editLocked" />必须实际调用子智能体并取得成功回执</label>
              <label class="budget-toggle"><input type="checkbox" v-model="draft.require_code_tests" :disabled="editLocked" />必须交付独立源码并通过回归测试</label>
            </template>
            <p class="field-hint">代码与配套文档按任务作为同一交付目标，不是互斥模式。预编排由确认拓扑分工；按需由主节点统一负责。未勾选强制委派时，主节点可自行判断。仅需报告时无需勾选源码与回归。切换架构会重建拓扑并需重新确认；权限、预算与适用的独立验收门禁不变。</p>
                <label>交付验收方式<select v-model="draft.delivery_mode" :disabled="editLocked">
                  <option value="auto">自动判断</option><option value="required">必须实跑并校验成果</option><option value="code">仅验收代码</option>
                </select></label>
                <label class="budget-toggle"><input type="checkbox" v-model="draft.auto_correct_added_tests" :disabled="editLocked" />经独立核查确认后，自动纠正本轮新增的错误测试</label>
                <p class="field-hint">只限有证据支持的本轮新增测试；冻结基线、产品代码和原断言不在自动修改范围内。纠正后会重跑完整测试，失败仍保留原记录。</p>
                <div v-if="canPrepareDelivery" class="button-row">
                  <button class="small" :disabled="!!busy" title="使用已保存的需求和资料" @click="openProjectDeliveryPlan"><Sparkles :size="15" />让领航生成交付方案</button>
                </div>
                <DeliveryFields v-if="draft.executor !== 'java' || draft.delivery_entry" :key="project.id" v-model:entry="draft.delivery_entry" v-model:outputs="draft.delivery_outputs" v-model:config="draft.execution_config" @valid="briefExecutionValid = $event" :disabled="editLocked" />
                <PublicSearchPermission v-model="draft.public_search_permission" :legacy="draft.allow_public_search" :disabled="editLocked" />
                <details>
                  <summary>按需阅读资料的预算</summary>
                  <div class="field-grid">
                    <label>单个智能体正文字符数<input type="number" min="4000" max="160000" step="1000" v-model.number="draft.budget.max_resource_chars" :placeholder="'48000'" :disabled="editLocked" /></label>
                    <label>单个智能体检索轮数<input type="number" min="1" max="12" v-model.number="draft.budget.max_resource_rounds" :placeholder="'4'" :disabled="editLocked" /></label>
                    <label>节点工具轮数<input type="number" min="2" max="30" v-model.number="draft.budget.max_node_steps" placeholder="10" :disabled="editLocked" /></label>
                    <label>节点草稿试跑次数<input type="number" min="1" max="20" v-model.number="draft.budget.max_node_checks" placeholder="6" :disabled="editLocked" /></label>
                  </div>
                </details>
                <div class="field-grid">
                  <label
                    >模型供应商<select
                      v-model="draft.provider_id"
                      :disabled="editLocked"
                      @change="
                        draft.model = '';
                        draft.reasoning_effort = '';
                        draft.context_input_tokens = null;
                      "
                    >
                      <option v-for="p in boot.providers" :value="p.id">
                        {{ p.data.name }}
                      </option>
                    </select></label
                  ><label
                    >模型<ModelPicker
                      v-model="draft.model"
                      :provider-id="draft.provider_id"
                      :disabled="editLocked"
                  /></label>
                </div>
                <div class="field-grid">
                  <TokenAmountInput v-model="draft.context_input_tokens" label="项目上下文预算" placeholder="跟随供应商配置" :disabled="editLocked" />
                  <TokenAmountInput :model-value="draft.budget.output_tokens" @update:model-value="draft.budget.output_tokens = $event ?? 8192" label="单次模型输出上限" :min="512" :max="262144" :disabled="editLocked" />
                </div>
                <label
                  >项目思考强度<ReasoningPicker
                    v-model="draft.reasoning_effort"
                    :provider-id="draft.provider_id"
                    :model="draft.model"
                    :disabled="editLocked"
                    inherit-label="跟随供应商默认强度"
                /></label>
                <label
                  >代码执行方式<select
                    v-model="draft.execution_mode"
                    :disabled="editLocked"
                  >
                    <option value="sandbox">隔离执行（需要配置容器）</option>
                    <option value="trusted_local">
                      可信本地执行（直接在本机运行生成代码）
                    </option>
                  </select></label
                >
                <p
                  v-if="draft.execution_mode === 'trusted_local'"
                  class="risk-note"
                >
                  生成代码会以当前用户权限在本机运行。仅用于你信任的任务和项目资料。
                </p>
                <div v-if="draft.budget" class="field-grid budget-grid">
                  <label
                    >最大开发轮次<input
                      v-model.number="draft.budget.max_rounds"
                      type="number"
                      min="1"
                      max="20" /></label
                  ><label
                    >并发角色（1–16）<input
                      v-model.number="draft.budget.concurrency"
                      type="number"
                      min="1"
                      max="16" /></label
                  ><label
                    >模型请求总上限<input
                      v-model.number="draft.budget.max_calls"
                      :disabled="draft.budget.max_calls === null"
                      placeholder="不限"
                      type="number"
                      min="1"
                      max="10000" /></label
                  ><label
                    >运行 Token 总上限<input
                      v-model.number="draft.budget.max_tokens"
                      :disabled="draft.budget.max_tokens === null"
                      placeholder="不限"
                      type="number"
                      min="5000"
                      max="50000000"
                  /></label>
                </div>
                <p class="budget-explanation">
                  可配置最多 32 个阶段节点，并发角色数可设 1–16（默认
                  2）。并发限制是同时调用数，不是智能体总数；依赖和同一角色串行规则仍有效。请求上限包含重试；Token
                  上限包含预留，并非 API
                  账户余额。到达运行上限后可追加预算继续。
                </p>
                <div class="budget-toggles">
                  <label
                    ><input
                      type="checkbox"
                      :checked="draft.budget.max_calls === null"
                      @change="
                        (e: any) =>
                          (draft.budget.max_calls = e.target.checked
                            ? null
                            : 60)
                      "
                    />不限制模型调用次数</label
                  ><label
                    ><input
                      type="checkbox"
                      :checked="draft.budget.max_tokens === null"
                      @change="
                        (e: any) =>
                          (draft.budget.max_tokens = e.target.checked
                            ? null
                            : 300000)
                      "
                    />不限制运行 Token</label
                  >
                </div>
                <p class="field-hint">
                  不限仅取消本平台总量门槛，仍受供应商余额、限流、单次输出上限及开发轮次限制。
                </p>
                <details>
                  <summary>按角色加载 Skill</summary>
                  <label
                    ><input
                      type="checkbox"
                      :checked="draft.builtin_skills !== false"
                      @change="
                        (e: any) => (draft.builtin_skills = e.target.checked)
                      "
                    />启用预设工作 Skill</label
                  ><label
                    v-for="s in (boot.skills || []).filter(
                      (s: any) => !s.builtin,
                    )"
                    class="skill-option"
                    ><input
                      type="checkbox"
                      :checked="(draft.skill_ids || []).includes(s.id)"
                      @change="
                        (e: any) =>
                          (draft.skill_ids = e.target.checked
                            ? [...(draft.skill_ids || []), s.id]
                            : (draft.skill_ids || []).filter(
                                (id: string) => id !== s.id,
                              ))
                      "
                    />{{ s.name }} @{{ s.version }}</label
                  >
                  <p class="field-hint">
                    自定义 Skill
                    可在平台设置中导入；只向适用角色发送，运行开始时固定其版本。
                  </p>
                </details>
                <p class="field-hint">项目目录：{{ project.data.root }}</p>
              </section>
              <section class="content-card">
                <div class="card-heading">
                  <div>
                    <h3>参考资料与团队约定</h3>
                    <p class="field-hint">
                      支持现有的 DOCX、PPTX、PDF、Markdown、文本、代码等格式，另支持 PNG、JPEG、WebP 图片。保留原文件；图片可查看原图并按需让智能体描述，图表以原图为准。每份最多 10 MB。
                    </p>
                  </div>
                  <div class="button-row">
                    <button :disabled="editLocked" @click="openDocument()">
                      <Plus :size="15" />新建资料</button
                    ><label class="upload-button" :class="{ disabled: active }"
                      ><Plus :size="15" />导入文件<input
                        type="file"
                        multiple
                        :disabled="editLocked"
                        @change="upload"
                    /></label>
                  </div>
                </div>
                <button
                  v-for="d in detail!.documents"
                  class="material-row"
                  @click="openDocument(d)"
                >
                  <FileText :size="19" /><span
                    ><strong>{{ d.data.name }}</strong
                    ><small
                      >版本 {{ d.data.revision || 1 }} ·
                      {{ d.data.text.length.toLocaleString() }} 字符</small
                    ></span
                  ><ArrowUpRight :size="15" />
                </button>
                <p v-if="!detail!.documents.length" class="empty-small">
                  没有额外资料也可以开始。阶段文档由团队生成，无需你提前填写。
                </p>
              </section>
            </section>
            <section v-if="view === 'graph'" class="graph-page">
              <div class="graph-toolbar">
                <div class="button-row">
                  <button
                    v-if="planningJobId"
                    class="quiet"
                    @click="recentPlan"
                  >
                    最近规划 / 进度
                  </button>
                  <button
                    v-if="run && (!isOnDemand || !runtimeMode)"
                    :class="{ primary: runtimeMode }"
                    :disabled="active && runtimeMode"
                    @click="
                      runtimeMode = !runtimeMode;
                      selected = '';
                    "
                  >
                    {{
                      runtimeMode
                        ? active
                          ? "执行记录"
                          : "切换到设计拓扑"
                        : "查看执行记录"
                    }}</button
                  ><template v-if="!isOnDemand"
                    ><button
                      :disabled="!!busy || graphReadonly"
                      @click="plan('design')"
                    >
                      <Sparkles :size="15" />领航设计拓扑</button
                    ><button
                      :disabled="!!busy || graphReadonly"
                      @click="plan('advise')"
                    >
                      请领航提建议</button
                    ><button :disabled="graphReadonly" @click="addNode">
                      <Plus :size="15" />节点</button
                    ><button
                      :disabled="graphReadonly"
                      @click="
                        graphJson = JSON.stringify(graph, null, 2);
                        modal = 'graph-json';
                      "
                    >
                      图设置</button
                    ><button
                      class="quiet"
                      :disabled="graphReadonly"
                      @click="autoLayout"
                    >
                      自动布局
                    </button></template
                  >
                  <label
                    v-if="runtimeMode && runRounds.length > 1"
                    class="graph-round-picker"
                  >
                    <select
                      aria-label="查看执行轮次"
                      :value="visibleRunRound"
                      @change="
                        selectedRunRound = Number(
                          ($event.target as HTMLSelectElement).value,
                        );
                        selected = '';
                      "
                    >
                      <option
                        v-for="round in runRounds"
                        :key="round"
                        :value="round"
                      >
                        {{
                          round === 1
                            ? "首轮 · 已确认拓扑"
                            : "第 " + round + " 轮 · 修复记录"
                        }}
                      </option>
                    </select>
                  </label>
                </div>
                <div class="button-row">
                  <span
                    class="approval-state"
                    :class="{
                      approved:
                        (detail?.graph.data.approved ||
                          detail?.graph.data.executed) &&
                        !graphDirty,
                    }"
                    >{{
                      graphDirty
                        ? "有未保存修改"
                        : detail?.graph.data.approved ||
                            detail?.graph.data.executed
                          ? "执行版本已确认"
                          : "待确认"
                    }}</span><button
                    :disabled="active || !!busy"
                    @click="checkGraph"
                  >
                    校验</button
                  ><button
                    :disabled="graphReadonly || !!busy || !graphDirty"
                    @click="task('保存拓扑', saveGraph)"
                  >
                    保存</button
                  ><button
                    v-if="graphDirty"
                    class="quiet"
                    :disabled="active"
                    @click="discardGraph"
                  >
                    丢弃草稿</button
                  ><button
                    class="primary"
                    :disabled="projectActive || runtimeMode || published || !!busy"
                    @click="approve"
                  >
                    <Check :size="15" />确认拓扑
                  </button>
                </div>
              </div>
              <div
                v-if="validation"
                class="validation-result"
                :class="{ invalid: !validation.valid }"
              >
                <strong>{{
                  validation.valid ? "拓扑校验通过" : "需要修正"
                }}</strong>
                <p
                  v-for="line in [...validation.errors, ...validation.warnings]"
                >
                  {{ line }}
                </p>
              </div>
              <FeedbackLoops v-if="canvasGraph && (project?.data.profile === 'adaptive' || canvasGraph.loops?.length)"
                :graph="runtimeMode ? run!.run.data.graph : canvasGraph" :states="runtimeMode ? run?.run.data.loop_states : undefined"
                :readonly="graphReadonly" @change="changeGraph" />
              <GraphCanvas
                v-if="canvasGraph"
                :key="
                  runtimeMode ? run?.run.id + ':' + visibleRunRound : 'design'
                "
                :graph="canvasGraph"
                :runtime="runtimeMode ? run?.nodes : undefined"
                :runtime-round="runtimeMode ? visibleRunRound : undefined"
                :activity="runtimeMode ? run?.node_activity : undefined"
                :call-progress="runtimeMode ? topologyCallProgress : undefined"
                :caption="
                  runtimeMode && visibleRunRound > 1
                    ? '第 ' + visibleRunRound + ' 轮修复流程'
                    : undefined
                "
                :readonly="graphReadonly"
                :selected="selected"
                @change="changeGraph"
                @select="selectNode"
                @edge="addEdge"
              />
              <div class="graph-bottom">
                <span v-if="isOnDemand && !runtimeMode">
                  <Sparkles :size="14" />主模型按需调用 · {{ project.data.require_delegation ? "须有真实专家回执" : "按需委派专家" }}{{ project.data.require_code_tests ? " · 须交源码并通过回归" : "" }} · 实际委派后显示专家节点
                </span>
                <span v-else-if="runtimeMode && visibleRunRound > 1">
                  <GitBranch :size="14" />本轮节点按实际执行顺序排列
                </span>
                <template v-else>
                  <span
                    ><GitBranch :size="14" />{{
                      graph?.complexity === "complex"
                        ? "复杂任务"
                        : graph?.complexity === "simple"
                          ? "简单任务"
                          : "一般任务"
                    }}
                    · {{ agentCount }} 个角色</span
                  ><span>{{ graph?.rationale }}</span>
                </template>
              </div>
            </section>
            <KnowledgePanel
              v-if="view === 'knowledge'"
              :key="project.id"
              :project-id="project.id"
              :documents="detail?.documents || []"
            />
            <FileWorkspace
              v-if="fileWorkspaceVisited"
              v-show="view === 'files'"
              :key="project.id"
              :project-id="project.id"
              :files="files"
              :total-files="fileTotal"
              :truncated="fileListTruncated"
              :search-cursor="filesNextCursor"
              :loading-more="filesMoreLoading"
              :loading-history="filesFullFor !== project.id"
              :open-path="openPath"
              :running="active"
              :parent-version="parentFileVersion?.number"
              @open-parent="parentFileVersion && navigateProject(parentFileVersion.id)"
              @notice="tell"
              @changed="refreshFiles"
              @load-more="loadMoreFiles"
              @dirty="filesDirty = $event"
            />
          </main>
          <ResizeHandle
            v-model="inspectorWidth"
            :min="280"
            :max="760"
            reverse
            label="调整领航与节点面板宽度"
            storage-key="mas.inspector.width"
          />
          <aside class="inspector">
            <section
              v-if="view === 'graph' && todoGroups.length"
              class="inspector-todo"
              :class="{ open: inspectorTodoOpen }"
            >
              <button
                type="button"
                class="inspector-todo-toggle"
                :aria-expanded="inspectorTodoOpen"
                aria-controls="inspector-todo-pop"
                @click="inspectorTodoOpen = !inspectorTodoOpen"
              >
                <ChevronDown :size="14" />
                <h3>任务待办</h3>
                <div v-if="mainTodoGroup" class="run-todo-progress">
                  <div class="run-todo-bar">
                    <i :style="{ width: mainTodoGroup.percent + '%' }"></i>
                  </div>
                  <strong>{{ mainTodoGroup.done }}/{{ mainTodoGroup.total }}</strong>
                </div>
              </button>
              <div
                v-if="inspectorTodoOpen"
                id="inspector-todo-pop"
                class="inspector-todo-pop"
              >
                <p class="todo-note">
                  由智能体自行规划并勾选，仅展示进度，不作为验收依据。
                </p>
                <div v-if="mainTodoGroup" class="run-todo-main">
                  <span class="run-todo-owner">{{ mainTodoGroup.owner }}</span>
                  <TodoList :items="mainTodoGroup.items" />
                </div>
                <div v-if="otherTodoGroups.length" class="run-todo-others">
                  <details v-for="group in otherTodoGroups" :key="group.id">
                    <summary>
                      <span>{{ group.owner }}</span>
                      <small>{{ group.done }}/{{ group.total }} 已完成</small>
                    </summary>
                    <TodoList :items="group.items" />
                  </details>
                </div>
              </div>
            </section>
            <div class="inspector-tabs">
              <button
                :class="{ active: rightTab === 'assistant' }"
                @click="rightTab = 'assistant'"
              >
                <Sparkles :size="15" />领航助手</button
              ><button
                :class="{ active: rightTab === 'node' }"
                @click="rightTab = 'node'"
              >
                <SlidersHorizontal :size="15" />节点详情
              </button>
            </div>
            <template v-if="rightTab === 'assistant'"
              ><AssistantPanel
                ref="projectAssistant"
                :key="project.id"
                :project-id="project.id"
                :run-id="run?.run.id"
                :node-id="stageRun?.id"
                :delivery-plan-available="canPrepareDelivery"
                @applied="assistantApplied"
                @proposal="showProposal"
                @open-file="openFile"
                @notice="tell"
                @delivery-plan="openProjectDeliveryPlan"
                :auto-reanalysis="autoReanalysis"
                @recovery-preview="openNavigatorRecovery"
                @reanalysis-detail="showNavigatorReanalysisDetail"
            /></template>
            <template v-else
              ><div v-if="!node" class="node-empty">
                <GitBranch :size="30" />
                <h3>选择一个节点</h3>
                <p>查看职责、通信依赖、执行记录与实际模型上下文。</p>
              </div>
              <div v-else class="node-details">
                <div class="node-detail-title">
                  <span class="section-eyebrow">{{ node.id }}</span>
                  <h3>{{ node.title }}</h3>
                  <span class="status-chip" :class="stageStatus">{{
                    statusNames[stageStatus]
                  }}</span>
                </div>
                <section v-if="stageTodos.length" class="node-todo-block">
                  <div class="node-todo-head">
                    <h4>子任务清单</h4>
                    <small
                      >{{ stageTodoDone }}/{{ stageTodos.length }} 已完成</small
                    >
                  </div>
                  <TodoList :items="stageTodos" />
                </section>
                <template v-if="!graphReadonly"
                  ><label
                    >阶段名称<input
                      v-model="node.title"
                      @change="changeNode" /></label
                  ><label
                    >节点类型<select v-model="node.kind" @change="changeNode">
                      <option v-for="(label, key) in stageNames" :value="key">
                        {{ label }}
                      </option>
                    </select></label
                  ><label
                    >执行智能体<input
                      v-model="node.agent_id"
                      @change="changeNode" /></label
                  ><label
                    >具体职责<textarea
                      v-model="node.role"
                      rows="4"
                      @change="changeNode"
                    /></label
                  ><label
                    >选择理由<textarea
                      v-model="node.reason"
                      rows="2"
                      @change="changeNode"
                    /></label
                  ><label
                    >依赖节点
                    <div class="dependency-list">
                      <label
                        v-for="n in graph!.nodes.filter(
                          (n) => n.id !== node!.id,
                        )"
                        ><input
                          type="checkbox"
                          :checked="node.depends_on.includes(n.id)"
                          @change="
                            (e: any) => {
                              node!.depends_on = e.target.checked
                                ? [...node!.depends_on, n.id]
                                : node!.depends_on.filter((d) => d !== n.id);
                              changeNode();
                            }
                          "
                        />{{ n.title }}</label
                      >
                    </div></label
                  >
                  <ArtifactReviewTargets v-if="node.kind === 'artifact_review'" :node="node" :nodes="graph!.nodes"
                    @change="(value) => { Object.assign(node!, value); changeNode(); }" />
                  <label
                    >协作方式<select v-model="node.mode" @change="changeNode">
                      <option value="single">单智能体</option>
                      <option value="parallel">两个实现者按文件并行</option>
                      <option value="challenge">
                        实现与据证审查（最多两轮）
                      </option>
                    </select></label
                  >
                  <p v-if="node.mode !== 'single'" class="field-hint">
                    团队模式限复杂任务的实现节点。并行模式需在下方 JSON
                    中提供两个互不重叠的 work_packages。
                  </p>
                  <label
                    >独占文件（每行一个）<textarea
                      :value="node.owned_files?.join('\n')"
                      rows="3"
                      @change="
                        (e: any) => {
                          node!.owned_files = e.target.value
                            .split('\n')
                            .map((s: string) => s.trim())
                            .filter(Boolean);
                          changeNode();
                        }
                      "
                    /></label
                  ><label
                    >节点供应商<select
                      v-model="node.provider_id"
                      @change="
                        node.model = '';
                        node.reasoning_effort = '';
                        changeNode();
                      "
                    >
                      <option value="">跟随项目</option>
                      <option v-for="p in boot.providers" :value="p.id">
                        {{ p.data.name }}
                      </option>
                    </select></label
                  ><label
                    >节点模型<ModelPicker
                      v-model="node.model"
                      :provider-id="
                        node.provider_id || project.data.provider_id
                      "
                      placeholder="跟随项目/所选供应商默认模型"
                      @update:model-value="changeNode"
                  /></label>
                  <label
                    >节点思考强度<ReasoningPicker
                      v-model="node.reasoning_effort"
                      :provider-id="
                        node.provider_id || project.data.provider_id
                      "
                      :model="
                        node.model ||
                        (!node.provider_id ||
                        node.provider_id === project.data.provider_id
                          ? project.data.model
                          : '')
                      "
                      @update:model-value="changeNode"
                  /></label>
                  <details>
                    <summary>节点 JSON</summary>
                    <textarea
                      :value="JSON.stringify(node, null, 2)"
                      rows="14"
                      @change="
                        (e: any) => {
                          try {
                            const value = JSON.parse(e.target.value);
                            if (value.id !== node!.id)
                              throw Error('请保留节点 ID');
                            Object.assign(node!, value);
                            changeNode();
                          } catch (err: any) {
                            tell(err.message);
                          }
                        }
                      "
                    />
                  </details>
                  <button class="danger quiet small" @click="removeNode">
                    <Trash2 :size="14" />删除节点
                  </button></template
                ><template v-else
                  ><p>{{ node.role }}</p>
                  <p class="field-hint">
                    {{ node.agent_id }} · {{ node.mode }}<br />依赖：{{
                      node.depends_on.join("、") || "无"
                    }}
                  </p></template
                >
                <div v-if="stageRun" class="node-runtime">
                  <section
                    v-if="nodeActivity.length || stageStatus === 'running'"
                    :key="run?.run.id + ':' + stageRun?.id"
                    class="node-activity"
                  >
                    <h4>
                      实时活动
                      <span
                        v-if="stageStatus === 'running'"
                        class="activity-live"
                        >实时</span
                      >
                      <span class="activity-count"
                        >{{ nodeActivity.length }} 条</span
                      >
                      <button
                        v-if="!activityAtBottom"
                        class="activity-jump"
                        @click="scrollActivityToEnd"
                      >
                        回到最新 ↓
                      </button>
                    </h4>
                    <p v-if="!nodeActivity.length" class="activity-empty">
                      等待节点活动…
                    </p>
                    <ol
                      v-else
                      ref="activityList"
                      class="node-activity-list"
                      @scroll.passive="trackActivityScroll"
                    >
                      <li
                        v-for="item in nodeActivity"
                        :key="item.seq"
                        class="activity-entry"
                        :class="item.tone"
                      >
                        <time>{{ clockLabel(item.at) }}</time>
                        <span
                          v-if="item.duration !== undefined"
                          class="activity-duration"
                          >{{ durationLabel(item.duration) }}</span
                        >
                        <span class="activity-marker"></span>
                        <div class="activity-text">
                          <strong>{{ item.title }}</strong>
                          <p v-if="item.detail">{{ item.detail }}</p>
                        </div>
                      </li>
                    </ol>
                  </section>
                  <section
                    v-if="stageRun.data.telemetry"
                    class="node-telemetry"
                  >
                    <h4>节点累计用量与计时</h4>
                    <p>
                      {{ stageRun.data.telemetry.calls }} 次模型调用 ·
                      {{ tokenLabel(stageRun.data.telemetry) }}
                      <template
                        v-if="
                          stageRun.data.telemetry.calls >
                          stageRun.data.telemetry.unknown_calls
                        "
                      >
                        · 输入
                        {{
                          stageRun.data.telemetry.input_tokens.toLocaleString()
                        }}
                        / 输出
                        {{
                          stageRun.data.telemetry.output_tokens.toLocaleString()
                        }}
                        <template v-if="stageRun.data.telemetry.cached_input_tokens">
                          · 缓存输入 {{ stageRun.data.telemetry.cached_input_tokens.toLocaleString() }}
                          <span v-if="stageRun.data.telemetry.separate_cache_read_tokens">（Anthropic 缓存另列）</span>
                        </template>
                        <template v-if="stageRun.data.telemetry.cache_write_tokens"> · 缓存写入 {{ stageRun.data.telemetry.cache_write_tokens.toLocaleString() }}</template>
                        <template v-if="stageRun.data.telemetry.reasoning_tokens">
                          · 推理 {{ stageRun.data.telemetry.reasoning_tokens.toLocaleString() }}
                        </template>
                      </template
                      ><br />
                      <span v-if="stageRun.data.telemetry.unknown_calls">
                        {{ stageRun.data.telemetry.unknown_calls }} 次用量未确认
                        · 已记录预留
                        {{
                          stageRun.data.telemetry.reserved_tokens.toLocaleString()
                        }}
                        Token
                        <template
                          v-if="stageRun.data.telemetry.missing_reservations"
                        >
                          ·
                          {{ stageRun.data.telemetry.missing_reservations }}
                          次历史请求缺少预留明细
                        </template>
                      </span>
                    </p>
                    <p>
                      首次开始 {{ timeLabel(stageRun.data.telemetry.started_at)
                      }}<br />
                      最近结束 {{ timeLabel(stageRun.data.telemetry.ended_at)
                      }}<br />
                      累计执行
                      {{ duration(stageRun.data.telemetry.elapsed_seconds) }}
                    </p>
                    <details v-if="stageRun.data.telemetry.attempts?.length">
                      <summary>
                        {{ stageRun.data.telemetry.attempt_count }} 次执行尝试
                      </summary>
                      <div
                        v-for="a in stageRun.data.telemetry.attempts"
                        :key="a.number"
                        class="node-attempt"
                      >
                        <strong
                          >第 {{ a.number }} 次 ·
                          {{ statusNames[a.status] || a.status }}</strong
                        >
                        <p>
                          {{ timeLabel(a.started_at) }} ～
                          {{
                            a.ended_at
                              ? timeLabel(a.ended_at)
                              : a.status === "running"
                                ? "执行中"
                                : "结束时间缺失"
                          }}<br />
                          {{
                            a.elapsed_seconds == null
                              ? "耗时缺少记录"
                              : duration(a.elapsed_seconds)
                          }}
                          · {{ a.calls }} 次调用 · {{ tokenLabel(a) }}
                          <template v-if="a.unknown_calls">
                            · {{ a.unknown_calls }} 次用量未确认</template
                          >
                        </p>
                      </div>
                    </details>
                  </section>
                  <h4>实际执行</h4>
                  <NodeConversation
                    v-if="stageRun.data.session_id && run"
                    :project-id="project.id"
                    :run-id="run.run.id"
                    :node-id="stageRun.id"
                    :session-id="stageRun.data.session_id"
                  />
                  <details v-if="stageRun.data.skill_refs?.length">
                    <summary>已加载 Skill</summary>
                    <p v-for="s in stageRun.data.skill_refs">
                      {{ s.name }} @{{ s.version }}
                    </p>
                  </details>
                  <details v-if="stageRun.data.context_documents?.length">
                    <summary>已读取的资料与文件</summary>
                    <p v-for="d in stageRun.data.context_documents">
                      {{ d.path }} · {{ d.characters }} 字符
                      <span v-if="d.lines"> · 第 {{ d.lines[0] }}–{{ d.lines[1] }} 行</span>
                      {{
                        d.offset
                          ? " · 从第 " + (d.offset + 1) + " 字符开始"
                          : ""
                      }}
                      {{ d.truncated ? "（截取）" : "" }}
                    </p>
                  </details>
                  <details v-if="stageRun.data.required_unread?.length" open>
                    <summary>尚未获得的必要资料</summary>
                    <p v-for="item in stageRun.data.required_unread" :key="item">{{ item }}</p>
                  </details>
                  <details v-if="stageRun.data.development_checks?.length" open>
                    <summary>实现草稿自检</summary>
                    <div v-for="(check, index) in stageRun.data.development_checks" :key="index">
                      <p>{{ ({ syntax: '语法检查', regression: '回归试跑', short: '短测' } as any)[check.action] || check.action }} · {{ check.passed ? '通过' : check.infrastructure_failure ? '未能执行（环境）' : '未通过' }}</p>
                      <p v-if="check.error">{{ check.error }}</p>
                      <button v-if="check.log" class="small" @click="openFile(check.log)">查看自检日志</button>
                    </div>
                  </details>
                  <details v-if="stageRun.data.submission_checks?.length">
                    <summary>提交前检查</summary>
                    <div v-for="(check, index) in stageRun.data.submission_checks" :key="index">
                      <p>{{ ({ syntax: '语法检查', regression: '回归试跑', short: '短测' } as any)[check.action] || check.action }} · {{ check.passed ? '通过' : check.infrastructure_failure ? '未能执行（环境）' : '未通过' }}</p>
                      <p v-if="check.error">{{ check.error }}</p>
                      <button v-if="check.log" class="small" @click="openFile(check.log)">查看检查日志</button>
                    </div>
                  </details>
                  <details v-if="stageRun.data.draft_checkpoint">
                    <summary>草稿检查点 {{ stageRun.data.draft_checkpoint.revision }}</summary>
                    <p v-for="path in stageRun.data.draft_checkpoint.paths" :key="path">{{ path }}</p>
                  </details>
                  <div v-for="member in nodeMembers" :key="member.id">
                    <p class="member-status">
                      {{ member.data.definition.role }} ·
                      {{ statusNames[member.data.status] }}
                      <span v-if="member.data.telemetry">
                        · {{ tokenLabel(member.data.telemetry) }} ·
                        {{ duration(member.data.telemetry.elapsed_seconds) }}
                      </span>
                    </p>
                    <LiveCallPreview v-for="progress in progressByNode.get(member.id) || []"
                      :key="progress.id" :progress="progress" compact />
                    <NodeConversation
                      v-if="member.data.session_id && project && run"
                      :project-id="project.id"
                      :run-id="run.run.id"
                      :node-id="member.id"
                      :session-id="member.data.session_id"
                    />
                  </div>
                  <p>
                    {{
                      stageRun.data.summary ||
                      stageRun.data.error ||
                      "等待阶段产出"
                    }}
                  </p>
                  <button
                    v-if="stageRun.data.status === 'running'"
                    class="danger small"
                    @click="modal = 'interrupt'"
                  >
                    中断当前节点
                  </button>
                  <div v-for="c in nodeCalls" :key="c.id" class="call-item">
                    <strong>{{ c.data.model }}</strong><small
                      >{{ c.data.status }} · {{ c.data.provider_id }} · 思考
                      {{ c.data.reasoning_effort || "auto" }}</small
                    >
                    <small v-if="c.data.error">{{ c.data.error }}</small>
                    <div class="button-row">
                      <button class="small" @click="showContext(c.id, 'input')">
                        输入上下文</button
                      ><button
                        class="small"
                        @click="showContext(c.id, 'output')"
                      >
                        可见输出
                      </button>
                    </div>
                    <LiveCallPreview :progress="progressForCall(c)" compact />
                  </div>
                  <button
                    v-for="p in stageRun.data.artifacts || []"
                    class="artifact-link"
                    @click="openFile(p)"
                  >
                    <FileText :size="13" />{{
                      p.split("/").slice(-2).join("/")
                    }}
                  </button>
                </div>
              </div></template
            >
          </aside>
        </div></template
      >
    </div>
  </div>
  <Transition name="toast"
    ><div v-if="notice" class="toast-message">
      <Check :size="17" />{{ notice
      }}<button @click="notice = ''" aria-label="关闭提示">
        <X :size="15" />
      </button></div
  ></Transition>
  <div v-if="modal" class="modal-backdrop" @click.self="modal = ''">
    <section
      class="modal"
      :class="{
        wide: [
          'project',
          'proposal',
          'document',
          'assistant',
          'planning',
          'run-diagnostics',
          'navigator-reanalysis',
        ].includes(modal),
      }"
    >
      <header>
        <div>
          <span class="section-eyebrow">MAS STUDIO</span>
          <h2>
            {{
              (
                {
                  "navigator-reanalysis": "\u91cd\u65b0\u5206\u6790\u5f53\u524d\u72b6\u6001",
                  "graph-json": "拓扑与工程约定",
                  version: "交付版本与代码变更",
                  project: "创建协作项目",
                  proposal: "领航的拓扑方案",
                  revision: "创建下一开发版本",
                  "new-run": "从原任务准备新运行",
                  assistant: "领航 · 工作区对话",
                  planning: "领航 · 拓扑规划进度",
                  budget: "追加本次运行预算",
                  "run-model": "切换本次运行模型",
                  trash: "项目回收站",
                  purge: "永久删除回收站项目",
                  "development-versions": "开发版本管理与回退",
                  resume: awaitingInput ? "运行中的节点提问" : "检查后继续运行",
                  "repair-delivery": "继续修复交付",
                  interrupt: "中断当前节点",
                  cancel: "终止本次运行",
                  "archive-run": "移除当前运行",
                  "archived-runs": "已移除的运行",
                  "purge-run": "永久删除运行与文件",
                  "run-diagnostics": "运行诊断",
                  "verify-candidate": "复验冻结候选",
                  "run-delivery": "补跑冻结候选的交付成果",
                  "development-only": "先开发并验收代码",
                  document: "项目参考资料",
                  folder: "选择本地目录",
                  "project-folder": "选择本地目录",
                } as any
              )[modal]
            }}
          </h2>
        </div>
        <button class="icon-button" @click="modal = ''" aria-label="关闭">
          <X :size="20" />
        </button>
      </header>
      <div class="modal-body">
        <template v-if="modal === 'purge' && purgePreview"
          ><h3>{{ purgePreview.name }}</h3>
          <p>
            此操作无法从平台恢复。仅删除记录会保留本机文件；同时删除文件将递归删除以下项目输出目录，不会删除独立的导入源目录。
          </p>
          <pre>{{
            [...purgePreview.paths, ...purgePreview.attachment_paths].join("\n")
          }}</pre>
          <p v-if="purgePreview.files_blocked" class="error-text">
            {{ purgePreview.files_blocked }}
          </p>
          <label
            ><input
              type="radio"
              value="records"
              v-model="purgeMode"
            />仅永久删除平台记录，保留文件</label
          ><label
            ><input
              type="radio"
              value="files"
              :disabled="!!purgePreview.files_blocked"
              v-model="purgeMode"
            />永久删除记录及上述全部输出文件</label
          ><label
            >输入完整项目名称确认<input
              v-model="purgeName"
              :placeholder="purgePreview.name" /></label
          ><button
            class="danger"
            :disabled="purgeName !== purgePreview.name || !!busy"
            @click="confirmPurge"
          >
            确认永久删除
          </button></template
        >
        <template v-if="modal === 'development-versions'">
          <p>
            未交付时只完善当前草稿。交付后的零散修改会沿用已有修改草稿，不会每条意见都新增版本。旧版留下的多余草稿可在此移入版本回收站。
          </p>
          <p>
            回退会将选定交付设为项目基线，保留后续版本；不会覆盖其他版本的文件。
          </p>
          <div
            v-for="r in developmentVersions"
            :key="r.id"
            class="history-item revision-item"
          >
            <span
              >v{{ r.number }} · {{ statusNames[r.status] || r.status }}
              <small v-if="r.archived">已删除，可恢复</small
              ><small v-else-if="r.preferred">当前基线</small></span
            >
            <div class="button-row">
              <button
                v-if="r.archived"
                @click="manageDevelopmentVersion(r.id, 'restore')"
              >
                恢复版本
              </button>
              <template v-else>
                <button
                  @click="
                    task('查看版本', () => choose(r.id)).then(
                      () => (modal = ''),
                    )
                  "
                >
                  查看版本
                </button>
                <button
                  v-if="r.delivered"
                  :disabled="r.preferred"
                  @click="manageDevelopmentVersion(r.id, 'activate')"
                >
                  回退到此版本
                </button>
                <button
                  class="quiet danger"
                  :disabled="
                    developmentVersions.filter((v) => !v.archived).length <= 1
                  "
                  @click="manageDevelopmentVersion(r.id, 'archive')"
                >
                  删除版本
                </button>
              </template>
            </div>
          </div>
        </template>
        <template v-if="modal === 'assistant'"
          ><AssistantPanel
            project-id=""
            :conversation-id="creationConversation"
            @new-conversation="newCreationConversation"
            @applied="assistantApplied"
            @proposal="showProposal"
            @notice="tell"
        /></template>
        <template v-if="modal === 'planning'"
          ><OperationProgress v-if="planningJobId" :job-id="planningJobId" />
          <p class="field-hint">
            关闭窗口不会停止后台规划；可通过“最近规划 / 进度”重新查看。
          </p></template
        >
        <template v-if="modal === 'trash'"
          ><p>删除的项目及其开发版本仍保留本机文件，可恢复到项目列表。</p>
          <div v-for="p in trash" class="history-item">
            <span
              >{{ p.data.name }} ·
              {{ p.revisions?.length || 1 }} 个开发版本</span
            ><button @click="restoreProject(p.id)">恢复项目</button
            ><button class="quiet danger" @click="previewPurge(p.id)">
              永久删除…
            </button>
          </div>
          <p v-if="!trash.length" class="empty-small">回收站为空</p></template
        >
        <template v-if="modal === 'run-model'">
          <p v-if="runModelBinding">运行 {{ run?.run.id.slice(0, 8) }} 当前配置 · {{ providerName(runModelBinding.provider_id) }} / {{ runModelBinding.model }}</p>
          <p class="field-hint">从下一次模型请求开始使用新配置。已发出的请求继续使用原模型，原会话、产物和累计用量会保留。</p>
          <div class="field-grid">
            <label>供应商<select v-model="runModelDraft.provider_id" :disabled="!!busy" @change="runModelDraft.model = ''; runModelDraft.reasoning_effort = ''; runModelDraft.context_input_tokens = null; runModelDraft.output_tokens = null">
              <option value="" disabled>选择供应商</option>
              <option v-for="item in boot.providers.filter((item: RecordData) => item.data.enabled !== false)" :key="item.id" :value="item.id">{{ item.data.name }}</option>
            </select></label>
            <label>模型<ModelPicker v-model="runModelDraft.model" :provider-id="runModelDraft.provider_id" :disabled="!!busy" /></label>
          </div>
          <label>思考强度<ReasoningPicker v-model="runModelDraft.reasoning_effort" :provider-id="runModelDraft.provider_id" :model="runModelDraft.model" :disabled="!!busy" inherit-label="跟随供应商默认" /></label>
          <TokenAmountInput :key="runModelDraft.provider_id" v-model="runModelDraft.context_input_tokens" label="本次运行的上下文窗口" placeholder="留空跟随供应商" :disabled="!!busy" />
          <TokenAmountInput v-model="runModelDraft.output_tokens" label="单次模型输出上限" :min="512" :max="262144" :placeholder="runModelDraft.output_tokens === 0 ? '自动' : '留空沿用运行预算'" :disabled="!!busy || runModelDraft.output_tokens === 0" />
          <label class="check-row">
            <input type="checkbox" :checked="runModelDraft.output_tokens === 0" :disabled="!!busy" @change="runModelDraft.output_tokens = ($event.target as HTMLInputElement).checked ? 0 : null" />
            自动输出上限（Anthropic 按模型和可用预算设置，其余由供应商决定；压缩等内部任务单独限额）
          </label>
          <label class="check-row"><input type="checkbox" v-model="runModelDraft.allow_fallback" :disabled="!!busy" />允许使用供应商配置的备用模型或备用供应商</label>
          <button type="button" :disabled="!!busy" @click="useProjectModelForRun">采用当前项目设置</button>
        </template>
        <template v-if="modal === 'budget'"
          ><p>
            这是平台的执行上限，不是供应商账户余额。追加后已用请求和 Token
            不清零，已完成阶段不会重跑。
          </p>
          <p>
            已用 {{ run?.run.data.calls_reserved }} 次请求、{{
              run?.run.data.tokens_charged?.toLocaleString()
            }}
            Token。
          </p>
          <div class="field-grid">
            <label
              >新的请求总上限<input
                v-model.number="budgetDraft.max_calls"
                :disabled="budgetDraft.max_calls === null"
                placeholder="不限"
                type="number"
                min="1"
                max="10000" /></label
            ><label
              >新的 Token 总上限<input
                v-model.number="budgetDraft.max_tokens"
                :disabled="budgetDraft.max_tokens === null"
                placeholder="不限"
                type="number"
                min="5000"
                max="50000000" /></label
            ><label
              >新的开发轮次上限<input
                v-model.number="budgetDraft.max_rounds"
                type="number"
                min="1"
                max="20"
            /></label>
            <label>每个执行节点的累计工具步骤
              <input v-model.number="budgetDraft.max_node_steps" type="number" min="2" max="120" />
            </label>
            <label>每个节点的累计草稿检查次数
              <input v-model.number="budgetDraft.max_node_checks" type="number" min="1" max="20" />
            </label>
            <label>资料读取轮次
              <input v-model.number="budgetDraft.max_resource_rounds" type="number" min="1" max="60" />
            </label>
            <label v-if="budgetDraft.delivery_max_seconds !== undefined">实验总时长（秒）
              <input v-model.number="budgetDraft.delivery_max_seconds" type="number" min="1" max="604800" />
            </label>
            <label v-if="budgetDraft.delivery_max_evaluations !== undefined">声明求值总上限
              <input v-model.number="budgetDraft.delivery_max_evaluations" type="number" min="1" />
            </label>
          </div>
          <p class="field-hint">草稿检查次数按节点跨尝试累计，语法检查、短测和回归共享此额度；提交前检查另计。</p>
          <label v-if="!awaitingInput && !deliveryWaiting"
            ><input
              type="checkbox"
              v-model="budgetDraft.resume"
            />额度追加后继续执行</label
          >
          <div class="budget-toggles">
            <label
              ><input
                type="checkbox"
                :checked="budgetDraft.max_calls === null"
                @change="
                  (e: any) =>
                    (budgetDraft.max_calls = e.target.checked
                      ? null
                      : Math.max(60, run?.run.data.calls_reserved || 0))
                "
              />不限制调用次数</label
            ><label
              ><input
                type="checkbox"
                :checked="budgetDraft.max_tokens === null"
                @change="
                  (e: any) =>
                    (budgetDraft.max_tokens = e.target.checked
                      ? null
                      : Math.max(300000, run?.run.data.tokens_charged || 0))
                "
              />不限制 Token</label
            >
          </div></template
        >
        <template v-if="modal === 'graph-json'"
          ><p>
            可设置 complexity（simple / medium /
            complex）、uses_database、engineering_standards
            和完整节点结构。保存草稿后仍需校验并确认。
          </p>
          <textarea
            v-model="graphJson"
            rows="20"
            spellcheck="false"
          /></template
        ><template v-if="modal === 'project'"
          ><label
            >项目名称<input
              v-model="creationDraft.name"
              placeholder="例如：带可视化界面的待办清单" /></label
          ><label
            >你希望团队完成什么？<textarea
              v-model="creationDraft.task"
              rows="6"
              placeholder="描述目标、功能、约束和如何验收。无需替团队编写中间文档。"
            />
          </label>
          <div class="field-grid">
            <label
              >技术环境<select v-model="creationDraft.executor">
                <option value="python">Python</option>
                <option value="node">Node.js / 前端</option>
                <option value="java">Java / Maven</option>
              </select></label
            ><label
              >工程文档<select v-model="creationDraft.profile">
                <option value="adaptive">按任务规划（默认）</option>
                <option value="direct">直达实跑（代码预检 → 运行出图 → 总结）</option>
                <option value="standard">完整工程文档</option>
                <option value="light">轻量（合并设计）</option>
                <option value="patch">小修复（复用已有契约）</option>
              </select></label
            >
          </div>
          <label>协作架构<select v-model="creationDraft.orchestration">
            <option value="preplanned">预编排 · 领航规划后按依赖调度</option>
            <option value="on_demand">主模型按需调用 · 主智能体全程，按需委派只读专家（仅按任务规划）</option>
          </select></label>
          <template v-if="creationDraft.orchestration === 'on_demand'">
              <label class="budget-toggle"><input type="checkbox" v-model="creationDraft.require_delegation" />必须实际调用子智能体并取得成功回执</label>
              <label class="budget-toggle"><input type="checkbox" v-model="creationDraft.require_code_tests" />必须交付独立源码并通过回归测试</label>
            </template>
            <p class="field-hint">代码与配套文档按任务作为一个交付目标，不再选择互斥的产物模式。预编排按已确认的节点依赖组织责任；按需主节点统一负责并自行判断是否需要只读专家。两种架构都保留权限、预算和适用的独立验收门禁。</p>
          <label>交付验收方式<select v-model="creationDraft.delivery_mode">
            <option value="auto">自动判断</option><option value="required">必须实跑并校验成果</option><option value="code">仅验收代码</option>
          </select></label>
          <details><summary>测试冲突处理</summary>
            <label class="budget-toggle"><input type="checkbox" v-model="creationDraft.auto_correct_added_tests" />经独立核查确认后，自动纠正本轮新增的错误测试</label>
            <p class="field-hint">只限有证据支持的本轮新增测试；冻结基线、产品代码和原断言不在自动修改范围内。纠正后会重跑完整测试，失败仍保留原记录。</p>
          </details>
          <DeliveryFields v-if="creationDraft.executor !== 'java' || creationDraft.delivery_entry" v-model:entry="creationDraft.delivery_entry" v-model:outputs="creationDraft.delivery_outputs" v-model:config="creationDraft.execution_config" @valid="creationExecutionValid = $event" />
          <PublicSearchPermission v-model="creationDraft.public_search_permission" :legacy="creationDraft.allow_public_search" />
          <label
            >模型供应商<select
              v-model="creationDraft.provider_id"
              @change="
                creationDraft.model = '';
                creationDraft.reasoning_effort = '';
                creationDraft.context_input_tokens = null;
              "
            >
              <option v-for="p in boot.providers" :value="p.id">
                {{ p.data.name }}{{ p.data.has_key ? "" : " · 待配置" }}
              </option>
            </select></label
          >
          <div class="field-grid">
            <label
              >所用模型<ModelPicker
                v-model="creationDraft.model"
                :provider-id="creationDraft.provider_id" /></label
            ><label
              >思考强度<ReasoningPicker
                v-model="creationDraft.reasoning_effort"
                :provider-id="creationDraft.provider_id"
                :model="creationDraft.model"
                inherit-label="跟随供应商默认强度"
            /></label>
          </div>
          <details>
            <summary>预设运行额度</summary>
            <div class="field-grid">
              <TokenAmountInput v-model="creationDraft.context_input_tokens" label="项目上下文预算" placeholder="跟随供应商配置" />
              <TokenAmountInput :model-value="creationDraft.budget.output_tokens" @update:model-value="creationDraft.budget.output_tokens = $event ?? 8192" label="单次模型输出上限" :min="512" :max="262144" />
            </div>
            <div class="field-grid">
              <label
                >模型请求总上限<input
                  type="number"
                  v-model.number="creationDraft.budget.max_calls"
                  min="1"
                  max="10000"
                  :disabled="creationDraft.budget.max_calls === null"
                  placeholder="不限" /></label
              ><label
                >Token 总上限<input
                  type="number"
                  v-model.number="creationDraft.budget.max_tokens"
                  min="5000"
                  max="50000000"
                  :disabled="creationDraft.budget.max_tokens === null"
                  placeholder="不限"
              /></label>
            </div>
            <div class="budget-toggles">
              <label
                ><input
                  type="checkbox"
                  :checked="creationDraft.budget.max_calls === null"
                  @change="
                    (e: any) =>
                      (creationDraft.budget.max_calls = e.target.checked ? null : 60)
                  "
                />不限调用次数</label
              ><label
                ><input
                  type="checkbox"
                  :checked="creationDraft.budget.max_tokens === null"
                  @change="
                    (e: any) =>
                      (creationDraft.budget.max_tokens = e.target.checked
                        ? null
                        : 300000)
                  "
                />不限运行 Token</label
              >
            </div>
          </details>
          <details>
            <summary>导入已有项目与本地输出位置</summary>
            <label
              >源项目目录（可选）
              <div class="input-action">
                <input
                  v-model="creationDraft.source_directory"
                  placeholder="导入代码副本，保留原目录"
                /><button @click="browse('source_directory')">
                  <FolderOpen :size="16" />
                </button></div></label
            ><label
              >输出目录（留空自动创建）<input
                v-model="creationDraft.output_directory"
                placeholder="必须为空目录或尚不存在的目录"
            /></label>
          </details>
          <p class="field-hint">
            创建后补充团队规范和参考资料，由领航
            规划拓扑，再由你确认执行。默认隔离执行；本地运行需在项目设置中明确选择。
          </p></template
        >
        <template v-if="modal === 'proposal'"
          ><article
            class="assistant-markdown proposal-summary"
            v-html="
              chatHtml(
                proposal?.data.value.summary ||
                  proposal?.data.value.assessment ||
                  proposal?.data.value.rationale ||
                  '请检查下方角色分工和执行顺序。',
              )
            "
          ></article>
          <details v-if="proposal?.data.delivery?.delivery_outputs?.length">
            <summary>平台交付实跑 · {{ proposal.data.delivery.delivery_outputs.length }} 项必交文件</summary>
            <p>评审与回归通过后，平台执行交付入口并归档成果。</p>
            <p v-if="proposal.data.delivery.delivery_entry">运行入口 <code>{{ proposal.data.delivery.delivery_entry }}</code></p>
            <ul><li v-for="path in proposal.data.delivery.delivery_outputs" :key="path"><code>{{ path }}</code></li></ul>
          </details>
          <p v-if="!proposal?.data.check" class="field-hint">
            {{
              proposal?.data.action === "advise"
                ? "领航仅给出了审查说明，没有提交替换拓扑，因此无需应用。"
                : "此次响应缺少完整拓扑，尚不能应用；请重新规划或补充要求。"
            }}
          </p>
          <div
            v-for="issue in proposal?.data.value.issues"
            class="proposal-issue"
          >
            <strong
              >{{ issue.node_id || issue.id || "整体方案" }} ·
              {{
                (
                  {
                    high: "高优先级",
                    medium: "中优先级",
                    low: "低优先级",
                  } as any
                )[issue.severity] || issue.severity
              }}</strong
            >
            <p>{{ issue.problem || issue.finding || issue.description }}</p>
            <p>
              {{ issue.suggestion || issue.resolution || issue.recommendation }}
            </p>
          </div>
          <div
            v-if="proposal?.data.check"
            class="validation-result"
            :class="{ invalid: !proposal.data.check.valid }"
          >
            {{
              proposal.data.check.valid
                ? "建议图通过结构校验"
                : "建议图校验未通过"
            }}
            <p
              v-for="line in [
                ...proposal.data.check.errors,
                ...proposal.data.check.warnings,
              ]"
            >
              {{ line }}
            </p>
          </div>
          <div class="proposed-stages">
            <div
              v-for="n in (
                proposal?.data.value.graph ||
                proposal?.data.value.suggested_graph
              )?.nodes"
            >
              <strong>{{ n.title }}</strong><small
                >{{ n.agent_id }} · {{ n.mode }} · 依赖
                {{ n.depends_on.join("、") || "无" }}</small
              >
              <p>{{ n.role }}</p>
            </div>
          </div>
          <div class="proposal-feedback-section">
            <label class="proposal-feedback-label">
              <strong>与领航沟通调整此方案：</strong>
              <small>提出删减、增补或简化要求，让领航直接微调</small>
            </label>
            <div class="proposal-feedback-row">
              <input
                v-model="proposalFeedback"
                type="text"
                class="proposal-feedback-input"
                placeholder="例如：太复杂了，我只要现有代码预检、实验运行出图、总结报告 3 个节点..."
                :disabled="!!busy || active || published"
                @keydown.enter.prevent="adjustProposalWithFeedback"
              />
              <button
                type="button"
                class="primary"
                :disabled="!proposalFeedback.trim() || !!busy || active || published"
                @click="adjustProposalWithFeedback"
              >
                发送调整要求
              </button>
            </div>
          </div>
          <details>
            <summary>完整建议 JSON</summary>
            <pre>{{ JSON.stringify(proposal?.data.value, null, 2) }}</pre>
          </details></template
        >
        <template v-if="modal === 'version'"
          ><p>版本 {{ versionView.data.hash }}</p>
          <details v-for="change in versionView.data.changes">
            <summary>{{ change.status }} · {{ change.path }}</summary>
            <pre>{{ change.diff }}</pre>
          </details></template
        >        <template v-if="modal === 'revision'"
          ><p>
            如已有未交付的修改草稿，将把这次意见追加到草稿；否则基于当前交付创建一份。继承资料、模型和预算，可重新设计拓扑，旧交付记录保留。零散意见可先在草稿中累积，再统一运行。
          </p>
          <textarea
            v-model="feedback"
            rows="7"
            placeholder="哪些地方不满意？需要新增或调整什么？"
          />
        </template>
        <template v-if="modal === 'new-run' && newRunSource"
          ><p><strong>当前运行不能直接续跑：</strong>{{ newRunSource.blocker }}</p>
          <p>{{ newRunSource.next_step }}</p>
          <p>
            这一步只基于原任务准备一份新的运行草稿：保留原任务与已核验资料，不修改旧运行记录，不会自动启动，也不会消耗模型额度。请填写有限的新预算并在草稿中核对后再手动启动。
          </p>
          <label>原任务（可调整）<textarea v-model="newRunTask" rows="5" /></label>
          <p class="field-hint">
            将继承的可核验资料：{{ newRunDocuments.map(d => d.data.name).join('、') || '无' }}
          </p>
          <label>补充说明（可选）<textarea v-model="newRunNote" rows="3" placeholder="说明这次新运行要调整或注意的地方" /></label>
          <div class="field-grid">
            <label>请求总上限<input v-model.number="newRunMaxCalls" type="number" min="1" max="10000" /></label>
            <label>Token 总上限<input v-model.number="newRunMaxTokens" type="number" min="5000" max="50000000" /></label>
          </div>
          <p v-if="!newRunValid" class="risk-note">
            请填写不少于 5 个字符的任务，以及有效的有限预算（请求 1–10000，Token 5000–50000000）。
          </p>
        </template>
        <template v-if="modal === 'navigator-reanalysis'">
          <section v-if="currentReanalysis" class="navigator-reanalysis-preview">
            <p><strong>来源运行 {{ currentReanalysis.run_id.slice(0, 8) }}</strong> · 记录版本 {{ currentReanalysis.run_version }}</p>
            <p v-if="currentReanalysis.snapshot.state === 'verified_delivery'">
              已确认的交付快照：{{ currentReanalysis.snapshot.revision || '—' }}。只作为分析参考，不会自动切回。
            </p>
            <p v-else class="risk-note">未核实可复用的快照。只以已确认的原任务和平台记录为依据，不复用未核实状态。</p>
            <p v-if="currentReanalysis.receipts">
              草稿版本：{{ currentReanalysis.receipts.saved_revision ?? '未知' }} ·
              编辑回执：{{ currentReanalysis.receipts.edit_receipt.state === 'matches_saved_revision' ? '与保存版本匹配' : '缺失或未核实' }} ·
              检查回执：{{ currentReanalysis.receipts.check_receipt.state === 'matches_saved_revision' ? '仅适用于所记录版本' : '缺失或未核实' }}
            </p>
            <p v-else>没有可确认的编辑或检查回执。</p>
            <p v-if="currentReanalysis.unknown_effects" class="risk-note">有操作结果未明，先核对记录，不重放旧操作。</p>
            <p>这一步只预览。不回滚文件、不猜测旧操作、不启动任务。后续要运行新方案，必须单独确认有限次数和 Token 限额。</p>
            <label>准备给领航的问题<textarea :value="currentReanalysis.prepared_instruction" readonly rows="5" /></label>
          </section>
          <p v-else>当前运行或版本已变化。请关闭并重新预览。</p>
        </template>
        <template v-if="modal === 'repair-delivery'">
          <p v-if="run?.run.data.message"><strong>当前运行状态：</strong>{{ run.run.data.message }}</p>
          <p v-if="deliveryCheck?.error">
            <strong>{{ deliveryEvidenceScope === 'current' ? '当前候选的交付记录：' : deliveryEvidenceScope === 'historical' ? '历史候选的交付记录（仅供参考，当前候选未由此记录验证）：' : '交付记录（候选归属未知）：' }}</strong>
            {{ deliveryCheck.error }}
          </p>
          <p v-if="currentStatus === 'waiting_provider'" class="risk-note">
            {{ run?.run.data.message }}
            <button v-if="run?.can_switch_model" class="small" type="button" @click="openRunModel">切换本次运行模型</button>
          </p>
          <p v-if="run?.delivery?.blocked_by_repair_round">第 {{ run.delivery.blocked_by_repair_round }} 轮已有未验收的修复草稿。平台会继续该轮的修复。</p>
          <p v-if="deliveryRepairToolBudget">
            本节点已用 {{ deliveryRepairToolBudget.used }} / {{ deliveryRepairToolBudget.limit }} 个工具步骤。
            <button v-if="deliveryRepairToolBudget.limit - deliveryRepairToolBudget.used <= 1" class="small" type="button" @click="openBudget">追加运行预算</button>
          </p>
          <p>沿用当前冻结候选和已完成阶段，从交付失败处继续开发。</p>
          <label>交付修复要求<textarea v-model="instruction" rows="5" placeholder="填写需要修复的入口、产物路径或验收失败项" /></label>
          <label v-if="run?.delivery?.blocked_by_repair_round">
            <input v-model="continueSavedDeliveryDraft" type="checkbox" />按上述要求直接继续已保存的修复草稿
          </label>
        </template>
        <template v-if="modal === 'resume'"
          ><p v-if="run">
            <strong
              >{{ awaitingInput ? "当前运行 " : "恢复运行 "
              }}{{ run.run.id.slice(0, 8) }}</strong
            ><br />开始
            {{ timeLabel(run.telemetry?.started_at || run.run.created_at) }} ·
            已完成 {{ completed }} 个阶段<br />{{ run.run.data.message }}
          </p>
          <p v-if="awaitingInput">
            节点在等待你的答复。答复后，该节点会继续处理，已完成的工作会保留。
          </p>
          <p v-else>
            将沿用已确认的拓扑和已完成的阶段。失败或中断的节点会发起新的模型请求，之前的可见输出、耗时和预算记录会保留。
          </p>
          <section v-if="unknownModelCalls.length" class="risk-note">
            <p>部分模型调用结果未知。请先核对原调用和已保留的用量预留，再决定是否继续。</p>
            <div class="button-row">
              <button v-for="call in unknownModelCalls" :key="call.id" class="small" type="button"
                :disabled="!!busy" @click="task('打开调用记录', () => showContext(call.id, 'output'))">
                查看原调用 {{ call.id.slice(0, 8) }}
              </button>
            </div>
          </section>
          <p v-if="!awaitingInput" class="risk-note">
            追加指令可能与既有设计、契约或上游产物冲突。涉及功能或结构变化，建议使用“提出修改”建立新轮次。
          </p>
          <div v-if="run?.test_correction_targets?.length">
            <p>如果错误在新增测试中，填写要求后选择「退回测试节点纠正」。平台会用同一份冻结源码重新执行完整回归。</p>
            <ul><li v-for="path in run.test_correction_targets" :key="path">{{ path }}</li></ul>
          </div>
          <div v-if="localDocumentQuestions.length" class="button-row">
            <button v-for="[nodeId, pages] in localDocumentQuestions" :key="nodeId" type="button" :disabled="!!busy" @click="readLocalDocument(nodeId)">让节点读取已有原页（{{ pages.length }} 页）</button>
          </div>
          <section v-for="decision in pendingDecisions" :key="decision.id ?? decision.nodeId" class="node-decision">
            <strong>{{ decision.requested_by }} · {{ decision.question }}</strong>
            <p v-if="decision.reason">{{ decision.reason }}</p>
            <p v-if="decision.permission"><strong>公开检索查询</strong> <code>{{ decision.permission.query }}</code></p>
            <ul v-if="decision.sources?.length">
              <li v-for="source in decision.sources" :key="source.id">
                <a :href="source.url" target="_blank" rel="noopener noreferrer">{{ source.title }}</a>
                <p>{{ source.excerpt }}</p>
              </li>
            </ul>
            <ul v-if="decision.options.length">
              <li v-for="option in decision.options" :key="option">
                <button v-if="decision.id" type="button" :aria-pressed="decisionReplies[decision.id] === option" @click="decisionReplies[decision.id] = option">{{ option }}</button>
                <template v-else>{{ option }}</template>
              </li>
            </ul>
            <ReplyAttachments v-if="decision.id && !decision.permission && project"
              :key="`${run?.run.id}:${decision.id}`" :project-id="project.id" :disabled="!!busy || uploadingReply"
              :model-value="decisionFiles[decision.id] ?? []"
              @update:model-value="decisionFiles[decision.id!] = $event" @uploading="uploadingReply = $event">
              <label>答复<textarea v-model="decisionReplies[decision.id]" rows="3" /></label>
            </ReplyAttachments>
          </section>
          <ReplyAttachments v-if="!numberedDecisions.length && awaitingInput && project"
            :key="run?.run.id" v-model="legacyReplyFiles" :project-id="project.id"
            :disabled="!!busy || uploadingReply" @uploading="uploadingReply = $event">
            <label>待确认事项的答复<textarea v-model="instruction" rows="5" /></label>
          </ReplyAttachments>
          <label v-else-if="!numberedDecisions.length">本次追加指令（可选）<textarea v-model="instruction" rows="5" /></label>
          <label v-if="!numberedDecisions.length && !awaitingInput && !active && instruction.trim()">
            <input type="checkbox" v-model="retryNodesOnly" />仅发给本次重试的节点
          </label>
          <section v-if="!numberedDecisions.length && !active && unknownTools.length">
            <p>这些工具未能确认执行结果。核对文件或日志后，可允许重试。</p>
            <label v-for="tool in unknownTools" :key="tool.id">
              <input type="checkbox" v-model="retryToolSteps" :value="tool.id" />允许重试 {{ tool.title }} · {{ tool.actions }}
            </label>
          </section>
        </template>
        <template v-if="modal === 'interrupt'"
          ><p>
            将停止当前节点的模型请求或测试进程，保留已接收的部分输出。已发送到供应商的请求可能仍计费。检查上下文后可追加指令并恢复。
          </p></template
        >
        <template v-if="modal === 'cancel'"
          ><p>终止本次模型与测试任务，保留已完成的文档和执行记录。</p></template
        >
        <template v-if="modal === 'run-diagnostics' && run">
          <p>
            运行 {{ run.run.id.slice(0, 8) }} ·
            {{ statusNames[currentStatus] || currentStatus }}
          </p>
          <p class="run-diagnostic-message">{{ run.run.data.message }}</p>
          <section v-if="deliveryCheck">
            <h3>{{ deliveryCheck.review_version ? '最终 Word 交付' : '交付入口实跑' }}</h3>
            <p><code>{{ deliveryCheck.entry || deliveryCheck.review_version }}</code> · {{ deliveryCheck.passed ? "通过" : deliveryCheck.blocking === "environment" ? "未能执行（环境）" : "未通过" }}</p>
            <p v-if="deliveryCheck.error">{{ deliveryCheck.error }}</p>
            <p v-if="(deliveryCheck.consecutive_failures ?? 0) > 1">同类失败连续出现 {{ deliveryCheck.consecutive_failures }} 次。</p>
            <dl v-if="Object.keys(deliveryCheck.path_suggestions || {}).length">
              <template v-for="(actual, expected) in deliveryCheck.path_suggestions" :key="expected">
                <dt>要求 <code>{{ expected }}</code></dt>
                <dd>实跑写出 <code>{{ actual }}</code></dd>
              </template>
            </dl>
            <p v-if="deliveryCheck.missing.length">缺失产物 {{ deliveryCheck.missing.join('、') }}</p>
            <ul v-if="deliveryCheck.batches?.length">
              <li v-for="batch in deliveryCheck.batches" :key="batch.id">{{ batch.id }} · {{ { passed: '通过', reused: '已恢复', failed: '未通过' }[batch.status] }}</li>
            </ul>
            <div class="button-row">
              <template v-for="item in deliveryCheck.outputs" :key="item.path">
                <a v-if="item.download && project" :href="'/api/projects/' + project.id + '/delivery-file?path=' + encodeURIComponent(item.artifact)">{{ item.path }} · 下载</a>
                <button v-else @click="modal = ''; openFile(item.artifact)">{{ item.path }}</button>
              </template>
              <button v-if="deliveryCheck.log" @click="modal = ''; openFile(deliveryCheck.log!)">{{ deliveryCheck.log_truncated ? '实跑原始日志（已截断）' : '实跑原始日志' }}</button>
            </div>
          </section>
          <section v-if="experimentJobs.length">
            <h3>实验任务日志</h3>
            <div class="button-row">
              <button v-for="job in experimentJobs" :key="job.id" :disabled="!!busy" @click="readExperimentLog(job.id)">{{ job.batch }} · {{ job.id.slice(0, 8) }}</button>
            </div>
            <template v-if="experimentLog?.runId === run.run.id">
              <p>{{ experimentStatus[experimentLog.status] }} · 已读取 {{ experimentLog.offset }} 字节</p>
              <pre style="max-height: 18rem; overflow: auto; white-space: pre-wrap">{{ experimentLog.text || '暂无输出' }}</pre>
              <button :disabled="!!busy" @click="readExperimentLog(experimentLog.id)">读取后续日志</button>
            </template>
          </section>
          <ul v-if="evidence?.diagnostic?.length" class="run-diagnostic-lines">
            <li v-for="line in evidence.diagnostic" :key="line">
              <code>{{ line }}</code>
            </li>
          </ul>
          <div class="button-row">
            <button
              v-if="evidence?.summary"
              @click="
                modal = '';
                openFile(evidence.summary!);
              "
            >
              成果与阶段汇总
            </button>
            <button
              v-if="evidence?.usage"
              @click="
                modal = '';
                openFile(evidence.usage!);
              "
            >
              {{ currentStatus === "passed" ? "使用说明" : "候选使用说明" }}
            </button>
            <button
              v-if="evidence?.test_log"
              @click="
                modal = '';
                openFile(evidence.test_log!);
              "
            >
              测试原始日志
            </button>
            <button
              v-for="report in evidence?.review_reports"
              :key="report.path"
              @click="
                modal = '';
                openFile(report.path);
              "
            >
              {{ report.title }}报告
            </button>
            <button
              v-for="check in evidence?.supplemental_checks"
              :key="check.path"
              @click="
                modal = '';
                openFile(check.path);
              "
            >
              {{ check.title || "补测证据" }}
            </button>
          </div>
        </template>
        <template v-if="modal === 'run-delivery' && run?.delivery">
          <p>平台会用冻结候选 <code>{{ run.run.data.candidate_version.slice(0, 12) }}</code> 实跑并校验成果，沿用该候选的验收记录。</p>
          <p>执行环境 {{ run.delivery.config.executor }} · {{ run.delivery.config.execution_mode === 'trusted_local' ? '可信本地执行' : '隔离环境' }}</p>
          <section v-if="deliveryCheck && !deliveryCheck.passed" class="risk-note">
            <p>{{ deliveryCheck.error || `上次实跑缺少 ${deliveryCheck.missing.length} 项必交成果` }}</p>
            <p v-if="deliveryCheck.next_action">{{ deliveryCheck.next_action }}</p>
            <button v-if="canRepairDelivery" class="small" :disabled="!!busy" @click="openDeliveryRepair">继续修复交付</button>
          </section>
          <OperationProgress v-if="deliveryPlanJob" :job-id="deliveryPlanJob" :show-output="false" @completed="completeDeliveryPlan" @failed="deliveryPlanFailed" />
          <p v-else-if="deliveryPlanPending" role="status">正在请领航读取冻结候选并准备实跑配置…</p>
          <p v-if="deliveryPlanError" class="error-text" role="alert">{{ deliveryPlanError }}</p>
          <div v-if="deliveryPlanSummary && !deliveryPlanPending" class="assistant-markdown" v-html="renderMarkdown(deliveryPlanSummary)" />
          <div v-if="!deliveryPlanPending" class="button-row">
            <button class="small" :disabled="!!busy" @click="prepareDeliveryPlan(true)">让领航重新核对</button>
            <button v-if="!showDeliveryFields" class="quiet small" @click="showDeliveryFields = true">手动调整实跑配置</button>
          </div>
          <DeliveryFields v-if="showDeliveryFields" open v-model:entry="deliveryDraft.delivery_entry" v-model:outputs="deliveryDraft.delivery_outputs" v-model:config="deliveryDraft.execution_config" @valid="deliveryDraftValid = $event" :disabled="!!busy || deliveryPlanPending" />
        </template>
        <p v-if="modal === 'development-only'">代码验收通过后，平台会冻结候选并等待确认实跑配置。生成并校验全部必交成果后才会标记交付。</p>
        <template v-if="modal === 'verify-candidate' && run">
          <p>将用本地配置的 Python 验收入口复跑原测试，结果记录在当前运行。</p>
          <p>
            候选版本
            <code>{{ run.run.data.candidate_version?.slice(0, 12) }}</code> ·
            测试在快照副本里执行，无模型调用。
          </p>
        </template>
        <template v-if="modal === 'archive-run' && run">
          <p>
            移除 {{ run.run.id.slice(0, 8) }} ·
            {{ timeLabel(run.telemetry?.started_at || run.run.created_at) }}？
          </p>
          <p>
            运行将从下拉列表移除。产物、日志和用量会保留，可在「已移除的运行」恢复。
          </p>
        </template>
        <template v-if="modal === 'archived-runs'">
          <p v-if="!detail?.archived_runs?.length">暂无已移除的运行。</p>
          <div
            v-for="r in detail?.archived_runs"
            :key="r.id"
            class="history-item"
          >
            <span
              >{{ r.id.slice(0, 8) }} ·
              {{ statusNames[r.data.status] || r.data.status }} ·
              {{ timeLabel(r.data.started_at || r.created_at) }}</span
            >
            <button :disabled="!!busy" @click="setRunArchived(r.id, false)">
              恢复到列表
            </button>
            <button
              :disabled="!!busy"
              class="quiet danger"
              @click="previewRunPurge(r.id)"
            >
              永久删除…
            </button>
          </div>
        </template>
        <template v-if="modal === 'purge-run' && runPurgePreview">
          <p>
            将永久删除运行
            {{ runPurgePreview.id.slice(0, 8) }}
            的记录及其专用目录。此操作不可恢复。
          </p>
          <p class="purge-run-path">
            <code>{{ runPurgePreview.path }}</code>
          </p>
          <p v-if="!runPurgePreview.exists">这个目录在本机已不存在。</p>
        </template>
        <template v-if="modal === 'document'"
          ><label
            >资料名称<input
              v-model="documentForm.name"
              :disabled="active || !!documentVisual" /></label>
          <div v-if="documentVisual" class="button-row">
            <button type="button" :aria-pressed="!documentTextMode" @click="documentTextMode = false">原页预览</button>
            <button type="button" :aria-pressed="documentTextMode" @click="documentTextMode = true">可检索文本</button>
            <a :href="'/api' + documentVisual + '?download=true'">下载原件</a>
          </div>
          <template v-if="documentVisual && !documentTextMode">
            <div class="button-row" v-if="documentPageCount">
              <button type="button" :disabled="documentPage <= 1" @click="documentPage--">上一页</button>
              <label>页码 <input type="number" :value="documentPage" min="1" :max="documentPageCount" @change="documentPage = Math.min(documentPageCount, Math.max(1, Number(($event.target as HTMLInputElement).value) || 1))" /></label>
              <span>共 {{ documentPageCount }} {{ documentPageLabel }}</span>
              <button type="button" :disabled="documentPage >= documentPageCount" @click="documentPage++">下一页</button>
              <button type="button" :disabled="!!busy" title="使用项目的视觉模型，消耗模型额度" @click="transcribeDocumentPage">{{ /^(png|jpe?g|webp)$/.test(documentVisualKind) ? '智能体描述原图' : '智能体转写本页' }}</button>
            </div>
            <img v-if="documentPageCount" :src="'/api' + documentVisual + '?page=' + documentPage" :alt="`第 ${documentPage} ${documentPageLabel}原图`" style="display: block; max-width: 100%; margin: 10px auto; border: 1px solid #dfe5f0" />
            <section v-if="pdfTranscription?.key === pdfKey">
              <h3>共享视觉转写 · 可对照原页核验</h3>
              <div class="assistant-markdown" v-html="renderMarkdown(pdfTranscription.markdown)" />
            </section>
          </template>
          <label v-if="documentTextMode"
            >{{ documentVisual ? '可检索文本（公式和图表以原页为准）' : '资料正文' }}<textarea
              v-model="documentForm.text"
              rows="17"
              :disabled="active || published"
            />
          </label>
          <p class="field-hint">
            保存为不可变的新版本，不覆盖旧资料；运行中的项目暂不可修改资料。
          </p></template
        >
        <template v-if="modal === 'folder' || modal === 'project-folder'"
          ><div class="input-action">
            <input
              v-model="folderInput"
              @keydown.enter="
                listFolder(folderInput).catch((e: any) => tell(e.message))
              "
            /><button
              @click="
                listFolder(folderInput).catch((e: any) => tell(e.message))
              "
            >
              打开
            </button>
          </div>
          <button class="folder-row" @click="listFolder(folder.parent)">
            .. 上级目录</button
          ><button
            v-for="f in folder?.folders"
            class="folder-row"
            @click="listFolder(f.path)"
          >
            <FolderOpen :size="16" />{{ f.name }}
          </button></template
        >
      </div>
      <footer>
        <button v-if="modal === 'run-delivery'" class="primary" :disabled="!!busy || deliveryPlanPending || !deliveryDraftValid || !deliveryDraft.delivery_entry || !deliveryDraft.delivery_outputs?.length" @click="submitDeliveryRun">确认实跑并归档成果</button>
        <button v-if="modal === 'development-only'" class="primary" :disabled="!!busy" @click="modal = ''; start(true)">确认先执行开发和代码验收</button>
        <button
          v-if="modal === 'verify-candidate'"
          class="primary"
          :disabled="!!busy"
          @click="verifyCandidate"
        >
          开始复验
        </button>
        <button
          v-if="modal === 'run-model'"
          class="primary"
          :disabled="!!busy || !runModelDraft.provider_id || !run?.can_switch_model"
          @click="saveRunModel"
        >保存本次模型</button>
        <button
          v-if="modal === 'budget'"
          class="primary"
          :disabled="!!busy || !Number.isInteger(budgetDraft.max_node_checks) || budgetDraft.max_node_checks! < 1 || budgetDraft.max_node_checks! > 20"
          @click="extendBudget"
        >
          确认追加预算</button
        ><button
          v-if="modal === 'proposal' && proposal?.data.status !== 'applied'"
          class="quiet"
          @click="
            post('/proposals/' + proposal.id + '/dismiss').then(
              () => (modal = ''),
            )
          "
        >
          放弃本方案</button
        ><span
          v-if="modal === 'proposal' && proposalBlockReason"
          class="proposal-block-reason"
          >{{ proposalBlockReason }}</span
        >
        <button
          v-if="
            modal === 'proposal' &&
            (proposal?.data.action !== 'advise' || !!proposal?.data.check) &&
            (!proposal?.data.check?.valid ||
              proposal?.data.status === 'dismissed')
          "
          :disabled="!!busy || active || published"
          @click="plan('design', true)"
        >
          修复并重新校验
        </button>
        <button @click="modal = ''">关闭</button
        ><button
          v-if="modal === 'archive-run' && run"
          class="danger"
          :disabled="!!busy || !canArchiveRun"
          @click="setRunArchived(run.run.id, true)"
        >
          确认移除</button
        ><button
          v-if="modal === 'graph-json'"
          class="primary"
          :disabled="isOnDemand"
          @click="
            () => {
              try {
                if (isOnDemand) throw Error('主模型按需调用使用平台固定拓扑，不可改写');
                const g = JSON.parse(graphJson);
                if (!Array.isArray(g.nodes)) throw Error('需要 nodes 数组');
                changeGraph(g);
                modal = '';
              } catch (e: any) {
                tell(e.message);
              }
            }
          "
        >
          应用草稿</button
        ><button
          v-if="modal === 'project'"
          class="primary"
          :disabled="!!busy || !creationDraft.name || creationDraft.task.length < 5 || !creationExecutionValid"
          @click="create"
        >
          创建项目 <ArrowUpRight :size="15" /></button
        ><button
          v-if="
            modal === 'proposal' &&
            (proposal?.data.action !== 'advise' || !!proposal?.data.check)
          "
          class="primary"
          :disabled="!!busy || !!proposalBlockReason"
          @click="adopt"
        >
          {{
            proposal?.data.status === "applied"
              ? "已应用"
              : "应用到当前开发版本"
          }}</button
        ><button
          v-if="modal === 'version' && project"
          @click="openVersionDownload(project.id, versionView.id)"
        >下载交付快照</button
        ><button
          v-if="modal === 'version'"
          class="primary"
          :disabled="!!busy"
          @click="
            task('创建版本分支', async () => {
              const p = await post(
                '/projects/' +
                  project!.id +
                  '/versions/' +
                  versionView.id +
                  '/branch',
              );
              modal = '';
              projects = await api('/projects');
              await choose(p.id);
              editBrief();
              tell('已从该版本创建独立项目');
            })
          "
        >
          从此版本继续</button
        >        <button
          v-if="modal === 'revision'"
          class="primary"
          :disabled="!!busy || feedback.trim().length < 2"
          @click="revise"
        >
          创建修改轮次</button
        ><button
          v-if="modal === 'new-run'"
          class="primary"
          :disabled="!!busy || !newRunValid"
          @click="confirmNewRun"
        >
          准备新运行草稿</button
        ><button v-if="modal === 'navigator-reanalysis' && currentReanalysis" class="primary" type="button"
          @click="prepareNavigatorReanalysisQuestion">填入领航问题（不发送）</button
        ><button v-if="modal === 'repair-delivery'" class="primary" :disabled="!!busy || !instruction.trim()" @click="control('repair_delivery')">确认并继续修复</button><button
          v-if="modal === 'resume' && run?.test_correction_targets?.length"
          class="primary"
          :disabled="!!busy || !instruction.trim()"
          @click="control('correct_tests')"
        >
          退回测试节点纠正</button
        ><button
          v-if="modal === 'resume'"
          :class="{ primary: !run?.test_correction_targets?.length }"
          :disabled="!!busy || uploadingReply || (awaitingInput && (numberedDecisions.length ? !Object.keys(submittedReplies).length : !instruction.trim() && !legacyReplyFiles.length && !retryOnlyUnknownWaiters))"
          @click="control('resume')"
        >
          {{ awaitingInput ? (retryOnlyUnknownWaiters && !instruction.trim() && !legacyReplyFiles.length ? "确认工具重试并继续" : "提交答复") : run?.test_correction_targets?.length ? "按原流程继续" : "继续运行" }}</button
        ><button
          v-if="modal === 'purge-run'"
          class="danger"
          :disabled="!!busy"
          @click="purgeArchivedRun"
        >
          永久删除运行与文件</button
        ><button
          v-if="modal === 'interrupt'"
          class="danger"
          @click="control('interrupt')"
        >
          确认中断节点</button
        ><button
          v-if="modal === 'cancel'"
          class="danger"
          @click="control('cancel')"
        >
          确认终止</button
        ><button
          v-if="modal === 'document' && documentTextMode"
          class="primary"
          :disabled="!!busy || active"
          @click="saveDocument"
        >
          保存新版本</button
        ><button
          v-if="modal === 'folder' || modal === 'project-folder'"
          class="primary"
          @click="selectFolder"
        >
          选择此目录
        </button>
      </footer>
    </section>
  </div>
  <div
    v-if="callView"
    class="modal-backdrop"
    @click.self="callView = undefined"
  >
    <section class="modal wide context-modal">
      <header>
        <div>
          <span class="section-eyebrow">ACTUAL MODEL CONTEXT</span>
          <h2>
            {{ contextPart === "input" ? "真实请求上下文" : "模型可见输出" }}
          </h2>
          <p>
            {{ callView.model }} · {{ inspectionProgress?.label || callView.status }}
            <template v-if="callView.requested_output_token_limit != null">
              · {{ callView.requested_output_token_limit === 0 ? '自动' : '指定' }}输出上限 {{ callView.output_token_limit ? callView.output_token_limit.toLocaleString() + ' Token' : '由供应商决定' }}
            </template> · 思考
            {{ callView.reasoning_effort || "auto" }}
            <template v-if="contextPart === 'input'"> · {{ callView.total.toLocaleString() }}</template>
          </p>
        </div>
        <button class="icon-button" @click="callView = undefined">
          <X :size="20" />
        </button>
      </header>
      <div class="modal-body">
        <div v-if="inspectionRecord?.data.error_category === 'provider_outcome_unknown'" class="risk-note">
          <p>{{ "供应商请求结果未确认，不展示未经校验的内容。" }}</p>
          <p v-if="inspectionRecord.data.characters > 0">{{ "已保留部分输出，但不展示未经校验的正文。" }}</p>
          <p v-if="inspectionRecord.data.usage_known === false && inspectionRecord.data.reservation_tokens != null">
            {{ "用量尚未确认；运行预算保留" }} {{ inspectionRecord.data.reservation_tokens.toLocaleString() }} Token.
          </p>
        </div>
        <ModelActivity
          v-if="contextPart === 'output' && inspectionProgress"
          :call-id="callView.id" :progress="inspectionProgress" :parsed="inspectionParsed"
          @open-file="
            (path) => {
              callView = undefined;
              openFile(path);
            }
          "
        />
        <pre v-else-if="contextPart === 'input'">{{ callView.content }}</pre>
        <button
          v-if="contextPart === 'input' && Array.from(callView.content || '').length < callView.total"
          @click="moreContext"
        >
          加载更多
        </button>
      </div>
      <footer>
        <small>展示实际发送的提示与模型返回的可见文本。</small
        ><button
          @click="
            showContext(
              callView.id,
              contextPart === 'input' ? 'output' : 'input',
            )
          "
        >
          切换到{{ contextPart === "input" ? "输出" : "输入" }}
        </button>
      </footer>
    </section>
  </div>
</template>
