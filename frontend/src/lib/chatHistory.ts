/**
 * The last few conversations with the chat (ADR 0041), kept in this browser. Each one has its own storage key, so
 * two open tabs never overwrite each other's conversations.
 */
import { type ChatMessage, type ChatModel, finishAnswer } from "./chat";

export const MODELS: ChatModel[] = ["haiku", "sonnet", "opus"];
export const MAX_CONVERSATIONS = 15;
const PREFIX = "surplus.chat.c.";
const CURRENT = "surplus.chat.current";
const V1 = "surplus.chat.v1"; // one conversation, before there was a history

export type Conversation = {
  id: string;
  /** The project it is about, null for everything, undefined while it still follows the open page. */
  projectId?: string | null;
  sessionId: string | null;
  model: ChatModel;
  messages: ChatMessage[];
  /** Set while the server is answering; the answer can be picked up again with it (ADR 0035). */
  turnId: string | null;
  updatedAt: number;
};

let made = 0;
export function newConversation(model: ChatModel = "sonnet", now = Date.now()): Conversation {
  // crypto.randomUUID needs HTTPS or localhost; this only has to be unique in one browser.
  const id = `${now.toString(36)}-${++made}-${Math.random().toString(36).slice(2, 8)}`;
  return { id, sessionId: null, model, messages: [], turnId: null, updatedAt: now };
}

function parse(text: string | null, id: string): Conversation | null {
  try {
    const raw = JSON.parse(text ?? "null") as Partial<Conversation> | null;
    if (!raw || !Array.isArray(raw.messages)) return null;
    const turnId = typeof raw.turnId === "string" ? raw.turnId : null;
    return {
      id,
      projectId: typeof raw.projectId === "string" ? raw.projectId : null,
      sessionId: typeof raw.sessionId === "string" ? raw.sessionId : null,
      model: MODELS.includes(raw.model as ChatModel) ? (raw.model as ChatModel) : "sonnet",
      // With an id the server still has the answer; without one it is finished as it stands.
      messages: turnId ? raw.messages : finishAnswer(raw.messages, "Interrupted."),
      turnId,
      updatedAt: typeof raw.updatedAt === "number" ? raw.updatedAt : 0,
    };
  } catch {
    return null; // a corrupt entry
  }
}

/** Newest first. */
export function sorted(list: Conversation[]): Conversation[] {
  return [...list].sort((a, b) => b.updatedAt - a.updatedAt);
}

export function loadConversations(store: Storage = localStorage, now = Date.now()): Conversation[] {
  const v1 = parse(store.getItem(V1), newConversation("sonnet", now).id);
  if (v1?.messages.length) saveConversation({ ...v1, updatedAt: now }, store);
  store.removeItem(V1);
  const out: Conversation[] = [];
  for (const key of Object.keys(store)) {
    if (!key.startsWith(PREFIX)) continue;
    const c = parse(store.getItem(key), key.slice(PREFIX.length));
    if (c?.messages.length) out.push(c);
  }
  return sorted(out);
}

/** Store it, and forget the oldest ones beyond the limit or when the browser's storage is full. */
export function saveConversation(c: Conversation, store: Storage = localStorage): void {
  if (!c.messages.length) return;
  const others = () => {
    const keys = Object.keys(store).filter((k) => k.startsWith(PREFIX) && k !== PREFIX + c.id);
    return sorted(keys.map((k) => parse(store.getItem(k), k.slice(PREFIX.length))).filter((o) => o !== null));
  };
  const isNew = store.getItem(PREFIX + c.id) === null;
  for (;;) {
    try {
      store.setItem(PREFIX + c.id, JSON.stringify(c));
      break;
    } catch {
      const oldest = others().pop();
      if (!oldest) return; // it stays on screen, only not after a reload
      removeConversation(oldest.id, store);
    }
  }
  if (isNew) others().slice(MAX_CONVERSATIONS - 1).forEach((o) => removeConversation(o.id, store));
}

export function removeConversation(id: string, store: Storage = localStorage): void {
  store.removeItem(PREFIX + id);
}

export function rememberCurrent(id: string, store: Storage = localStorage): void {
  try {
    store.setItem(CURRENT, id);
  } catch {
    // Full storage: the next visit starts with the newest conversation.
  }
}

/**
 * What the panel shows when it opens: the answer that is still running, else the last conversation. On the page
 * of another project it is a new one, so that "how far is it?" is never answered about the wrong project.
 */
export function firstConversation(
  list: Conversation[],
  pageProject: string | null,
  store: Storage = localStorage,
): Conversation {
  const running = list.find((c) => c.turnId);
  if (running) return running;
  const last = list.find((c) => c.id === store.getItem(CURRENT));
  if (last && (!pageProject || last.projectId === pageProject)) return last;
  return newConversation(last?.model ?? list[0]?.model);
}

/** The first question, on one line. */
export function conversationTitle(c: Conversation, max = 80): string {
  const first = c.messages.find((m) => m.role === "user")?.text.trim().replace(/\s+/g, " ") ?? "";
  return first.length > max ? `${first.slice(0, max - 1).trimEnd()}…` : first || "New chat";
}
