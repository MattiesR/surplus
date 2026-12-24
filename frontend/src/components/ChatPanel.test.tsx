import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from "vitest";
import { App } from "../App";
import * as client from "../api/client";
import { applyEvent, type ChatEvent, emptyAnswer } from "../lib/chat";
import { ChatPanel } from "./ChatPanel";

vi.hoisted(() => {
  // jsdom has no media queries, and the editor asks for one when it is imported.
  window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) as unknown as MediaQueryList;
});

const { api, ApiError } = client;
let root: Root;
let host: HTMLElement;
let emit: (ev: ChatEvent) => void = () => undefined;
let end: () => void = () => undefined;
let fail: (err: Error) => void = () => undefined;
/** What Surplus has stored, newest first: the same for every device. */
let server: client.Chat[] = [];
const text = (c: client.Chat | undefined) => JSON.stringify(c?.messages);

const update = (id: string, fn: (c: client.Chat) => client.Chat) => {
  server = server.map((c) => (c.id === id ? fn(c) : c));
};
/** A question arrives, from this page or from another device. */
function store(turn: client.ChatTurn, turnId: string | null): void {
  const old = server.find((c) => c.id === turn.chat_id);
  if (!old && !turn.new_chat) throw new ApiError(404, "This chat was deleted. Start a new one.");
  const chat: client.Chat = {
    id: turn.chat_id,
    title: old?.title ?? turn.message,
    project_id: turn.project || null,
    model: turn.model,
    updated_at: new Date().toISOString(),
    turn_id: turnId,
    messages: [...(old?.messages ?? []), { role: "user", text: turn.message }, emptyAnswer()],
  };
  server = [chat, ...server.filter((c) => c !== old)];
}

const pause = () => act(async () => new Promise<void>((r) => setTimeout(r, 20)));
/** The panel reads the list and then the open chat: wait until both are there. */
async function settle(): Promise<void> {
  await pause();
  for (let i = 0; i < 50 && host.textContent!.includes("Loading…"); i++) await pause();
}
async function show(node: React.ReactNode): Promise<void> {
  await act(async () => root.render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>));
  await settle();
}
const panel = (path: string, onClose = () => undefined) => <ChatPanel path={path} onClose={onClose} />;
/** Close and open the panel again. */
async function reopen(path: string): Promise<void> {
  await act(async () => root.render(null));
  await show(panel(path));
}
const button = (name: string) =>
  [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
const click = async (name: string) => {
  await act(async () => button(name)!.click());
  await settle();
};
async function type(question: string): Promise<void> {
  const area = host.querySelector("textarea")!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(area, question);
    area.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
const about = () => host.querySelector<HTMLSelectElement>("select[aria-label='What the chat is about']")!;
const rows = () => [...host.querySelectorAll(".chat-row > button:first-child")].map((b) => b.textContent);
async function answer(text: string, id = "t1", notice?: string): Promise<void> {
  const events: ChatEvent[] = [
    ...(notice ? [{ type: "notice" as const, text: notice }] : []),
    { type: "session", session_id: `session-${id}`, model: "m" },
    { type: "text", text },
    { type: "done", session_id: `session-${id}`, is_error: false, subtype: "success", turns: 1 },
  ];
  await act(async () => {
    emit({ type: "turn", turn_id: id });
    events.forEach(emit);
    const chat = server.find((c) => c.turn_id)!;
    update(chat.id, (c) => ({ ...c, turn_id: null, messages: events.reduce(applyEvent, c.messages) }));
    end();
  });
  await settle();
}

describe("ChatPanel", () => {
  let stream: MockInstance<typeof client.streamChat>;
  const asked = () => stream.mock.calls.at(-1)![0] as client.ChatTurn;

  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    localStorage.clear();
    server = [];
    host = document.body.appendChild(document.createElement("div"));
    root = createRoot(host);
    vi.spyOn(api, "chatInfo").mockResolvedValue({ available: true } as client.ChatInfo);
    vi.spyOn(api, "chatSeen").mockResolvedValue(undefined);
    vi.spyOn(api, "projects").mockResolvedValue([
      { id: "demo", name: "Demo App" },
      { id: "other", name: "Other" },
    ] as client.ProjectCard[]);
    vi.spyOn(api, "chats").mockImplementation(async () => server);
    vi.spyOn(api, "chat").mockImplementation(async (id) => {
      const chat = server.find((c) => c.id === id);
      if (!chat) throw new ApiError(404, "This chat was deleted. Start a new one.");
      return chat;
    });
    vi.spyOn(api, "chatDelete").mockImplementation(async (id) => {
      server = server.filter((c) => c.id !== id);
    });
    stream = vi.spyOn(client, "streamChat").mockImplementation(
      (turn, _signal, onEvent) =>
        new Promise<void>((resolve, reject) => {
          if (typeof turn !== "string") store(turn, "running");
          emit = onEvent;
          end = resolve;
          fail = reject;
        }),
    );
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    host.remove();
    history.replaceState(null, "", "/");
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("asks about the project of the page and keeps the chat", async () => {
    await show(panel("/projects/demo/goals"));
    expect(about().value).toBe("demo");
    expect(host.textContent).toContain("What do you want to know about Demo App?");
    await click("What is the progress so far?");
    expect(asked()).toMatchObject({
      message: "What is the progress so far?",
      project: "demo",
      page: "/projects/demo/goals",
      new_chat: true,
    });
    await answer("r12 is merged: [r12](/runs/12), [site](https://example.com), [code](src/a.py)");
    expect(host.querySelector('a[href="/runs/12"]')!.getAttribute("target")).toBeNull();
    expect(host.querySelector('a[href="https://example.com"]')!.getAttribute("target")).toBe("_blank");
    expect([...host.querySelectorAll("a")].map((a) => a.textContent)).not.toContain("code");

    await reopen("/projects/demo");
    expect(host.textContent).toContain("r12 is merged");
    await reopen("/projects/other"); // never the wrong project's chat
    expect(host.textContent).not.toContain("r12 is merged");
    expect(about().value).toBe("other");
  });

  it("says why the source code of the chosen project cannot be read", async () => {
    vi.spyOn(api, "chatInfo").mockResolvedValue({
      available: true,
      source_problems: { demo: "the folder /code/demo does not exist." },
    } as Partial<client.ChatInfo> as client.ChatInfo);
    const note = () => host.querySelector("[role=note]")?.textContent;
    const choose = (id: string) =>
      act(async () => {
        about().value = id;
        about().dispatchEvent(new Event("change", { bubbles: true }));
      });
    await show(panel("/projects/demo"));
    expect(note()).toBe("Claude cannot read the source code of Demo App: the folder /code/demo does not exist.");
    expect(host.textContent).not.toContain("and the project's source code"); // the welcome text does not promise it
    await choose("other"); // readable
    expect(host.textContent).toContain("and the project's source code");
    expect(note()).toBeUndefined();
    await choose("");
    expect(note()).toBeUndefined();
    await choose("demo");
    await click("What is the progress so far?"); // the note does not stop a question, and stays during the chat
    expect(stream).toHaveBeenCalledOnce();
    expect(note()).toContain("/code/demo");
  });

  it("can be about everything on a project page", async () => {
    await show(panel("/projects/demo"));
    await act(async () => {
      about().value = "";
      about().dispatchEvent(new Event("change", { bubbles: true }));
    });
    await click("How are my projects doing?");
    expect(stream.mock.calls[0]![0]).toMatchObject({ project: "" });
  });

  it("lists past chats, continues one, and deletes one", async () => {
    await show(panel("/projects/demo"));
    await click("What is the progress so far?");
    await answer("First answer", "t1");
    await click("New chat");
    expect(host.textContent).not.toContain("First answer");
    await click("Suggest the next tasks");
    await answer("Second answer", "t2");

    await click("History");
    expect(rows()).toHaveLength(2);
    expect(rows().join()).toContain("Demo App");
    const first = [...host.querySelectorAll<HTMLButtonElement>(".chat-row > button")].find((b) =>
      b.textContent!.startsWith("What is the progress"),
    )!;
    await act(async () => first.click());
    expect(host.textContent).toContain("First answer");
    await type("And then?");
    await click("Send");
    expect(asked()).toMatchObject({ message: "And then?", new_chat: false });
    expect(server).toHaveLength(2);
    expect(server[0]!.messages).toHaveLength(4);
    // Its Claude Code session was gone: the server went on in a new one, and says so for as long as the chat is kept.
    await answer("Third", "t3", "Continues in a new session.");
    expect(host.textContent).toContain("Continues in a new session.");
    expect(host.textContent).toContain("First answer");

    await click("History");
    await click("Delete chat: What is the progress so far?");
    expect(rows()).toHaveLength(1);
    expect(server.map((c) => c.title)).toEqual(["Suggest the next tasks"]);
  });

  it("puts a running answer in its own chat while another one is open", async () => {
    await show(panel("/projects/demo"));
    await click("What is the progress so far?");
    await click("History");
    await click("New chat"); // the answer has no id yet, so it cannot be stopped and goes on
    expect(host.textContent).toContain("still answering in another chat");
    expect((button("Suggest the next tasks") as HTMLButtonElement).disabled).toBe(true);
    await answer("Late answer");
    expect(host.textContent).not.toContain("Late answer");
    expect(host.textContent).not.toContain("still answering");
    expect(text(server[0])).toContain("Late answer");
  });

  it("picks a running answer up again, and shows what Surplus kept when it ended without this page", async () => {
    await show(panel("/projects/demo"));
    await click("What is the progress so far?");
    await act(async () => {
      update(server[0]!.id, (c) => ({ ...c, turn_id: "t9" }));
      emit({ type: "turn", turn_id: "t9" });
      emit({ type: "text", text: "Half an ans" });
    });
    await reopen("/");
    expect(stream.mock.calls.at(-1)![0]).toBe("t9");
    await act(async () => {
      update(server[0]!.id, (c) => ({
        ...c,
        turn_id: null,
        messages: [c.messages[0]!, { ...emptyAnswer(), text: "Half an ans", done: true, error: "Interrupted." } as never],
      }));
      fail(new ApiError(404, "This answer is no longer available. Ask again."));
    });
    await settle();
    expect(host.textContent).toContain("Half an ans");
    expect(host.textContent).toContain("Interrupted.");
    expect(button("Stop")).toBeUndefined();
  });

  it("follows a question that was asked on another device", async () => {
    const qc = new QueryClient();
    await act(async () => root.render(<QueryClientProvider client={qc}>{panel("/")}</QueryClientProvider>));
    await settle();
    store({ message: "From the PC", model: "opus", chat_id: "pc", new_chat: true, page: "/", project: "" }, "t5");
    await act(async () => qc.invalidateQueries({ queryKey: ["chats"] })); // what the chat.changed event does
    await settle();
    expect(stream.mock.calls.at(-1)![0]).toBe("t5");
    await click("Show it");
    expect(host.textContent).toContain("From the PC");
    await answer("Seen on both", "t5");
    expect(host.textContent).toContain("Seen on both");
    expect(stream).toHaveBeenCalledTimes(1); // it ended, so it is not followed again
  });

  it("starts a new chat when the open one was deleted on another device, and keeps the question", async () => {
    await show(panel("/projects/demo"));
    await click("What is the progress so far?");
    await answer("First answer");
    server = [];
    await type("And then?");
    await click("Send");
    expect(host.textContent).toContain("deleted");
    expect(host.textContent).not.toContain("First answer");
    expect(host.querySelector("textarea")!.value).toBe("And then?");
    await click("Send");
    expect(asked()).toMatchObject({ message: "And then?", new_chat: true });
  });

  it("gives the question back when it did not reach Surplus", async () => {
    await show(panel("/"));
    stream.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await type("Are you there?");
    await click("Send");
    expect(host.querySelector("[role=alert]")!.textContent).toBe("Failed to fetch");
    expect(host.querySelector("textarea")!.value).toBe("Are you there?");
  });

  it("moves the chats of this browser to Surplus before it lists them", async () => {
    localStorage.setItem("surplus.chat.c.old", JSON.stringify({ model: "opus", updatedAt: 1, messages: [{ role: "user", text: "Old one" }] }));
    vi.spyOn(api, "chatImport").mockImplementation(async (c) => {
      store({ message: c.messages[0]!.text, model: c.model, chat_id: c.id, new_chat: true, page: "/", project: "" }, null);
      return { added: true };
    });
    await show(panel("/"));
    expect(rows().join()).toContain("Old one");
    expect(localStorage.getItem("surplus.chat.c.old")).toBeNull();
  });

  it.each([
    ["a mouse", false, 0, true],
    ["a touch screen", true, 5, false],
    ["touch that only the navigator reports", false, 5, false],
  ])("focuses the question box with %s: %s, %s → %s", async (_name, coarse, points, focused) => {
    vi.spyOn(window, "matchMedia").mockImplementation((q) => ({ matches: coarse && q.includes("coarse") }) as MediaQueryList);
    vi.stubGlobal("navigator", Object.create(navigator, { maxTouchPoints: { value: points } }));
    await show(panel("/projects/demo"));
    const has = () => document.activeElement === host.querySelector("textarea");
    expect(has()).toBe(focused);
    await click("What is the progress so far?");
    await answer("Done");
    await click("History");
    await click("New chat");
    expect(has()).toBe(focused);
  });

  it("does not open by itself when the app starts, only from a notification", async () => {
    vi.stubGlobal("EventSource", class { addEventListener() {} close() {} });
    vi.stubGlobal("fetch", () => new Promise(() => undefined));
    localStorage.setItem("surplus.chat.open", "1"); // what the old version stored
    history.replaceState(null, "", "/inbox");
    await show(<App />);
    expect(host.querySelector(".chat-panel")).toBeNull();
    await click("Ask");
    expect(host.querySelector(".chat-panel")).not.toBeNull();

    await act(async () => root.render(null));
    history.replaceState(null, "", "/inbox?chat=1");
    await show(<App />);
    expect(host.querySelector(".chat-panel")).not.toBeNull();
    expect(location.search).toBe("");
  });
});
