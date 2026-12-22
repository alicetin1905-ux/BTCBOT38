// Writes which sources the built files belong to; tests/test_frontend_bundle.py checks it.
import { createHash } from "node:crypto";
import { readdirSync, readFileSync, writeFileSync } from "node:fs";

const files = readdirSync("src", { recursive: true, withFileTypes: true })
  .filter((f) => f.isFile() && !f.name.includes(".test."))
  .map((f) => `${f.parentPath}/${f.name}`.replaceAll("\\", "/"));
const all = [...files, "index.html", "package-lock.json", "vite.config.ts"].sort();
const hash = createHash("sha256");
for (const f of all) hash.update(`${f}\n`).update(readFileSync(f)).update("\n");
writeFileSync("../src/btcbot/api/static/sources.sha256", `${hash.digest("hex")}\n`);
