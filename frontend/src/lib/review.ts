/** The Review page (ADR 0036): short texts, order and drafts — pure except for merging and the draft storage. */
import { useCallback, useState } from "react";
import { api, ApiError, type Run } from "../api/client";

/**
 * Merge a run. Unsaved work of your own in the same files is only committed after you agree (ADR 0037).
 * The run still waits for feedback when an agent has to combine it with newer work first.
 */
export async function mergeRun(id: number, ask: (question: string) => boolean = (q) => confirm(q)): Promise<Run> {
  try {
    return await api.merge(id);
  } catch (e) {
    const why = e instanceof ApiError ? e.problems[0] : undefined;
    if (!why || !ask(`Not merged yet: ${why}.\n\nSave your changes as a commit first? Nothing of yours is lost.`)) throw e;
    return api.merge(id, true);
  }
}

/** The first sentences of a report that fit in `max` characters; the whole text when it is short. */
export function brief(text: string, max = 220): string {
  const t = text.trim();
  if (t.length <= max) return t;
  const ends = [...t.slice(0, max + 1).matchAll(/[.!?](?=\s+[A-Z0-9"'(])/g)].map((m) => m.index + 1);
  const end = ends[ends.length - 1];
  if (end && end > 40) return t.slice(0, end);
  return `${t.slice(0, max).replace(/\s+\S*$/, "")}…`;
}

/** Runs project by project, in the projects' own order; each project's newest first. */
export function byProject<T extends { project_id: string }>(items: T[], projects: { id: string }[]): T[] {
  const rank = new Map(projects.map((p, i) => [p.id, i]));
  const at = (x: T) => rank.get(x.project_id) ?? projects.length;
  return [...items].sort((a, b) => at(a) - at(b));
}

/** The item to show after `id` is handled: the next one, else the one before, else none. */
export function nextId(ids: number[], id: number): number | null {
  const i = ids.indexOf(id);
  return ids[i + 1] ?? ids[i - 1] ?? null;
}

export type Draft = { accept: string[]; text: string };
const EMPTY: Draft = { accept: [], text: "" };
const STORE = "surplus.review.drafts";

function all(): Record<string, Draft> {
  try {
    return (JSON.parse(localStorage.getItem(STORE) ?? "null") as Record<string, Draft> | null) ?? {};
  } catch {
    return {};
  }
}

/** What you selected and typed but did not send: it survives switching screens, and the phone closing the app. */
export function useDraft(key: string): [Draft, (d: Draft) => void] {
  const [draft, setDraft] = useState<Draft>(() => all()[key] ?? EMPTY);
  const save = useCallback(
    (d: Draft) => {
      setDraft(d);
      const drafts = all();
      if (d.accept.length || d.text.trim()) drafts[key] = d;
      else delete drafts[key];
      localStorage.setItem(STORE, JSON.stringify(drafts));
    },
    [key],
  );
  return [draft, save];
}

export const undoQuestion = (name: string) =>
  `Undo the merge of ${name}? Its work is taken out with a new commit, and its task goes back to your proposals.`;
