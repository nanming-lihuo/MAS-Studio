import assert from "node:assert/strict";
import { test } from "node:test";
import { describeActivity } from "../src/activity.ts";

test("TeleAI cache reads are separately shown once and never billed twice", () => {
  const item = describeActivity({ type: "call.completed", data: {
    usage_known: true, reservation_tokens: 99,
    usage: { input_tokens: 11, output_tokens: 8, cache_read_input_tokens: 40,
      prompt_tokens_details: { cached_tokens: 40 }, cache_creation_input_tokens: 4 },
  } });
  assert.equal(item.detail, "计入 19 Token / 输入 11 / 输出 8 / 另列缓存读取 40 / 另列缓存写入 4");
});

test("other providers retain explicit totals and inclusive cached counts", () => {
  const detail = (usage: object) => describeActivity({ type: "call.completed", data: { usage } }).detail;
  assert.equal(detail({ prompt_tokens: 20, completion_tokens: 2, total_tokens: 22,
    prompt_tokens_details: { cached_tokens: 6 } }), "计入 22 Token / 输入 20 / 输出 2 / 输入中含缓存 6");
  assert.equal(detail({ promptTokenCount: 20, candidatesTokenCount: 2,
    totalTokenCount: 30, cachedContentTokenCount: 8 }), "计入 30 Token / 输入 20 / 输出 2 / 输入中含缓存 8");
});

test("unknown, reserved and released usage is clearly distinguished", () => {
  const data = { usage_known: false, usage: { input_tokens: 12 }, reservation_tokens: 80 };
  assert.equal(describeActivity({ type: "call.started", data }).detail, "预留 80 Token");
  for (const type of ["call.completed", "call.failed"])
    assert.equal(describeActivity({ type, data }).detail, "用量未知 · 预留 80 Token");
  assert.equal(describeActivity({ type: "call.budget_released",
    data: { released_tokens: 80 } }).detail, "已释放 80 Token");
});

test("model requests distinguish the applied output limit from the reservation", () => {
  const data = { requested_output_token_limit: 0, output_token_limit: 512, reservation_tokens: 800 };
  assert.equal(describeActivity({ type: "call.started", data }).detail,
    "请求输出上限 512 Token（自动设置） / 预留 800 Token");
  assert.equal(describeActivity({ type: "call.started", data: { output_token_limit: 0 } }).detail,
    "输出上限由供应商决定");
});
