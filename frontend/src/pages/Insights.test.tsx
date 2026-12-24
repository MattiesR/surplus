import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type AgentWork, type Insights } from "../api/client";
import { InsightsPage, WeekTooltip } from "./Insights";

const NONE: AgentWork = {
  runs: 0,
  merged: 0,
  discarded: 0,
  open: 0,
  helper: 0,
  failed: 0,
  spent_pct: 0,
  unmeasured: 0,
  merged_share: null,
  spent_per_merged: null,
};
const DEMO: AgentWork = { ...NONE, runs: 4, merged: 2, discarded: 1, open: 1, spent_pct: 30, merged_share: 2 / 3, spent_per_merged: 15 };
const OLD: AgentWork = { ...NONE, runs: 1, failed: 1, unmeasured: 1 };
const DATA: Insights = {
  weeks: ["2026-12-14", "2026-12-21"],
  total: { ...DEMO, runs: 5, failed: 1, unmeasured: 1 },
  by_week: [OLD, DEMO],
  projects: [
    { project_id: "demo", name: "Demo", total: DEMO, weeks: [NONE, DEMO] },
    { project_id: "old", name: null, total: OLD, weeks: [OLD, NONE] },
  ],
};

function show(data: Insights) {
  const insights = vi.spyOn(api, "insights").mockResolvedValue(data);
  vi.spyOn(api, "utilisation").mockResolvedValue({ weeks: [], average_used_pct: null });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <InsightsPage />
    </QueryClientProvider>,
  );
  return insights;
}

const cells = (row: HTMLElement) => within(row).getAllByRole("cell").map((c) => c.textContent);

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("InsightsPage", () => {
  it("sums up all projects and each project", async () => {
    show(DATA);
    const tiles = await screen.findByLabelText("All projects");
    expect(tiles.textContent).toContain("Runs51 open · 1 failed or stopped");
    expect(tiles.textContent).toContain("Merged67%2 merged · 1 discarded (33%)");
    expect(tiles.textContent).toContain("Spent per merged run15.0 pp");
    expect(
      screen.getByText("4 runs · 30.0 pp · 2 (67%) merged · 1 (33%) discarded · 15.0 pp per merged run"),
    ).toBeTruthy();
    expect(screen.getByRole("link", { name: "Demo" }).getAttribute("href")).toBe("/projects/demo/runs");
    expect(screen.queryByRole("link", { name: /old/ })).toBeNull(); // no longer in Surplus
    expect(screen.getByText(/The spend of 1 run is unknown/)).toBeTruthy();
  });

  it("draws one bar per week with spend, on an axis the projects share", async () => {
    // jsdom has no layout: give the chart containers a size.
    const box = { width: 400, height: 144, top: 0, left: 0, right: 400, bottom: 144, x: 0, y: 0, toJSON: () => ({}) };
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(box);
    vi.stubGlobal("ResizeObserver", class {
      constructor(private cb: (entries: { contentRect: typeof box }[]) => void) {}
      observe() {
        this.cb([{ contentRect: box }]);
      }
      unobserve() {}
      disconnect() {}
    });
    const other = { ...OLD, failed: 0, merged: 1, unmeasured: 0, spent_pct: 10, merged_share: 1, spent_per_merged: 10 };
    show({ ...DATA, projects: [DATA.projects[0]!, { project_id: "b", name: "B", total: other, weeks: [other, NONE] }] });
    await screen.findByRole("link", { name: "Demo" });
    const bars = await vi.waitFor(() => {
      const found = [...document.querySelectorAll(".recharts-bar-rectangle path")];
      expect(found).toHaveLength(2);
      return found;
    });
    const [demo, b] = bars.map((bar) => Number(bar.getAttribute("height")));
    expect(demo! / b!).toBeCloseTo(3); // 30 pp against 10 pp
    expect(Number(bars[0]!.getAttribute("width"))).toBeLessThanOrEqual(24);
  });

  it("has a table view with a row per week and project", async () => {
    show(DATA);
    fireEvent.click(await screen.findByRole("button", { name: "Table" }));
    const table = screen.getByRole("table", { name: "Agent work per week and project" });
    const demo = within(table).getAllByRole("row", { name: /^Demo/ });
    expect(demo).toHaveLength(2); // the whole period, and its one week with runs
    expect(cells(demo[1]!)).toEqual(["4", "2 (67%)", "1 (33%)", "30.0 pp", "15.0 pp", "1 open"]);
    expect(within(table).getByRole("row", { name: /^Week of .*\(so far\)/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Chart" }));
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("asks for another range", async () => {
    const insights = show(DATA);
    fireEvent.change(await screen.findByLabelText("Show"), { target: { value: "26" } });
    await vi.waitFor(() => expect(insights).toHaveBeenLastCalledWith(26));
  });

  it("says when there were no runs", async () => {
    show({ ...DATA, total: NONE, by_week: [NONE, NONE], projects: [] });
    expect(await screen.findByText("No agent runs in the last 2 weeks.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Table" })).toBeNull();
  });

  it("shows an error", async () => {
    vi.spyOn(api, "insights").mockRejectedValue(new Error("offline"));
    vi.spyOn(api, "utilisation").mockResolvedValue({ weeks: [], average_used_pct: null });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <InsightsPage />
      </QueryClientProvider>,
    );
    expect((await screen.findByRole("alert")).textContent).toContain("offline");
  });
});

describe("WeekTooltip", () => {
  it("gives the week's figures", () => {
    render(<WeekTooltip active payload={[{ payload: { week: "2026-12-21", current: true, spent: 30, work: DEMO } }]} />);
    expect(screen.getByText(/\(so far\)/)).toBeTruthy();
    expect(screen.getByText("2 (67%)")).toBeTruthy();
    expect(screen.getByText("15.0 pp")).toBeTruthy();
  });
});
