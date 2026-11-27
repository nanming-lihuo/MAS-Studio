// Editing drafts contain project text only. Platform credentials never enter here.
export function readDraft(key: string) {
  try {
    return JSON.parse(localStorage.getItem("mas.draft." + key) || "null");
  } catch {
    return null;
  }
}
export function writeDraft(key: string, value: unknown) {
  try {
    localStorage.setItem("mas.draft." + key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}
export function clearDraft(key: string) {
  localStorage.removeItem("mas.draft." + key);
}
