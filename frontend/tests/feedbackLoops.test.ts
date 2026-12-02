import assert from "node:assert/strict";
import { test } from "node:test";
import { addFeedbackLoop, eligibleLoops, loopDeclarations } from "../src/feedbackLoops.ts";

test("document loops require an existing independent reviewer and do not overwrite graph settings", () => {
  const graph = {
    complexity: "simple", rationale: "report", uses_database: false, engineering_standards: "evidence",
    nodes: [
      { id: "draft", kind: "document", agent_id: "author", review_of: [] },
      { id: "review", kind: "artifact_review", agent_id: "auditor", review_of: ["draft"] },
      { id: "self", kind: "artifact_review", agent_id: "author", review_of: ["draft"] },
    ],
  } as any;
  assert.equal(eligibleLoops(graph).length, 1);
  const updated = addFeedbackLoop(graph, "draft");
  assert.deepEqual(updated.loops?.[0]?.reviewers, ["review"]);
  assert.equal(updated.nodes, graph.nodes);
  assert.equal(graph.loops, undefined);
  assert.deepEqual(eligibleLoops(updated), []);
  assert.throws(() => addFeedbackLoop(updated, "draft"));
});

test("malformed historical or draft loop fields cannot crash the configuration panel or be silently replaced", () => {
  for (const loops of ["bad", [null], [{ id: "bad", driver: "draft", reviewers: null }]]) {
    const graph = { nodes: [], loops } as any;
    assert.deepEqual(loopDeclarations(graph), []);
    assert.deepEqual(eligibleLoops(graph), []);
    assert.throws(() => addFeedbackLoop(graph, "draft"));
    assert.equal(graph.loops, loops);
  }
});
