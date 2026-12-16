import assert from "node:assert/strict";
import test from "node:test";
import { canOpenNavigatorRecovery, matchesNavigatorRecovery, navigatorRecoveryPath, navigatorReanalysisPath, scopedReanalysis, makeReanalysisKey, reanalysisEligibleStates } from "../src/navigatorRecovery.ts";
import type { NavigatorRecoveryCard, NavigatorReanalysisPreview } from "../src/navigatorRecovery.ts";

const p = "p1", r = "r1";
const card: NavigatorRecoveryCard = {
  project_id: p, run_id: r, state: "ready", blocker: "test", next_step: "test", options: ["resume_preview"],
};

test("only the exact current project and run can open resume", () => {
  assert.equal(canOpenNavigatorRecovery(card, p, r, "resume_preview"), true);
  assert.equal(canOpenNavigatorRecovery(card, p, "other", "resume_preview"), false);
  assert.equal(matchesNavigatorRecovery(card, "other", r), false);
  assert.equal(canOpenNavigatorRecovery({ ...card, state: "unknown_edit" }, p, r, "resume_preview"), false);
  assert.equal(canOpenNavigatorRecovery({ ...card, options: [] }, p, r, "resume_preview"), false);
  assert.equal(navigatorRecoveryPath(card), "/projects/p1/runs/r1/navigator-recovery");
});

test("an ambiguous blocked card can prepare a revision without offering resume", () => {
  const blocked: NavigatorRecoveryCard = { ...card, state: "unknown_edit", options: ["revision_preview", "versions_review"] };
  assert.equal(canOpenNavigatorRecovery(blocked, p, r, "revision_preview"), true);
  assert.equal(canOpenNavigatorRecovery(blocked, p, r, "resume_preview"), false);
  assert.equal(canOpenNavigatorRecovery(blocked, p, r, "budget_preview"), false);
});

test("only a version-matched nonexecuting reanalysis preview may prefill the selected run", () => {
  const preview: NavigatorReanalysisPreview = {
    execution_allowed: false, run_id: r, run_version: 4, status: "failed", blocked_reason_code: "unknown_edit",
    prepared_instruction: "Only consider confirmed requirements", snapshot: { state: "not_verified", revision: null, sha256: null },
    remaining_limits: {}, unknown_effects: true, phase_kind: "implementation", node_id: "chief", receipts: null,
  };
  const blocked: NavigatorRecoveryCard = { ...card, state: "unknown_edit", options: ["reanalysis_preview"] };
  assert.equal(canOpenNavigatorRecovery(blocked, p, r, "reanalysis_preview"), true);
  assert.equal(canOpenNavigatorRecovery(blocked, p, r, "resume_preview"), false);
  assert.equal(navigatorReanalysisPath(blocked, 4), "/projects/p1/runs/r1/reanalysis-preview?expected_run_version=4");
  assert.equal(scopedReanalysis(preview, r, 4), true);
  assert.equal(scopedReanalysis(preview, r, 5), false);
  assert.equal(scopedReanalysis(preview, "r2", 4), false);
  assert.equal(scopedReanalysis({ ...preview, execution_allowed: true } as unknown as NavigatorReanalysisPreview, r, 4), false);
});

test("automatic diagnostics key is isolated across projects, runs and persisted versions", () => {
  assert.equal(makeReanalysisKey("p1","r1",2), makeReanalysisKey("p1","r1",2));
  assert.notEqual(makeReanalysisKey("p1","r1",2), makeReanalysisKey("p1","r1",3));
  assert.notEqual(makeReanalysisKey("p1","r1",2), makeReanalysisKey("p2","r1",2));
  assert.notEqual(makeReanalysisKey("p1","r1",2), makeReanalysisKey("p1","r2",2));
  assert.equal(reanalysisEligibleStates.has("failed"), true);
  assert.equal(reanalysisEligibleStates.has("running"), false);
});
