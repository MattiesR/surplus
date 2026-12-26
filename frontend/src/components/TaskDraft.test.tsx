import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, type ProjectDetail, type Task } from "../api/client";
import { TaskDraft } from "./TaskDraft";

const DRAFT = "- (P1, ~S) Read a CSV — acceptance: names come from the header\n- (P2) Export PNG\n- (P2) Old one\nprose\n";
const task = (id: string, title: string): Task => ({
  id,
  title,
  priority: 2,
  size: null,
  done: false,
  acceptance: null,
  flags: [],
  notes: [],
  after: [],
  waits_for: [],
  waits_for_review: [],
});
const project = (backlog: Task[] | null) => ({ id: "demo", name: "Demo", backlog }) as unknown as ProjectDetail;

let root: Root;
let host: HTMLElement;
let shown = 0; // a new key per show: each one is a fresh page

async function show(ready = true, content = DRAFT): Promise<void> {
  const client = new QueryClient();
  await act(async () =>
    root.render(
      <QueryClientProvider key={++shown} client={client}>
        <TaskDraft projectId="demo" content={content} ready={ready} />
      </QueryClientProvider>,
    ),
  );
  await settle();
}
const settle = () => act(async () => new Promise<void>((r) => setTimeout(r, 20)));
const boxes = () => [...host.querySelectorAll<HTMLInputElement>("input[type=checkbox]")];
const button = () => host.querySelector("button");

describe("TaskDraft", () => {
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

  it("adds only the ticked tasks, and never one that is already there", async () => {
    const before = [task("T-001", "Old one")];
    const load = vi.spyOn(api, "project").mockResolvedValue(project(before));
    const add = vi.spyOn(api, "addTasks").mockResolvedValue({ ids: ["T-002"] });
    await show();
    expect(boxes().map((b) => [b.checked, b.disabled])).toEqual([[true, false], [true, false], [false, true]]);
    expect(host.textContent).toContain("In the backlog as T-001");
    expect(host.textContent).toContain("Surplus cannot read this, so it will not be added:prose");
    expect(add).not.toHaveBeenCalled();

    await act(async () => boxes()[1]!.click());
    expect(button()?.textContent).toBe("Add 1 task to the backlog");
    load.mockResolvedValue(project([...before, task("T-002", "Read a CSV")]));
    await act(async () => button()!.click());
    await settle();
    expect(add).toHaveBeenCalledExactlyOnceWith("demo", [
      { title: "Read a CSV", priority: 1, size: "S", acceptance: "names come from the header", after: [] },
    ], []);
    expect(host.textContent).toContain("In the backlog as T-002");
    expect(button()?.disabled).toBe(true); // only the unticked one is left
  });

  it("adds a draft that waits for another only together with it", async () => {
    vi.spyOn(api, "project").mockResolvedValue(project([]));
    const add = vi.spyOn(api, "addTasks").mockResolvedValue({ ids: ["T-001", "T-002"] });
    await show(true, "- (P1) First\n- (P2, after #1) Second\n");
    expect(host.textContent).toContain("Starts only after: #1");
    await act(async () => boxes()[0]!.click());
    expect(host.textContent).toContain("Task #2 waits for #1, which is not picked.");
    expect(button()?.disabled).toBe(true);
    await act(async () => boxes()[0]!.click());
    await act(async () => button()!.click());
    expect(add.mock.calls[0]![1].map((t) => t.after)).toEqual([[], ["#1"]]);
  });

  it("shows what the user decided and sends it with the tasks", async () => {
    vi.spyOn(api, "project").mockResolvedValue(project([]));
    const add = vi.spyOn(api, "addTasks").mockResolvedValue({ ids: ["T-001", "T-002"] });
    await show(
      true,
      "Decided: Which files? → Only CSV,\n  no Excel\n- Decided: Old ones -> Keep\nDecided: no arrow\n- (P1) First\n- (P2, after #1) Second\n",
    );
    expect(host.querySelector("[aria-label=Decided]")?.textContent).toBe("Which files? Only CSV, no ExcelOld ones Keep");
    expect(host.textContent).toContain("so it will not be added:Decided: no arrow");
    await act(async () => button()!.click());
    expect(add.mock.calls[0]![1].map((t) => [t.title, t.after])).toEqual([["First", []], ["Second", ["#1"]]]);
    expect(add.mock.calls[0]![2]).toEqual([
      { question: "Which files?", answer: "Only CSV, no Excel" },
      { question: "Old ones", answer: "Keep" },
    ]);
  });

  it("waits for the answer to finish", async () => {
    vi.spyOn(api, "project").mockResolvedValue(project([]));
    await show(false);
    expect(button()?.disabled).toBe(true);
    expect(boxes().every((b) => b.disabled)).toBe(true);
  });

  it("says why nothing can be added", async () => {
    const load = vi.spyOn(api, "project").mockResolvedValue(project(null));
    await show();
    expect(host.textContent).toContain("backlog.md cannot be read");
    load.mockRejectedValue(new ApiError(404, "unknown project"));
    await show();
    expect(host.textContent).toContain("No project “demo”.");
    expect(button()).toBeNull();
  });
});
