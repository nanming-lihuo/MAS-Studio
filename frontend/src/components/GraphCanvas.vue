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
const props = defineProps<{
  graph: Graph;
  runtime?: RecordData[];
  readonly?: boolean;
  selected?: string;
  caption?: string;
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
    if (!r.data.member_of) result[r.data.stage_id] = r.data;
  return result;
});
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
}
watch(() => [props.graph, props.runtime, props.selected], refresh, {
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
      }}<span class="divider">/</span>{{ graph.nodes.length }} 个阶段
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
          :class="[data.status, { chosen: data.id === selected }]"
        >
          <Handle type="target" :position="Position.Left" />
          <div class="stage-card-top">
            <span class="stage-icon" :class="data.kind"
              ><component :is="icons[data.kind] || FileText" :size="18" /></span
            ><span class="stage-kind">{{ stageNames[data.kind] }}</span
            ><span class="node-dot" :class="data.status"></span>
          </div>
          <strong>{{ data.title }}</strong>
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
