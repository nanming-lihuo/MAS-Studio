import type { RecordData } from "./types";

export interface HistoryPage { items: RecordData[]; has_more: boolean; next_cursor: string | null; limit: number }

export function mergeRunHistory(detail: any, projectId: string, page: HistoryPage) {
  if (!detail || detail.project?.id !== projectId) return detail;
  const byId = new Map<string, RecordData>();
  for (const row of [...(detail.runs || []), ...(detail.archived_runs || []), ...page.items]) {
    const previous = byId.get(row.id);
    if (!previous || (row.version || 0) > (previous.version || 0)) byId.set(row.id, row);
  }
  const rows = [...byId.values()].sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id));
  return { ...detail, runs: rows.filter((row) => !row.data.archived_at),
    archived_runs: rows.filter((row) => row.data.archived_at),
    runs_page: { has_more: page.has_more, next_cursor: page.next_cursor, limit: page.limit } };
}
