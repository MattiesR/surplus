import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type Utilisation } from "../api/client";
import { UtilisationHistory, UtilisationTooltip } from "./UtilisationHistory";

const DATA: Utilisation = {
  average_used_pct: 55,
  weeks: [
    {
      start: "2026-11-06T09:00:00Z",
      end: "2026-11-13T09:00:00Z",
      current: false,
      used_pct: 40,
      last_reading_at: "2026-11-12T09:00:00Z",
      may_be_higher: true,
      split: null,
    },
    {
      start: "2026-11-20T09:00:00Z",
      end: "2026-11-27T09:00:00Z",
      current: false,
      used_pct: 70,
      last_reading_at: "2026-11-27T08:50:00Z",
      may_be_higher: false,
      split: { manual: 20, agent: 45, invisible: 5 },
    },
  ],
};

function show(data: Promise<Utilisation>) {
  vi.spyOn(api, "utilisation").mockReturnValue(data);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <UtilisationHistory weeks={8} />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("UtilisationHistory", () => {
  it("sums up the weeks and names who used them", async () => {
    show(Promise.resolve(DATA));
    expect(await screen.findByText(/The 2 finished weeks ended at 55% on average\./)).toBeTruthy();
    expect(screen.getByText(/the week may have ended higher/)).toBeTruthy();
    const legend = within(screen.getByRole("list", { name: "Who used it" })).getAllByRole("listitem");
    expect(legend.map((l) => l.textContent)).toEqual([
      "You · Claude Code",
      "You · chat & other apps",
      "Surplus agents",
      "Not measured by whom",
    ]);
  });

  it("has a table, newest week first, that shows missing weeks and unknown splits", async () => {
    show(Promise.resolve(DATA));
    fireEvent.click(await screen.findByRole("button", { name: "Table" }));
    const rows = within(screen.getByRole("table", { name: "Weekly limit used per week" })).getAllByRole("row");
    const cells = rows.slice(1).map((r) => within(r).getAllByRole("cell").map((c) => c.textContent));
    expect(cells).toEqual([
      ["70%", "20.0%", "5.0%", "45.0%"],
      ["no readings", "—", "—", "—"],
      ["≥ 40%", "—", "—", "—"],
    ]);
  });

  it("says when there is no reading", async () => {
    show(Promise.resolve({ weeks: [], average_used_pct: null }));
    expect(await screen.findByText(/No reading of the weekly limit/)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows an error", async () => {
    show(Promise.reject(new Error("offline")));
    expect((await screen.findByRole("alert")).textContent).toContain("offline");
  });
});

describe("UtilisationTooltip", () => {
  const entry = { start: "2026-11-20T09:00:00Z", end: "2026-11-27T09:00:00Z", manual: 20, invisible: 5, agent: 45, unknown: 0 };

  it("gives the week's figures", () => {
    render(<UtilisationTooltip active payload={[{ payload: { ...entry, week: DATA.weeks[1]! } }]} />);
    expect(screen.getByText("45.0%")).toBeTruthy();
    expect(screen.getByText("70%")).toBeTruthy();
  });

  it("does not show an unmeasured split as zeros", () => {
    render(<UtilisationTooltip active payload={[{ payload: { ...entry, week: DATA.weeks[0]! } }]} />);
    expect(screen.queryByText("Surplus agents")).toBeNull();
    expect(screen.getByText("Who used it was not measured.")).toBeTruthy();
  });
});
