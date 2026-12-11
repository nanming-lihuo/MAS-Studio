import assert from "node:assert/strict";
import { test } from "node:test";
import { delegationViews, selectedRuntimeNode } from "../src/delegationViews.ts";

test("runtime graph maps parallel delegate records to owner and live statuses", () => {
  const runtime = [
    { id: "chief-instance", data: { stage_id: "chief", status: "running" } },
    { id: "delegate-a", data: { stage_id: "delegate_a", delegated_by: "chief-instance", status: "running" } },
    { id: "delegate-b", data: { stage_id: "delegate_b", delegated_by: "chief-instance", status: "completed" } },
    { id: "delegate-c", data: { stage_id: "delegate_c", delegated_by: "chief-instance", status: "failed" } },
    { id: "other", data: { stage_id: "other", status: "completed" } },
  ] as any;
  const views = delegationViews(runtime);
  assert.deepEqual(views.map((view) => view.ownerStage), ["chief", "chief", "chief"]);
  assert.deepEqual(views.map((view) => view.status), ["running", "completed", "failed"]);
});

test("delegation views only include delegates from the visible repair round", () => {
  const runtime = [
    { id: "chief-r1", data: { stage_id: "chief_r1", round: 1, status: "completed" } },
    { id: "delegate-r1", data: { stage_id: "delegate_r1", round: 1, delegated_by: "chief-r1", status: "completed" } },
    { id: "chief-r2", data: { stage_id: "chief_r2", round: 2, status: "running" } },
    { id: "delegate-r2", data: { stage_id: "delegate_r2", round: 2, delegated_by: "chief-r2", status: "running" } },
  ] as any;

  const views = delegationViews(runtime, 2);

  assert.deepEqual(views.map((view) => view.data.stage_id), ["delegate_r2"]);
  assert.deepEqual(views.map((view) => view.ownerStage), ["chief_r2"]);
});

test("completed delegates with an environment-blocked test read as tests_blocked", () => {
  const views = delegationViews([
    {
      id: "delegate-b",
      data: {
        stage_id: "delegate_b",
        delegated_by: "chief",
        status: "completed",
        test_result: { passed: false, infrastructure_failure: true },
      },
    },
  ] as any);
  assert.equal(views[0].status, "tests_blocked");
});

test("selecting a dynamic delegate resolves its runtime definition for the details panel", () => {
  const definition = {
    id: "delegate_a", kind: "report", title: "只读专家核验", role: "检查证据",
    agent_id: "evidence_expert", depends_on: [], mode: "single",
  };
  const selected = selectedRuntimeNode([], [{
    id: "record-1",
    data: { ...definition, stage_id: "delegate_a", delegated_by: "chief-record", definition },
  }] as any, "delegate_a");
  assert.deepEqual(selected, definition);
});

test("delegation view falls back to ledger owner and maps interrupted calls", () => {
  const views = delegationViews([{
    id: "delegate-x",
    data: {
      stage_id: "delegate_x", delegated_by: "missing-owner", status: "interrupted",
      coordination_source: { stage: "chief" },
    },
  }] as any);
  assert.equal(views[0].ownerStage, "chief");
  assert.equal(views[0].status, "interrupted");
});
