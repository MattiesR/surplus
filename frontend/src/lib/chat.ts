/** Help chat (ADR 0023): wire events, message state, proposals and a small line diff — pure, no React. */

export type ChatModel = "haiku" | "sonnet" | "opus";

export type ChatEvent =
  | { type: "turn"; turn_id: string; chat_id?: string }
  | { type: "session"; session_id: string | null; model: string | null }
  | { type: "text"; text: string }
  | { type: "tool"; text: string; is_error: boolean }
  | { type: "done"; session_id: string | null; is_error: boolean; subtype: string; turns: number }
  | { type: "notice"; text: string }
  | { type: "error"; message: string };

export type ToolUse = { text: string; is_error: boolean };

export type ChatMessage =
  | { role: "user"; text: string }
  | {
      role: "assistant";
      text: string;
      tools: ToolUse[];
      error: string | null;
      done: boolean;
      model: string | null;
      /** What the user should know about this answer, such as a chat that goes on in a new session. */
      notice?: string | null;
    };

export function emptyAnswer(): ChatMessage {
  return { role: "assistant", text: "", tools: [], error: null, done: false, model: null };
}

/** Apply one event to the last (assistant) message. Returns a new array; other messages are untouched. */
export function applyEvent(messages: ChatMessage[], ev: ChatEvent): ChatMessage[] {
  const last = messages[messages.length - 1];
  if (!last || last.role !== "assistant") return messages;
  const next = { ...last };
  switch (ev.type) {
    case "session":
      next.model = ev.model;
      break;
    case "text":
      next.text += ev.text;
      break;
    case "tool":
      next.tools = [...next.tools, { text: ev.text, is_error: ev.is_error }];
      break;
    case "done":
      next.done = true;
      if (ev.is_error && !next.error && ev.subtype === "error_max_turns") {
        next.error = "Claude ran out of turns before finishing. Ask it to continue.";
      }
      break;
    case "notice":
      next.notice = ev.text;
      break;
    case "error":
      next.error = ev.message;
      next.done = true;
      break;
  }
  return [...messages.slice(0, -1), next];
}

/** Empty the last answer: following a turn again replays it from the start. */
export function restartAnswer(messages: ChatMessage[]): ChatMessage[] {
  return messages[messages.length - 1]?.role === "assistant" ? [...messages.slice(0, -1), emptyAnswer()] : messages;
}

/** Mark an unfinished answer as stopped (user pressed Stop, or the connection dropped). */
export function finishAnswer(messages: ChatMessage[], error: string | null): ChatMessage[] {
  const last = messages[messages.length - 1];
  if (!last || last.role !== "assistant" || last.done) return messages;
  return [...messages.slice(0, -1), { ...last, done: true, error: last.error ?? error }];
}

/** Split a growing NDJSON buffer into complete events and the unfinished rest. */
export function splitNdjson(buffer: string): { events: ChatEvent[]; rest: string } {
  const parts = buffer.split("\n");
  const rest = parts.pop() ?? "";
  const events: ChatEvent[] = [];
  for (const line of parts) {
    if (!line.trim()) continue;
    try {
      events.push(JSON.parse(line) as ChatEvent);
    } catch {
      // A broken line is skipped; the stream's last event still says how the turn ended.
    }
  }
  return { events, rest };
}

export type ProposalKind = "goals" | "description" | "tasks";
export type Proposal = { kind: ProposalKind; projectId: string };

/** ```surplus-goals|description|tasks:<id>``` blocks (react-markdown puts the info in className). */
export function parseProposal(className: string | undefined | null): Proposal | null {
  const m = /(?:^|\s)language-surplus-(goals|description|tasks):([a-z0-9][a-z0-9_-]{0,99})(?:\s|$)/.exec(className ?? "");
  return m ? { kind: m[1] as ProposalKind, projectId: m[2]! } : null;
}

export type Size = "S" | "M" | "L";
export type NewTask = { title: string; priority: number; size: Size | null; acceptance: string | null; after: string[] };
/** `n` is the task's place in its block, counted from 1: other drafts name it as "#n" in `after`. */
export type DraftTask = NewTask & { n: number };
/** Something the user settled while planning, stored with the tasks (ADR 0065). */
export type Decided = { question: string; answer: string };

const oneLine = (text: string) => text.trim().replace(/\s+/g, " ");

/**
 * The tasks in a surplus-tasks block (ADR 0039): backlog.md's own line, without an id. Checkbox, id and meta are
 * optional and indented lines continue the one above. "Decided: question → answer" lines say what the user settled.
 * Other lines are returned, never guessed at.
 */
export function parseTasks(text: string): { tasks: DraftTask[]; decided: Decided[]; unread: string[] } {
  const lines: string[] = [];
  const unread: string[] = [];
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    if (/^(- |Decided:)/.test(line)) lines.push(line.replace(/^- /, ""));
    else if (/^\s/.test(line) && lines.length) lines[lines.length - 1] += ` ${line}`;
    else unread.push(line);
  }
  const decided: Decided[] = [];
  const entries: string[] = [];
  for (const line of lines) {
    if (!line.startsWith("Decided:")) {
      entries.push(line);
      continue;
    }
    const m = /^Decided: (.+?) (?:→|->) (.+)$/.exec(oneLine(line));
    if (m) decided.push({ question: m[1]!, answer: m[2]! });
    else unread.push(oneLine(line));
  }
  const tasks: DraftTask[] = [];
  for (const [i, entry] of entries.entries()) {
    const m =
      /^(?:\[ \] )?(?:T-\d+ )?(?:\(P([0-3])(?:, ~([SML]))?(?:, after ((?:T-\d{3,}|#\d+)(?:, (?:T-\d{3,}|#\d+))*))?\) )?(.*)$/.exec(
        oneLine(entry),
      );
    const [title = "", ...rest] = (m?.[4] ?? "").split(/ — acceptance:/);
    // "(P" or "[" left at the start is a marker that was written wrong; more than one separator is ambiguous.
    if (!title.trim() || /^(\(P\d|\[[ x]?\] )/.test(title) || rest.length > 1) unread.push(`- ${oneLine(entry)}`);
    else
      tasks.push({
        n: i + 1,
        title: title.trim(),
        priority: m?.[1] ? Number(m[1]) : 2,
        size: (m?.[2] as Size | undefined) ?? null,
        acceptance: rest[0]?.trim() || null,
        after: [...new Set(m?.[3]?.split(", ") ?? [])],
      });
  }
  return { tasks, decided, unread };
}

/** The backlog task with the same title, so that a draft that was already added is not added twice. */
export function sameTask<T extends { title: string }>(draft: DraftTask, backlog: T[]): T | undefined {
  const key = (t: string) => oneLine(t).toLowerCase();
  return backlog.find((t) => key(t.title) === key(draft.title));
}

/**
 * What to send for the picked drafts. A "#n" becomes the id of a draft that is already in the backlog, or the place of
 * a picked one in the new list. A draft that waits for one that will not be there is a problem, never dropped silently.
 */
export function toAdd(
  picked: DraftTask[],
  existing: ReadonlyMap<number, string>,
): { tasks: NewTask[]; problems: string[] } {
  const problems: string[] = [];
  const tasks = picked.map(({ n, ...task }) => ({
    ...task,
    after: task.after.flatMap((ref) => {
      if (!ref.startsWith("#")) return [ref];
      const wanted = Number(ref.slice(1));
      const id = existing.get(wanted);
      if (id) return [id];
      const at = picked.findIndex((p) => p.n === wanted);
      if (at < 0 || wanted === n) problems.push(`Task #${n} waits for ${ref}, which is not picked. Pick both or neither.`);
      return [`#${at + 1}`];
    }),
  }));
  return { tasks, problems };
}

export type DiffLine = { op: " " | "+" | "-"; text: string };

/** Line diff (LCS). Files here are small; above ~2000×2000 lines it falls back to remove-all/add-all. */
export function diffLines(before: string, after: string): DiffLine[] {
  const a = before.replace(/\n$/, "").split("\n");
  const b = after.replace(/\n$/, "").split("\n");
  if (a.length * b.length > 4_000_000) {
    return [...a.map((text) => ({ op: "-" as const, text })), ...b.map((text) => ({ op: "+" as const, text }))];
  }
  const w = b.length + 1;
  const lcs = new Uint32Array((a.length + 1) * w);
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      lcs[i * w + j] = a[i] === b[j] ? lcs[(i + 1) * w + j + 1]! + 1 : Math.max(lcs[(i + 1) * w + j]!, lcs[i * w + j + 1]!);
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      out.push({ op: " ", text: a[i]! });
      i++;
      j++;
    } else if (lcs[(i + 1) * w + j]! >= lcs[i * w + j + 1]!) out.push({ op: "-", text: a[i++]! });
    else out.push({ op: "+", text: b[j++]! });
  }
  while (i < a.length) out.push({ op: "-", text: a[i++]! });
  while (j < b.length) out.push({ op: "+", text: b[j++]! });
  return out;
}

export const SUGGESTIONS = [
  "How are my projects doing?",
  "What is waiting for me?",
  "Why is no automatic run starting?",
  "How does Surplus decide how much an agent may use right now?",
];

/** Goes into the question box, for the user to finish. */
export const PLAN_FEATURE = "Plan this feature with me: ";

export const PROJECT_SUGGESTIONS = [
  "What is the progress so far?",
  "What did the last runs do, and what should I review?",
  "What is still needed to reach the goals?",
  "Suggest the next tasks",
  "Improve the description and goals",
];

/** A link in an answer: a page of this app, a website, or neither (such as a source file). */
export function linkKind(href: string | undefined): "app" | "web" | null {
  if (/^\/(?![/\\])/.test(href ?? "")) return "app";
  return /^https?:\/\//i.test(href ?? "") ? "web" : null;
}
