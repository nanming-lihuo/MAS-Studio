import assert from "node:assert/strict";
import test from "node:test";
import { callProgress, callRetryIds, liveCallProgress, nodeLiveCalls, sidebarProjectStatus } from "../src/liveCallProgress.ts";
import type { RecordData, RunDetail } from "../src/types.ts";

const call = (id: string, data: any) => ({ id, data }) as RecordData;
const now = Date.parse("2026-12-15T10:00:08Z");

test("structured calls show progress without forwarding response content", () => {
  const results = liveCallProgress([
    call("old-attempt", { status: "failed", response_chunks: 10 }),
    call("fresh-attempt", { status: "running", stream_requested: true, response_chunks: 0, started_at: "2026-12-15T10:00:00Z" }),
    call("received", { status: "running", stream_requested: true, response_chunks: 3, output: "DO NOT SHOW" }),
    call("batch", { status: "running", stream_requested: false, response_chunks: 3 }),
    call("legacy", { status: "running" }),
  ], now);
  assert.deepEqual(results.map(({ id, phase }) => [id, phase]), [["fresh-attempt", "waiting"], ["received", "receiving"], ["batch", "nonStreaming"], ["legacy", "unknown"]]);
  assert.equal(results[0].elapsed, 8);
  assert.doesNotMatch(JSON.stringify(results), /DO NOT SHOW/);
});

test("sidebar uses authoritative current project state, not a selected older run", () => {
  const sidebar = call("current-revision", { status: "queued" });
  const detail = (project_id: string, project_status: string, viewedStatus: string) =>
    ({ run: { project_id, data: { status: viewedStatus } }, project_status }) as RunDetail;
  assert.equal(sidebarProjectStatus(sidebar, detail("current-revision", "running", "failed")), "running");
  assert.equal(sidebarProjectStatus(sidebar, detail("current-revision", "passed", "failed")), "passed");
  assert.equal(sidebarProjectStatus(sidebar, detail("old-revision", "failed", "failed")), "queued");
});


test("shared progress tracks actual first frames, retry and fixed terminal duration", () => {
  const data = { status: "running", stream_requested: true, started_at: "2026-12-15T10:00:00Z" };
  const waiting = callProgress(call("a", data), now);
  const receiving = callProgress(call("a", { ...data, first_response_at: "2026-12-15T10:00:02Z", response_chunks: 5 }), now, true);
  const done = callProgress(call("a", { ...data, status: "completed", ended_at: "2026-12-15T10:00:07Z" }), now + 9999);
  assert.deepEqual([waiting.phase, receiving.phase, done.phase], ["waiting", "receiving", "completed"]);
  assert.equal(receiving.firstElapsed, 2);
  assert.equal(receiving.chunks, 5);
  assert.equal(receiving.retry, true);
  assert.equal(done.elapsed, 7);
  assert.equal(done.active, false);
});

test("multi-node and same-node earlier attempt progress never bleeds to current card", () => {
  const started_at = "2026-12-15T10:00:03Z";
  const calls = [call("old", { node_id: "chief", node_attempt: 1, status: "running", response_chunks: 99 }),
    call("chief-new", { node_id: "chief", node_attempt: 2, status: "running", stream_requested: false, started_at }),
    call("expert-new", { node_id: "expert", node_attempt: 1, status: "running", response_chunks: 2, started_at }),
    call("stale-terminal", { node_id: "done", status: "running", started_at })];
  const nodes = [call("chief", { status: "running", attempt: 2 }), call("expert", { status: "running", attempt: 1 }), call("done", { status: "completed" })];
  const retry = callRetryIds(calls, [{ seq: 4, node_id: "expert", at: "2026-12-15T10:00:02Z", type: "output.retry", data: {} }]);
  const mapping = nodeLiveCalls(calls, nodes, now, retry);
  assert.deepEqual([...mapping.keys()], ["chief", "expert"]);
  assert.deepEqual(mapping.get("chief")?.map(c => [c.id, c.phase, c.retry]), [["chief-new", "nonStreaming", false]]);
  assert.deepEqual(mapping.get("expert")?.map(c => [c.id, c.phase, c.retry]), [["expert-new", "receiving", true]]);
});
