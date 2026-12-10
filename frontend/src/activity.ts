export interface ActivityDescriptor {
  title: string;
  detail: string;
  tone: "running" | "success" | "failed" | "warn" | "delegation" | "info";
}

function list(value: unknown): string {
  return Array.isArray(value) ? value.filter(Boolean).join("、") : typeof value === "string" ? value : "";
}

function clip(text: string, limit = 260): string {
  const value = (text || "").replace(/\s+/g, " ").trim();
  return value.length > limit ? value.slice(0, limit) + "…" : value;
}

function usageText(data: any): string {
  const usage = data?.usage;
  if (!usage || typeof usage !== "object") return "";
  const input = Number(usage.input_tokens) || 0;
  const output = Number(usage.output_tokens) || 0;
  if (!input && !output) return "";
  const cache = Number(usage.cache_read_input_tokens) || 0;
  return `输入 ${input.toLocaleString()} / 输出 ${output.toLocaleString()}` + (cache ? ` / 缓存 ${cache.toLocaleString()}` : "");
}

export function describeActivity(event?: { type: string; data?: any } | null): ActivityDescriptor {
  const data = event?.data || {};
  const message = typeof data.message === "string" ? data.message : "";
  const operations = list(data.operations);
  const effects = list(data.effects);
  const command = Array.isArray(data.command)
    ? data.command.join(" ")
    : typeof data.command === "string" ? data.command : "";
  const paths = Array.isArray(data.changes)
    ? data.changes.map((change: any) => change?.path).filter(Boolean).join("、")
    : "";
  switch (event?.type) {
    case "call.started":
      return { title: "调用模型", detail: [data.provider_id, data.model].filter(Boolean).join(" / "), tone: "running" };
    case "call.completed":
      return { title: "模型已返回", detail: usageText(data), tone: "success" };
    case "call.failed":
      return { title: "模型调用失败", detail: clip(data.error || message), tone: "failed" };
    case "node.started":
      return { title: "开始执行", detail: clip(message), tone: "running" };
    case "node.completed":
      return { title: "节点完成", detail: clip(message), tone: "success" };
    case "node.failed":
      return { title: "节点失败", detail: clip(message || data.error), tone: "failed" };
    case "node.interrupted":
      return { title: "节点中断", detail: clip(message), tone: "warn" };
    case "node.error":
      return { title: "节点错误", detail: clip(message), tone: "failed" };
    case "node.tool_started":
      return {
        title: "执行工具：" + (operations || "tool"),
        detail: clip(effects ? "影响：" + effects : ""),
        tone: "running",
      };
    case "node.tool_result":
      return {
        title: data.status === "failed" ? "工具执行失败：" + (operations || "") : "工具完成：" + (operations || ""),
        detail: clip(data.error || ""),
        tone: data.status === "failed" ? "failed" : "success",
      };
    case "node.resource_read":
      return { title: "读取资料", detail: clip(message || data.ref || ""), tone: "info" };
    case "test.command_started":
    case "test.submission_command_started":
      return { title: "执行命令", detail: clip(command || message), tone: "running" };
    case "test.development_check":
    case "test.submission_check":
      return {
        title: "执行检查" + (data.action ? "：" + data.action : ""),
        detail: clip(message),
        tone: /未通过|失败/.test(message) ? "failed" : "success",
      };
    case "test.paired_retest_passed":
      return { title: "配对复验通过", detail: clip(message), tone: "success" };
    case "files.written":
      return { title: "写入文件", detail: clip(paths || message), tone: "success" };
    case "output.retry":
      return { title: "纠正输出格式", detail: clip(message), tone: "warn" };
    case "output.recovery_guard_cleared":
      return { title: "清除恢复保护", detail: clip(message), tone: "warn" };
    case "orchestration.delegate_started":
      return {
        title: "委派专家" + (data.expert_role ? "：" + data.expert_role : ""),
        detail: clip(message),
        tone: "delegation",
      };
    case "orchestration.delegated":
      return { title: "专家已返回建议", detail: clip(message), tone: "success" };
    case "orchestration.delegate_failed":
      return { title: "专家调用失败", detail: clip(message), tone: "failed" };
    case "orchestration.delegate_cancelled":
      return { title: "专家调用取消", detail: clip(message), tone: "warn" };
    case "orchestration.delegate_retry":
      return { title: "专家输出纠正", detail: clip(message), tone: "warn" };
    default:
      return { title: event?.type || "活动", detail: clip(message), tone: "info" };
  }
}
