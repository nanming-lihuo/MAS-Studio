import type { ProjectDraft, RecordData } from "./types";

export function projectDraft(providerId = ""): ProjectDraft {
  return {
    name: "",
    task: "",
    standards: "代码应清晰、可读，提供必要注释；接口与数据库设计保持一致；保留测试计划、用例、执行记录和各阶段报告。敏感配置从环境读取。",
    executor: "python",
    profile: "standard",
    delivery_entry: "",
    delivery_outputs: [],
    provider_id: providerId,
    model: "",
    reasoning_effort: "",
    execution_mode: "sandbox",
    source_directory: "",
    output_directory: "",
    budget: {
      concurrency: 2,
      max_rounds: 2,
      max_calls: 60,
      max_tokens: 300000,
      output_tokens: 8192,
      test_timeout: 120,
      max_resource_chars: 48000,
      max_resource_rounds: 4,
    },
  };
}

export function latestRequest() {
  let sequence = 0;
  return {
    begin() {
      const current = ++sequence;
      return () => current === sequence;
    },
  };
}

export function sameOrNewer(current: Pick<RecordData, "id" | "version"> | undefined, incoming: Pick<RecordData, "id" | "version">) {
  return current?.id === incoming.id && incoming.version >= current.version;
}
