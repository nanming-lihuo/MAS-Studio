import assert from "node:assert/strict";
import { test } from "node:test";
import { latestRequest, projectDraft, sameOrNewer } from "../src/workspaceState.ts";

test("late project and run selections are discarded independently", () => {
  const selectProject = latestRequest();
  const selectRun = latestRequest();
  const olderProject = selectProject.begin();
  const olderRun = selectRun.begin();
  assert.equal(selectRun.begin()(), true);
  assert.equal(olderRun(), false);
  assert.equal(olderProject(), true);
  assert.equal(selectProject.begin()(), true);
  assert.equal(olderProject(), false);
});

test("reconnect refresh keeps only versions of the currently selected run", () => {
  const current = { id: "run-b", version: 5 };
  assert.equal(sameOrNewer(current, { id: "run-a", version: 6 }), false);
  assert.equal(sameOrNewer(current, { id: "run-b", version: 4 }), false);
  assert.equal(sameOrNewer(current, { id: "run-b", version: 6 }), true);
});

test("new project inputs and budgets are independent of the previous draft", () => {
  const first = projectDraft("one");
  first.delivery_outputs?.push("results.csv");
  first.budget.max_resource_rounds = 2;
  const second = projectDraft("two");
  assert.deepEqual(second.delivery_outputs, []);
  assert.equal(second.budget.max_resource_rounds, 4);
  assert.equal(second.provider_id, "two");
});
