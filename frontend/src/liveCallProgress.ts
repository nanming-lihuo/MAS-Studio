import type { ActivityEvent, RecordData, RunDetail } from "./types.ts";

const labels = {
  waiting: "等待供应商首个响应块",
  receiving: "已收到响应块，等待完整回复及校验",
  nonStreaming: "非流式请求，等待完整回复",
  unknown: "等待供应商回复",
  completed: "模型响应已结束，以节点校验结果为准",
  failed: "模型调用失败",
  interrupted: "模型调用已中断",
};
const time = (value: unknown) => typeof value === "string" ? Date.parse(value) : NaN;
const seconds = (from: number, to: number) => Number.isFinite(from) && Number.isFinite(to) && to >= from
  ? Math.floor((to - from) / 1000) : undefined;

export function callProgress({ id, data }: RecordData, now: number, retry = false) {
  const phase = data.status === "completed" ? "completed"
    : ["cancelled", "interrupted"].includes(data.status) ? "interrupted"
    : data.status === "failed" ? "failed"
    : data.stream_requested === false ? "nonStreaming"
    : data.response_chunks > 0 ? "receiving"
    : data.stream_requested === true ? "waiting" : "unknown";
  const start = time(data.started_at), first = time(data.first_response_at);
  const active = data.status === "running" || data.status === "queued";
  return { id, model: typeof data.model === "string" ? data.model : "", phase, label: labels[phase], active, retry,
    elapsed: seconds(start, active ? Math.max(start, now) : time(data.ended_at)),
    firstElapsed: seconds(start, first), firstAt: Number.isFinite(first) ? first : undefined,
    chunks: Number.isInteger(data.response_chunks) && data.response_chunks > 0 ? data.response_chunks as number : 0 };
}
export type CallProgress = ReturnType<typeof callProgress>;

export function liveCallProgress(calls: RecordData[], now: number, retryIds = new Set<string>()) {
  return calls.filter(({ data }) => data.status === "running").map(call => callProgress(call, now, retryIds.has(call.id)));
}

// A retry event describes the next call on that node only. Calls on siblings or old attempts must not inherit it.
export function callRetryIds(calls: RecordData[], feed: ActivityEvent[]) {
  const ids = new Set<string>();
  for (const event of feed) {
    if (event.type !== "output.retry") continue;
    const at = time(event.at);
    const next = calls.filter(c => c.data.node_id === event.node_id && time(c.data.started_at) >= at)
      .sort((a, b) => time(a.data.started_at) - time(b.data.started_at))[0];
    if (next) ids.add(next.id);
  }
  return ids;
}

export function nodeLiveCalls(calls: RecordData[], nodes: RecordData[], now: number, retryIds = new Set<string>()) {
  const out = new Map<string, CallProgress[]>();
  const current = new Map(nodes.map(n => [n.id, n.data]));
  for (const call of calls) {
    const node = current.get(call.data.node_id);
    if (!node || node.status !== "running" || call.data.status !== "running" ||
        (call.data.node_attempt != null && call.data.node_attempt !== (node.attempt ?? 0))) continue;
    const progress = callProgress(call, now, retryIds.has(call.id));
    out.set(call.data.node_id, [...(out.get(call.data.node_id) || []), progress]);
  }
  return out;
}

// Sidebar entries represent a specific latest revision. Never infer project
// status from the currently viewed run, which can be historical.
export function sidebarProjectStatus(project: RecordData, run?: RunDetail) {
  return run?.run.project_id === project.id && typeof run.project_status === "string"
    ? run.project_status : project.data.status;
}
