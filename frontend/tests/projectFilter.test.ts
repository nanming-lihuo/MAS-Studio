import assert from "node:assert/strict";
import test from "node:test";
import { filterProjects, projectStatusOptions, statusFilterStillAvailable } from "../src/projectFilter.ts";
import type { RecordData, RunDetail } from "../src/types.ts";

const labels = { draft: "待规划", ready: "已交付", failed: "执行失败" };
const projects: RecordData[] = [
  { id: "p1", data: { name: "Alpha 加法器", status: "draft" } },
  { id: "p2", data: { name: "Beta 报表", status: "ready" } },
  { id: "p3", data: { name: "alpha 副本", status: "failed" } },
];
const run = {
  run: { id: "r1", project_id: "p2", data: { status: "running" } },
  project_status: "running",
} as unknown as RunDetail;

test("status options count the selected run's project status without changing others", () => {
  assert.deepEqual(
    projectStatusOptions(projects, run, labels).map(({ value, count }) => [value, count]),
    [["draft", 1], ["failed", 1], ["running", 1]],
  );
  assert.equal(projectStatusOptions(projects, run, labels).find(o => o.value === "running")?.label, "running");
});

test("filtering combines case-insensitive name search and status filter", () => {
  assert.deepEqual(filterProjects(projects, "ALPHA", "all", undefined, labels).map(p => p.id), ["p1", "p3"]);
  assert.deepEqual(filterProjects(projects, "", "ready", undefined, labels).map(p => p.id), ["p2"]);
  assert.deepEqual(filterProjects(projects, "报表", "ready", undefined, labels).map(p => p.id), ["p2"]);
  assert.deepEqual(filterProjects(projects, "alpha", "failed", undefined, labels).map(p => p.id), ["p3"]);
  // Status label text also matches the query.
  assert.deepEqual(filterProjects(projects, "待规划", "all", undefined, labels).map(p => p.id), ["p1"]);
  assert.deepEqual(filterProjects(projects, "不存在", "all", undefined, labels), []);
  // The selected project uses its live run status instead of the stored one.
  assert.deepEqual(filterProjects(projects, "", "running", run, labels).map(p => p.id), ["p2"]);
  assert.deepEqual(filterProjects(projects, "", "ready", run, labels), []);
});

test("a status filter that disappeared from the list falls back to all", () => {
  const options = projectStatusOptions(projects, undefined, labels);
  assert.equal(statusFilterStillAvailable(options, "all"), true);
  assert.equal(statusFilterStillAvailable(options, "draft"), true);
  assert.equal(statusFilterStillAvailable(options, "running"), false);
});
