// @vitest-environment node
import { createHash } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { build } from "vite";
import { afterEach, beforeEach, expect, it } from "vitest";
import { BUILT_FROM, builtFrom } from "./builtFrom";

const files = {
  "index.html": '<script type="module" src="/src/main.ts"></script>',
  "package-lock.json": "{}",
  "public/icons/a.svg": "<svg/>",
  "src/main.ts": 'import "./style.css"; import type { T } from "./types"; import { x } from "pkg"; const t: T = x; console.log(t);',
  "src/style.css": "a { color: red }",
  "src/types.ts": "export type T = number;",
  "src/main.test.ts": "",
  "node_modules/pkg/package.json": '{"name":"pkg","main":"index.js","type":"module"}',
  "node_modules/pkg/index.js": "export const x = 1;",
};
let root = "";

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "built-from-"));
  for (const [name, text] of Object.entries(files)) {
    mkdirSync(dirname(join(root, name)), { recursive: true });
    writeFileSync(join(root, name), text);
  }
});
afterEach(() => rmSync(root, { recursive: true }));

it("lists what the pages were made from: no tests, types or packages", async () => {
  const result = await build({ root, configFile: false, logLevel: "silent", plugins: [builtFrom()], build: { write: false } });
  const { output } = result as Extract<typeof result, { output: unknown }>;
  const asset = output.find((o) => o.fileName === BUILT_FROM);
  const record = JSON.parse(String(asset?.type === "asset" ? asset.source : "null")) as Record<string, string>;
  expect(Object.keys(record)).toEqual(["index.html", "package-lock.json", "public/icons/a.svg", "src/main.ts", "src/style.css"]);
  expect(record["src/main.ts"]).toBe(createHash("sha256").update(files["src/main.ts"]).digest("hex"));
});
