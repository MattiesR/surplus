import { beforeEach, describe, expect, it, vi } from "vitest";
import type { BrowserChat, ChatSummary } from "../api/client";
import { firstChat, moveBrowserChats, newChatId, rememberCurrent } from "./chatHistory";

const summary = (id: string, more: Partial<ChatSummary> = {}): ChatSummary => ({
  id,
  title: id,
  project_id: null,
  model: "haiku",
  updated_at: "2026-12-23T10:00:00Z",
  turn_id: null,
  ...more,
});
const answer = { role: "assistant", text: "A.", tools: [{ text: "Read: x", isError: true }], error: null, done: true, model: "m" };
const old = (more: object = {}) =>
  JSON.stringify({ projectId: "demo", sessionId: "s", model: "opus", turnId: null, updatedAt: 5, messages: [{ role: "user", text: "Q" }, answer], ...more });

describe("chat history", () => {
  beforeEach(() => localStorage.clear());

  it("opens the running answer, else the last chat, but never one about another project", () => {
    const demo = summary("demo-chat", { project_id: "demo" });
    const general = summary("general");
    rememberCurrent("demo-chat");
    expect(firstChat([general, demo], null)).toBe(demo);
    expect(firstChat([general, demo], "demo")).toBe(demo);
    expect(firstChat([general, demo], "other")).toBeNull();
    const running = { ...general, turn_id: "t" };
    expect(firstChat([running, demo], "demo")).toBe(running);
    expect(firstChat([], null)).toBeNull();
  });

  it("makes ids the server accepts", () => {
    expect(newChatId()).toMatch(/^[a-z0-9][a-z0-9-]{0,63}$/);
    expect(newChatId()).not.toBe(newChatId());
  });

  it("hands the browser's chats to Surplus once", async () => {
    localStorage.setItem("surplus.chat.c.a", old());
    const send = vi.fn((_: BrowserChat) => Promise.resolve());
    await moveBrowserChats(send);
    expect(send.mock.calls).toEqual([
      [
        {
          id: "a",
          project_id: "demo",
          session_id: "s",
          model: "opus",
          updated_at: 5,
          messages: [
            { role: "user", text: "Q", tools: [], error: null, model: null },
            { role: "assistant", text: "A.", tools: [{ text: "Read: x", is_error: true }], error: null, model: "m" },
          ],
        },
      ],
    ]);
    await moveBrowserChats(send);
    expect(send).toHaveBeenCalledTimes(1);
    expect(localStorage).toHaveLength(0);
  });

  it("keeps a chat that could not be sent, under the same id, and still sends the others", async () => {
    localStorage.setItem("surplus.chat.v1", old({ updatedAt: undefined }));
    localStorage.setItem("surplus.chat.c.b", old());
    const ids: string[] = [];
    const send = vi.fn((c: BrowserChat) => {
      ids.push(c.id);
      return c.id === "b" ? Promise.resolve() : Promise.reject(new Error("offline"));
    });
    await moveBrowserChats(send);
    expect(ids).toHaveLength(2);
    expect(localStorage.getItem("surplus.chat.v1")).toBeNull();
    const first = ids.find((id) => id !== "b");
    send.mockResolvedValue(undefined);
    await moveBrowserChats(send);
    expect(send).toHaveBeenCalledTimes(3);
    expect(send.mock.calls[2]![0].id).toBe(first);
    expect(localStorage).toHaveLength(0);
  });

  it("leaves broken entries alone and closes an answer nobody can finish", async () => {
    localStorage.setItem("surplus.chat.c.bad", "{");
    localStorage.setItem("surplus.chat.c.odd", '{"messages":3}');
    localStorage.setItem("surplus.chat.c.cut", old({ turnId: "t", messages: [{ role: "user", text: "Q" }, { ...answer, done: false }] }));
    const send = vi.fn((_: BrowserChat) => Promise.resolve());
    await moveBrowserChats(send);
    expect(send).toHaveBeenCalledTimes(1);
    expect(send.mock.calls[0]![0].messages[1]).toMatchObject({ text: "A.", error: "Interrupted." });
    expect(localStorage).toHaveLength(2);
  });
});
