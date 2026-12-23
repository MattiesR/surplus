import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type Control } from "../api/client";
import { Dashboard } from "./Dashboard";

const control = (waiting: Control["waiting"]) => ({ breaker_paused: [], max_parallel_runs: 4, waiting }) as unknown as Control;

function show(waiting: Control["waiting"]) {
  vi.stubGlobal("fetch", () => new Promise(() => {})); // the other cards keep loading
  vi.spyOn(api, "control").mockResolvedValue(control(waiting));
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
