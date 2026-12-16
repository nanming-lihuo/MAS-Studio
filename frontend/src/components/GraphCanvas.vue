<script setup lang="ts">
import { computed, watch, ref } from "vue";
import { VueFlow, Handle, Position, MarkerType } from "@vue-flow/core";
import { Background } from "@vue-flow/background";
import { Controls } from "@vue-flow/controls";
import {
  FileText,
  Code2,
  ShieldCheck,
  FlaskConical,
  Database,
  Layers,
  Users,
  GitBranch,
} from "lucide-vue-next";
import type { Graph, Stage, RecordData } from "../types";
import { stageNames, statusNames, nodeRunStatus } from "../types";
import { delegationViews } from "../delegationViews";
import type { CallProgress } from "../liveCallProgress";
const props = defineProps<{
  graph: Graph;
  runtime?: RecordData[];
  activity?: Record<string, { type: string; at: string; data: any }>;
  callProgress?: Map<string, CallProgress[]>;
  readonly?: boolean;
  selected?: string;
  caption?: string;
  runtimeRound?: number;
}>();
const emit = defineEmits<{
  (e: "change", value: Graph): void;
  (e: "select", value: string): void;
  (e: "edge", value: { source: string; target: string }): void;
}>();
const selectedEdge = ref<{ source: string; target: string } | null>(null);
const icons: any = {
  implementation: Code2,
  review: ShieldCheck,
  artifact_review: ShieldCheck,
  tests: FlaskConical,
  database: Database,
  architecture: Layers,
};
const nodes = ref<any[]>([]);
const edges = ref<any[]>([]);
const statuses = computed(() => {
  const result: any = {};
  for (const r of props.runtime || [])
    if (!r.data.member_of) result[r.data.stage_id] = { ...r.data, runtimeId: r.id };
  return result;
});
// Activity events are keyed by node record id; the canvas uses stage ids.
const activities = computed(() => {
  const result: any = {};
  for (const r of props.runtime || []) {
    if (r.data.member_of) continue;
    const item = props.activity?.[r.id];
    if (item) result[r.data.stage_id] = item;
  }
  return result;
});
const delegations = computed(() =>
  delegationViews(props.runtime || [], props.runtimeRound),
);
function activityLabel(activity?: { type: string; data: any }): string {
  if (!activity) return "";
  const d = activity.data || {};
  const operations = Array.isArray(d.operations) ? d.operations.join("、") : "";
  let text = "";
  switch (activity.type) {
    case "call.started": text = "模型调用中…"; break;
    case "call.completed": text = "模型已返回"; break;
    case "call.failed": text = (d.status === "interrupted" ? "模型调用已中断" : "模型调用失败：") + (d.error || ""); break;
    case "call.budget_released": text = "释放调用预留用量"; break;
    case "node.started": text = "开始执行"; break;
    case "node.tool_started": text = "执行：" + (operations || d.message || ""); break;
    case "node.tool_result": text = "工具完成：" + (operations || ""); break;
    case "node.resource_read": text = "读取：" + (d.message || ""); break;
    case "test.command_started":
    case "test.submission_command_started": {
      const command = Array.isArray(d.command) ? d.command.join(" ") : "";
      text = "执行命令：" + (command || d.message || "");
      break;
    }
    case "orchestration.delegate_started": text = "委派专家：" + (d.expert_role || ""); break;
    case "orchestration.delegated": text = "专家已返回建议"; break;
    case "orchestration.delegate_failed": text = "专家调用失败"; break;
    case "orchestration.delegate_cancelled": text = "专家调用已取消"; break;
    case "output.retry": text = "纠正输出格式"; break;
    default: text = d.message || activity.type;
  }
  return text.length > 64 ? text.slice(0, 64) + "…" : text;
}
function refresh() {
  const levels: Record<string, number> = {};
  const groups: Record<number, number> = {};
  for (let i = 0; i <= props.graph.nodes.length; i++)
    for (const n of props.graph.nodes) {
      if (
        levels[n.id] === undefined &&
        n.depends_on.every((d) => levels[d] !== undefined)
      )
        levels[n.id] = n.depends_on.length
          ? Math.max(...n.depends_on.map((d) => levels[d])) + 1
          : 0;
    }
  nodes.value = props.graph.nodes.map((n) => {
    const level = levels[n.id] || 0;
    const row = groups[level] || 0;
    groups[level] = row + 1;
    return {
      id: n.id,
      type: "stage",
      position:
        n.position && n.position.x !== undefined
          ? n.position
          : { x: level * 245 + 30, y: row * 135 + 90 },
      data: {
        ...n,
        status: nodeRunStatus(statuses.value[n.id]),
        telemetry: statuses.value[n.id]?.telemetry,
        activity: activities.value[n.id],
        runtimeId: statuses.value[n.id]?.runtimeId,
      },
      draggable: !props.readonly,
      connectable: !props.readonly,
      selected: n.id === props.selected,
    };
  });
  edges.value = props.graph.nodes.flatMap((n) =>
    n.depends_on.map((d) => ({
      id: d + "__" + n.id,
      source: d,
      target: n.id,
      type: "smoothstep",
      animated: statuses.value[n.id]?.status === "running",
      style: { stroke: "#b8c1ce", strokeWidth: 1.5 },
      markerEnd: MarkerType.ArrowClosed,
    })),
  );
  // 动态委派节点：挂在负责人下方，虚线连出，状态随运行轮询刷新。
  delegations.value.forEach((item) => {
    const owner = nodes.value.find((n) => n.id === item.ownerStage);
    const stageId = item.data.stage_id;
    const siblingIndex = delegations.value
      .filter((candidate) => candidate.ownerStage === item.ownerStage)
      .indexOf(item);
    nodes.value.push({
      id: stageId,
      type: "stage",
      position: owner
        ? {
            x: owner.position.x + (siblingIndex % 2) * 245,
            y: owner.position.y + 150 + Math.floor(siblingIndex / 2) * 145,
          }
        : { x: 30 + (siblingIndex % 2) * 245, y: 90 + (props.graph.nodes.length + Math.floor(siblingIndex / 2)) * 145 },
      data: {
        id: stageId,
        kind: "report",
        title: item.data.title || "按需委派专家",
        role: "只读核查",
        agent_id: item.data.definition?.agent_id || "expert",
        delegated: true,
        status: item.status,
        telemetry: item.data.telemetry,
        activity: activities.value[stageId],
        runtimeId: props.runtime?.find(record => record.data === item.data)?.id,
      },
      draggable: false,
      connectable: false,
      selectable: true,
    });
    edges.value.push({
      id: item.ownerStage + "__delegate__" + stageId,
      source: item.ownerStage,
      target: stageId,
      type: "smoothstep",
      animated: item.data.status === "running",
      style: { stroke: "#8a7fd4", strokeWidth: 1.4, strokeDasharray: "6 4" },
      markerEnd: MarkerType.ArrowClosed,
    });
  });
}
watch(() => [props.graph, props.runtime, props.runtimeRound, props.selected], refresh, {
  immediate: true,
  deep: true,
});
function moved(event: any) {
  if (props.readonly) return;
  const graph = JSON.parse(JSON.stringify(props.graph)) as Graph;
  const node = graph.nodes.find((n) => n.id === event.node.id);
  if (node) {
    node.position = event.node.position;
    emit("change", graph);
  }
}
function removeEdge() {
  if (!selectedEdge.value) return;
  const g = JSON.parse(JSON.stringify(props.graph)) as Graph;
  const n = g.nodes.find((n) => n.id === selectedEdge.value?.target);
  if (n) {
    n.depends_on = n.depends_on.filter((d) => d !== selectedEdge.value?.source);
    emit("change", g);
  }
  selectedEdge.value = null;
}
</script>
<template>
  <div class="graph-canvas">
    <div class="canvas-badge">
      <span class="live-dot"></span
      >{{ caption || (readonly ? "运行拓扑" : "工作流画布")
      }}<span class="divider">/</span>{{ graph.nodes.length }} 个阶段<span
        v-if="delegations.length"
        class="divider"
        >/ {{ delegations.length }} 项按需委派</span
      >
    </div>
    <VueFlow
      v-model:nodes="nodes"
      v-model:edges="edges"
      :fit-view-on-init="true"
      :min-zoom="0.2"
      :max-zoom="1.8"
      :delete-key-code="null"
      :nodes-connectable="!readonly"
      @node-click="(e: any) => emit('select', e.node.id)"
      @node-drag-stop="moved"
      @connect="
        (e: any) => emit('edge', { source: e.source, target: e.target })
      "
      @edge-click="
        (e: any) =>
          (selectedEdge = { source: e.edge.source, target: e.edge.target })
      "
    >
      <template #node-stage="{ data }"
        ><div
          class="stage-card"
          :class="[data.status, { chosen: data.id === selected, delegated: data.delegated }]"
        >
          <Handle type="target" :position="Position.Left" />
          <div class="stage-card-top">
            <span class="stage-icon" :class="data.kind"
              ><component :is="icons[data.kind] || FileText" :size="18" /></span
            ><span class="stage-kind">{{
              data.delegated ? "按需委派 · 只读" : stageNames[data.kind]
            }}</span
            ><span class="node-dot" :class="data.status"></span>
          </div>
          <strong>{{ data.title }}</strong>
          <small v-if="data.status === 'running' && callProgress?.get(data.runtimeId)?.length" class="stage-activity" aria-label="Model call progress">
            {{ callProgress.get(data.runtimeId)?.[0]?.retry ? '格式重试 · ' : '' }}{{ callProgress.get(data.runtimeId)?.[0]?.label }}
            <template v-if="callProgress.get(data.runtimeId)?.[0]?.elapsed !== undefined"> · {{ callProgress.get(data.runtimeId)?.[0]?.elapsed }} {{ '秒' }}</template>
            <template v-if="(callProgress.get(data.runtimeId)?.length || 0) > 1"> · {{ callProgress.get(data.runtimeId)?.length }} {{ '个调用' }}</template>
          </small>
          <small
            v-else-if="data.activity && ['running', 'needs_input', 'waiting_provider'].includes(data.status)"
            class="stage-activity"
            >{{ activityLabel(data.activity) }}</small
          >
          <small v-if="data.telemetry" class="stage-usage"
            >{{
              !data.telemetry.calls
                ? "尚无模型调用"
                : data.telemetry.unknown_calls === data.telemetry.calls
                  ? "Token 待确认"
                  : data.telemetry.actual_tokens.toLocaleString() +
                    " Token" +
                    (data.telemetry.unknown_calls ? " + 待确认" : "")
            }}<template v-if="data.telemetry.elapsed_seconds != null">
              · {{ Math.round(data.telemetry.elapsed_seconds) }}秒 </template
            ><template v-if="data.telemetry.attempt_count > 1">
              · {{ data.telemetry.attempt_count }} 次尝试
            </template></small
          >
          <div class="stage-card-bottom">
            <span>{{ data.agent_id }}</span><span>{{
              statusNames[data.status] || data.status
            }}</span>
          </div>
          <Handle type="source" :position="Position.Right" /></div
      ></template>
      <Background pattern-color="#cbd2dc" :gap="20" :size="1" /><Controls
        position="bottom-left"
      />
    </VueFlow>
    <div v-if="selectedEdge && !readonly" class="edge-action">
      <span>{{ selectedEdge.source }} → {{ selectedEdge.target }}</span
      ><button @click="removeEdge">移除此依赖</button>
    </div>
    <div class="canvas-hint">
      {{
        readonly
          ? "点击节点，查看实际上下文与执行结果"
          : "拖动节点整理布局 · 从连接点拖出依赖 · 点击节点编辑职责"
      }}
    </div>
  </div>
</template>
