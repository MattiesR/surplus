import { type Conversation, conversationTitle } from "../lib/chatHistory";
import { since } from "../lib/format";

/** Past chats, newest first. */
export function ChatList({
  chats,
  currentId,
  nameOf,
  onOpen,
  onDelete,
}: {
  chats: Conversation[];
  currentId: string;
  nameOf: (projectId: string) => string;
  onOpen: (id: string) => void;
  onDelete?: (id: string) => void;
}) {
  if (!chats.length) return <p className="text-sm muted">No chats yet.</p>;
  return (
    <ul className="space-y-1" aria-label="Chats">
      {chats.map((c) => (
        <li key={c.id} className="chat-row" aria-current={c.id === currentId ? "true" : undefined}>
          <button type="button" className="min-w-0 flex-1 px-2.5 py-2 text-left" onClick={() => onOpen(c.id)}>
            <span className="block truncate text-sm">{conversationTitle(c)}</span>
            <span className="block truncate text-xs muted">
              {c.projectId ? `${nameOf(c.projectId)} · ` : ""}
              {c.turnId ? "answering…" : since(new Date(c.updatedAt).toISOString())}
            </span>
          </button>
          {onDelete ? (
            <button
              type="button"
              className="px-3 text-xs muted"
              onClick={() => onDelete(c.id)}
              aria-label={`Delete chat: ${conversationTitle(c)}`}
              title="Delete this chat"
            >
              ✕
            </button>
          ) : null}
        </li>
      ))}
    </ul>
  );
}
