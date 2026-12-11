import assert from "node:assert/strict";
import { test } from "node:test";
import { nodeActivityEntries } from "../src/nodeActivity.ts";

const at = (second: number) =>
  `2026-12-11T10:00:${String(second).padStart(2, "0")}+00:00`;

test("node activity merges tool parameters, filters preparation and computes durations", () => {
  const entries = nodeActivityEntries(
    [
      {
        seq: 5,
        node_id: "node",
        type: "call.completed",
        at: at(3),
        data: { call_id: "call-1", usage: { input_tokens: 10, output_tokens: 4 } },
      },
      {
        seq: 4,
        node_id: "node",
        type: "node.tool_result",
        at: at(2),
        data: {
          id: "step-1",
          operations: ["read"],
          status: "succeeded",
          started_at: at(1),
          ended_at: at(2),
          result: "read: ok",
        },
      },
      {
        seq: 3,
        node_id: "node",
        type: "node.tool_started",
        at: at(1),
        data: { id: "step-1", operations: ["read"], started_at: at(1) },
      },
      {
        seq: 2,
        node_id: "node",
        type: "node.tool_prepared",
        at: at(1),
        data: {
          id: "step-1",
          operations: ["read"],
          parameters: '{"read":[{"ref":"evidence:task"}]}',
        },
      },
      {
        seq: 1,
        node_id: "node",
        type: "call.started",
        at: at(0),
        data: { call_id: "call-1", model: "fixture" },
      },
    ],
    ["node"],
  );
  assert.deepEqual(
    entries.map((item) => item.seq),
    [1, 3, 4, 5],
  );
  assert.equal(entries[1].detail, "read: evidence:task");
  assert.equal(entries[2].duration, 1);
  assert.equal(entries[2].detail, "read: ok");
  assert.equal(entries[3].duration, 3);
});

test("node activity only includes the selected nodes and remains bounded", () => {
  const feed = Array.from({ length: 60 }, (_, index) => {
    const seq = 60 - index;
    return {
      seq,
      node_id: seq % 2 === 0 ? "node" : "other",
      type: "call.started",
      at: at(index % 60),
      data: { call_id: "call-" + seq },
    };
  });
  const entries = nodeActivityEntries(feed, ["node"], 10);
  assert.equal(entries.length, 10);
  assert.ok(entries.every((item) => item.node_id === "node"));
  assert.deepEqual(
    entries.map((item) => item.seq),
    [42, 44, 46, 48, 50, 52, 54, 56, 58, 60],
  );
});
