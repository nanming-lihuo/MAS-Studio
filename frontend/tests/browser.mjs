import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const result = spawnSync(process.env.MAS_TEST_PYTHON || "python", [fileURLToPath(new URL("./workspace_browser.py", import.meta.url))], { stdio: "inherit" });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
