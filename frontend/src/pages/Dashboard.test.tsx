import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type Control, type Status } from "../api/client";
import type { PlanState as Plan } from "../lib/plan";
import { Dashboard } from "./Dashboard";

const control = (waiting: Control["waiting"], kept_going: Control["kept_going"]) =>
  ({ breaker_paused: [], max_parallel_runs: 4, waiting, kept_going }) as unknown as Control;

function show(waiting: Control["waiting"], keptGoing: Control["kept_going"] = []) {
  vi.stubGlobal("fetch", () => new Promise(() => {})); // the other cards keep loading
  vi.spyOn(api, "inbox").mockResolvedValue([]);
  vi.spyOn(api, "review").mockResolvedValue({ projects: [], runs: [], auto_merged: [], ideas: [] });
  vi.spyOn(api, "control").mockResolvedValue(control(waiting, keptGoing));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Dashboard />
    </QueryClientProvider>,
  );
}

/** jsdom does not open <details> on a click. */
function openPlan() {
  const fold = screen.getByText(/^The plan/).closest("details")!;
  fold.open = true;
  fireEvent(fold, new Event("toggle"));
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
});

describe("Needs you", () => {
  it("shows the control API's counts and follows the link", async () => {
    show({ review: 0, answer: 0, proposed: 3, review_runs: [], proposed_projects: ["demo"] });
    fireEvent.click(await screen.findByRole("link", { name: "Decide" }));
    expect(location.pathname).toBe("/projects/demo/backlog/proposals");
    expect(screen.getByText(/Agents are idle: they wait on you/)).toBeTruthy();
  });

  it("stays away when the agents do not wait on you", async () => {
    show(null);
    await screen.findByTestId("control-headline");
    expect(screen.queryByText(/they wait on you/)).toBeNull();
    expect(await screen.findByText("Nothing right now.")).toBeTruthy();
  });
});

describe("Restart and build notes", () => {
  it("show what the status API says about the running code and the built pages", async () => {
    const status = { buckets: [], sources: [], resets_fresh: true, week_split: null, restart: { service: true, active_runs: 0 }, rebuild: { install: false } };
    vi.spyOn(api, "status").mockResolvedValue(status as unknown as Status);
    show(null);
    expect(await screen.findByRole("region", { name: /Restart Surplus/ })).toBeTruthy();
    expect(screen.getByRole("region", { name: /Build the dashboard/ })).toBeTruthy();
  });
});

describe("Runs that kept going while you worked", () => {
  it("lists them with their state and a link to the run", async () => {
    const at = "2026-12-25T10:00:00Z";
    show(null, [
      { id: 9, name: "r9", task_id: "T-002", task_title: "Add x", state: "running", resolution: null, kept_going_at: at },
      { id: 7, name: "r7", task_id: "T-001", task_title: "Fix y", state: "done", resolution: "merged", kept_going_at: at },
    ]);
    await screen.findByTestId("control-headline");
    openPlan();
    const list = await screen.findByRole("list", { name: /Kept going while you worked/ });
    expect([...list.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
      "r9 T-002 Add x ◐running",
      "r7 T-001 Fix y ●merged",
    ]);
    fireEvent.click(screen.getByRole("link", { name: "r7" }));
    expect(location.pathname).toBe("/runs/7");
  });

  it("shows nothing when there are none", async () => {
    show(null);
    await screen.findByTestId("control-headline");
    openPlan();
    expect(screen.queryByText(/Kept going while you worked/)).toBeNull();
  });
});

describe("The large number", () => {
  const bucket = { bucket: "seven_day", used_pct: 32, next_reset_at: "2026-12-30T19:00:00Z", source: "probe", age_seconds: 5 };
  const status = { buckets: [bucket], sources: [], resets_fresh: true, week_split: { manual: 7, invisible: 3, agent: 22 }, restart: null };
  const weekly = { free: 68, manual_future: 19, reserve: 11, surplus: 38, planned: 38, reasons: [] };

  it("is what is free for agents, and the parts add up to the whole week", async () => {
    vi.spyOn(api, "status").mockResolvedValue(status as unknown as Status);
    vi.spyOn(api, "plan").mockResolvedValue({ available: true, unavailable: null, weekly, windows: [] } as unknown as Plan);
    show(null);
    const week = await screen.findByRole("region", { name: "This week" });
    await waitFor(() => expect(week.textContent).toContain("38%of this week is still free for your agents."));
    const parts = [...week.querySelectorAll("b")].map((b) => Number.parseInt(b.textContent!, 10));
    expect(parts).toEqual([7, 3, 22, 19, 38, 11]);
  });

  it("is what is used while there is no plan", async () => {
    vi.spyOn(api, "status").mockResolvedValue(status as unknown as Status);
    vi.spyOn(api, "plan").mockResolvedValue({ available: false, unavailable: "no fit", weekly: null, windows: [] } as unknown as Plan);
    show(null);
    await waitFor(() => expect(screen.getByRole("region", { name: "This week" }).textContent).toContain("No plan yet: no fit."));
    expect(screen.getByRole("region", { name: "This week" }).textContent).toContain("32%of this week is used.");
  });
});
