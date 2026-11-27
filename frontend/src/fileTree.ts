import type { FileEntry } from "./types";
export interface FileTreeNode {
  id: string;
  name: string;
  children: FileTreeNode[];
  file?: FileEntry;
  count: number;
}
export function fileTree(files: FileEntry[], physical = false): FileTreeNode[] {
  const roots: FileTreeNode[] = [];
  for (const file of files) {
    const parts = (physical ? file.path : file.display_path || file.path).split(
      "/",
    );
    let children = roots;
    let prefix = "";
    parts.forEach((name, index) => {
      prefix += (prefix ? "/" : "") + name;
      const leaf = index === parts.length - 1;
      const id = leaf ? "file:" + file.path : "folder:" + prefix;
      let node = children.find((n) => n.id === id);
      if (!node) {
        node = { id, name, children: [], count: 0, ...(leaf ? { file } : {}) };
        children.push(node);
      }
      node.count++;
      children = node.children;
    });
  }
  function sort(nodes: FileTreeNode[]) {
    nodes.sort(
      (a, b) =>
        Number(!!a.file) - Number(!!b.file) ||
        a.name.localeCompare(b.name, "zh-CN", { numeric: true }),
    );
    nodes.forEach((n) => sort(n.children));
  }
  sort(roots);
  return roots;
}
export function flattenTree(
  nodes: FileTreeNode[],
  collapsed: Set<string>,
  expand = false,
  depth = 0,
): Array<FileTreeNode & { depth: number }> {
  return nodes.flatMap((n) => [
    { ...n, depth },
    ...(!n.file && (expand || !collapsed.has(n.id))
      ? flattenTree(n.children, collapsed, expand, depth + 1)
      : []),
  ]);
}
