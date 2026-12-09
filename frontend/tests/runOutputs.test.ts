import assert from "node:assert/strict";
import { test } from "node:test";
import { runOutputs } from "../src/runOutputs.ts";

test("run output listing includes recorded files and labels candidates", () => {
  const nodes = [{
    id: "chief",
    data: {
      definition: { kind: "implementation" },
      file_changes: [
        { path: "main.py", status: "added" },
        { path: "README.md", status: "modified" },
        { path: "discarded.py", status: "deleted" },
      ],
      produced_artifacts: ["runs/r1/artifacts/n1/attempt-1/docs/summary.md"],
    },
  }] as any;
  const artifacts = [{
    id: "a1", data: { path: "runs/r1/artifacts/n1/attempt-1/docs/summary.md", name: "summary.md" },
  }] as any;

  const candidates = runOutputs(nodes, artifacts, [], "failed");
  assert.equal(candidates.length, 3);
  assert.equal(candidates[0].type, "文档/资源产物");
  assert.equal(candidates[1].available, false);
  assert.equal(candidates[1].type, "候选代码（尚未交付）");
  assert.equal(candidates.some((item) => item.title === "discarded.py"), false);

  const delivered = runOutputs(nodes, artifacts, [], "passed");
  assert.equal(delivered[1].available, true);
  assert.equal(delivered[1].path, "workspace/main.py");
});

test("run output listing deduplicates delivery output references", () => {
  const outputs = runOutputs([], [], [
    { path: "result.csv", artifact: "runs/r1/artifacts/n1/attempt-1/outputs/result.csv" },
    { path: "result.csv", artifact: "runs/r1/artifacts/n1/attempt-1/outputs/result.csv" },
  ]);
  assert.equal(outputs.length, 1);
  assert.equal(outputs[0].type, "实跑交付产物");
});
