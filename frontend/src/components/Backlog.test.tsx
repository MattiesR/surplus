import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, type ProjectDetail, type References, type Task } from "../api/client";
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
  after: [],
  waits_for: [],
  waits_for_review: [],
});

const PROJECT = {
  id: "demo",
  backlog: [task("T-001"), task("T-002", true), task("T-003", false, ["proposed"]), task("T-004")],
  docs: { backlog: { content: "", hash: "h1" } },
  errors: [],
} as unknown as ProjectDetail;

const file = (name: string, task_id: string | null) => ({
  name, task_id, media_type: "image/png", size: 10, modified_at: "2026-12-26T10:00:00Z", note: null,
});
const REFERENCES: References = {
  files: [file("a.png", "T-001"), file("b.png", "T-001"), file("c.png", null), file("d.png", "T-002")],
  unusable: [],
  used_bytes: 40,
  limits: { project_bytes: 1000, file_bytes: { ".png": 100 } },
};

let root: Root;
let host: HTMLElement;

async function show(view: View, project = PROJECT): Promise<void> {
  await act(async () =>
    root.render(
      <QueryClientProvider client={new QueryClient()}>
        <Backlog project={project} view={view} />
      </QueryClientProvider>,
    ),
  );
}

const rows = () => [...host.querySelectorAll("ol > li")].map((li) => li.textContent?.match(/T-\d+/)?.[0]);
const labelled = (label: string) => host.querySelector<HTMLElement>(`[aria-label="${label}"]`);

describe("Backlog", () => {
  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    vi.spyOn(api, "references").mockResolvedValue(REFERENCES);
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

  it("waits for the new file after a change, because the old hash would be refused", async () => {
    vi.spyOn(api, "updateTask").mockResolvedValue({ hash: "h2" });
    let arrive = () => {};
    vi.spyOn(QueryClient.prototype, "invalidateQueries").mockImplementation((filters) =>
      filters?.queryKey?.[0] === "project" ? new Promise<void>((done) => (arrive = done)) : Promise.resolve(),
    );
    await show("todo");
    await act(async () => labelled("Mark T-001 done")?.click());
    const remove = () => labelled("Delete T-004") as HTMLButtonElement;
    expect(remove().disabled).toBe(true);
    await act(async () => arrive());
    await vi.waitFor(() => expect(remove().disabled).toBe(false));
  });

  it("counts the files of each open task, and shows those of one task at a time", async () => {
    await show("todo");
    await vi.waitFor(() => expect(labelled("Files for T-001: 2")).not.toBeNull());
    const shown = () => [...host.querySelectorAll(".ref-card")].map((c) => c.getAttribute("aria-label"));
    expect(shown()).toEqual([]);
    await act(async () => labelled("Files for T-001: 2")?.click());
    expect(shown()).toEqual(["a.png", "b.png"]);
    expect(labelled("Add files for T-001")).not.toBeNull();
    expect(host.querySelector<HTMLElement>("ol > li")!.draggable).toBe(false); // so that text in a note can be selected
    await act(async () => labelled("Files for T-004: 0")?.click());
    expect(shown()).toEqual([]);
    expect(host.querySelectorAll(".file-drop")).toHaveLength(1);
    await show("proposals");
    expect(labelled("Files for T-003: 0")).not.toBeNull();
    await show("done");
    expect(host.querySelector('[aria-label^="Files for"]')).toBeNull();
  });

  it("shows what a task waits for, and changes it", async () => {
    const update = vi.spyOn(api, "updateTask").mockResolvedValue({ hash: "h2" });
    const waiting = { ...task("T-004"), after: ["T-001", "T-002"], waits_for: ["T-001"], waits_for_review: ["T-002"] };
    await show("todo", { ...PROJECT, backlog: [...PROJECT.backlog!.slice(0, 3), waiting] });
    expect(host.textContent).toContain("Waits for T-001 (not done yet), T-002 (waits for your review)");
    await act(async () => labelled("Choose what T-004 waits for")?.click());
    const pick = labelled("Add a task that T-004 waits for") as HTMLSelectElement;
    expect([...pick.options].map((o) => o.value)).toEqual(["", "T-003"]);
    await act(async () => {
      pick.value = "T-003";
      pick.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(update).toHaveBeenLastCalledWith("demo", "T-004", { base_hash: "h1", after: ["T-001", "T-002", "T-003"] });
    await vi.waitFor(() => expect((labelled("Do not wait for T-001") as HTMLButtonElement).disabled).toBe(false));
    await act(async () => labelled("Do not wait for T-001")?.click());
    expect(update).toHaveBeenLastCalledWith("demo", "T-004", { base_hash: "h1", after: ["T-002"] });
    await act(async () => labelled("Choose what T-001 waits for")?.click());
    const other = labelled("Add a task that T-001 waits for") as HTMLSelectElement;
    expect([...other.options].map((o) => o.value)).not.toContain("T-004"); // that would be a circle
  });

  describe("several proposals at once", () => {
    const three = { ...PROJECT, backlog: [...PROJECT.backlog!, task("T-005", false, ["proposed"]), task("T-006", false, ["proposed"])] };
    const button = (text: string) => [...host.querySelectorAll("button")].find((b) => b.textContent === text)!;
    const click = (el: HTMLElement | null | undefined) => act(async () => el?.click());
    const all = () => host.querySelector<HTMLInputElement>('[aria-label="Selected proposals"] input')!;
    const status = () => host.querySelector('[role="status"]')?.textContent;

    it("accepts the ticked ones in one request, in the file's order", async () => {
      const decide = vi.spyOn(api, "decideProposals").mockResolvedValue({ hash: "h2" });
      await show("proposals", three);
      expect(button("Accept selected").disabled).toBe(true);
      expect(button("Delete selected").disabled).toBe(true);
      await click(labelled("Select T-006"));
      await click(labelled("Select T-003"));
      expect(all().indeterminate).toBe(true);
      expect(host.textContent).toContain("2 of 3 selected");
      await click(button("Accept selected"));
      expect(decide).toHaveBeenCalledExactlyOnceWith("demo", { ids: ["T-003", "T-006"], action: "accept", base_hash: "h1" });
      await vi.waitFor(() => expect(status()).toBe("2 proposals are now under To do."));
      expect(button("Accept selected").disabled).toBe(true);
    });

    it("deletes all of them only after you confirm", async () => {
      const decide = vi.spyOn(api, "decideProposals").mockResolvedValue({ hash: "h2" });
      const ask = vi.fn().mockReturnValueOnce(false).mockReturnValue(true);
      vi.stubGlobal("confirm", ask);
      await show("proposals", three);
      await click(all());
      await click(button("Delete selected"));
      expect(ask.mock.calls[0]![0]).toContain("T-005 Title T-005");
      expect(decide).not.toHaveBeenCalled();
      await click(button("Delete selected"));
      expect(decide).toHaveBeenCalledExactlyOnceWith("demo", {
        ids: ["T-003", "T-005", "T-006"],
        action: "delete",
        base_hash: "h1",
      });
      await vi.waitFor(() => expect(status()).toBe("3 proposals are deleted."));
    });

    it("keeps the selection when saving fails, without proposals that are gone", async () => {
      vi.spyOn(api, "decideProposals").mockRejectedValue(new ApiError(409, "changed"));
      await show("proposals", three);
      await click(all());
      await click(button("Accept selected"));
      await vi.waitFor(() => expect(host.querySelector('[role="alert"]')?.textContent).toContain("changed on disk"));
      await show("proposals", { ...three, backlog: three.backlog.filter((t) => t.id !== "T-005") });
      expect(host.textContent).toContain("2 of 2 selected");
      await show("todo", three);
      await show("proposals", three);
      expect(host.textContent).not.toContain("of 3 selected");
      expect(all().checked).toBe(false);
    });

    it("can still mark a proposal done", async () => {
      const update = vi.spyOn(api, "updateTask").mockResolvedValue({ hash: "h2" });
      await show("proposals", three);
      await click(labelled("Mark T-005 done"));
      expect(update).toHaveBeenCalledWith("demo", "T-005", { base_hash: "h1", done: true });
    });
  });
});
