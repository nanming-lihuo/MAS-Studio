import assert from "node:assert/strict";
import { test } from "node:test";
import { mergeRunHistory } from "../src/runHistory.ts";

test("older pages deduplicate runs, preserve newer status and never merge across projects", () => {
  const active = { id: "active", version: 3, created_at: "2026-12-01", data: { status: "passed" } };
  const restored = { id: "restored", version: 5, created_at: "2026-11-30", data: { status: "interrupted" } };
  const detail = { project: { id: "one" }, runs: [active, restored], archived_runs: [] };
  const page = { items: [{ ...active, version: 1, data: { status: "running" } },
    { ...restored, version: 4, data: { archived_at: "then" } },
    { id: "older", version: 1, created_at: "2026-11-29", data: { status: "failed" } }],
    has_more: false, next_cursor: null, limit: 100 } as any;
  assert.equal(mergeRunHistory(detail, "other", page), detail);
  const merged = mergeRunHistory(detail, "one", page);
  assert.equal(merged.runs.length, 3);
  assert.equal(merged.archived_runs.length, 0);
  assert.equal(merged.runs[0].data.status, "passed");
  assert.equal(merged.runs_page.has_more, false);
  assert.equal(detail.runs.length, 2);
});
