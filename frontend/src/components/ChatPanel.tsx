import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ComponentProps, type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import type { Components, ExtraProps } from "react-markdown";
import { api, ApiError, streamChat } from "../api/client";
import {
  applyEvent,
  type ChatMessage,
  type ChatModel,
  diffLines,
  emptyAnswer,
  finishAnswer,
  parseProposal,
  type ProposalKind,
  projectSuggestions,
  restartAnswer,
  SUGGESTIONS,
} from "../lib/chat";
import { Link } from "../lib/router";
import { Markdown } from "./Markdown";
import { SpeakField } from "./SpeakField";
import { TaskDraft } from "./TaskDraft";

const STORE = "surplus.chat.v1";
const MODELS: ChatModel[] = ["haiku", "sonnet", "opus"];

type Saved = { sessionId: string | null; messages: ChatMessage[]; model: ChatModel; turnId: string | null };
type Listener = { closed: boolean; conn: AbortController };

function load(): Saved {
  try {
    const raw = JSON.parse(localStorage.getItem(STORE) ?? "null") as Partial<Saved> | null;
    if (raw && Array.isArray(raw.messages)) {
      const turnId = typeof raw.turnId === "string" ? raw.turnId : null;
      return {
        sessionId: typeof raw.sessionId === "string" ? raw.sessionId : null,
        // With an id the server still has the answer; without one it is finished as it stands.
        messages: turnId ? raw.messages : finishAnswer(raw.messages, "Interrupted."),
        turnId,
        model: MODELS.includes(raw.model as ChatModel) ? (raw.model as ChatModel) : "sonnet",
      };
    }
  } catch {
    // ignore a corrupt entry
  }
  return { sessionId: null, messages: [], model: "sonnet", turnId: null };
}

function pageProject(path: string): string | null {
  const parts = path.split("/").filter(Boolean);
  return parts[0] === "projects" && parts[1] && parts[1] !== "new" ? decodeURIComponent(parts[1]) : null;
}

/** The help chat (ADR 0023): a read-only Claude Code session about Surplus, in a panel on the right. */
export function ChatPanel({ path, onClose }: { path: string; onClose: () => void }) {
  const initial = useMemo(load, []);
  const [messages, setMessages] = useState<ChatMessage[]>(initial.messages);
  const [sessionId, setSessionId] = useState<string | null>(initial.sessionId);
  const [model, setModel] = useState<ChatModel>(initial.model);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [turnId, setTurnId] = useState<string | null>(initial.turnId);
  const listener = useRef<Listener | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const info = useQuery({ queryKey: ["chat-info"], queryFn: api.chatInfo, staleTime: 60_000 });
  const focusProject = pageProject(path);

  useEffect(() => {
    localStorage.setItem(STORE, JSON.stringify({ sessionId, messages, model, turnId } satisfies Saved));
  }, [sessionId, messages, model, turnId]);

  useEffect(() => {
    const el = scroller.current;
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 160) el.scrollTop = el.scrollHeight;
  }, [messages]);

  /** Ask, or pick up a running answer. A lost connection is retried: the server keeps answering (ADR 0035). */
  const listen = async (first: Parameters<typeof streamChat>[0]) => {
    const self: Listener = { closed: false, conn: new AbortController() };
    listener.current = self;
    setBusy(true);
    let turn = first;
    let ended = false;
    let failure = "";
    while (!ended && !self.closed && !failure) {
      self.conn = new AbortController();
      try {
        if (typeof turn === "string") setMessages(restartAnswer);
        await streamChat(turn, self.conn.signal, (ev) => {
          if (self.closed) return;
          if (ev.type === "turn") {
            turn = ev.turn_id;
            setTurnId(ev.turn_id);
            return;
          }
          if ((ev.type === "session" || ev.type === "done") && ev.session_id) setSessionId(ev.session_id);
          // The server closes the stream after the last event; an `error` can still be followed by `done`.
          if (ev.type === "done" || ev.type === "error") ended = true;
          setMessages((m) => applyEvent(m, ev));
        });
      } catch (err) {
        // Without an id the question may not have arrived; an answer from the server (409, 404, …) is final.
        if (!ended && (typeof turn !== "string" || err instanceof ApiError)) {
          failure = err instanceof Error ? err.message : "The request failed.";
        }
      }
      if (!ended && !self.closed && !failure) {
        if (typeof turn !== "string") failure = "The answer ended unexpectedly.";
        else await new Promise((r) => setTimeout(r, 1500));
      }
    }
    if (self.closed) return;
    if (ended && typeof turn === "string" && document.visibilityState === "visible") {
      void api.chatSeen(turn).catch(() => undefined); // no notification needed
    }
    if (failure) setMessages((m) => finishAnswer(m, failure));
    setTurnId(null);
    setBusy(false);
  };

  const hangUp = () => {
    if (!listener.current) return;
    listener.current.closed = true;
    listener.current.conn.abort();
  };

  useEffect(() => {
    input.current?.focus();
    if (initial.turnId) void listen(initial.turnId);
    // A phone freezes hidden apps and their connections: start a fresh one when the app is back.
    const onVisible = () => {
      if (document.visibilityState === "visible") listener.current?.conn.abort();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      hangUp();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const ask = async (text: string) => {
    const question = text.trim();
    if (!question || busy) return;
    setDraft("");
    setMessages((m) => [...m, { role: "user", text: question }, emptyAnswer()]);
    await listen({ message: question, model, session_id: sessionId, page: path });
    input.current?.focus();
  };

  const stop = () => {
    if (turnId) api.chatStop(turnId).catch((err: Error) => setMessages((m) => finishAnswer(m, err.message)));
  };

  const reset = () => {
    stop();
    hangUp();
    setBusy(false);
    setTurnId(null);
    setMessages([]);
    setSessionId(null);
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void ask(draft);
    } else if (e.key === "Escape") {
      onClose();
    }
  };

  const unavailable = info.data && !info.data.available ? info.data.unavailable : null;
  const suggestions = focusProject ? [...projectSuggestions(focusProject), ...SUGGESTIONS.slice(0, 1)] : SUGGESTIONS;

  return (
    <section aria-label="Ask about Surplus" className="chat-panel flex flex-col">
      <header className="flex items-center gap-2 border-b px-3 py-2" style={{ borderColor: "var(--border)" }}>
        <h2 className="text-sm font-semibold">Ask about Surplus</h2>
        <label className="ml-auto text-xs muted">
          <span className="sr-only">Model</span>
          <select
            className="field text-xs"
            value={model}
            onChange={(e) => setModel(e.target.value as ChatModel)}
            disabled={busy}
            title="Model for the next question (uses your subscription like any Claude Code session)"
          >
            {MODELS.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="btn text-xs" onClick={reset} disabled={messages.length === 0 && !sessionId}>
          New chat
        </button>
        <button type="button" className="btn text-xs" onClick={onClose} aria-label="Close the chat">
          ✕
        </button>
      </header>

      <div ref={scroller} className="flex-1 space-y-3 overflow-y-auto px-3 py-3" aria-live="polite">
        {messages.length === 0 ? (
          <div className="space-y-3 text-sm">
            <p className="muted">
              Claude can read the Surplus source and docs and the <code>.surplus</code> files of your projects. It cannot
              run commands or change code itself. Ask for a change and it drafts backlog tasks for the agents; it can also
              draft a project description or goals. Nothing is saved until you review it and click the button.
            </p>
            <ul className="space-y-1.5">
              {suggestions.map((s) => (
                <li key={s}>
                  <button type="button" className="btn w-full text-left text-xs" onClick={() => void ask(s)}>
                    {s}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ) : (
          messages.map((m, i) => <Message key={i} message={m} />)
        )}
      </div>

      <form
        className="border-t p-3"
        style={{ borderColor: "var(--border)" }}
        onSubmit={(e) => {
          e.preventDefault();
          void ask(draft);
        }}
      >
        {unavailable ? (
          <p className="mb-2 text-xs" role="alert" style={{ color: "var(--status-warning)" }}>
            {unavailable}
          </p>
        ) : null}
        <SpeakField
          id="chat-input"
          label="Question"
          ref={input}
          placeholder={focusProject ? `Ask about Surplus or project ${focusProject}…` : "Ask how Surplus works…"}
          value={draft}
          onChange={setDraft}
          onKeyDown={onKey}
          maxLength={8000}
        />
        <div className="mt-2 flex items-center gap-2">
          <span className="text-xs muted max-sm:hidden">
            <kbd>Enter</kbd> send · <kbd>Shift</kbd>+<kbd>Enter</kbd> new line
          </span>
          {busy ? (
            <button type="button" className="btn ml-auto" onClick={stop} disabled={!turnId}>
              Stop
            </button>
          ) : (
            <button type="submit" className="btn ml-auto" disabled={!draft.trim() || Boolean(unavailable)}>
              Send
            </button>
          )}
        </div>
      </form>
    </section>
  );
}

function Message({ message }: { message: ChatMessage }) {
  if (message.role === "user") {
    return (
      <div className="ml-6 whitespace-pre-wrap rounded-lg px-3 py-2 text-sm" style={{ background: "var(--surface-2)" }}>
        {message.text}
      </div>
    );
  }
  return <Answer message={message} />;
}

function Answer({ message }: { message: Extract<ChatMessage, { role: "assistant" }> }) {
  const components = useMemo<Components>(
    () => ({
      pre: ({ node, children, ...rest }: ComponentProps<"pre"> & ExtraProps) => {
        const code = node?.children[0];
        const proposal =
          code && code.type === "element" && code.tagName === "code"
            ? parseProposal(((code.properties.className as string[] | undefined) ?? []).join(" "))
            : null;
        if (proposal && code && code.type === "element") {
          const text = code.children.map((c) => (c.type === "text" ? c.value : "")).join("");
          const ready = message.done && !message.error;
          const { kind, projectId } = proposal;
          if (kind === "tasks") return <TaskDraft projectId={projectId} content={text} ready={ready} />;
          return <ProposalCard kind={kind} projectId={projectId} content={text} ready={ready} />;
        }
        return <pre {...rest}>{children}</pre>;
      },
      // Never load a remote image from an answer: a prompt-injected URL could carry data out (ADR 0023).
      img: ({ src, alt }: ComponentProps<"img">) => (
        <span className="muted">
          [image: {alt || "untitled"}
          {typeof src === "string" ? ` (${src})` : ""}]
        </span>
      ),
    }),
    [message.done, message.error],
  );
  const reading = !message.done && !message.text;
  return (
    <div className="space-y-1.5">
      {message.tools.length > 0 ? (
        <details className="text-xs muted">
          <summary className="cursor-pointer">
            Looked at {message.tools.length} {message.tools.length === 1 ? "thing" : "things"}
            {message.tools.some((t) => t.isError) ? " (some refused)" : ""}
          </summary>
          <ul className="mt-1 space-y-0.5 font-mono">
            {message.tools.map((t, i) => (
              <li key={i} className="truncate" title={t.text} style={t.isError ? { color: "var(--status-warning)" } : undefined}>
                {t.isError ? "✕ " : ""}
                {t.text}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {message.text ? <Markdown components={components}>{message.text}</Markdown> : null}
      {reading ? (
        <p className="text-xs muted" role="status">
          {message.tools.length ? `Reading… ${message.tools[message.tools.length - 1]!.text}` : "Thinking…"}
        </p>
      ) : null}
      {message.error ? (
        <p className="text-xs" role="alert" style={{ color: "var(--status-warning)" }}>
          {message.error}
        </p>
      ) : null}
    </div>
  );
}

type FileKind = Exclude<ProposalKind, "tasks">;
const FILE: Record<FileKind, string> = { goals: "goals.md", description: "description (project.md)" };

/** A drafted project file: review it (text or changes), then Apply. Undo restores what was there. */
function ProposalCard({
  kind,
  projectId,
  content,
  ready,
}: {
  kind: FileKind;
  projectId: string;
  content: string;
  ready: boolean;
}) {
  const qc = useQueryClient();
  const project = useQuery({ queryKey: ["project", projectId], queryFn: () => api.project(projectId), retry: false });
  const [view, setView] = useState<"proposed" | "changes">("proposed");
  const [applied, setApplied] = useState<{ hash: string; previous: string } | null>(null);
  const p = project.data;
  // project.md's description starts after the front matter's blank line; drafts start at the heading.
  const current = p ? (kind === "goals" ? p.docs.goals!.content : p.description_md.replace(/^\s*\n/, "")) : "";

  const write = useMutation({
    mutationFn: async ({ text, base }: { text: string; base: string }) =>
      kind === "goals" ? api.writeDoc(projectId, "goals", text, base) : api.writeDescription(projectId, text, base),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["project", projectId] });
      void qc.invalidateQueries({ queryKey: ["projects"] });
    },
  });

  const apply = () => {
    if (!p) return;
    const base = kind === "goals" ? p.docs.goals!.hash : p.docs.project!.hash;
    write.mutate({ text: content, base }, { onSuccess: (r) => setApplied({ hash: r.hash, previous: current }) });
  };
  const undo = () => {
    if (!applied) return;
    write.mutate({ text: applied.previous, base: applied.hash }, { onSuccess: () => setApplied(null) });
  };

  const missing = project.error instanceof ApiError && project.error.status === 404;
  const tab = kind === "goals" ? "goals" : "overview";
  return (
    <div className="my-2 rounded-lg border" style={{ borderColor: "var(--border)", background: "var(--surface-0)" }}>
      <div className="flex flex-wrap items-center gap-2 border-b px-2 py-1.5 text-xs" style={{ borderColor: "var(--border)" }}>
        <span className="font-semibold">
          Proposed {FILE[kind]} · {p?.name ?? projectId}
        </span>
        <span role="radiogroup" aria-label="View" className="ml-auto flex gap-1">
          {(["proposed", "changes"] as const).map((v) => (
            <button
              key={v}
              type="button"
              role="radio"
              aria-checked={view === v}
              className="btn text-xs"
              style={{ padding: "0.1rem 0.4rem" }}
              onClick={() => setView(v)}
            >
              {v === "proposed" ? "Text" : "Changes"}
            </button>
          ))}
        </span>
      </div>
      <pre className="max-h-72 overflow-auto px-2 py-1.5 text-xs" style={{ background: "none", margin: 0 }}>
        {view === "proposed"
          ? content
          : diffLines(applied ? applied.previous : current, content).map((d, i) => (
              <div
                key={i}
                style={
                  d.op === "+"
                    ? { background: "color-mix(in srgb, var(--status-good) 18%, transparent)" }
                    : d.op === "-"
                      ? { background: "color-mix(in srgb, var(--status-critical) 18%, transparent)" }
                      : { opacity: 0.7 }
                }
              >
                {d.op} {d.text}
              </div>
            ))}
      </pre>
      <div className="flex flex-wrap items-center gap-2 border-t px-2 py-1.5 text-xs" style={{ borderColor: "var(--border)" }}>
        {missing ? (
          <span style={{ color: "var(--status-warning)" }}>No project “{projectId}”.</span>
        ) : applied ? (
          <>
            <span style={{ color: "var(--status-good)" }}>Applied.</span>
            <button type="button" className="btn text-xs" onClick={undo} disabled={write.isPending}>
              Undo
            </button>
            <Link href={`/projects/${encodeURIComponent(projectId)}/${tab}`}>Open</Link>
          </>
        ) : (
          <button
            type="button"
            className="btn text-xs"
            onClick={apply}
            disabled={!ready || !p || write.isPending || content.trim() === current.trim()}
            title={!ready ? "Wait for the answer to finish" : undefined}
          >
            {content.trim() === current.trim() && p ? "Same as the current file" : `Apply to ${FILE[kind]}`}
          </button>
        )}
        {write.error ? (
          <span role="alert" style={{ color: "var(--status-warning)" }}>
            {write.error instanceof ApiError && write.error.isConflict
              ? "The file changed since this was drafted. Ask again for a fresh draft."
              : write.error.message}
          </span>
        ) : null}
      </div>
    </div>
  );
}
