import type { ExecutionConfig, Project, ProjectDraft, RecordData, RuntimeBudgetDraft } from "./types";

export function executionRoundByNode(nodes: Pick<RecordData, "id" | "created_at" | "data">[]) {
  const rounds = new Map<string, number>();
  let repairRound = 1;
  for (const node of [...nodes].sort((a, b) => a.created_at.localeCompare(b.created_at))) {
    const round = Number(node.data.round) || 1;
    if (!node.data.member_of && node.data.definition?.kind === "implementation")
      repairRound = Math.max(repairRound, round);
    const correction = String(node.data.stage_id ?? "").startsWith("test_correction_");
    rounds.set(node.id, correction ? Math.max(round, repairRound) : round);
  }
  return rounds;
}

export function projectDraft(providerId = ""): ProjectDraft {
  return {
    name: "",
    task: "",
    standards: "按已确认的要求交付成果，保留可核对的来源和验收证据。敏感配置从环境读取。",
    executor: "python",
    profile: "adaptive",
    orchestration: "preplanned",
    on_demand_output: "document",
    delivery_mode: "auto",
    auto_correct_added_tests: false,
    delivery_entry: "",
    delivery_outputs: [],
    provider_id: providerId,
    model: "",
    context_input_tokens: null,
    reasoning_effort: "",
    execution_mode: "sandbox",
    source_directory: "",
    output_directory: "",
    budget: {
      concurrency: 2,
      max_rounds: 2,
      max_calls: 60,
      max_tokens: 300000,
      output_tokens: 8192,
      test_timeout: 120,
      max_resource_chars: 48000,
      max_resource_rounds: 4,
    },
  };
}

export function rebaseProjectDraft(
  current: ProjectDraft,
  previous: Project,
  next: Project,
  version: number,
): ProjectDraft {
  const draft = { ...current, version };
  const saved = JSON.parse(JSON.stringify(next)) as Project;
  const fields = new Set([...Object.keys(previous), ...Object.keys(next)]) as Set<keyof Project>;
  for (const key of fields) {
    if (JSON.stringify(previous[key]) === JSON.stringify(next[key])) continue;
    if (key in saved) Object.assign(draft, { [key]: saved[key] });
    else Reflect.deleteProperty(draft, key);
  }
  draft.delivery_mode ??= "auto";
  return draft;
}

export function latestRequest() {
  let sequence = 0;
  return {
    begin() {
      const current = ++sequence;
      return () => current === sequence;
    },
  };
}

export function runtimeBudgetDraft(
  budget: Project["budget"], resume: boolean, config?: ExecutionConfig,
  limits?: { delivery_max_seconds?: number; delivery_max_evaluations?: number },
): RuntimeBudgetDraft {
  const seconds = limits?.delivery_max_seconds ?? config?.max_seconds;
  const evaluations = limits?.delivery_max_evaluations ?? config?.max_evaluations;
  return {
    max_calls: budget.max_calls == null ? null : Math.min(10000, budget.max_calls + 20),
    max_tokens: budget.max_tokens == null ? null : Math.min(50000000, budget.max_tokens + 200000),
    max_rounds: budget.max_rounds,
    max_node_steps: budget.max_node_steps ?? 10,
    max_node_checks: budget.max_node_checks ?? 6,
    max_resource_rounds: budget.max_resource_rounds ?? 4,
    resume,
    delivery_max_seconds: seconds == null ? undefined : Math.min(604800, seconds + 300),
    delivery_max_evaluations: evaluations == null ? undefined : Math.min(10 ** 15, evaluations + 1000),
  };
}

export function sameOrNewer(current: Pick<RecordData, "id" | "version"> | undefined, incoming: Pick<RecordData, "id" | "version">) {
  return current?.id === incoming.id && incoming.version >= current.version;
}
