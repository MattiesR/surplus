import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, type Idea, type ReviewRun, type Run } from "../api/client";
import { ReviewPage, ReviewRunPage } from "./Review";

const run = {
  id: 7, project_id: "demo", project_name: "Demo", task_id: "T-1", task_title: "Look around", ended_at: null, exit_reason: "completed",
  tests: "pass", check: null, commits: 0, base_branch: "main", can_continue: false, rating: null, summary: "Looked around.", done: [], not_done: [],
  media: [], merging: false, fix_run_id: null, merge_waits: null, merge_after: null, note: null,
} as ReviewRun;
const idea = (task_id: string, title: string): Idea => ({ project_id: "demo", task_id, title, size: "S", why: "", run_id: 7 });

async function show(over: Partial<ReviewRun> = {}) {
  vi.spyOn(api, "review").mockResolvedValue({
    projects: [{ id: "demo", name: "Demo" }],
    runs: [{ ...run, ...over }],
    auto_merged: [],
    ideas: [idea("T-2", "Add a door"), idea("T-3", "Paint it")],
  });
  vi.spyOn(api, "inbox").mockResolvedValue([]);
  const calls = {
    merge: vi.spyOn(api, "merge").mockResolvedValue({ state: "done" } as Run),
    improve: vi.spyOn(api, "improve").mockResolvedValue({ accepted: [], added: null }),
    confirm: vi.spyOn(window, "confirm").mockReturnValue(true),
  };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ReviewRunPage id={7} />
    </QueryClientProvider>,
  );
  await screen.findByRole("heading", { name: "Look around" });
  return calls;
}

const button = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });
const pick = (name: string) => fireEvent.click(screen.getByRole("checkbox", { name }));

beforeEach(() => localStorage.clear());
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("shows what the second agent found, in words", async () => {
  await show({
    check: {
      status: "needs_user", summary: "The date is missing.", fixed: ["A crash on an empty list"], problems: ["Which date format?"], spent_pct: 1.25,
      points: [
        { point: "Lists every bird", result: "met", proof: "Opened it with 3 birds." },
        { point: "Shows a date", result: "not_met", proof: "" },
      ],
    },
  });
  const check = screen.getByRole("region", { name: "Check by a second agent" });
  for (const words of ["Needs you", "Met: Lists every bird", "Opened it with 3 birds.", "Not met: Shows a date", "A crash on an empty list", "Which date format?"])
    expect(check.textContent).toContain(words);
});

it("has nothing to do for a run without commits when nothing is selected", async () => {
  await show();
  expect(button("Merge").disabled).toBe(true);
  expect(screen.getByText(/nothing to merge/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Send without merging" })).toBeNull();
});

it("sends the selected task of a run without commits, without a merge or a question", async () => {
  const { merge, improve, confirm } = await show();
  pick("Add a door");
  expect(screen.getByText(/nothing to merge/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Send without merging" })).toBeNull();
  expect(button("Send 1 task").disabled).toBe(false);
  fireEvent.click(button("Send 1 task"));
  await screen.findByText(/1 task given to the agents/);
  expect(improve).toHaveBeenCalledExactlyOnceWith("demo", { accept: ["T-2"], text: "", run_id: 7 });
  expect(merge).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();
  await waitFor(() => expect(button("Merge").disabled).toBe(true)); // sent: nothing is selected any more
});

it("counts typed text as a task for a run without commits", async () => {
  const { improve } = await show();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "  A bigger door " } });
  expect(button("Send 1 task").disabled).toBe(false);
  pick("Add a door");
  pick("Paint it");
  fireEvent.click(button("Send 3 tasks"));
  await waitFor(() => expect(improve).toHaveBeenCalledExactlyOnceWith("demo", { accept: ["T-2", "T-3"], text: "A bigger door", run_id: 7 }));
});

it("still merges a run with commits first, after a question", async () => {
  const { merge, improve, confirm } = await show({ commits: 2 });
  expect(button("Merge").disabled).toBe(false);
  pick("Add a door");
  expect(button("Send without merging")).toBeTruthy();
  fireEvent.click(button("Merge and send 1 task"));
  await waitFor(() => expect(improve).toHaveBeenCalledOnce());
  expect(confirm).toHaveBeenCalledOnce();
  expect(merge).toHaveBeenCalledExactlyOnceWith(7);
  expect(merge.mock.invocationCallOrder[0]).toBeLessThan(improve.mock.invocationCallOrder[0]!);
});

it("says which combined run comes first", async () => {
  await show({ commits: 2, merging: true, merge_after: 7 });
  expect(document.body.textContent).toContain("Waiting until r7 is merged or discarded");
});

it("says why the merge cannot go on", async () => {
  await show({ commits: 2, merging: true, merge_waits: "Surplus is paused until you resume; resume first" });
  expect(document.body.textContent).toContain("Cannot be combined with newer work yet: Surplus is paused");
});

it("still sends without merging a run with commits when you ask for that", async () => {
  const { merge, improve, confirm } = await show({ commits: 2 });
  pick("Add a door");
  fireEvent.click(button("Send without merging"));
  await waitFor(() => expect(improve).toHaveBeenCalledOnce());
  expect(merge).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();
});

it("only sends while Claude is combining the run with newer work", async () => {
  const { merge, improve } = await show({ commits: 2, merging: true });
  expect(button("Merging…").disabled).toBe(true);
  pick("Add a door");
  fireEvent.click(button("Send 1 task"));
  await waitFor(() => expect(improve).toHaveBeenCalledOnce());
  expect(merge).not.toHaveBeenCalled();
});

it("shows the files of the run under its summary", async () => {
  await show({ media: [{ file: "a.png", caption: "The new door", option: null }] });
  expect(screen.getByAltText("The new door").getAttribute("src")).toBe("/api/runs/7/media/a.png");
});

it("undoes what merged by itself, after a question", async () => {
  const merged = { id: 9, project_id: "demo", project_name: "Demo", task_title: "Add a lamp", summary: "It lights up.", ended_at: null };
  vi.spyOn(api, "review").mockResolvedValue({ projects: [{ id: "demo", name: "Demo" }], runs: [], auto_merged: [merged], ideas: [] });
  vi.spyOn(api, "inbox").mockResolvedValue([]);
  const undo = vi.spyOn(api, "runAction").mockResolvedValue({} as Run);
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ReviewPage />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Undo r9" }));
  expect(undo).not.toHaveBeenCalled();
  fireEvent.click(button("Undo r9"));
  await waitFor(() => expect(undo).toHaveBeenCalledExactlyOnceWith(9, "undo"));
  expect(confirm.mock.calls[0]![0]).toContain("goes back to your proposals");
});
