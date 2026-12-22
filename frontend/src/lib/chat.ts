/** Help chat (ADR 0023): wire events, message state, proposals and a small line diff — pure, no React. */

export type ChatModel = "haiku" | "sonnet" | "opus";

export type ChatEvent =
  | { type: "turn"; turn_id: string }
  | { type: "session"; session_id: string | null; model: string | null }
  | { type: "text"; text: string }
  | { type: "tool"; text: string; is_error: boolean }
  | { type: "done"; session_id: string | null; is_error: boolean; subtype: string; turns: number }
  | { type: "error"; message: string };

export type ToolUse = { text: string; isError: boolean };

export type ChatMessage =
  | { role: "user"; text: string }
  | { role: "assistant"; text: string; tools: ToolUse[]; error: string | null; done: boolean; model: string | null };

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
      next.tools = [...next.tools, { text: ev.text, isError: ev.is_error }];
      break;
    case "done":
      next.done = true;
      if (ev.is_error && !next.error && ev.subtype === "error_max_turns") {
        next.error = "Claude ran out of turns before finishing. Ask it to continue.";
      }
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

export type ProposalKind = "goals" | "description";
export type Proposal = { kind: ProposalKind; projectId: string };

/** ```surplus-goals:<id>``` and ```surplus-description:<id>``` blocks (react-markdown puts the info in className). */
export function parseProposal(className: string | undefined | null): Proposal | null {
  const m = /(?:^|\s)language-surplus-(goals|description):([a-z0-9][a-z0-9_-]{0,99})(?:\s|$)/.exec(className ?? "");
  return m ? { kind: m[1] as ProposalKind, projectId: m[2]! } : null;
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
  "How does Surplus decide how much an agent may use right now?",
  "What exactly happens when I press Pause?",
  "Why is no automatic run starting?",
];

export function projectSuggestions(projectId: string): string[] {
  return [
    `Improve the description of project ${projectId}`,
    `Write goals with acceptance criteria for project ${projectId}`,
  ];
}
