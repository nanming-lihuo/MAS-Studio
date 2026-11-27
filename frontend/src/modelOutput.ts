export interface StreamFile {
  path: string;
  content: string;
  length: number;
  complete: boolean;
}

// Read only fields with a defined meaning from a possibly unfinished JSON response.
// File contents are scanned as strings, so code with JSON-like text cannot add UI fields.
export function readStreamOutput(source: string) {
  const text = source.trimStart().replace(/^```(?:json)?\s*/i, "");
  let cursor = 0;
  let summary = "";
  const files: StreamFile[] = [];
  const whitespace = () => {
    while (/\s/.test(text[cursor] || "")) cursor++;
  };
  function take(char: string) {
    whitespace();
    if (text[cursor] !== char) return false;
    cursor++;
    return true;
  }
  function string() {
    whitespace();
    if (text[cursor] !== '"') return null;
    const start = cursor++;
    let end = cursor;
    let complete = false;
    while (cursor < text.length) {
      const char = text[cursor++];
      if (char === '"') {
        complete = true;
        break;
      }
      if (char === "\\") {
        const escape = text[cursor++];
        if (escape === "u") cursor += 4;
        if (cursor > text.length) break;
      }
      end = cursor;
    }
    try {
      const value: string = JSON.parse(text.slice(start, end) + '"');
      return { value, complete };
    } catch {
      return null;
    }
  }
  function skipValue() {
    whitespace();
    if (text[cursor] === '"') return Boolean(string()?.complete);
    if (text[cursor] !== "{" && text[cursor] !== "[") {
      while (cursor < text.length && !/[,}\]]/.test(text[cursor])) cursor++;
      return cursor < text.length;
    }
    const stack = [];
    while (cursor < text.length) {
      const char = text[cursor];
      if (char === '"') {
        if (!string()?.complete) return false;
        continue;
      }
      cursor++;
      if (char === "{" || char === "[") stack.push(char);
      if (char === "}" || char === "]") {
        if (stack.pop() !== (char === "}" ? "{" : "[")) return false;
        if (!stack.length) return true;
      }
    }
    return false;
  }
  function readFiles() {
    do {
      const name = string();
      if (!name?.complete || !take(":")) return false;
      const content = string();
      files.push({
        path: name.value,
        content: content?.value.slice(-6000) || "",
        length: content?.value.length || 0,
        complete: content?.complete || false,
      });
      if (!content?.complete) return false;
    } while (take(","));
    return take("}");
  }
  if (take("{")) {
    do {
      const key = string();
      if (!key?.complete || !take(":")) break;
      whitespace();
      if (
        ["summary", "answer", "assessment"].includes(key.value) &&
        text[cursor] === '"'
      ) {
        const field = string();
        if (field) summary = field.value.slice(0, 4000);
        if (!field?.complete) break;
      } else if (key.value === "files" && take("{")) {
        if (!take("}") && !readFiles()) break;
      } else if (!skipValue()) break;
    } while (take(","));
  }
  return { summary, files };
}
