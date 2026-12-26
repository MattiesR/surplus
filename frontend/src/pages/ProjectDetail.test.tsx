import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type ProjectDetail } from "../api/client";
import { ProjectDetailPage } from "./ProjectDetail";

vi.hoisted(() => {
  // jsdom has no media queries, and the editor asks for one when it is imported.
  window.matchMedia = (query: string) =>
    ({ matches: false, media: query, addEventListener: () => {}, removeEventListener: () => {} }) as unknown as MediaQueryList;
});

const PROJECT: ProjectDetail = {
  id: "demo",
  path: "/projects/demo",
  name: "Demo",
  status: "active",
  priority: 2,
  model: "sonnet",
  max_share_of_surplus: 0.5,
  test_command: null,
  feedback_format: "automatic",
  check_runs: false,
  auto_merge: false,
  checked_runs: 3,
  auto_merge_after: 20,
  next_task: null,
  held_by: [],
  description_md: "",
  goals: [],
  backlog: [],
  decisions: [],
  runs: [],
  docs: { project: { content: "", hash: "h1" } },
  errors: [],
};

async function showSettings(project: ProjectDetail) {
  vi.spyOn(api, "project").mockResolvedValue(project);
  const save = vi.spyOn(api, "updateSettings").mockResolvedValue({ hash: "h2" });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ProjectDetailPage id="demo" tab="settings" />
    </QueryClientProvider>,
  );
  return { save, format: await screen.findByLabelText<HTMLSelectElement>("Feedback format") };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("project settings", () => {
  it("saves the feedback format", async () => {
    const { save, format } = await showSettings(PROJECT);
    expect(format.value).toBe("automatic");
    fireEvent.change(format, { target: { value: "text_only" } });
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0]).toEqual(["demo", expect.objectContaining({ base_hash: "h1", feedback_format: "text_only" })]);
  });

  it("says what merging by itself still needs", async () => {
    const { save } = await showSettings(PROJECT);
    expect(document.body.textContent).toContain("It starts after 20 checked runs; there are 3 now.");
    expect(document.body.textContent).not.toContain("Nothing is merged yet");
    fireEvent.click(screen.getByRole("checkbox", { name: "Merge safe work without asking me" }));
    expect(document.body.textContent).toContain("this also needs the second agent and a test command");
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0]![1]).toMatchObject({ auto_merge: true, check_runs: false });
  });

  it("asks for a second agent only when you tick it", async () => {
    const { save } = await showSettings(PROJECT);
    fireEvent.click(screen.getByRole("checkbox", { name: "Check finished work with a second agent" }));
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0]![1]).toMatchObject({ check_runs: true });
  });

  it("shows the format the project has", async () => {
    const { format } = await showSettings({ ...PROJECT, feedback_format: "text_only" });
    expect(format.selectedOptions[0]?.textContent).toBe("text only");
  });

  it("explains the format without saying that files cannot be shown", async () => {
    const { format } = await showSettings(PROJECT);
    const hint = document.getElementById(format.getAttribute("aria-describedby") ?? "");
    expect(hint?.textContent).toContain("mockup, animation, video or presentation");
    expect(hint?.textContent).not.toMatch(/until|always ask in text/i);
  });
});
