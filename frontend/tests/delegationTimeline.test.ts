import assert from "node:assert/strict";
import { test } from "node:test";
import { delegationTimeline } from "../src/delegationTimeline.ts";

test("delegation timeline correlates start and terminal events to an expert and owner", () => {
  const items = delegationTimeline([
    {
      seq: 12,
      at: "2026-12-10T12:00:03+00:00",
      type: "orchestration.delegated",
      node_id: "chief-node",
      data: { expert_id: "expert-node", expert_role: "evidence_expert", expert_agent_id: "evidence_consultant", status: "completed" },
    },
    {
      seq: 7,
      at: "2026-12-10T12:00:00+00:00",
      type: "orchestration.delegate_started",
      node_id: "chief-node",
      data: { expert_id: "expert-node", expert_role: "evidence_expert", expert_agent_id: "evidence_consultant", batch_id: "batch-1", batch_index: 1, batch_size: 2 },
    },
  ]);

  assert.deepEqual(items.map((item) => item.action), ["started", "completed"]);
  assert.equal(items[0].expertId, items[1].expertId);
  assert.equal(items[0].ownerId, "chief-node");
  assert.equal(items[0].role, "evidence_expert");
  assert.equal(items[0].agentId, "evidence_consultant");
  assert.equal(items[0].batchId, "batch-1");
  assert.equal(items[0].batchIndex, 1);
  assert.equal(items[0].batchSize, 2);
});

test("unknown, failed and cancelled outcomes remain distinct in the timeline", () => {
  const items = delegationTimeline([
    { seq: 1, type: "orchestration.delegate_failed", data: { status: "unknown", expert_id: "u" } },
    { seq: 2, type: "orchestration.delegate_failed", data: { status: "failed", expert_id: "f" } },
    { seq: 3, type: "orchestration.delegate_cancelled", data: { status: "cancelled", expert_id: "c" } },
  ]);
  assert.deepEqual(items.map((item) => item.label), ["调用结果未知", "调用未成功", "调用已取消"]);
});

test("older lifecycle events recover the role from the persisted expert node", () => {
  const [item] = delegationTimeline([
    { seq: 1, type: "orchestration.delegated", node_id: "chief", data: { expert_id: "expert" } },
  ], [{ id: "expert", data: { role: "format_expert", definition: { role: "核对格式", agent_id: "format_consultant" } } }]);
  assert.equal(item.role, "核对格式");
  assert.equal(item.agentId, "format_consultant");
});
