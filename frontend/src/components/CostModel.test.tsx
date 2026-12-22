import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type CostModel } from "../api/client";
import { CostModelCard } from "./CostModel";

const coefficient = (family: string, source: string) => ({
  family,
  pct_per_weighted_token: 1e-5,
  source,
  n_windows: source === "fit" ? 50 : 0,
});

const MODEL: CostModel = {
  r2_threshold: 0.7,
  min_windows: 6,
  refit_every_hours: 24,
  last_fit_at: "2026-12-21T08:00:00Z",
  next_fit_at: "2026-12-22T08:00:00Z",
  fits: [
    {
      bucket: "five_hour",
      fitted_at: "2026-12-21T08:00:00Z",
      r2: 0.94,
      n_windows: 40,
      dropped_windows: 0,
      low_confidence: false,
      reasons: [],
      weights: { input: 1 },
      coefficients: [coefficient("opus", "fit"), coefficient("haiku", "prior")],
    },
    {
      bucket: "seven_day",
      fitted_at: "2026-12-21T08:00:00Z",
      r2: 0.55,
      n_windows: 50,
      dropped_windows: 10,
      low_confidence: true,
      reasons: ["dropped 10 windows that rose more than their tokens explain", "R² 0.550 < 0.7"],
      weights: { input: 1 },
      coefficients: [coefficient("opus", "fit")],
    },
  ],
};

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <CostModelCard />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("CostModelCard", () => {
  it("shows R², the windows left out and the reasons per bucket", async () => {
    vi.spyOn(api, "costModel").mockResolvedValue(MODEL);
    renderCard();

    expect(await screen.findByText("R² 0.94 (needs ≥ 0.70): token counts explain the rises well.")).toBeTruthy();
    expect(screen.getByText("Fitted on 40 windows.")).toBeTruthy();
    expect(screen.getByText("Nothing flagged.")).toBeTruthy();
    expect(screen.getByText("Trusted")).toBeTruthy();

    expect(screen.getByText("R² 0.55 is below 0.70: token counts explain the rises poorly.")).toBeTruthy();
    expect(screen.getByText("Fitted on 50 windows; 10 of 60 left out for usage the logs cannot see.")).toBeTruthy();
    expect(screen.getByText("Low confidence")).toBeTruthy();
    const reasons = screen.getByRole("list", { name: "Reasons for the Weekly · all models fit" });
    expect(reasons.textContent).toContain("Dropped 10 windows that rose more than their tokens explain.");
    expect(reasons.textContent).toContain("R² 0.550 < 0.7.");
  });

  it("explains an empty model", async () => {
    vi.spyOn(api, "costModel").mockResolvedValue({ ...MODEL, fits: [], last_fit_at: null, next_fit_at: null });
    renderCard();
    expect(await screen.findByText(/No fit yet/)).toBeTruthy();
  });
});
