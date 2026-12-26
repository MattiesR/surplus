import type { Reference, ReferenceLimits } from "../api/client";

/** Reference files (ADR 0057): what can be checked before a file is sent. The server checks everything again. */

const MB = 1024 * 1024;
const GB = 1024 * MB;
export const MAX_NOTE = 1000;

export function fileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < MB) return `${Math.round(bytes / 1024)} KB`;
  if (bytes >= GB) return `${(bytes / GB).toFixed(1)} GB`;
  return `${(bytes / MB).toFixed(bytes < 10 * MB ? 1 : 0)} MB`;
}

const suffix = (name: string): string => /\.[^.]+$/.exec(name)?.[0].toLowerCase() ?? "";

const MIME: Record<string, string> = {
  ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
  ".pdf": "application/pdf", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".txt": "text/plain",
};

/** For a file picker. Never `image/*`: with the exact types, an iPhone turns its HEIC photos into JPEG. */
export const accepted = (limits: ReferenceLimits): string =>
  Object.keys(limits.file_bytes)
    .flatMap((s) => (MIME[s] ? [s, MIME[s]] : [s]))
    .join(",");

/** "png, jpg, pdf" for people. */
export const typeNames = (limits: ReferenceLimits): string =>
  Object.keys(limits.file_bytes)
    .filter((s) => s !== ".jpeg")
    .map((s) => s.slice(1))
    .join(", ");

export interface Checked {
  file: File;
  problem: string | null;
}

/** Why each file would be refused, if so. `used` is what the project has already, with the files on their way. */
export function check(files: File[], limits: ReferenceLimits | undefined, used: number): Checked[] {
  if (!limits) return files.map((file) => ({ file, problem: null }));
  let total = used;
  return files.map((file) => {
    const problem = problemOf(file, limits, total);
    if (!problem) total += file.size;
    return { file, problem };
  });
}

function problemOf(file: File, limits: ReferenceLimits, used: number): string | null {
  const type = suffix(file.name);
  const max = limits.file_bytes[type];
  if (type === ".heic" || type === ".heif") return "Agents cannot read HEIC photos. Save it as JPEG or PNG first.";
  if (max === undefined) return `This type of file cannot be used. Possible are ${typeNames(limits)}.`;
  if (file.size === 0) return "The file is empty.";
  if (file.size > max) return `It is ${fileSize(file.size)}; the limit for ${type.slice(1)} files is ${fileSize(max)}.`;
  if (used + file.size > limits.project_bytes)
    return `The reference files of this project would be larger than ${fileSize(limits.project_bytes)} together. Remove some first.`;
  return null;
}

/** The files of a paste. Browsers call every copied picture `image.png`, which says nothing. */
export const pasted = (files: File[]): File[] =>
  files.map((f) => (f.name === "image.png" ? new File([f], "screenshot.png", { type: f.type }) : f));

export const sameFile = (a: Pick<Reference, "name" | "task_id">, b: Pick<Reference, "name" | "task_id">): boolean =>
  a.name === b.name && a.task_id === b.task_id;

/** An unusable file's path below the references folder, as the API wants it. */
export function fromPath(path: string): Pick<Reference, "name" | "task_id"> {
  const m = /^(T-\d{3,9})\/(.+)$/s.exec(path);
  return m ? { task_id: m[1]!, name: m[2]! } : { task_id: null, name: path };
}
