import type { RecordData, Stage } from "./types";

export interface DelegationView {
  data: RecordData["data"];
  ownerStage: string | undefined;
  status: string;
}

function delegationStatus(data: RecordData["data"]): string {
  if (data?.status === "completed") {
    if (data.test_result) return data.test_result.passed ? "tests_passed" : "tests_failed";
    if (data.verdict) return data.verdict === "pass" ? "review_passed" : "review_changes";
    if (data.decision?.action === "needs_input") return "needs_input";
  }
  return data?.status || "pending";
}

export function selectedRuntimeNode(
  graphNodes: Stage[],
  runtime: RecordData[] = [],
  selected = "",
): Stage | undefined {
  const graphNode = graphNodes.find((node) => node.id === selected);
  if (graphNode) return graphNode;
  const record = runtime.filter(
    (item) => item.data.stage_id === selected && item.data.delegated_by,
  ).at(-1);
  return record?.data.definition
    ? { ...record.data.definition, id: record.data.stage_id }
    : undefined;
}

export function delegationViews(
  runtime: RecordData[] = [],
  visibleRound?: number,
): DelegationView[] {
  const byId = new Map(runtime.map((record) => [record.id, record.data]));
  return runtime.flatMap((record) => {
    const data = record.data;
    if (!data.delegated_by) return [];
    if (visibleRound !== undefined && (Number(data.round) || 1) !== visibleRound)
      return [];
    const owner = byId.get(data.delegated_by);
    return [{
      data,
      ownerStage: owner?.stage_id || data.coordination_source?.stage,
      status: delegationStatus(data),
    }];
  });
}
