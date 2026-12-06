import assert from "node:assert/strict";
import { test } from "node:test";
import { executionRoundByNode, latestRequest, projectDraft, sameOrNewer } from "../src/workspaceState.ts";

test("test correction appears beside the repair that preceded it", () => {
  const node = (id: string, created_at: string, round: number, kind: string) =>
    ({ id, created_at, data: { stage_id: id, round, definition: { kind } } });
  const rounds = executionRoundByNode([
    node("fix_3", "2026-12-06T10:06:00Z", 3, "implementation"),
    node("test_correction_later", "2026-12-06T10:04:00Z", 1, "tests"),
    node("fix_2", "2026-12-06T10:03:00Z", 2, "implementation"),
    node("test_correction_review_later", "2026-12-06T10:05:00Z", 1, "report"),
    node("test_correction_initial", "2026-12-06T10:02:00Z", 1, "tests"),
    node("initial_implementation", "2026-12-06T10:01:00Z", 1, "implementation"),
  ]);
  assert.equal(rounds.get("test_correction_initial"), 1);
  assert.equal(rounds.get("test_correction_later"), 2);
  assert.equal(rounds.get("test_correction_review_later"), 2);
  assert.equal(rounds.get("fix_3"), 3);
});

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
