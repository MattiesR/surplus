import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ComponentProps, type KeyboardEvent, type MouseEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import type { Components, ExtraProps } from "react-markdown";
import { api, ApiError, streamChat } from "../api/client";
import {
  applyEvent,
  type ChatMessage,
  type ChatModel,
  diffLines,
  earlierMessages,
  emptyAnswer,
  finishAnswer,
  linkKind,
  parseProposal,
  PROJECT_SUGGESTIONS,
  type ProposalKind,
  restartAnswer,
  SUGGESTIONS,
} from "../lib/chat";
import {
  type Conversation,
  firstConversation,
  loadConversations,
  MAX_CONVERSATIONS,
  MODELS,
  newConversation,
  rememberCurrent,
  removeConversation,
  saveConversation,
  sorted,
} from "../lib/chatHistory";
import { Link } from "../lib/router";
import { ChatList } from "./ChatList";
import { Markdown } from "./Markdown";
import { SpeakField } from "./SpeakField";
import { TaskDraft } from "./TaskDraft";

type Listener = { closed: boolean; conn: AbortController };

function pageProject(path: string): string | null {
  const parts = path.split("/").filter(Boolean);
  return parts[0] === "projects" && parts[1] && parts[1] !== "new" ? decodeURIComponent(parts[1]) : null;
}

const media = (query: string) => typeof window.matchMedia === "function" && window.matchMedia(query).matches;

/** The chat (ADR 0023, 0041): a read-only Claude Code session about Surplus and your projects, in a side panel. */
export function ChatPanel({ path, onClose }: { path: string; onClose: () => void }) {
  const focusProject = pageProject(path);
  const [initial] = useState(() => {
    const stored = loadConversations();
    const first = firstConversation(stored, focusProject);
    return { first, list: stored.includes(first) ? stored : [first, ...stored] };
  });
  const [chats, setChats] = useState<Conversation[]>(initial.list);
  const [currentId, setCurrentId] = useState(initial.first.id);
  const [history, setHistory] = useState(false);
  const [draft, setDraft] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null); // the server answers one question at a time
  const listener = useRef<Listener | null>(null);
  const saved = useRef(new Map(initial.list.map((c) => [c.id, c])));
  const scroller = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const info = useQuery({ queryKey: ["chat-info"], queryFn: api.chatInfo, staleTime: 60_000 });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });

  const chat = chats.find((c) => c.id === currentId) ?? initial.first;
  const { messages, model } = chat;
  const busy = busyId === chat.id;
  const scope = chat.projectId === undefined ? focusProject : chat.projectId;
  const past = sorted(chats.filter((c) => c.messages.length)).slice(0, MAX_CONVERSATIONS);
  const nameOf = (id: string) => projects.data?.find((p) => p.id === id)?.name ?? id;

  const change = (id: string, fn: (c: Conversation) => Conversation) =>
    setChats((all) => all.map((c) => (c.id === id ? fn(c) : c)));
  const changeMessages = (id: string, fn: (m: ChatMessage[]) => ChatMessage[]) =>
    change(id, (c) => ({ ...c, messages: fn(c.messages) }));

  useEffect(() => {
    for (const c of chats) {
      if (saved.current.get(c.id) === c) continue;
      saveConversation(c);
      saved.current.set(c.id, c);
    }
  }, [chats]);
  useEffect(() => rememberCurrent(currentId), [currentId]);

  useEffect(() => {
    const el = scroller.current;
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 160) el.scrollTop = el.scrollHeight;
  }, [messages]);
  // A new question, or another chat: go to its end wherever the reader was.
  useEffect(() => {
    if (scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight;
  }, [currentId, messages.length, history]);

  /** On a phone, focus would open the keyboard over what the user wants to read. */
  const focusInput = () => {
    if (!media("(pointer: coarse)")) input.current?.focus();
  };
  useEffect(() => {
    if (!history) focusInput();
  }, [currentId, history]);

  /** Ask, or pick up a running answer. A lost connection is retried: the server keeps answering (ADR 0035). */
  const listen = async (id: string, first: Parameters<typeof streamChat>[0]) => {
    const self: Listener = { closed: false, conn: new AbortController() };
    listener.current = self;
    setBusyId(id);
    let turn = first;
    let ended = false;
    let failure = "";
    while (!ended && !self.closed && !failure) {
      self.conn = new AbortController();
      try {
        await streamChat(turn, self.conn.signal, (ev) => {
          if (self.closed) return;
          if (ev.type === "turn") {
            turn = ev.turn_id;
            // Every stream starts with this event and then replays the whole answer.
            change(id, (c) => ({ ...c, turnId: ev.turn_id, messages: restartAnswer(c.messages) }));
            return;
          }
          // The server closes the stream after the last event; an `error` can still be followed by `done`.
          if (ev.type === "done" || ev.type === "error") ended = true;
          const sessionId = ev.type === "session" || ev.type === "done" ? ev.session_id : null;
          change(id, (c) => ({ ...c, sessionId: sessionId ?? c.sessionId, messages: applyEvent(c.messages, ev) }));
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
    change(id, (c) => ({
      ...c,
      turnId: null,
      updatedAt: Date.now(),
      messages: failure ? finishAnswer(c.messages, failure) : c.messages,
    }));
    setBusyId(null);
  };

  useEffect(() => {
    const running = initial.list.find((c) => c.turnId);
    if (running) void listen(running.id, running.turnId!);
    // A phone freezes hidden apps and their connections: start a fresh one when the app is back.
    const onVisible = () => {
      if (document.visibilityState === "visible") listener.current?.conn.abort();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      if (!listener.current) return;
      listener.current.closed = true;
      listener.current.conn.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const ask = async (text: string) => {
    const question = text.trim();
    if (!question || busyId) return;
    setDraft("");
    change(chat.id, (c) => ({
      ...c,
      projectId: scope,
      updatedAt: Date.now(),
      messages: [...c.messages, { role: "user", text: question }, emptyAnswer()],
    }));
    await listen(chat.id, {
      message: question,
      model,
      session_id: chat.sessionId,
      earlier: chat.sessionId ? earlierMessages(messages) : [],
      page: path,
      project: scope ?? "",
    });
    focusInput();
  };

  const stop = (id: string) => {
    const turnId = chats.find((c) => c.id === id)?.turnId;
    if (turnId) api.chatStop(turnId).catch((err: Error) => changeMessages(id, (m) => finishAnswer(m, err.message)));
  };

  const open = (id: string) => {
    setCurrentId(id);
    setHistory(false);
  };

  const startNew = () => {
    if (busy) stop(chat.id);
    const fresh = newConversation(model);
    setChats((all) => [fresh, ...all.filter((c) => c.messages.length)]);
    open(fresh.id);
  };

  const remove = (id: string) => {
    if (busyId === id) stop(id);
    removeConversation(id);
    const fresh = id === currentId ? newConversation(model) : null;
    setChats((all) => [...(fresh ? [fresh] : []), ...all.filter((c) => c.id !== id)]);
    if (fresh) setCurrentId(fresh.id);
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void ask(draft);
    }
  };
  const onEscape = (e: KeyboardEvent) => {
    if (e.key !== "Escape" || e.nativeEvent.isComposing || (e.target as HTMLElement).tagName === "SELECT") return;
    if (history) setHistory(false);
    else onClose();
  };
  /** On a narrow screen the chat covers the page, so following a link has to uncover it. */
  const onFollow = (e: MouseEvent) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || !(e.target as HTMLElement).closest('a[href^="/"]')) return;
    if (media("(max-width: 1023.98px)")) onClose();
  };

  const unavailable = info.data && !info.data.available ? info.data.unavailable : null;
  const sourceProblem = scope ? info.data?.source_problems?.[scope] : undefined;
  const recent = past.filter((c) => !scope || c.projectId === scope).slice(0, 3);
  const known = projects.data?.filter((p) => !p.missing || p.id === scope) ?? [];

  return (
    <section aria-label="Ask about Surplus" className="chat-panel flex flex-col" onKeyDown={onEscape}>
      <header className="flex items-center gap-1.5 border-b px-3 py-2" style={{ borderColor: "var(--border)" }}>
        <h2 className="shrink-0 text-sm font-semibold">{history ? "Your chats" : "Ask about"}</h2>
        {history ? null : (
          <select
            className="field min-w-0 flex-1 truncate text-xs"
            aria-label="What the chat is about"
            value={scope ?? ""}
            onChange={(e) => change(chat.id, (c) => ({ ...c, projectId: e.target.value || null }))}
            disabled={busy}
          >
            <option value="">Surplus and all projects</option>
            {scope && !known.some((p) => p.id === scope) ? <option value={scope}>{scope}</option> : null}
            {known.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        )}
        <span className="ml-auto flex shrink-0 gap-1.5">
          <button type="button" className="btn text-xs" onClick={startNew} aria-label="New chat" title="New chat">
            + New
          </button>
          <button type="button" className="btn text-xs" onClick={() => setHistory((h) => !h)} aria-pressed={history}>
            History
          </button>
          <button type="button" className="btn text-xs" onClick={onClose} aria-label="Close the chat">
            ✕
          </button>
        </span>
      </header>

      {history ? (
        <div className="flex-1 overflow-y-auto px-3 py-3">
          <ChatList chats={past} currentId={chat.id} nameOf={nameOf} onOpen={open} onDelete={remove} />
          <p className="mt-3 text-xs muted">The last {MAX_CONVERSATIONS} chats are kept, in this browser only.</p>
        </div>
      ) : (
        <>
          <div ref={scroller} className="flex-1 space-y-4 overflow-y-auto px-3 py-3" aria-live="polite" onClick={onFollow}>
            {messages.length === 0 ? (
              <Welcome
                about={scope ? nameOf(scope) : null}
                onAsk={busyId ? null : (q) => void ask(q)}
                recent={
                  recent.length ? (
                    <ChatList chats={recent} currentId={chat.id} nameOf={nameOf} onOpen={open} />
                  ) : null
                }
              />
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
            {scope && sourceProblem ? (
              <p className="mb-2 text-xs muted [overflow-wrap:anywhere]" role="note">
                Claude cannot read the source code of {nameOf(scope)}: {sourceProblem}
              </p>
            ) : null}
            {busyId && !busy ? (
              <p className="mb-2 flex items-center gap-2 text-xs muted" role="status">
                Claude is still answering in another chat.
                <button type="button" className="btn text-xs" onClick={() => open(busyId)}>
                  Show it
                </button>
              </p>
            ) : null}
            {messages.length && focusProject && scope !== focusProject ? (
              <p className="mb-2 flex items-center gap-2 text-xs muted">
                <button type="button" className="btn text-xs" onClick={startNew}>
                  New chat about {nameOf(focusProject)}
                </button>
              </p>
            ) : null}
            <SpeakField
              id="chat-input"
              label="Question"
              ref={input}
              rows={2}
              placeholder={scope ? `Ask about ${nameOf(scope)}…` : "Ask about Surplus or your projects…"}
              value={draft}
              onChange={setDraft}
              onKeyDown={onKey}
              maxLength={8000}
            />
            <div className="mt-2 flex items-center gap-2">
              <select
                className="field text-xs"
                aria-label="Model"
                value={model}
                onChange={(e) => change(chat.id, (c) => ({ ...c, model: e.target.value as ChatModel }))}
                disabled={busy}
                title="Model for the next question (uses your subscription like any Claude Code session)"
              >
                {MODELS.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
              <span className="text-xs muted max-sm:hidden">
                <kbd>Shift</kbd>+<kbd>Enter</kbd> new line
              </span>
              {busy ? (
                <button type="button" className="btn ml-auto" onClick={() => stop(chat.id)} disabled={!chat.turnId}>
                  Stop
                </button>
              ) : (
                <button
                  type="submit"
                  className="btn btn-primary ml-auto"
                  disabled={!draft.trim() || Boolean(unavailable) || busyId !== null}
                >
                  Send
                </button>
              )}
            </div>
          </form>
        </>
      )}
    </section>
  );
}

/** An empty chat: what it can do, questions to start with, and the last chats. */
function Welcome({
  about,
  onAsk,
  recent,
}: {
  about: string | null;
  onAsk: ((question: string) => void) | null;
  recent: ReactNode;
}) {
  return (
    <div className="space-y-4 text-sm">
      <div>
        <p className="font-medium">{about ? `What do you want to know about ${about}?` : "What do you want to know?"}</p>
        <p className="mt-1 text-xs muted">
          {about
            ? "Claude knows its goals, tasks, runs and open questions, and can read their reports."
            : "Claude knows how Surplus works and how each project is doing."}{" "}
          It changes nothing itself: ask for a change and it drafts tasks, goals or a description for you to apply.
        </p>
      </div>
      <ul className="space-y-1.5" aria-label="Suggestions">
        {(about ? PROJECT_SUGGESTIONS : SUGGESTIONS).map((s) => (
          <li key={s}>
            <button type="button" className="btn w-full text-left text-xs" onClick={() => onAsk?.(s)} disabled={!onAsk}>
              {s}
            </button>
          </li>
        ))}
      </ul>
      {recent ? (
        <div>
          <h3 className="mb-1.5 text-xs font-semibold muted">Recent chats</h3>
          {recent}
        </div>
      ) : null}
    </div>
  );
}

function Message({ message }: { message: ChatMessage }) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="chat-question">{message.text}</div>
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
      a: ({ href, children }: ComponentProps<"a">) => {
        const kind = linkKind(href);
        if (kind === "app") return <Link href={href!}>{children}</Link>;
        if (kind === "web")
          return (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          );
        return <span title={href}>{children}</span>;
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
      {message.notice ? <p className="text-xs muted">{message.notice}</p> : null}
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
          <span aria-hidden className="chat-working" />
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
