import type { Task } from "../api/client";
import { canWaitFor } from "../lib/backlog";

const clip = (text: string) => (text.length > 70 ? `${text.slice(0, 69).trimEnd()}…` : text);

/** What a task depends on (ADR 0060), with what is still missing for each. */
export function WaitsFor({ task }: { task: Task }) {
  if (task.after.length === 0) return null;
  const state = (id: string) =>
    task.waits_for.includes(id) ? "not done yet" : task.waits_for_review.includes(id) ? "waits for your review" : "done";
  const waiting = !task.done && task.waits_for.length + task.waits_for_review.length > 0;
  return (
    <p className="mt-0.5 text-xs muted">
      {waiting && <span aria-hidden>⏳ </span>}
      {waiting ? "Waits for" : "After"} {task.after.map((id) => (task.done ? id : `${id} (${state(id)})`)).join(", ")}
    </p>
  );
}

/** Choose the tasks that must be finished first. Tasks that would close a circle are not offered. */
export function DependencyPicker(props: {
  tasks: Task[];
  /** The task that waits; null for one that does not exist yet. */
  taskId: string | null;
  value: string[];
  onChange: (after: string[]) => void;
  disabled: boolean;
}) {
  const { tasks, taskId, value, disabled } = props;
  const options = canWaitFor(tasks, taskId).filter((t) => !value.includes(t.id));
  const groups = [
    { label: "Not done", tasks: options.filter((t) => !t.done) },
    { label: "Done", tasks: options.filter((t) => t.done).reverse() },
  ].filter((g) => g.tasks.length > 0);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      {value.map((id) => (
        <button
          key={id}
          type="button"
          className="btn text-xs"
          disabled={disabled}
          onClick={() => props.onChange(value.filter((v) => v !== id))}
          aria-label={`Do not wait for ${id}`}
          title={tasks.find((t) => t.id === id)?.title}
        >
          {id} <span aria-hidden>✕</span>
        </button>
      ))}
      <select
        className="field min-w-0 max-w-full text-sm"
        value=""
        disabled={disabled || groups.length === 0}
        aria-label={taskId ? `Add a task that ${taskId} waits for` : "Add a task that the new task waits for"}
        onChange={(e) => e.target.value && props.onChange([...value, e.target.value])}
      >
        <option value="">{groups.length === 0 ? "No task to wait for" : value.length ? "And after…" : "Choose a task…"}</option>
        {groups.map((g) => (
          <optgroup key={g.label} label={g.label}>
            {g.tasks.map((t) => (
              <option key={t.id} value={t.id}>
                {t.id} {clip(t.title)}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
    </div>
  );
}
