import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type ProjectDetail, type Task } from "../api/client";
import type { View } from "../lib/backlog";
import { Backlog } from "./Backlog";

const task = (id: string, done = false, flags: string[] = []): Task => ({
  id,
  title: `Title ${id}`,
  priority: 2,
  size: null,
  done,
  acceptance: null,
  flags,
  notes: [],
});

const PROJECT = {
  id: "demo",
  backlog: [task("T-001"), task("T-002", true), task("T-003", false, ["proposed"]), task("T-004")],
  docs: { backlog: { content: "", hash: "h1" } },
  errors: [],
} as unknown as ProjectDetail;

let root: Root;
let host: HTMLElement;

async function show(view: View): Promise<void> {
  await act(async () =>
    root.render(
      <QueryClientProvider client={new QueryClient()}>
        <Backlog project={PROJECT} view={view} />
      </QueryClientProvider>,
    ),
  );
}

const rows = () => [...host.querySelectorAll("ol > li")].map((li) => li.textContent?.match(/T-\d+/)?.[0]);
const labelled = (label: string) => host.querySelector<HTMLElement>(`[aria-label="${label}"]`);

describe("Backlog", () => {
  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    host = document.body.appendChild(document.createElement("div"));
    root = createRoot(host);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    host.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("shows one list at a time, with counts and links to all three", async () => {
    await show("todo");
    expect(rows()).toEqual(["T-001", "T-004"]);
    const links = [...host.querySelectorAll('nav[aria-label="Backlog lists"] a')];
    expect(links.map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
      ["To do 2", "/projects/demo/backlog"],
      ["Proposals 1", "/projects/demo/backlog/proposals"],
      ["Done 1", "/projects/demo/backlog/done"],
    ]);
    await show("proposals");
    expect(rows()).toEqual(["T-003"]);
    expect(host.querySelector("form")).toBeNull();
    await show("done");
    expect(rows()).toEqual(["T-002"]);
  });

  it("reorders around the hidden tasks", async () => {
    const reorder = vi.spyOn(api, "reorderTasks").mockResolvedValue({ hash: "h2" });
    await show("todo");
    await act(async () => labelled("Move T-004 up")?.click());
    expect(reorder).toHaveBeenCalledWith("demo", ["T-004", "T-002", "T-003", "T-001"], "h1");
  });

  it("says where a task went", async () => {
    const update = vi.spyOn(api, "updateTask").mockResolvedValue({ hash: "h2" });
    const status = () => host.querySelector('[role="status"]')?.textContent;
    await show("todo");
    await act(async () => labelled("Mark T-001 done")?.click());
    expect(update).toHaveBeenLastCalledWith("demo", "T-001", { base_hash: "h1", done: true });
    await vi.waitFor(() => expect(status()).toBe("T-001 is now under Done."));
    await show("proposals");
    expect(status()).toBe("");
    const accept = [...host.querySelectorAll("button")].find((b) => b.textContent === "Accept");
    await act(async () => accept?.click());
    expect(update).toHaveBeenLastCalledWith("demo", "T-003", { base_hash: "h1", proposed: false });
    await vi.waitFor(() => expect(status()).toBe("T-003 is now under To do."));
  });
});
