import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from "vitest";
import { App } from "../App";
import * as client from "../api/client";
import type { ChatEvent } from "../lib/chat";
import { loadConversations } from "../lib/chatHistory";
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

const settle = () => act(async () => new Promise<void>((r) => setTimeout(r, 20)));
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
const about = () => host.querySelector<HTMLSelectElement>("select[aria-label='What the chat is about']")!;
const rows = () => [...host.querySelectorAll(".chat-row > button:first-child")].map((b) => b.textContent);
async function answer(text: string, id = "t1"): Promise<void> {
  await act(async () => {
    emit({ type: "turn", turn_id: id });
    emit({ type: "session", session_id: `session-${id}`, model: "m" });
    emit({ type: "text", text });
    emit({ type: "done", session_id: `session-${id}`, is_error: false, subtype: "success", turns: 1 });
    end();
  });
  await settle();
}

describe("ChatPanel", () => {
  let stream: MockInstance<typeof client.streamChat>;

  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    localStorage.clear();
    host = document.body.appendChild(document.createElement("div"));
    root = createRoot(host);
    vi.spyOn(api, "chatInfo").mockResolvedValue({ available: true } as client.ChatInfo);
    vi.spyOn(api, "chatSeen").mockResolvedValue(undefined);
    vi.spyOn(api, "projects").mockResolvedValue([
      { id: "demo", name: "Demo App" },
      { id: "other", name: "Other" },
    ] as client.ProjectCard[]);
    stream = vi.spyOn(client, "streamChat").mockImplementation(
      (_turn, _signal, onEvent) =>
        new Promise<void>((resolve, reject) => {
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
    expect(stream.mock.calls[0]![0]).toMatchObject({
      message: "What is the progress so far?",
      project: "demo",
      page: "/projects/demo/goals",
      session_id: null,
      earlier: [],
    });
    await answer("r12 is merged: [r12](/runs/12), [site](https://example.com), [code](src/a.py)");
    expect(host.querySelector('a[href="/runs/12"]')!.getAttribute("target")).toBeNull();
    expect(host.querySelector('a[href="https://example.com"]')!.getAttribute("target")).toBe("_blank");
    expect([...host.querySelectorAll("a")].map((a) => a.textContent)).not.toContain("code");
    expect(loadConversations()).toMatchObject([{ projectId: "demo", sessionId: "session-t1", turnId: null }]);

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
    await choose("other"); // readable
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

  it("lists past chats, opens one with its session, and deletes one", async () => {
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
    const area = host.querySelector("textarea")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(area, "And then?");
      area.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click("Send");
    expect(stream.mock.calls.at(-1)![0]).toMatchObject({
      message: "And then?",
      session_id: "session-t1",
      earlier: [
        { role: "user", text: "What is the progress so far?" },
        { role: "assistant", text: "First answer" },
      ],
    });
    // Its session was gone: the server went on in a new one, which the next question resumes.
    await act(async () => {
      emit({ type: "turn", turn_id: "t3" });
      emit({ type: "notice", text: "Continues in a new session." });
      emit({ type: "session", session_id: "session-t3", model: "m" });
      emit({ type: "text", text: "Third" });
      emit({ type: "done", session_id: "session-t3", is_error: false, subtype: "success", turns: 1 });
      end();
    });
    await settle();
    expect(host.textContent).toContain("Continues in a new session.");
    expect(host.textContent).toContain("First answer");
    expect(loadConversations()[0]).toMatchObject({ sessionId: "session-t3" });

    await click("History");
    await click("Delete chat: What is the progress so far?");
    expect(rows()).toHaveLength(1);
    expect(loadConversations()).toHaveLength(1);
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
    expect(JSON.stringify(loadConversations()[0]!.messages)).toContain("Late answer");
  });

  it("picks a running answer up again, and keeps its text when the server no longer has it", async () => {
    await show(panel("/projects/demo"));
    await click("What is the progress so far?");
    await act(async () => {
      emit({ type: "turn", turn_id: "t9" });
      emit({ type: "text", text: "Half an ans" });
    });
    await reopen("/");
    expect(stream.mock.calls.at(-1)![0]).toBe("t9");
    await act(async () => fail(new ApiError(404, "This answer is no longer available. Ask again.")));
    await settle();
    expect(host.textContent).toContain("Half an ans");
    expect(host.textContent).toContain("no longer available");
    expect(loadConversations()[0]!.turnId).toBeNull();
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
