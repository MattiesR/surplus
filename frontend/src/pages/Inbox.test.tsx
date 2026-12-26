import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, type InboxQuestion } from "../api/client";
import { InboxPage } from "./Inbox";

const q = (id: string, text: string, extra: object = {}) =>
  ({
    project_id: "demo", project_name: "Demo", run_id: 4, question_id: id, task_id: "T-001", task_title: "Menu", text,
    options: ["A Top", "B Side"], recommended: "B", asked_at: "2026-12-26T10:00:00Z", media: [], ...extra,
  }) as unknown as InboxQuestion;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("shows one question at a time, and the next one after an answer", async () => {
  vi.stubGlobal("scrollTo", () => {});
  const [first, second] = [q("Q1", "Where does the menu go?"), q("Q2", "Which colour?")];
  vi.spyOn(api, "inbox").mockResolvedValue([first, second]);
  const answer = vi.spyOn(api, "answer").mockResolvedValue([first]);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <InboxPage />
    </QueryClientProvider>,
  );
  await screen.findByRole("group", { name: "Options for Q1" });
  expect(screen.queryByRole("group", { name: "Options for Q2" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show: Which colour?" }));
  fireEvent.click(screen.getByRole("button", { name: /B Side.*recommends/ }));
  await waitFor(() => expect(answer.mock.calls[0]![0]).toMatchObject({ question_id: "Q2", answer: "B Side" }));
  await screen.findByRole("group", { name: "Options for Q1" });
  expect(screen.queryByText("After this")).toBeNull();
});
