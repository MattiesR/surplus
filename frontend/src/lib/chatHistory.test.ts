import { beforeEach, describe, expect, it, vi } from "vitest";
import { type ChatMessage, emptyAnswer } from "./chat";
import {
  type Conversation,
  conversationTitle,
  firstConversation,
  loadConversations,
  MAX_CONVERSATIONS,
  newConversation,
  rememberCurrent,
  removeConversation,
  saveConversation,
} from "./chatHistory";

const answered = (text: string): ChatMessage[] => [
  { role: "user", text },
  { ...(emptyAnswer() as Extract<ChatMessage, { role: "assistant" }>), text: "A.", done: true },
];
const chat = (id: string, updatedAt: number, more: Partial<Conversation> = {}): Conversation => ({
  ...newConversation("haiku", updatedAt),
  id,
  projectId: null,
  messages: answered(id),
  ...more,
});
const ids = () => loadConversations().map((c) => c.id);

describe("chat history", () => {
  beforeEach(() => localStorage.clear());

  it("keeps chats newest first and never an empty one", () => {
    saveConversation(chat("a", 1, { projectId: "demo", sessionId: "s" }));
    saveConversation(chat("b", 2));
    saveConversation(newConversation());
    expect(ids()).toEqual(["b", "a"]);
    expect(loadConversations()[1]).toEqual(chat("a", 1, { projectId: "demo", sessionId: "s" }));
    removeConversation("b");
    expect(ids()).toEqual(["a"]);
  });

  it("forgets the oldest beyond the limit", () => {
    for (let i = 0; i < MAX_CONVERSATIONS + 3; i++) saveConversation(chat(`c${i}`, i));
    expect(ids()).toHaveLength(MAX_CONVERSATIONS);
    expect(ids()).not.toContain("c2");
    expect(ids()[0]).toBe(`c${MAX_CONVERSATIONS + 2}`);
  });

  it("drops the oldest when the browser's storage is full", () => {
    saveConversation(chat("old", 1));
    saveConversation(chat("mid", 2));
    const real = Storage.prototype.setItem;
    const full = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, k, v) {
      if (localStorage.getItem("surplus.chat.c.old")) throw new DOMException("full", "QuotaExceededError");
      real.call(this, k, v);
    });
    saveConversation(chat("new", 3));
    expect(ids()).toEqual(["new", "mid"]);
    full.mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    expect(() => saveConversation(chat("huge", 4))).not.toThrow();
    full.mockRestore();
  });

  it("takes over the one conversation of the old version, once", () => {
    localStorage.setItem("surplus.chat.v1", JSON.stringify({ sessionId: "s1", messages: answered("old"), model: "opus" }));
    expect(loadConversations()).toMatchObject([{ sessionId: "s1", model: "opus", projectId: null, messages: answered("old") }]);
    expect(loadConversations()).toHaveLength(1);
    expect(localStorage.getItem("surplus.chat.v1")).toBeNull();
  });

  it("ignores broken entries and closes an answer nobody can finish", () => {
    localStorage.setItem("surplus.chat.c.bad", "{");
    localStorage.setItem("surplus.chat.c.odd", '{"messages":3}');
    saveConversation(chat("cut", 1, { messages: [{ role: "user", text: "q" }, emptyAnswer()] }));
    saveConversation(chat("live", 2, { messages: [{ role: "user", text: "q" }, emptyAnswer()], turnId: "t" }));
    const [live, cut, ...rest] = loadConversations();
    expect(rest).toEqual([]);
    expect(live!.messages[1]).toMatchObject({ done: false });
    expect(cut!.messages[1]).toMatchObject({ done: true, error: "Interrupted." });
  });

  it("opens the running answer, else the last chat, but never one about another project", () => {
    const demo = chat("demo-chat", 1, { projectId: "demo" });
    const general = chat("general", 2);
    rememberCurrent("demo-chat");
    expect(firstConversation([general, demo], null)).toBe(demo);
    expect(firstConversation([general, demo], "demo")).toBe(demo);
    const fresh = firstConversation([general, demo], "other");
    expect(fresh).toMatchObject({ messages: [], model: "haiku" });
    expect(fresh.projectId).toBeUndefined(); // it follows the page
    const running = { ...general, turnId: "t" };
    expect(firstConversation([running, demo], "demo")).toBe(running);
    expect(firstConversation([], null).messages).toEqual([]);
  });

  it("is named after its first question", () => {
    expect(conversationTitle(chat("What is\n the  progress?", 1))).toBe("What is the progress?");
    expect(conversationTitle(chat("x".repeat(200), 1), 20)).toHaveLength(20);
    expect(conversationTitle(newConversation())).toBe("New chat");
  });
});
