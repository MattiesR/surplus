import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type Backtest } from "../api/client";
import { ForecastBacktestCard } from "./ForecastBacktest";

const score = (model: string, sum: number, points: number) => ({
  model,
  description: model,
  p50_loss: sum / 2,
  p90_loss: sum / 2,
  score: sum,
  points,
  fits: 0,
});

const bucket = (name: string, scores: ReturnType<typeof score>[]) => ({
  bucket: name,
  computed_at: "2026-12-23T00:00:00Z",
  period_start: "2026-11-25T00:00:00Z",
  weeks: 4,
  v2_better: true,
  scores,
});

const BASE = [score("v1", 1, 9000), score("v2", 0.8, 9000), score("v1_stored", 1.1, 2600)];

const DATA: Backtest = {
  // v2 was live for the 5-hour window only.
  reports: [bucket("five_hour", [...BASE, score("v2_stored", 0.9, 40)]), bucket("seven_day", BASE)],
  live_model: "v2",
  min_points: 500,
  refresh_hours: 24,
  next_run_at: null,
  running: false,
  run_now_at: null,
  cooldown_minutes: 5,
  calendar: { configured: false, usable: false, read_at: null, error: null },
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("ForecastBacktestCard", () => {
  it("shows v2's stored forecasts, with a note, only for the limit that has them", async () => {
    vi.spyOn(api, "backtest").mockResolvedValue(DATA);
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ForecastBacktestCard />
      </QueryClientProvider>,
    );
    const [fiveHour, weekly] = await screen.findAllByRole("table");
    const row = within(fiveHour!).getByText("v2 as stored").closest("tr")!;
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual([
      "v2 as stored",
      "0.450",
      "0.450",
      "0.900",
      "40",
    ]);
    expect(within(weekly!).queryByText("v2 as stored")).toBeNull();
    expect(screen.getAllByText(/while it was live/)).toHaveLength(1);
  });
});
