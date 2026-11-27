import { marked } from "marked";
import DOMPurify from "dompurify";
export function renderMarkdown(value: string) {
  const text = (value || "")
    .split(/(```[\s\S]*?```|`[^`\n]+`)/g)
    .map((part) =>
      part.startsWith("`")
        ? part
        : part.replace(/\*\*([^*\n]+)\*\*(?=[\p{L}\p{N}])/gu, "**$1** "),
    )
    .join("");
  return DOMPurify.sanitize(
    String(marked.parse(text, { gfm: true, breaks: true })),
  );
}
