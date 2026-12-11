// A value import needs the explicit extension: the unit tests load this file
// through Node's type stripping, which does not resolve extensionless paths.
import { nodeRunStatus } from "./types.ts";
import type { RecordData, Stage } from "./types";

export interface DelegationView {
  data: RecordData["data"];
  ownerStage: string | undefined;
  status: string;
}

// Delegates are runtime nodes too, so reuse the shared derivation instead of a
// second copy: otherwise a state added to one (tests_blocked) silently misses
// the other.
function delegationStatus(data: RecordData["data"]): string {
  return nodeRunStatus(data);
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
