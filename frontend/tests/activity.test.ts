import assert from "node:assert/strict";
import { test } from "node:test";
import { describeActivity } from "../src/activity.ts";

test("tool activity shows its argument summary", () => {
  const item = describeActivity({
    type: "node.tool_started",
    data: {
      operations: ["read"],
      parameters: '{"read":[{"ref":"artifact:report"}]}',
    },
  });
  assert.equal(item.title, "执行工具：read");
  assert.match(item.detail, /artifact:report/);
});

test("draft arguments list changed files without dumping content", () => {
  const item = describeActivity({
    type: "node.tool_started",
    data: {
      operations: ["draft"],
      parameters:
        '{"draft":{"action":"edit","files":{"README.md":"' +
        "x".repeat(2000) +
        '"}}}',
    },
  });
  assert.equal(item.detail, "draft: edit · 文件=README.md");
});

test("failed tool results without a saved error stay honest", () => {
  const item = describeActivity({
    type: "node.tool_result",
    data: {
      operations: ["draft"],
      status: "failed",
      message: "工具已结算",
      artifact: "runs/a/tools/1.json",
    },
  });
  assert.equal(item.detail, "错误详情已归档到工具记录");
});

test("tool results surface the compact result or error", () => {
  const completed = describeActivity({
    type: "node.tool_result",
    data: { operations: ["read"], status: "succeeded", result: "read: 12 lines" },
  });
  assert.equal(completed.title, "工具完成：read");
  assert.equal(completed.detail, "read: 12 lines");
  assert.equal(completed.tone, "success");
  const denied = describeActivity({
    type: "node.tool_result",
    data: { operations: ["write"], status: "denied" },
  });
  assert.equal(denied.title, "工具被拒绝：write");
  assert.equal(denied.tone, "warn");
});

test("unknown usage stays explicit instead of showing empty tokens", () => {
  const item = describeActivity({
    type: "call.completed",
    data: { usage_known: false },
  });
  assert.equal(item.detail, "用量未知");
});

test("cancelled model calls are shown as interrupted, not failed", () => {
  const item = describeActivity({
    type: "call.failed",
    data: { status: "interrupted", error: "模型请求已中断" },
  });
  assert.equal(item.title, "模型调用已中断");
  assert.equal(item.tone, "warn");
  const failed = describeActivity({
    type: "call.failed",
    data: { status: "failed", error: "模型服务 HTTP 500" },
  });
  assert.equal(failed.title, "模型调用失败");
  assert.equal(failed.tone, "failed");
});

test("serialized command arrays are displayed as one command line", () => {
  const item = describeActivity({
    type: "test.command_started",
    data: { command: '["python.exe","-m","py_compile","./primes.py"]' },
  });
  assert.equal(item.detail, "python.exe -m py_compile ./primes.py");
});
