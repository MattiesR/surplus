import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type Control, type Status } from "../api/client";
import { Dashboard } from "./Dashboard";

const control = (waiting: Control["waiting"], kept_going: Control["kept_going"]) =>
  ({ breaker_paused: [], max_parallel_runs: 4, waiting, kept_going }) as unknown as Control;

function show(waiting: Control["waiting"], keptGoing: Control["kept_going"] = []) {
  vi.stubGlobal("fetch", () => new Promise(() => {})); // the other cards keep loading
  vi.spyOn(api, "control").mockResolvedValue(control(waiting, keptGoing));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Dashboard />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
});

describe("Dashboard banner", () => {
  it("shows the control API's counts and follows the link", async () => {
    show({ review: 0, answer: 0, proposed: 3, review_runs: [], proposed_projects: ["demo"] });
    fireEvent.click(await screen.findByRole("link", { name: "Decide: 3 proposed tasks" }));
    expect(location.pathname).toBe("/projects/demo/backlog/proposals");
  });

  it("stays away when the agents do not wait on you", async () => {
    show(null);
    await screen.findByTestId("control-headline");
    expect(screen.queryByRole("region", { name: /they wait on you/ })).toBeNull();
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
    expect(screen.queryByText(/Kept going while you worked/)).toBeNull();
  });
});
