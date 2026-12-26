import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api, ApiError } from "../api/client";
import { parseTasks, sameTask, toAdd } from "../lib/chat";
import { Link } from "../lib/router";

/** Backlog tasks drafted in the chat (ADR 0039): pick which ones to add. Nothing is written before the click. */
export function TaskDraft({ projectId, content, ready }: { projectId: string; content: string; ready: boolean }) {
  const qc = useQueryClient();
  const project = useQuery({ queryKey: ["project", projectId], queryFn: () => api.project(projectId), retry: false });
  const [skipped, setSkipped] = useState<ReadonlySet<number>>(new Set());
  const { tasks, decided, unread } = useMemo(() => parseTasks(content), [content]);
  const p = project.data;
  const backlog = p?.backlog;

  const rows = tasks.map((task, i) => ({ task, i, existing: sameTask(task, backlog ?? []) }));
  const picked = rows.filter((r) => !r.existing && !skipped.has(r.i));
  const allThere = rows.length > 0 && rows.every((r) => r.existing);

  const inBacklog = new Map(rows.flatMap((r) => (r.existing ? [[r.task.n, r.existing.id] as const] : [])));
  const { tasks: chosen, problems } = toAdd(picked.map((r) => r.task), inBacklog);
  const numbered = tasks.some((t) => t.after.some((a) => a.startsWith("#")));

  const add = useMutation({
    mutationFn: () => api.addTasks(projectId, chosen, decided),
    // Wait for the new backlog: until it is here, the added tasks would look as if they could be added again.
    onSettled: () =>
      Promise.all([
        qc.invalidateQueries({ queryKey: ["project", projectId] }),
        qc.invalidateQueries({ queryKey: ["projects"] }),
      ]),
  });

  const toggle = (i: number) =>
    setSkipped((s) => {
      const next = new Set(s);
      if (!next.delete(i)) next.add(i);
      return next;
    });

  const missing = project.error instanceof ApiError && project.error.status === 404;
  const warning = { color: "var(--status-warning)" };
  return (
    <div className="my-2 rounded-lg border" style={{ borderColor: "var(--border)", background: "var(--surface-0)" }}>
      <div className="border-b px-2 py-1.5 text-xs font-semibold" style={{ borderColor: "var(--border)" }}>
        Proposed tasks · {p?.name ?? projectId}
      </div>
      {decided.length > 0 ? (
        <div className="border-b px-2 py-1.5 text-xs" style={{ borderColor: "var(--border)" }}>
          <p className="muted">You decided this. Every agent that works on these tasks gets it:</p>
          <ul aria-label="Decided" className="m-0 mt-1 max-h-48 list-none space-y-1 overflow-auto p-0">
            {decided.map((d, i) => (
              <li key={i} className="m-0 break-words">
                <span className="muted">{d.question}</span> {d.answer}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <ul aria-label="Proposed tasks" className="m-0 max-h-72 list-none space-y-1.5 overflow-auto px-2 py-1.5 text-xs">
        {rows.map(({ task, i, existing }) => (
          <li key={i} className="m-0">
            <label className="flex items-start gap-2">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={!existing && !skipped.has(i)}
                disabled={!ready || Boolean(existing) || add.isPending}
                onChange={() => toggle(i)}
              />
              <span className="min-w-0 flex-1 break-words">
                <span className="muted">
                  {numbered ? `#${task.n} · ` : ""}P{task.priority}
                  {task.size ? ` · ~${task.size}` : ""}
                </span>{" "}
                {task.title}
                {task.after.length > 0 ? <span className="block muted">Starts only after: {task.after.join(", ")}</span> : null}
                {task.acceptance ? <span className="block muted">Done when: {task.acceptance}</span> : null}
                {existing ? (
                  <span className="block" style={{ color: "var(--status-good)" }}>
                    In the backlog as {existing.id}
                    {existing.done ? " (done)" : ""}
                  </span>
                ) : null}
              </span>
            </label>
          </li>
        ))}
      </ul>
      {ready && unread.length > 0 ? (
        <div className="px-2 pb-1.5 text-xs" style={warning}>
          Surplus cannot read this, so it will not be added:
          {unread.map((line, i) => (
            <div key={i} className="break-words font-mono">
              {line}
            </div>
          ))}
        </div>
      ) : null}
      {ready && p && problems.length > 0 ? (
        <div role="status" className="px-2 pb-1.5 text-xs" style={warning}>
          {problems.map((text) => (
            <div key={text}>{text}</div>
          ))}
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-2 border-t px-2 py-1.5 text-xs" style={{ borderColor: "var(--border)" }}>
        {missing ? (
          <span style={warning}>No project “{projectId}”.</span>
        ) : p && !backlog ? (
          <span style={warning}>backlog.md cannot be read. Fix it in the Backlog tab first.</span>
        ) : allThere ? null : (
          <button
            type="button"
            className="btn text-xs"
            onClick={() => add.mutate()}
            disabled={!ready || !p || picked.length === 0 || problems.length > 0 || add.isPending}
            title={ready ? "Agents can then work on them, also in automatic runs" : "Wait for the answer to finish"}
          >
            Add {picked.length} {picked.length === 1 ? "task" : "tasks"} to the backlog
          </button>
        )}
        {p ? <Link href={`/projects/${encodeURIComponent(projectId)}/backlog`}>Open the backlog</Link> : null}
        {add.error ? (
          <span role="alert" style={warning}>
            {add.error.message}
          </span>
        ) : null}
      </div>
    </div>
  );
}
