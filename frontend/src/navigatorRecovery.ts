export type NavigatorRecoveryOption =
  | "resume_preview" | "budget_preview" | "revision_preview"
  | "versions_review" | "task_review" | "reanalysis_preview";

export interface NavigatorRecoveryCard {
  project_id: string;
  run_id: string;
  state: string;
  blocker: string;
  next_step: string;
  options: NavigatorRecoveryOption[];
}

export function matchesNavigatorRecovery(
  card: NavigatorRecoveryCard | undefined,
  projectId: string | undefined,
  runId: string | undefined,
): card is NavigatorRecoveryCard {
  return Boolean(card && projectId && runId &&
    card.project_id === projectId && card.run_id === runId);
}

export function canOpenNavigatorRecovery(
  card: NavigatorRecoveryCard | undefined,
  projectId: string | undefined,
  runId: string | undefined,
  option: NavigatorRecoveryOption,
): boolean {
  return matchesNavigatorRecovery(card, projectId, runId) &&
    Array.isArray(card.options) && card.options.includes(option) &&
    (option !== "resume_preview" || card.state === "ready");
}

export function navigatorRecoveryPath(card: NavigatorRecoveryCard) {
  return "/projects/" + encodeURIComponent(card.project_id) + "/runs/" +
    encodeURIComponent(card.run_id) + "/navigator-recovery";
}

export interface NavigatorReanalysisPreview {
  run_id: string;
  status: string;
  run_version: number;
  blocked_reason_code: string;
  prepared_instruction: string;
  snapshot: { state: "verified_delivery" | "not_verified"; revision: string | null; sha256: string | null };
  remaining_limits: { model_calls?: number; accounted_tokens?: number };
  unknown_effects: boolean;
  phase_kind: string | null;
  node_id: string | null;
  receipts: {
    saved_revision: number | null;
    edit_receipt: { state: string; revision?: number; draft_sha256?: string };
    check_receipt: { state: string; revision?: number; passed?: boolean; check?: string; workspace_sha256?: string };
  } | null;
  execution_allowed: false;
}

export function navigatorReanalysisPath(card: Pick<NavigatorRecoveryCard, "project_id" | "run_id">, version: number) {
  return "/projects/" + encodeURIComponent(card.project_id) + "/runs/" +
    encodeURIComponent(card.run_id) + "/reanalysis-preview?expected_run_version=" + encodeURIComponent(version);
}

export function scopedReanalysis(
  preview: NavigatorReanalysisPreview | null | undefined,
  runId: string | undefined,
  version: number | undefined,
): preview is NavigatorReanalysisPreview {
  return Boolean(preview && runId && Number.isSafeInteger(version) &&
    preview.execution_allowed === false && preview.run_id === runId && preview.run_version === version &&
    (preview.snapshot?.state === "not_verified" || preview.snapshot?.state === "verified_delivery") &&
    typeof preview.prepared_instruction === "string" && preview.prepared_instruction.length <= 4000);
}

export type AutoReanalysisState =
  | { status: "loading" }
  | { status: "unavailable" }
  | { status: "ready"; preview: NavigatorReanalysisPreview };

export const reanalysisEligibleStates = new Set([
  "failed", "interrupted", "waiting_provider", "budget_exhausted", "environment_required",
]);

export function makeReanalysisKey(projectId: string, runId: string, version: number): string {
  return JSON.stringify([projectId, runId, version]);
}
