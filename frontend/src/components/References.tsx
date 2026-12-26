import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { api, type ProjectDetail, type Reference, type References, referenceUrl } from "../api/client";
import { mediaKind } from "../lib/media";
import { check, fileSize, fromPath, MAX_NOTE, sameFile } from "../lib/references";
import { addUploads, type NewUpload, removeUpload, retryUpload, type Upload, useUploads } from "../lib/uploads";
import { FileDrop } from "./FileDrop";
import { Picture, Video } from "./Media";

/** Below ["project", id], so everything that refreshes the project refreshes its files too. */
const referencesKey = (projectId: string) => ["project", projectId, "references"];

export const useReferences = (projectId: string) =>
  useQuery({ queryKey: referencesKey(projectId), queryFn: () => api.references(projectId) });

/** Send files; also after the page that started it is gone. */
export function startUploads(qc: QueryClient, files: NewUpload[]): void {
  addUploads(files, (file, projectId) => {
    qc.setQueryData<References>(
      referencesKey(projectId),
      (old) => old && { ...old, files: [...old.files.filter((f) => !sameFile(f, file)), file], used_bytes: old.used_bytes + file.size },
    );
    void qc.invalidateQueries({ queryKey: referencesKey(projectId) });
  });
}

function Problem({ children }: { children: React.ReactNode }) {
  return (
    <p role="alert" className="break-words text-xs">
      <span aria-hidden style={{ color: "var(--status-critical)" }}>
        ▲
      </span>{" "}
      {children}
    </p>
  );
}

function UploadRow({ upload: u }: { upload: Upload }) {
  const percent = Math.round(u.progress * 100);
  const name = u.file.name;
  return (
    <li className="space-y-1 rounded-md border p-2 text-sm" style={{ borderColor: "var(--border)" }}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1 break-words">
          {name} <span className="text-xs muted">{fileSize(u.file.size)}</span>
        </span>
        {u.state === "failed" && u.retry && (
          <button type="button" className="btn" onClick={() => retryUpload(u.id)} aria-label={`Try again: ${name}`}>
            Try again
          </button>
        )}
        <button
          type="button"
          className="btn"
          onClick={() => removeUpload(u.id)}
          aria-label={`${u.state === "failed" ? "Dismiss" : "Cancel"}: ${name}`}
        >
          {u.state === "failed" ? "Dismiss" : "Cancel"}
        </button>
      </div>
      {u.state === "failed" ? (
        <Problem>Not added. {u.error}</Problem>
      ) : (
        <div className="flex items-center gap-2 text-xs muted">
          <progress className="upload-progress" max={100} value={percent} aria-label={`Upload of ${name}`} />
          <span className="tabular-nums">
            {u.state === "waiting" ? "Waiting" : percent === 100 ? "Checking…" : `${percent}%`}
          </span>
        </div>
      )}
    </li>
  );
}

function FileCard({ projectId, file: f }: { projectId: string; file: Reference }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null); // null: shows the saved note
  const url = referenceUrl(projectId, f);
  const kind = mediaKind(f.name);
  const refresh = () => void qc.invalidateQueries({ queryKey: referencesKey(projectId) });
  const change = (fn: (files: Reference[]) => Reference[]) =>
    qc.setQueryData<References>(referencesKey(projectId), (old) => old && { ...old, files: fn(old.files) });
  const save = useMutation({
    mutationFn: (note: string) => api.noteReference(projectId, f, note),
    onSuccess: (saved, sent) => {
      change((files) => files.map((x) => (sameFile(x, f) ? saved : x)));
      setDraft((now) => (now === sent ? null : now)); // keep what was typed meanwhile
    },
    onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: () => api.deleteReference(projectId, f),
    onSuccess: () => change((files) => files.filter((x) => !sameFile(x, f))),
    onSettled: refresh,
  });
  const error = save.error ?? remove.error;
  const shown = { url, file: f.name, label: f.note || f.name, hint: "This browser may not know this format; agents still get the file." };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (draft !== null) save.mutate(draft);
  };
  return (
    <li className="ref-card" aria-label={f.name}>
      <div className="media ref-view">
        {kind === "image" ? (
          <Picture {...shown} />
        ) : kind === "video" ? (
          <Video {...shown} />
        ) : (
          <a className="btn" href={url} target="_blank" rel="noreferrer" aria-label={`Open ${f.name}`}>
            Open {kind === "document" ? "PDF" : "text"}
          </a>
        )}
      </div>
      <div className="flex items-start gap-2">
        <p className="min-w-0 flex-1 text-sm" style={{ overflowWrap: "anywhere" }}>
          {f.name} <span className="text-xs whitespace-nowrap muted">{fileSize(f.size)}</span>
        </p>
        <button
          type="button"
          className="btn"
          aria-label={`Remove ${f.name}`}
          disabled={remove.isPending}
          onClick={() => {
            if (confirm(`Remove “${f.name}”? The file and its note are deleted, and cannot be brought back.`)) remove.mutate();
          }}
        >
          Remove
        </button>
      </div>
      <form className="space-y-1" onSubmit={submit}>
        <textarea
          className="field w-full"
          rows={2}
          maxLength={MAX_NOTE}
          aria-label={`Note for ${f.name}`}
          placeholder="What should agents use it for?"
          value={draft ?? f.note ?? ""}
          onChange={(e) => setDraft(e.target.value === (f.note ?? "") ? null : e.target.value)}
        />
        {draft !== null && (
          <button type="submit" className="btn" disabled={save.isPending} aria-label={`Save note for ${f.name}`}>
            {save.isPending ? "Saving…" : "Save note"}
          </button>
        )}
      </form>
      {error && <Problem>{error.message}</Problem>}
    </li>
  );
}

function Files({ projectId, files, label }: { projectId: string; files: Reference[]; label: string }) {
  if (files.length === 0) return null;
  return (
    // A thumbnail dragged into the box above would be added once more.
    <ul className="ref-grid" aria-label={label} onDragStart={(e) => e.preventDefault()}>
      {files.map((f) => (
        <FileCard key={`${f.task_id}/${f.name}/${f.modified_at}`} projectId={projectId} file={f} />
      ))}
    </ul>
  );
}

/** The files of a project (`taskId` null) or of one task: add, look, write notes, remove. */
export function ReferenceFiles({ projectId, taskId }: { projectId: string; taskId: string | null }) {
  const qc = useQueryClient();
  const list = useReferences(projectId);
  const all = useUploads(projectId);
  const uploads = all.filter((u) => u.taskId === taskId);
  const add = (files: File[]) => {
    const onTheirWay = all.filter((u) => u.state !== "failed").reduce((sum, u) => sum + u.file.size, 0);
    const checked = check(files, list.data?.limits, (list.data?.used_bytes ?? 0) + onTheirWay);
    startUploads(qc, checked.map(({ file, problem }) => ({ projectId, taskId, file, note: "", problem })));
  };
  const what = taskId ?? "the project";
  return (
    <div className="space-y-3" data-files>
      <FileDrop label={`Add files for ${what}`} limits={list.data?.limits} onFiles={add} />
      {uploads.length > 0 && (
        <ul className="space-y-2" aria-label={`Uploads for ${what}`}>
          {uploads.map((u) => (
            <UploadRow key={u.id} upload={u} />
          ))}
        </ul>
      )}
      {list.error && <Problem>{list.error.message}</Problem>}
      {list.data && <Files projectId={projectId} files={list.data.files.filter((f) => f.task_id === taskId)} label={`Files for ${what}`} />}
    </div>
  );
}

/** For a task's row: how many files it has, and whether an upload needs you. */
export function AttachButton(props: { taskId: string; count: number | undefined; uploads: Upload[]; open: boolean; onClick: () => void }) {
  const { taskId, count, uploads } = props;
  const failed = uploads.some((u) => u.state === "failed");
  const state = failed ? ", an upload failed" : uploads.length > 0 ? ", uploading" : "";
  return (
    <button
      type="button"
      className="btn whitespace-nowrap"
      onClick={props.onClick}
      aria-expanded={props.open}
      aria-label={`Files for ${taskId}: ${count ?? "…"}${state}`}
      title="Attach reference files: screenshots, PDFs, videos or notes for the agent"
    >
      <span aria-hidden>
        Files {count ?? "…"}
        {failed ? " ▲" : uploads.length > 0 ? " ↑" : ""}
      </span>
    </button>
  );
}

function Unusable({ projectId, items }: { projectId: string; items: References["unusable"] }) {
  const qc = useQueryClient();
  const remove = useMutation({
    mutationFn: (path: string) => api.deleteReference(projectId, fromPath(path)),
    onSettled: () => void qc.invalidateQueries({ queryKey: referencesKey(projectId) }),
  });
  if (items.length === 0) return null;
  return (
    <section className="card space-y-2 p-4 text-sm" aria-label="Files that cannot be used">
      <h2 className="text-sm font-medium muted">Files that cannot be used</h2>
      <p className="text-xs muted">They are in .surplus/references/, but agents do not get them.</p>
      <ul className="space-y-2">
        {items.map((u) => (
          <li key={u.path} className="flex items-start gap-2">
            <span className="min-w-0 flex-1" style={{ overflowWrap: "anywhere" }}>
              {u.path}: <span className="muted">{u.reason}</span>
            </span>
            <button
              type="button"
              className="btn"
              aria-label={`Remove ${u.path}`}
              disabled={remove.isPending}
              onClick={() => {
                if (confirm(`Remove “${u.path}”? The file is deleted, and cannot be brought back.`)) remove.mutate(u.path);
              }}
            >
              Remove
            </button>
          </li>
        ))}
      </ul>
      {remove.error && <Problem>{remove.error.message}</Problem>}
    </section>
  );
}

/** The project page's References tab: the project's own files, and those of its tasks, also of finished or deleted ones. */
export function ReferencesTab({ project: p }: { project: ProjectDetail }) {
  const list = useReferences(p.id);
  const files = list.data?.files ?? [];
  const taskIds = [...new Set(files.flatMap((f) => f.task_id ?? []))].sort();
  const title = (id: string) => {
    if (!p.backlog) return id; // backlog.md has an error, so its tasks are not known
    const task = p.backlog.find((t) => t.id === id);
    return task ? `${id} ${task.title}${task.done ? " (done)" : ""}` : `${id} (deleted task)`;
  };
  return (
    <section className="space-y-4" aria-label="References">
      <div className="card space-y-3 p-4">
        <div className="text-sm">
          <h2 className="text-sm font-medium muted">For the whole project</h2>
          <p className="mt-1 text-xs muted">
            Every agent run on this project can read these files. For one task only, use “Files” next to the task in the Backlog. Add nothing
            secret: agents have internet access.
          </p>
        </div>
        <ReferenceFiles projectId={p.id} taskId={null} />
        {list.data && (
          <p className="text-xs muted">
            {fileSize(list.data.used_bytes)} of {fileSize(list.data.limits.project_bytes)} used, with the files of all tasks.
          </p>
        )}
      </div>
      {taskIds.map((id) => (
        <div key={id} className="card space-y-3 p-4">
          <h2 className="text-sm">{title(id)}</h2>
          <Files projectId={p.id} files={files.filter((f) => f.task_id === id)} label={`Files for ${id}`} />
        </div>
      ))}
      <Unusable projectId={p.id} items={list.data?.unusable ?? []} />
    </section>
  );
}
