import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, type RunDetail } from "../api/client";
import { RunDetailPage } from "./RunDetail";

async function show(run: Partial<RunDetail>) {
  vi.spyOn(api, "run").mockResolvedValue({
    id: 7, name: "r7", project_id: "demo", state: "awaiting_feedback", resolution: null, trigger: "auto", mode: "work",
    max_turns: 10, commits: 0, kept_going_at: null, ...run,
  } as RunDetail);
  vi.spyOn(api, "runLog").mockResolvedValue([]);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RunDetailPage id={7} />
    </QueryClientProvider>,
  );
  await screen.findByRole("heading", { name: /Run r7/ });
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const at = new Date(Date.now() - 5 * 60_000).toISOString();

it("says that an ended run kept going while you worked", async () => {
  await show({ kept_going_at: at });
  expect(screen.getByText(/Kept going while you worked/).textContent).toContain("first seen active 5 min ago");
});

it("does not claim that you still work while the agent does", async () => {
  await show({ state: "running", kept_going_at: at });
  expect(screen.getByText(/Kept going while you worked/)).toBeTruthy();
  expect(screen.queryByText(/Keeps going/)).toBeNull();
});

it("says nothing about a run you did not work next to", async () => {
  await show({});
  expect(screen.queryByText(/going while you work/i)).toBeNull();
});

it("shows the files of the report and of its questions", async () => {
  const media = [{ file: "a.png", caption: "The result", option: null }];
  const questions = [{ id: "Q1", text: "Which?", options: ["A top"], recommended: null, media: [{ file: "b.png", caption: "A menu", option: "A top" }] }];
  await show({ report: { summary: "Done.", done: [], not_done: [], tests: "pass", next_suggestions: [], media, questions } });
  expect(screen.getByAltText("The result").getAttribute("src")).toBe("/api/runs/7/media/a.png");
  expect(screen.getByAltText("A top: A menu").getAttribute("src")).toBe("/api/runs/7/media/b.png");
});
