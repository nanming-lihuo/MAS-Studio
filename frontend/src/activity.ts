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

function reservationText(data: any): string {
  return data.reservation_tokens > 0
    ? `预留 ${data.reservation_tokens.toLocaleString()} Token`
    : "";
}

function usageText(data: any): string {
  if (data.usage_known === false)
    return ["用量未知", reservationText(data)].filter(Boolean).join(" · ");
  const usage = data?.usage;
  if (!usage || typeof usage !== "object") return "";
  const input = usage.input_tokens ?? usage.prompt_tokens ?? usage.promptTokenCount;
  const output = usage.output_tokens ?? usage.completion_tokens ?? usage.candidatesTokenCount;
  const separate = data.protocol === "anthropic" || usage.cache_read_input_tokens != null;
  const cache = usage.cache_read_input_tokens ?? usage.input_tokens_details?.cached_tokens
    ?? usage.prompt_tokens_details?.cached_tokens ?? usage.cachedContentTokenCount;
  const write = usage.cache_creation_input_tokens;
  const sum = input != null && output != null ? Number(input) + Number(output) : null;
  const total = separate && sum != null ? sum : usage.total_tokens ?? usage.totalTokenCount ?? sum;
  return [
    total != null && `计入 ${total.toLocaleString()} Token`,
    input != null && `输入 ${input.toLocaleString()}`,
    output != null && `输出 ${output.toLocaleString()}`,
    cache > 0 && `${separate ? "另列缓存读取" : "输入中含缓存"} ${cache.toLocaleString()}`,
    write > 0 && `另列缓存写入 ${write.toLocaleString()}`,
  ].filter(Boolean).join(" / ");
}

function operationDetail(operation: string, value: any): string {
  if (operation === "draft" && value && typeof value === "object") {
    const parts = [
      value.action,
      value.check ? `检查=${value.check}` : "",
      value.target ? `目标=${value.target}` : "",
    ].filter(Boolean);
    const files =
      value.files && typeof value.files === "object" ? Object.keys(value.files) : [];
    if (files.length) parts.push("文件=" + files.join("、"));
    return `draft: ${parts.join(" · ")}`;
  }
  if (operation === "read" && Array.isArray(value)) {
    const refs = value
      .map((item) => item?.ref || item?.path || JSON.stringify(item))
      .filter(Boolean);
    return (
      "read: " +
      refs.slice(0, 6).join("、") +
      (refs.length > 6 ? ` 等 ${refs.length} 项` : "")
    );
  }
  if (operation === "delegate" && value && typeof value === "object")
    return "delegate: " + clip(String(value.question || value.role || ""), 160);
  if (Array.isArray(value))
    return `${operation}: ${value
      .map((item) => (typeof item === "string" ? item : clip(JSON.stringify(item), 120)))
      .join("、")}`;
  if (value && typeof value === "object")
    return `${operation}: ${clip(JSON.stringify(value), 160)}`;
  return `${operation}: ${String(value)}`;
}

function argumentText(raw: unknown): string {
  if (typeof raw !== "string" || !raw.trim()) return "";
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return clip(String(parsed));
    if (Array.isArray(parsed))
      return clip(
        parsed
          .map((value) => (typeof value === "string" ? value : JSON.stringify(value)))
          .join("、"),
      );
    return clip(
      Object.entries(parsed)
        .map(([operation, value]) => operationDetail(operation, value))
        .join(" · "),
      320,
    );
  } catch {
    return clip(raw);
  }
}

function commandText(raw: unknown): string {
  if (Array.isArray(raw)) return raw.join(" ");
  if (typeof raw !== "string") return "";
  const text = raw.trim();
  if (text.startsWith("[")) {
    try {
      const parsed = JSON.parse(text);
      if (Array.isArray(parsed)) return parsed.join(" ");
    } catch {
      // Keep the original text when it is not a serialized command list.
    }
  }
  return text;
}

export function describeActivity(event?: { type: string; data?: any } | null): ActivityDescriptor {
  const data = event?.data || {};
  const message = typeof data.message === "string" ? data.message : "";
  const operations = list(data.operations);
  const effects = list(data.effects);
  const command = commandText(data.command);
  const paths = Array.isArray(data.changes)
    ? data.changes.map((change: any) => change?.path).filter(Boolean).join("、")
    : "";
  switch (event?.type) {
    case "call.started": {
      const limit = data.output_token_limit;
      const output = limit > 0
        ? `请求输出上限 ${limit.toLocaleString()} Token` +
          (data.requested_output_token_limit === 0 ? "（自动设置）" : "")
        : limit === 0 ? "输出上限由供应商决定" : "";
      return {
        title: "调用模型",
        detail: [data.provider_id, data.model, output, reservationText(data)].filter(Boolean).join(" / "),
        tone: "running",
      };
    }
    case "call.completed":
      return {
        title: "模型已返回",
        detail: usageText(data),
        tone: "success",
      };
    case "call.failed": {
      const detail = [clip(data.error || message), usageText(data)].filter(Boolean).join(" · ");
      return data.status === "interrupted"
        ? { title: "模型调用已中断", detail, tone: "warn" }
        : { title: "模型调用失败", detail, tone: "failed" };
    }
    case "call.budget_released":
      return {
        title: "释放调用预留用量",
        detail: [data.released_tokens > 0 && `已释放 ${data.released_tokens.toLocaleString()} Token`, clip(data.reason || message)].filter(Boolean).join(" · "),
        tone: "warn",
      };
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
    case "node.tool_prepared":
      return {
        title: "准备工具：" + (operations || "tool"),
        detail: argumentText(data.parameters),
        tone: "info",
      };
    case "node.tool_started":
      return {
        title: "执行工具：" + (operations || "tool"),
        detail: argumentText(data.parameters) || clip(effects ? "影响：" + effects : ""),
        tone: "running",
      };
    case "node.tool_result":
      return {
        title:
          data.status === "failed"
            ? "工具执行失败：" + (operations || "")
            : data.status === "denied"
              ? "工具被拒绝：" + (operations || "")
              : "工具完成：" + (operations || ""),
        detail: clip(
          data.error ||
            data.result ||
            (data.status === "denied"
              ? "权限校验未通过"
              : data.status === "failed"
                ? data.artifact
                  ? "错误详情已归档到工具记录"
                  : "未返回错误详情"
                : message),
          400,
        ),
        tone:
          data.status === "failed"
            ? "failed"
            : data.status === "denied"
              ? "warn"
              : "success",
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
        tone: data.infrastructure_failure
          ? "warn"
          : /未通过|失败/.test(message)
            ? "failed"
            : "success",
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
