/**
 * The chats, stored in Surplus so that every device shows the same ones (ADR 0044). This browser only remembers
 * which chat it showed last. Before that, chats were kept here: those are handed to Surplus once.
 */
import type { BrowserChat, ChatSummary } from "../api/client";
import type { ChatModel } from "./chat";

export const MODELS: ChatModel[] = ["haiku", "sonnet", "opus"];
const CURRENT = "surplus.chat.current";
const PREFIX = "surplus.chat.c."; // one key per chat, before they were stored in Surplus
const V1 = "surplus.chat.v1"; // one conversation, before there was a history

let made = 0;
/** crypto.randomUUID needs HTTPS or localhost; this only has to be unique among one user's chats. */
export function newChatId(now = Date.now()): string {
  return `${now.toString(36)}-${++made}-${Math.random().toString(36).slice(2, 10)}`;
}

export function rememberCurrent(id: string, store: Storage = localStorage): void {
  try {
    store.setItem(CURRENT, id);
  } catch {
    // Full or blocked storage: the next visit starts with a new chat.
  }
}

/**
 * The chat to show when the panel opens: the one being answered, else the last one shown here. On the page of
 * another project it is null, a new chat, so that "how far is it?" is never answered about the wrong project.
 */
export function firstChat(
  list: ChatSummary[],
  pageProject: string | null,
  store: Storage = localStorage,
): ChatSummary | null {
  const running = list.find((c) => c.turn_id);
  if (running) return running;
  const last = list.find((c) => c.id === store.getItem(CURRENT));
  return last && (!pageProject || last.project_id === pageProject) ? last : null;
}

const text = (v: unknown) => (typeof v === "string" ? v : null);

function parse(raw: string | null, id: string): BrowserChat | null {
  try {
    const c = JSON.parse(raw ?? "null") as Record<string, unknown> | null;
    if (!c || !Array.isArray(c.messages)) return null;
    const messages = (c.messages as (Record<string, unknown> | null)[]).flatMap((m): BrowserChat["messages"] => {
      if (m?.role !== "user" && m?.role !== "assistant") return [];
      const tools = Array.isArray(m.tools) ? (m.tools as (Record<string, unknown> | null)[]) : [];
      return [
        {
          role: m.role,
          text: text(m.text) ?? "",
          tools: tools.map((t) => ({ text: text(t?.text) ?? "", is_error: Boolean(t?.isError) })),
          // The update restarted Surplus, so an answer that was still running then has ended.
          error: text(m.error) ?? (m.role === "assistant" && !m.done ? "Interrupted." : null),
          model: text(m.model),
        },
      ];
    });
    if (!messages.length) return null;
    return {
      id,
      project_id: text(c.projectId),
      session_id: text(c.sessionId),
      model: MODELS.includes(c.model as ChatModel) ? (c.model as ChatModel) : "sonnet",
      updated_at: typeof c.updatedAt === "number" && c.updatedAt >= 0 ? c.updatedAt : 0,
      messages,
    };
  } catch {
    return null; // a corrupt entry
  }
}

/** Give the oldest version's one conversation an id first: sending it twice must not add it twice. */
function nameOldest(store: Storage): void {
  const old = store.getItem(V1);
  if (old === null) return;
  store.removeItem(V1);
  const id = newChatId();
  const chat = parse(old, id);
  if (!chat) return;
  try {
    store.setItem(PREFIX + id, JSON.stringify({ ...(JSON.parse(old) as object), updatedAt: Date.now() }));
  } catch {
    store.setItem(V1, old); // no room for the new form; what was there still fits
  }
}

/** Send the chats this browser still keeps, and forget each one only when Surplus has it. */
export async function moveBrowserChats(
  send: (chat: BrowserChat) => Promise<unknown>,
  store: Storage = localStorage,
): Promise<void> {
  nameOldest(store);
  for (const key of Object.keys(store).filter((k) => k.startsWith(PREFIX))) {
    const chat = parse(store.getItem(key), key.slice(PREFIX.length));
    if (!chat) continue; // unreadable: left alone, nothing else uses it
    try {
      await send(chat);
      store.removeItem(key);
    } catch {
      // It stays here and is sent again the next time the chat opens.
    }
  }
}
