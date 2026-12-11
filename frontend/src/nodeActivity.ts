import { describeActivity } from "./activity.ts";
import type { ActivityDescriptor } from "./activity.ts";
import type { ActivityEvent } from "./types.ts";

export interface NodeActivityEntry extends ActivityEvent, ActivityDescriptor {
  duration?: number;
}

export function nodeActivityEntries(
  feed: ActivityEvent[],
  nodeIds: Iterable<string>,
  limit = 40,
): NodeActivityEntry[] {
  const ids = new Set(nodeIds);
  const scoped = feed.filter((item) => ids.has(item.node_id));
  const parameters = new Map<string, string>();
  for (const item of scoped)
    if (
      item.type === "node.tool_prepared" &&
      item.data?.id &&
      item.data.parameters
    )
      parameters.set(item.data.id, item.data.parameters);
  const starts = new Map<string, number>();
  const durations = new Map<number, number>();
  for (const item of [...scoped].reverse()) {
    const data = item.data || {};
    if (item.type === "call.started" && data.call_id) {
      starts.set("call:" + data.call_id, Date.parse(item.at));
    } else if (
      (item.type === "call.completed" || item.type === "call.failed") &&
      data.call_id
    ) {
      const start = starts.get("call:" + data.call_id);
      const end = Date.parse(item.at);
      if (
        start !== undefined &&
        Number.isFinite(start) &&
        Number.isFinite(end)
      )
        durations.set(item.seq, (end - start) / 1000);
    } else if (item.type === "node.tool_started" && data.id) {
      starts.set("step:" + data.id, Date.parse(data.started_at || item.at));
    } else if (item.type === "node.tool_result") {
      const start = data.started_at
        ? Date.parse(data.started_at)
        : starts.get("step:" + data.id);
      const end = Date.parse(data.ended_at || item.at);
      if (start !== undefined && Number.isFinite(start) && Number.isFinite(end))
        durations.set(item.seq, (end - start) / 1000);
    }
  }
  return scoped
    .filter(
      (item) =>
        item.type !== "node.tool_prepared" ||
        !item.data?.id ||
        !scoped.some(
          (other) =>
            (other.type === "node.tool_started" ||
              other.type === "node.tool_result") &&
            other.data?.id === item.data?.id,
        ),
    )
    .slice(0, limit)
    .reverse()
    .map((item) => {
      const data =
        item.data?.id && parameters.has(item.data.id)
          ? { ...item.data, parameters: parameters.get(item.data.id) }
          : item.data;
      return {
        ...item,
        data,
        ...describeActivity({ ...item, data }),
        duration: durations.get(item.seq),
      };
    });
}
