import type { RecordData } from "./types";

export interface RunOutput {
  path: string;
  title: string;
  available: boolean;
  type: string;
}

export function runOutputs(
  nodes: RecordData[],
  artifacts: RecordData[],
  deliveryOutputs: any[] = [],
  runStatus = "",
): RunOutput[] {
  const outputs: RunOutput[] = [];
  const seen = new Set<string>();
  for (const node of nodes) {
    const data = node.data;
    for (const path of data.produced_artifacts ?? []) {
      if (typeof path !== "string" || seen.has(path)) continue;
      const record = artifacts.find((item) => item.data?.path === path);
      if (!record) continue;
      seen.add(path);
      outputs.push({
        path,
        title: record.data.name || path.split("/").at(-1) || path,
        available: true,
        type: "文档/资源产物",
      });
    }
    if (data.definition?.kind === "implementation") {
      for (const change of data.file_changes ?? []) {
        if (!change?.path || !["added", "modified"].includes(change.status)) continue;
        const path = `workspace/${change.path}`;
        if (seen.has(path)) continue;
        seen.add(path);
        outputs.push({
          path,
          title: change.path,
          available: runStatus === "passed",
          type: runStatus === "passed" ? "代码产物" : "候选代码（尚未交付）",
        });
      }
    }
  }
  for (const item of deliveryOutputs) {
    if (!item?.artifact || seen.has(item.artifact)) continue;
    seen.add(item.artifact);
    outputs.push({
      path: item.artifact,
      title: item.path || item.artifact.split("/").at(-1) || item.artifact,
      available: true,
      type: "实跑交付产物",
    });
  }
  return outputs;
}
