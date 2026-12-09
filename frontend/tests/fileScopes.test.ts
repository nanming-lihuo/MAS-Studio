import assert from "node:assert/strict";
import test from "node:test";
import { countWorkspaceFiles, matchesFileScope } from "../src/fileScopes.ts";

test("workspace counts and default scope exclude history without hiding it from other scopes", () => {
  const files = [
    { path: "workspace/main.py", category: "code", name: "main.py", size: 1, editable: true },
    { path: "workspace/tests/test_main.py", category: "tests", name: "test_main.py", size: 1, editable: true },
    { path: "runs/old/logs/test.txt", category: "history", name: "test.txt", size: 1, editable: false },
    { path: "reports/index.md", category: "reports", name: "index.md", size: 1, editable: false },
  ];
  assert.equal(countWorkspaceFiles(files), 2);
  assert.equal(countWorkspaceFiles(files.slice(0, 1), 1205), 1205);
  assert.equal(countWorkspaceFiles(files, -1), 2);
  assert.deepEqual(files.filter((file) => matchesFileScope(file, "workspace")), files.slice(0, 2));
  assert.equal(files.filter((file) => matchesFileScope(file, "")).length, 4);
  assert.equal(files.filter((file) => matchesFileScope(file, "history")).length, 1);
  assert.equal(files.filter((file) => matchesFileScope(file, "reports")).length, 1);
});
