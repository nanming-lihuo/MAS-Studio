export interface DelegationTimelineItem {
  seq: number;
  at: string;
  action: "started" | "completed" | "failed" | "cancelled";
  label: string;
  role: string;
  agentId: string;
  expertId: string;
  ownerId: string;
  batchId?: string;
  batchIndex?: number;
  batchSize?: number;
  status?: string;
}

const ACTIONS: Record<string, DelegationTimelineItem["action"]> = {
  "orchestration.delegate_started": "started",
  "orchestration.delegated": "completed",
  "orchestration.delegate_failed": "failed",
  "orchestration.delegate_cancelled": "cancelled",
};

const LABELS: Record<DelegationTimelineItem["action"], string> = {
  started: "开始调用",
  completed: "专家返回建议",
  failed: "调用未成功",
  cancelled: "调用已取消",
};

export function delegationTimeline(events: any[] = [], nodes: any[] = []): DelegationTimelineItem[] {
  const byId = new Map(nodes.map((node) => [node.id, node.data]));
  return events
    .filter((event) => ACTIONS[event.type])
    .map((event) => {
      const data = event.data || {};
      const expert = byId.get(data.expert_id) || {};
      const definition = expert.definition || expert;
      const action = ACTIONS[event.type];
      return {
        seq: Number(event.seq) || 0,
        at: event.at || "",
        action,
        label: action === "failed" && data.status === "unknown"
          ? "调用结果未知"
          : LABELS[action],
        role: data.expert_role || definition.role || "未记录角色",
        agentId: data.expert_agent_id || definition.agent_id || "未记录智能体标识",
        expertId: data.expert_id || "",
        ownerId: event.node_id || "",
        batchId: data.batch_id || undefined,
        batchIndex: Number(data.batch_index) || undefined,
        batchSize: Number(data.batch_size) || undefined,
        status: data.status || expert.status || undefined,
      };
    })
    .sort((a, b) => a.seq - b.seq);
}
