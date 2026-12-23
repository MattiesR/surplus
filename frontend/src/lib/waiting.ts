/** What the agents wait on you for (T-043): the dispatcher's idle counts, each with where to act on it. */
import type { components } from "../api/schema";

export type Waiting = components["schemas"]["WaitingOut"];

export interface WaitingItem {
  key: "review" | "answer" | "proposed";
  text: string;
  /** One link, or one per project for proposals: they live in each project's backlog. */
  links: { href: string; label: string }[];
}

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export function waitingItems(w: Waiting | null | undefined): WaitingItem[] {
  if (!w) return [];
  const items: WaitingItem[] = [];
  if (w.review > 0) {
    // `review` counts tasks; one task can have several runs to review.
    const n = w.review_runs.length || w.review;
    const href = w.review_runs.length === 1 ? `/review/${w.review_runs[0]}` : "/review";
    items.push({ key: "review", text: count(n, "run to review", "runs to review"), links: [{ href, label: "Review" }] });
  }
  if (w.answer > 0) {
    items.push({
      key: "answer",
      text: count(w.answer, "task with an open question", "tasks with open questions"),
      links: [{ href: "/inbox", label: "Answer" }],
    });
  }
  if (w.proposed > 0) {
    const several = w.proposed_projects.length > 1;
    items.push({
      key: "proposed",
      text: count(w.proposed, "proposed task", "proposed tasks"),
      links: w.proposed_projects.map((id) => ({
        href: `/projects/${encodeURIComponent(id)}/backlog/proposals`,
        label: several ? `Decide in ${id}` : "Decide",
      })),
    });
  }
  return items;
}
