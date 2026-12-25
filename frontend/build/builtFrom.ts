import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join, relative, sep } from "node:path";
import type { Plugin } from "vite";

export const BUILT_FROM = "built-from.json";

/** Writes `built-from.json` next to the built pages: each file of this folder they were made from, with its SHA-256.
 *  `surplus/source.py` compares it with the files that are there now (ADR 0056). */
export function builtFrom(): Plugin {
  let root = "";
  let config: string[] = [];
  let publicDir = "";
  return {
    name: "surplus-built-from",
    apply: "build",
    configResolved(c) {
      root = c.root;
      config = c.configFileDependencies; // vite.config.ts and what it imports, such as this file
      publicDir = c.publicDir;
    },
    generateBundle() {
      // The modules the build really read, so tests and files with only types are not in the list.
      const modules = [...this.getModuleIds()].map((id) => id.replace(/[?#].*$/, ""));
      const copied = existsSync(publicDir)
        ? readdirSync(publicDir, { recursive: true, withFileTypes: true })
            .filter((e) => e.isFile())
            .map((e) => join(e.parentPath, e.name))
        : [];
      const files = [...modules, ...config, ...copied, join(root, "package-lock.json")]
        .map((path) => [relative(root, path).split(sep).join("/"), path] as const)
        .filter(([name, path]) => !/^\.\.\/|(^|\/)node_modules\/|\0/.test(name) && existsSync(path));
      const hashes = files.map(([name, path]) => [name, createHash("sha256").update(readFileSync(path)).digest("hex")]);
      const source = JSON.stringify(Object.fromEntries(hashes.sort()), null, 1);
      this.emitFile({ type: "asset", fileName: BUILT_FROM, source });
    },
  };
}
