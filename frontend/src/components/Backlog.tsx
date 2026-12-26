import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type DragEvent, type FormEvent, type ReactNode, useEffect, useState } from "react";
import { api, ApiError, type ProjectDetail, type Task } from "../api/client";
import { mergeOrder, split, titleSaysAfter, type View, VIEWS, viewOf } from "../lib/backlog";
import { Link } from "../lib/router";
import { useUploads } from "../lib/uploads";
import { DependencyPicker, WaitsFor } from "./Dependencies";
import { Order } from "./Order";
import { AttachButton, ReferenceFiles, useReferences } from "./References";
import { RunNow } from "./Runs";

const SIZES = ["", "S", "M", "L"] as const;

const LABELS: Record<View, string> = { todo: "To do", proposals: "Proposals", done: "Done" };
const LIST_NAMES: Record<View, string> = {
  todo: "Tasks waiting to run, in priority order",
  proposals: "Proposals waiting for your decision",
  done: "Finished tasks, newest first",
};
const EMPTY: Record<View, string> = {
  todo: "Nothing is waiting to run. Add a task below, or accept a proposal.",
  proposals: "No proposals. When an agent suggests a follow-up task, it waits here until you accept or delete it.",
  done: "No finished tasks yet.",
};

/**
 * Backlog tab: tasks waiting to run, proposals and finished tasks, each in a list of its own (ADR 0038).
 * Every action edits .surplus/backlog.md through the API, guarded by the file's hash.
 */
export function Backlog({ project, view }: { project: ProjectDetail; view: View }) {
  const qc = useQueryClient();
  const hash = project.docs.backlog!.hash;
  const tasks = project.backlog ?? [];
  const [dragId, setDragId] = useState<string | null>(null);
  const [runFor, setRunFor] = useState<string | null>(null);
  const [filesFor, setFilesFor] = useState<string | null>(null);
  const [afterFor, setAfterFor] = useState<string | null>(null);
  const references = useReferences(project.id);
  const uploads = useUploads(project.id);
  const [error, setError] = useState<string | null>(null);
  const [moved, setMoved] = useState("");
  const [ticked, setTicked] = useState<string[]>([]);
  const lists = split(tasks);
  const shown = lists[view];
  // In the file's order, and without proposals that were accepted, finished or deleted elsewhere meanwhile.
  const selected = lists.proposals.filter((t) => ticked.includes(t.id));
  useEffect(() => {
    setMoved("");
    setError(null);
    setTicked([]);
  }, [view]);

  /** The buttons wait for the new file and its hash: a next change with the old hash would be refused. */
  const done = () => {
    void qc.invalidateQueries({ queryKey: ["projects"] });
    return qc.invalidateQueries({ queryKey: ["project", project.id], exact: true }); // no file changed
  };
  const run = useMutation({
    mutationFn: (fn: () => Promise<unknown>) => fn(),
    onMutate: () => setMoved(""),
    onSuccess: () => setError(null),
    onError: (e) =>
      setError(
        e instanceof ApiError && e.isConflict
          ? "backlog.md changed on disk; the list has been refreshed. Try again."
          : (e as Error).message,
      ),
    onSettled: done,
  });

  /** Save a change, and say where the task went when it leaves the list on the screen. */
  const change = (task: Task, patch: { done?: boolean; proposed?: boolean }) => {
    const flags = patch.proposed === false ? task.flags.filter((f) => f !== "proposed") : task.flags;
    const to = viewOf({ done: patch.done ?? task.done, flags });
    run.mutate(() => api.updateTask(project.id, task.id, { base_hash: hash, ...patch }), {
      onSuccess: () => setMoved(`${task.id} is now under ${LABELS[to]}.`),
    });
  };

  /** Accept or delete every ticked proposal in one edit of the file: all of them or none. */
  const decide = (action: "accept" | "delete") => {
    const ids = selected.map((t) => t.id);
    const what = ids.length === 1 ? ids[0]! : `${ids.length} proposals`;
    if (action === "delete") {
      const list = selected.map((t) => `${t.id} ${t.title}`).join("\n");
      if (!confirm(`Delete ${what} from backlog.md?\n\n${list}`)) return;
    }
    const be = ids.length === 1 ? "is" : "are";
    run.mutate(() => api.decideProposals(project.id, { ids, action, base_hash: hash }), {
      onSuccess: () => {
        setTicked([]);
        setMoved(action === "accept" ? `${what} ${be} now under ${LABELS.todo}.` : `${what} ${be} deleted.`);
      },
    });
  };

  const reorder = (ids: string[]) => {
    const all = mergeOrder(
      tasks.map((t) => t.id),
      ids,
    );
    run.mutate(() => api.reorderTasks(project.id, all, hash));
  };

  const move = (id: string, delta: number) => {
    const ids = shown.map((t) => t.id);
    const i = ids.indexOf(id);
    const j = i + delta;
    if (i < 0 || j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j]!, ids[i]!];
    reorder(ids);
  };

  const dropOn = (targetId: string) => (e: DragEvent) => {
    e.preventDefault();
    if (!dragId || dragId === targetId) return;
    const ids = shown.map((t) => t.id).filter((x) => x !== dragId);
    ids.splice(ids.indexOf(targetId), 0, dragId);
    setDragId(null);
    reorder(ids);
  };

  if (project.backlog === null) {
    const err = project.errors.find((e) => e.doc === "backlog");
    return (
      <p className="card p-4 text-sm" role="alert">
        backlog.md has an error{err?.line ? ` on line ${err.line}` : ""}: {err?.message}. Fix it in the “Edit as text” view.
      </p>
    );
  }

  return (
    <div className="space-y-3">
      <nav className="segments segments-3" aria-label="Backlog lists">
        {VIEWS.map((v) => (
          <Link
            key={v}
            href={`/projects/${encodeURIComponent(project.id)}/backlog${v === "todo" ? "" : `/${v}`}`}
            aria-current={v === view ? "page" : undefined}
          >
            {LABELS[v]} <span className="muted">{lists[v].length}</span>
          </Link>
        ))}
      </nav>
      <p role="status" className={moved ? "text-sm muted" : "sr-only"}>
        {moved}
      </p>
      {error && (
        <p className="text-sm" role="alert">
          <span aria-hidden style={{ color: "var(--status-critical)" }}>
            ▲
          </span>{" "}
          {error}
        </p>
      )}
      {view === "todo" && project.held_by && project.held_by.length > 0 && (
        <p className="text-sm">
          <span aria-hidden style={{ color: "var(--status-warning)" }}>
            ▲
          </span>{" "}
          Automatic runs start nothing new here: the work on {project.held_by.join(", ")} waits for you to merge or discard it.{" "}
          <Link href="/review" className="underline">
            Review
          </Link>
        </p>
      )}
      {view === "todo" && shown.length > 1 && <Order project={project} />}
      {view === "proposals" && shown.length > 0 && (
        <SelectionBar
          total={shown.length}
          selected={selected.length}
          busy={run.isPending}
          onAll={(all) => setTicked(all ? shown.map((t) => t.id) : [])}
          onAccept={() => decide("accept")}
          onDelete={() => decide("delete")}
        />
      )}
      <ol className="card divide-y" style={{ borderColor: "var(--border)" }} aria-label={LIST_NAMES[view]}>
        {shown.length === 0 && <li className="p-4 text-sm muted">{EMPTY[view]}</li>}
        {shown.map((t, i) => (
          <TaskRow
            key={t.id}
            task={t}
            next={t.id === project.next_task}
            first={i === 0}
            last={i === shown.length - 1}
            sortable={view === "todo"}
            busy={run.isPending}
            dragging={dragId === t.id}
            onDragStart={() => setDragId(t.id)}
            onDrop={dropOn(t.id)}
            onMove={(d) => move(t.id, d)}
            runPanel={runFor === t.id ? <RunNow projectId={project.id} task={t} onClose={() => setRunFor(null)} /> : null}
            onRun={() => setRunFor(runFor === t.id ? null : t.id)}
            attach={
              t.done ? null : (
                <AttachButton
                  taskId={t.id}
                  count={references.data?.files.filter((f) => f.task_id === t.id).length}
                  uploads={uploads.filter((u) => u.taskId === t.id)}
                  open={filesFor === t.id}
                  onClick={() => setFilesFor(filesFor === t.id ? null : t.id)}
                />
              )
            }
            filesPanel={!t.done && filesFor === t.id ? <ReferenceFiles projectId={project.id} taskId={t.id} /> : null}
            onAfter={() => setAfterFor(afterFor === t.id ? null : t.id)}
            afterPanel={
              !t.done && afterFor === t.id ? (
                <div className="space-y-1 text-xs muted" role="group" aria-label={`What ${t.id} waits for`}>
                  <p>Automatic runs start {t.id} only when these tasks are done and their runs are merged:</p>
                  <DependencyPicker
                    tasks={tasks}
                    taskId={t.id}
                    value={t.after}
                    disabled={run.isPending}
                    onChange={(after) => run.mutate(() => api.updateTask(project.id, t.id, { base_hash: hash, after }))}
                  />
                </div>
              ) : null
            }
            onToggle={() => change(t, { done: !t.done })}
            selected={selected.includes(t)}
            onSelect={() => setTicked((ids) => (ids.includes(t.id) ? ids.filter((x) => x !== t.id) : [...ids, t.id]))}
            onAccept={() => change(t, { proposed: false })}
            onDelete={() => {
              if (confirm(`Delete ${t.id} “${t.title}” from backlog.md?`)) {
                run.mutate(() => api.deleteTask(project.id, t.id, hash));
              }
            }}
          />
        ))}
      </ol>
      {view === "todo" && (
        <AddTask tasks={tasks} disabled={run.isPending} onAdd={(body) => run.mutate(() => api.addTask(project.id, { ...body, base_hash: hash }))} />
      )}
    </div>
  );
}

function SelectionBar(props: {
  total: number;
  selected: number;
  busy: boolean;
  onAll: (all: boolean) => void;
  onAccept: () => void;
  onDelete: () => void;
}) {
  const { total, selected, busy } = props;
  const all = selected === total;
  return (
    <div className="flex flex-wrap items-center gap-2 px-3" role="group" aria-label="Selected proposals">
      <label className="flex flex-1 items-center gap-3 text-sm">
        <input
          type="checkbox"
          checked={all}
          ref={(el) => {
            if (el) el.indeterminate = selected > 0 && !all;
          }}
          disabled={busy}
          onChange={() => props.onAll(!all)}
        />
        <span>
          Select all <span className="muted">{selected > 0 && `${selected} of ${total} selected`}</span>
        </span>
      </label>
      <button className="btn" onClick={props.onAccept} disabled={busy || selected === 0}>
        Accept selected
      </button>
      <button className="btn" onClick={props.onDelete} disabled={busy || selected === 0}>
        Delete selected
      </button>
    </div>
  );
}

function TaskRow(props: {
  task: Task;
  /** What an automatic run would take next. */
  next: boolean;
  first: boolean;
  last: boolean;
  /** Only the order of tasks waiting to run means something. */
  sortable: boolean;
  busy: boolean;
  dragging: boolean;
  onDragStart: () => void;
  onDrop: (e: DragEvent) => void;
  onMove: (delta: number) => void;
  onRun: () => void;
  runPanel: ReactNode;
  /** Open tasks only: the button for reference files, and what it opens. */
  attach: ReactNode;
  filesPanel: ReactNode;
  /** Open tasks only: choose what the task waits for (ADR 0060). */
  onAfter: () => void;
  afterPanel: ReactNode;
  onToggle: () => void;
  /** Proposals only: ticked for "Accept selected" and "Delete selected". */
  selected: boolean;
  onSelect: () => void;
  onAccept: () => void;
  onDelete: () => void;
}) {
  const { task: t } = props;
  const proposed = !t.done && t.flags.includes("proposed");
  const runnable = !t.done && !proposed && !t.flags.includes("blocked");
  return (
    <li
      className="flex flex-wrap items-start gap-3 p-3"
      style={{ borderColor: "var(--border)", opacity: props.dragging ? 0.4 : 1 }}
      draggable={props.sortable && props.filesPanel == null} // else text in a note cannot be selected with the mouse
      onDragStart={props.onDragStart}
      onDragOver={(e) => e.preventDefault()}
      onDrop={props.onDrop}
    >
      {props.sortable && (
        <span className="cursor-grab select-none pt-0.5 muted" aria-hidden title="Drag to reorder">
          ⋮⋮
        </span>
      )}
      <input
        type="checkbox"
        className="mt-1"
        checked={proposed ? props.selected : t.done}
        disabled={props.busy}
        onChange={proposed ? props.onSelect : props.onToggle}
        aria-label={proposed ? `Select ${t.id}` : `Mark ${t.id} ${t.done ? "not done" : "done"}`}
      />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className="text-xs muted tabular-nums">{t.id}</span>
          <span className={t.done ? "line-through muted" : ""}>{t.title}</span>
          <span className="rounded px-1 text-xs" style={{ background: "var(--surface-2)" }}>
            P{t.priority}
          </span>
          {t.size && (
            <span className="rounded px-1 text-xs" style={{ background: "var(--surface-2)" }}>
              ~{t.size}
            </span>
          )}
          {props.next && (
            <span className="rounded px-1 text-xs" style={{ background: "var(--surface-2)" }} title="An automatic run takes this task next, when there is room for it">
              next
            </span>
          )}
          {t.flags.map((f) => (
            <span key={f} className="rounded border px-1 text-xs" style={{ borderColor: "var(--border)" }}>
              {f}
            </span>
          ))}
        </div>
        <WaitsFor task={t} />
        {titleSaysAfter(t) && (
          <p className="mt-0.5 text-xs muted">
            <span aria-hidden>▲ </span>The title suggests that this waits for other work. Surplus only waits for tasks you choose with “After”.
          </p>
        )}
        {t.acceptance && <p className="mt-0.5 text-xs muted">Acceptance: {t.acceptance}</p>}
        {t.notes.length > 0 && <pre className="mt-1 whitespace-pre-wrap text-xs muted">{t.notes.join("\n")}</pre>}
        {props.runPanel}
      </div>
      <div className="flex basis-full flex-wrap justify-end gap-1 sm:shrink-0 sm:basis-auto">
        {runnable && (
          <button
            className="btn"
            onClick={props.onRun}
            aria-expanded={props.runPanel != null}
            title="Start an agent run on this task"
          >
            Run
          </button>
        )}
        {props.attach}
        {!t.done && (
          <button
            className="btn"
            onClick={props.onAfter}
            aria-expanded={props.afterPanel != null}
            aria-label={`Choose what ${t.id} waits for`}
            title="Choose the tasks that must be done first"
          >
            After
          </button>
        )}
        {proposed && (
          <button className="btn" onClick={props.onAccept} disabled={props.busy} title="Accept the agent's suggestion">
            Accept
          </button>
        )}
        {proposed && (
          <button
            className="btn"
            onClick={props.onToggle}
            disabled={props.busy}
            aria-label={`Mark ${t.id} done`}
            title="This is already done: move it to Done"
          >
            Done
          </button>
        )}
        {props.sortable && (
          <>
            <button className="btn" onClick={() => props.onMove(-1)} disabled={props.busy || props.first} aria-label={`Move ${t.id} up`}>
              ↑
            </button>
            <button className="btn" onClick={() => props.onMove(1)} disabled={props.busy || props.last} aria-label={`Move ${t.id} down`}>
              ↓
            </button>
          </>
        )}
        <button className="btn" onClick={props.onDelete} disabled={props.busy} aria-label={`Delete ${t.id}`}>
          ✕
        </button>
      </div>
      {props.afterPanel && <div className="min-w-0 basis-full">{props.afterPanel}</div>}
      {props.filesPanel && <div className="basis-full">{props.filesPanel}</div>}
    </li>
  );
}

function AddTask({
  tasks,
  onAdd,
  disabled,
}: {
  tasks: Task[];
  onAdd: (t: { title: string; priority: number; size: "S" | "M" | "L" | null; acceptance: string | null; after: string[] }) => void;
  disabled: boolean;
}) {
  const [title, setTitle] = useState("");
  const [priority, setPriority] = useState(2);
  const [size, setSize] = useState<(typeof SIZES)[number]>("");
  const [acceptance, setAcceptance] = useState("");
  const [after, setAfter] = useState<string[]>([]);
  const [choosing, setChoosing] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    onAdd({ title, priority, size: size || null, acceptance: acceptance.trim() || null, after });
    setTitle("");
    setAcceptance("");
    setAfter([]);
    setChoosing(false);
  };
  return (
    <form className="card flex flex-wrap items-end gap-2 p-3" onSubmit={submit} aria-label="Add a task">
      <label className="flex min-w-48 flex-1 flex-col text-xs muted">
        New task
        <input className="field mt-1" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="What should be built?" />
      </label>
      <label className="flex flex-col text-xs muted">
        Priority
        <select className="field mt-1" value={priority} onChange={(e) => setPriority(Number(e.target.value))}>
          {[0, 1, 2, 3].map((p) => (
            <option key={p} value={p}>
              P{p}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col text-xs muted">
        Size
        <select className="field mt-1" value={size} onChange={(e) => setSize(e.target.value as (typeof SIZES)[number])}>
          {SIZES.map((s) => (
            <option key={s} value={s}>
              {s ? `~${s}` : "—"}
            </option>
          ))}
        </select>
      </label>
      <label className="flex min-w-48 flex-1 flex-col text-xs muted">
        Acceptance (optional)
        <input className="field mt-1" value={acceptance} onChange={(e) => setAcceptance(e.target.value)} placeholder="How do we know it is done?" />
      </label>
      {choosing && (
        <div className="order-last flex min-w-0 basis-full flex-col gap-1 text-xs muted">
          Automatic runs start it only when these tasks are done and their runs are merged:
          <DependencyPicker tasks={tasks} taskId={null} value={after} onChange={setAfter} disabled={disabled} />
        </div>
      )}
      {tasks.length > 0 && (
        <button
          className="btn"
          type="button"
          onClick={() => setChoosing(!choosing)}
          aria-expanded={choosing}
          aria-label="Choose what it waits for"
          title="Choose the tasks that must be done first"
        >
          After{after.length > 0 ? ` (${after.length})` : ""}
        </button>
      )}
      <button className="btn" type="submit" disabled={disabled || !title.trim()}>
        Add
      </button>
    </form>
  );
}
