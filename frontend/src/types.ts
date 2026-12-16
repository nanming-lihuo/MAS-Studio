export interface RecordData<T = any> {
  telemetry?: any;
  revisions?: {
    id: string;
    number: number;
    status: string;
    created_at: string;
  }[];
  id: string;
  kind: string;
  project_id: string | null;
  parent_id: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  data: T;
}
export interface Stage {
  review_of?: string[];
  id: string;
  kind: string;
  title: string;
  role: string;
  agent_id: string;
  depends_on: string[];
  reason: string;
  mode: "single" | "parallel" | "challenge";
  owned_files: string[];
  position?: { x: number; y: number };
  provider_id?: string;
  model?: string;
  reasoning_effort?: string;
  work_packages?: { scope: string; files: string[] }[];
}
export interface Graph {
  loops?: FeedbackLoop[];
  complexity: string;
  rationale: string;
  uses_database: boolean;
  engineering_standards: string;
  nodes: Stage[];
}
export interface FeedbackLoop {
  id: string;
  driver: string;
  reviewers: string[];
  max_rounds: number;
  max_tokens?: number;
  exit_condition?: "all_reviewers_pass";
  carry?: ("issues" | "decisions")[];
  on_nonconvergence?: "needs_input";
}
export interface FeedbackLoopState {
  status?: string;
  round?: number;
  max_rounds?: number;
  open_issues?: number;
  reason?: string;
}
export interface FileEntry {
  category?: string;
  display_path?: string;
  report_type?: string | null;
  path: string;
  name: string;
  size: number;
  editable: boolean;
  download?: boolean;
}
export interface Project {
  family_id?: string;
  revision_number?: number;
  name: string;
  task: string;
  standards: string;
  executor: string;
  profile: string;
  orchestration?: "preplanned" | "on_demand";
  require_delegation?: boolean;
  require_code_tests?: boolean;
  delivery_mode?: "auto" | "required" | "code";
  auto_correct_added_tests?: boolean;
  delivery_entry?: string;
  allow_public_search?: boolean;
  public_search_permission?: "deny" | "ask" | "allow" | null;
  delivery_outputs?: string[];
  execution_config?: ExecutionConfig | null;
  provider_id: string;
  model: string;
  context_input_tokens?: number | null;
  reasoning_effort?: string;
  execution_mode: string;
  root: string;
  budget: {
    concurrency: number;
    max_rounds: number;
    max_calls: number | null;
    max_tokens: number | null;
    output_tokens: number;
    test_timeout: number;
    max_resource_chars?: number;
    max_resource_rounds?: number;
    max_node_steps?: number;
    max_node_checks?: number;
  };
  graph_id: string;
  status: string;
  current_version?: string;
  current_delivery_id?: string;
  dirty?: boolean;
  parent_project_id?: string;
}
export interface ExecutionConfig {
  evidence_directories?: string[];
  cwd?: string;
  args?: string[];
  dependencies?: string[];
  short_args?: string[] | null;
  batch_timeout?: number;
  max_seconds?: number | null;
  max_evaluations?: number | null;
  batches?: { id: string; args: string[]; outputs: string[]; evaluations?: number }[];
  output_checks?: Record<string, { exact_text?: string; min_rows?: number; columns?: string[]; group_by?: string[]; groups?: number; finite?: string[]; mean?: Record<string, number>; tolerance?: number; source_files?: string[] }>;
}
export interface RuntimeBudgetDraft {
  max_calls: number | null;
  max_tokens: number | null;
  max_rounds: number;
  max_node_steps?: number;
  max_node_checks?: number;
  max_resource_rounds?: number;
  resume: boolean;
  delivery_max_seconds?: number;
  delivery_max_evaluations?: number;
}
export type ProjectDraft = Omit<Project, "root" | "status" | "graph_id"> & {
  source_directory?: string;
  output_directory?: string;
  builtin_skills?: boolean;
  skill_ids?: string[];
  version?: number;
};
export interface DeliveryCheck {
  entry?: string;
  review_version?: string;
  code_version?: string;
  passed: boolean;
  missing: string[];
  outputs: { path: string; artifact: string; bytes: number; sha256: string; download?: boolean }[];
  batches?: { id: string; status: "passed" | "failed" | "reused" }[];
  exit_codes?: number[];
  error?: string;
  path_suggestions?: Record<string, string>;
  next_action?: string;
  consecutive_failures?: number;
  unexpected_outputs?: string[];
  modified_candidate_paths?: string[];
  log?: string;
  log_truncated?: boolean;
  blocking?: string;
}
export interface ProjectDetail {
  delivery_gap?: string;
  recommended_run_id?: string;
  project_telemetry?: any;
  assistant_jobs?: RecordData[];
  family?: {
    id: string;
    name: string;
    revisions: {
      id: string;
      number: number;
      created_at: string;
      status: string;
    }[];
  };
  project: RecordData<Project>;
  graph: RecordData<{
    graph: Graph;
    approved: boolean;
    executed?: boolean;
    signature: string;
  }>;
  documents: RecordData[];
  runs: RecordData[];
  runs_page?: { has_more: boolean; next_cursor: string | null; limit: number };
  archived_runs?: Pick<RecordData, "id" | "created_at" | "data">[];
  versions: RecordData[];
}
export interface ActivityEvent {
  seq: number;
  node_id: string;
  type: string;
  at: string;
  data: any;
}

export interface RunDetail {
  project_status?: string | null;
  delivery?: {
    required: boolean;
    code_accepted: boolean;
    delivery_passed: boolean;
    can_run: boolean;
    blocked_by_repair_round?: number | null;
    config: {
      delivery_entry?: string;
      delivery_outputs?: string[];
      execution_config?: ExecutionConfig | null;
      executor: string;
      execution_mode: string;
    };
  };
  can_switch_model?: boolean;
  test_correction_targets?: string[];
  local_document_questions?: Record<string, number[]>;
  has_acceptance_entry?: boolean;
  telemetry?: any;
  timeline?: any[];
  node_activity?: Record<string, { type: string; at: string; data: any }>;
  activity_feed?: ActivityEvent[];

  run: RecordData;
  nodes: RecordData[];
  calls: RecordData[];
  artifacts: RecordData[];
  evidence?: {
    overall?: string;
    delivery_overview?: string;
    summary?: string;
    usage?: string;
    test_log?: string;
    tests?: {
      passed: boolean;
      total: number;
      skipped: number;
      exit_codes: number[];
      infrastructure_failure?: boolean;
      error?: string;
    };
    review?: "pass" | "changes_requested";
    review_reports?: { title: string; path: string }[];
    diagnostic?: string[];
    supplemental_checks?: { title?: string; path: string }[];
  };
}
export function nodeRunStatus(data?: RecordData["data"]) {
  if (data?.status === "completed") {
    if (data.test_result)
      return data.test_result.passed
        ? "tests_passed"
        : data.test_result.infrastructure_failure
          ? "tests_blocked"
          : "tests_failed";
    if (data.verdict)
      return data.verdict === "pass" ? "review_passed" : "review_changes";
    if (data.decision?.action === "needs_input") return "needs_input";
  }
  return data?.status || "pending";
}
export const stageNames: Record<string, string> = {
  requirements: "需求分析",
  feasibility: "可行性分析",
  architecture: "概要设计",
  detailed: "详细设计",
  interfaces: "接口契约",
  database: "数据库设计",
  implementation: "代码实现",
  review: "代码评审",
  artifact_review: "产物审阅",
  tests: "测试验收",
  document: "专项设计",
  report: "汇总报告",
};
export const statusNames: Record<string, string> = {
  draft: "待规划",
  historical: "历史项目",
  ready: "已交付",
  queued: "等待调度",
  running: "执行中",
  paused: "已暂停",
  completed: "已完成",
  tests_passed: "测试通过",
  tests_failed: "测试未通过",
  tests_blocked: "测试未能执行（环境）",
  review_passed: "评审通过",
  review_changes: "评审需修改",
  passed: "验收通过",
  failed: "执行失败",
  cancelled: "已取消",
  pending: "等待执行",
  interrupted: "运行中断",
  waiting_provider: "等待模型服务",
  environment_required: "环境待配置",
  budget_exhausted: "预算已达上限",
  needs_input: "待确认",
  delivery_pending: "代码已验收 · 实跑待交付",
  limit_reached: "达到轮次上限",
};
export interface NodeSessionMessage {
  seq: number;
  at: string;
  role: "user" | "assistant";
  content: string;
  kind?: string;
  decision_id?: string;
}
export interface NodeSessionPage {
  session_id: string | null;
  messages: NodeSessionMessage[];
  next_after: number | null;
}
export type ReplyAttachment = {
  id: string;
  name: string;
  size: number;
  image: boolean;
  url: string;
};
