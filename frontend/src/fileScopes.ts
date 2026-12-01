import type { FileEntry } from "./types";

export function countWorkspaceFiles(files: FileEntry[]): number {
  return files.filter((file) => file.path.startsWith("workspace/")).length;
}

export function matchesFileScope(file: FileEntry, scope: string): boolean {
  return scope === "workspace" ? file.path.startsWith("workspace/") : !scope || file.category === scope;
}
