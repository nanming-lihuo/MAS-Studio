import type { RecordData, RunDetail } from "./types.ts";
import { sidebarProjectStatus } from "./liveCallProgress.ts";

export interface ProjectStatusOption {
  value: string;
  label: string;
  count: number;
}

export function projectStatusOptions(
  projects: RecordData[],
  run: RunDetail | undefined,
  labels: Record<string, string>,
): ProjectStatusOption[] {
  const counts = new Map<string, number>();
  for (const p of projects) {
    const status = sidebarProjectStatus(p, run);
    counts.set(status, (counts.get(status) || 0) + 1);
  }
  return [...counts.entries()]
    .map(([value, count]) => ({ value, label: labels[value] || value, count }))
    .sort((a, b) => a.label.localeCompare(b.label, "zh"));
}

export function filterProjects(
  projects: RecordData[],
  query: string,
  statusFilter: string,
  run: RunDetail | undefined,
  labels: Record<string, string>,
): RecordData[] {
  const keyword = query.trim().toLowerCase();
  return projects.filter((p) => {
    const status = sidebarProjectStatus(p, run);
    if (statusFilter !== "all" && status !== statusFilter) return false;
    if (!keyword) return true;
    return String(p.data.name || "").toLowerCase().includes(keyword) ||
      String(labels[status] || status).toLowerCase().includes(keyword);
  });
}

export function statusFilterStillAvailable(options: ProjectStatusOption[], selected: string): boolean {
  return selected === "all" || options.some((option) => option.value === selected);
}
