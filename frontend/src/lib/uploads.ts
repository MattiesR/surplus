import { useSyncExternalStore } from "react";
import { type Reference, type ReferenceUpload, uploadReference } from "../api/client";

/**
 * Reference files on their way to the server, for the whole app: an upload goes on when you open another tab or page, and
 * one that failed waits here, with its file, until you retry or dismiss it. Files are sent one after the other.
 */
export interface Upload extends ReferenceUpload {
  id: number;
  state: "waiting" | "sending" | "failed";
  progress: number; // 0..1
  error: string | null;
  /** False when the file was refused before it was sent: sending it again would not help. */
  retry: boolean;
}

export type NewUpload = ReferenceUpload & { problem?: string | null };
type Stored = (file: Reference, projectId: string) => void;

let uploads: Upload[] = [];
let nextId = 1;
let sending: { id: number; abort: AbortController } | null = null;
const stored = new Map<number, Stored>();
const listeners = new Set<() => void>();

function set(next: Upload[]): void {
  uploads = next;
  listeners.forEach((l) => l());
}
const patch = (id: number, change: Partial<Upload>) => set(uploads.map((u) => (u.id === id ? { ...u, ...change } : u)));

/** Closing the page would lose files that are not sent yet: let the browser ask first. */
const onLeave = (e: BeforeUnloadEvent) => e.preventDefault();

function next(): void {
  if (sending) return;
  const upload = uploads.find((u) => u.state === "waiting");
  if (!upload) {
    window.removeEventListener("beforeunload", onLeave);
    return;
  }
  window.addEventListener("beforeunload", onLeave);
  void send(upload);
}

async function send(upload: Upload): Promise<void> {
  const { id } = upload;
  const abort = new AbortController();
  sending = { id, abort };
  patch(id, { state: "sending", progress: 0 });
  try {
    const file = await uploadReference(upload, (progress) => patch(id, { progress }), abort.signal);
    stored.get(id)?.(file, upload.projectId);
    drop(id);
  } catch (e) {
    if (!abort.signal.aborted) patch(id, { state: "failed", error: (e as Error).message, retry: true });
  }
  sending = null;
  next();
}

function drop(id: number): void {
  stored.delete(id);
  set(uploads.filter((u) => u.id !== id));
}

export function addUploads(files: NewUpload[], onStored: Stored): void {
  const added = files.map(({ problem = null, ...file }): Upload => {
    const id = nextId++;
    stored.set(id, onStored);
    return { ...file, id, state: problem ? "failed" : "waiting", progress: 0, error: problem, retry: false };
  });
  set([...uploads, ...added]);
  next();
}

export function retryUpload(id: number): void {
  patch(id, { state: "waiting", progress: 0, error: null });
  next();
}

/** Stop an upload, or take a failed one off the list. */
export function removeUpload(id: number): void {
  drop(id);
  if (sending?.id === id) sending.abort.abort();
}

const subscribe = (fn: () => void) => {
  listeners.add(fn);
  return () => listeners.delete(fn);
};

export function useUploads(projectId: string): Upload[] {
  return useSyncExternalStore(subscribe, () => uploads).filter((u) => u.projectId === projectId);
}
