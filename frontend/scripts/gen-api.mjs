// Regenerates src/lib/api-types.ts from the FastAPI schema (no running server needed).
import { execFileSync } from "node:child_process";
import { existsSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const backend = resolve(root, "..", "backend");
const py = process.platform === "win32"
  ? join(backend, ".venv", "Scripts", "python.exe")
  : join(backend, ".venv", "bin", "python");
if (!existsSync(py)) {
  console.error(`Backend venv not found at ${py}. Run scripts/dev-setup.ps1 first.`);
  process.exit(1);
}
const schema = join(root, "openapi.json");
execFileSync(py, ["-m", "app.api.openapi_export", schema], { cwd: backend, stdio: "inherit" });
const cli = join(root, "node_modules", "openapi-typescript", "bin", "cli.js");
execFileSync(process.execPath, [cli, schema, "-o", join(root, "src", "lib", "api-types.ts")], { stdio: "inherit" });
rmSync(schema);
