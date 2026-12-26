import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ProjectDetail, type TaskOrder } from "../api/client";

const key = (l: TaskOrder["links"][number]) => `${l.task} ${l.after}`;

/** Which tasks should wait for which (ADR 0069): Claude suggests it, and one click stores what you keep ticked. */
export function Order({ project }: { project: ProjectDetail }) {
  const qc = useQueryClient();
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const ask = useMutation({ mutationFn: () => api.suggestOrder(project.id), onSuccess: () => setLeft(new Set()) });
  const add = useMutation({
    mutationFn: (links: TaskOrder["links"]) => api.addLinks(project.id, links.map(({ task, after }) => ({ task, after }))),
    onSuccess: () => ask.reset(),
    onSettled: () => qc.invalidateQueries({ queryKey: ["project", project.id], exact: true }),
  });
  const title = (id: string) => project.backlog?.find((t) => t.id === id)?.title ?? "";
  const found = ask.data;
  const picked = found?.links.filter((l) => !left.has(key(l))) ?? [];
  const toggle = (k: string) =>
    setLeft((s) => {
      const next = new Set(s);
      if (!next.delete(k)) next.add(k);
      return next;
    });
  const error = ask.error ?? add.error;
  return (
    <div className="space-y-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="btn" onClick={() => ask.mutate()} disabled={ask.isPending || add.isPending}>
          {ask.isPending ? "Claude reads the backlog…" : "Suggest the order"}
        </button>
        <span className="text-xs muted" role="status">
          {add.isSuccess && !found ? "Saved: agents now follow this order." : "Claude looks for tasks that should wait for others. Uses a little of your limits."}
        </span>
      </div>
      {error && (
        <p role="alert">
          <span aria-hidden style={{ color: "var(--status-critical)" }}>
            ▲
          </span>{" "}
          {error.message}
        </p>
      )}
      {found && (
        <section className="card space-y-3 p-4" aria-label="Suggested order">
          {found.links.length === 0 && <p>No task needs to wait for another one that it does not wait for already.</p>}
          {found.links.length > 0 && (
            <ul className="space-y-2">
              {found.links.map((l) => (
                <li key={key(l)}>
                  <label className="flex items-start gap-3">
                    <input type="checkbox" className="mt-1" checked={!left.has(key(l))} onChange={() => toggle(key(l))} disabled={add.isPending} />
                    <span className="min-w-0 break-words">
                      <strong className="font-medium">{l.task}</strong> {title(l.task)} <span className="muted">waits for</span>{" "}
                      <strong className="font-medium">{l.after}</strong> {title(l.after)}
                      {l.why && <span className="block text-xs muted">{l.why}</span>}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          )}
          {found.duplicates.length > 0 && (
            <div>
              <h3 className="font-medium">Probably the same task twice</h3>
              <ul className="mt-1 space-y-1.5">
                {found.duplicates.map((d) => (
                  <li key={d.task} className="break-words">
                    <strong className="font-medium">{d.task}</strong> {title(d.task)} <span className="muted">and</span>{" "}
                    <strong className="font-medium">{d.same_as}</strong> {title(d.same_as)}
                    {d.why && <span className="block text-xs muted">{d.why}</span>}
                  </li>
                ))}
              </ul>
              <p className="mt-1 text-xs muted">Delete the one you do not need under To do or Proposals.</p>
            </div>
          )}
          <div className="flex gap-2">
            {found.links.length > 0 && (
              <button type="button" className="btn btn-primary" onClick={() => add.mutate(picked)} disabled={picked.length === 0 || add.isPending}>
                {add.isPending ? "Saving…" : `Use ${picked.length === 1 ? "this link" : `these ${picked.length} links`}`}
              </button>
            )}
            <button type="button" className="btn" onClick={() => ask.reset()} disabled={add.isPending}>
              Close
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
