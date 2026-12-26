/** The Backlog tab's three lists (ADR 0038). They are views of one backlog.md: nothing here moves a line. */
import type { Task } from "../api/client";

export const VIEWS = ["todo", "proposals", "done"] as const;
export type View = (typeof VIEWS)[number];

export function toView(segment: string | undefined): View {
  return VIEWS.find((v) => v === segment) ?? "todo";
}

/** The one list a task belongs to. Done wins: a finished proposal needs no decision any more. */
export function viewOf(task: Pick<Task, "done" | "flags">): View {
  if (task.done) return "done";
  return task.flags.includes("proposed") ? "proposals" : "todo";
}

const num = (t: Task) => Number(t.id.replace(/\D/g, ""));

/** To do and proposals keep the file's order (it decides what runs first); done shows the newest task first. */
export function split(tasks: Task[]): Record<View, Task[]> {
  const out: Record<View, Task[]> = { todo: [], proposals: [], done: [] };
  for (const t of tasks) out[viewOf(t)].push(t);
  out.done.sort((a, b) => num(b) - num(a));
  return out;
}

/** The whole file's order after the shown tasks were rearranged: hidden tasks keep their places. */
export function mergeOrder(all: string[], shown: string[]): string[] {
  const moving = new Set(shown);
  const queue = [...shown];
  return all.map((id) => (moving.has(id) ? queue.shift()! : id));
}

/** The tasks `id` can wait for: all but itself and those that already wait for it, directly or through others. */
export function canWaitFor(tasks: Task[], id: string | null): Task[] {
  const circle = new Set(id ? [id] : []);
  for (let before = -1; before !== circle.size; ) {
    before = circle.size;
    for (const t of tasks) if (t.after.some((a) => circle.has(a))) circle.add(t.id);
  }
  return tasks.filter((t) => !circle.has(t.id));
}

/** A title such as "After T-133 is merged, …" or "After the page exists: …" says that the task waits, but Surplus only looks at `after`. */
export function titleSaysAfter(task: Pick<Task, "title" | "done" | "after">): boolean {
  return !task.done && task.after.length === 0 && /^after\b.*(\bmerged\b|: )/i.test(task.title);
}
