import { describe, expect, it } from "vitest";
import type { CostModelFit } from "../api/client";
import { costTrend, historyPoints, measuredFamilies, r2Floor, trustedSummary } from "./costModelHistory";

function fit(day: number, r2: number | null, opus: number, opts: { low?: boolean; opusPrior?: boolean } = {}): CostModelFit {
  return {
    bucket: "five_hour",
    fitted_at: `2026-12-0${day}T02:00:00Z`,
    r2,
    n_windows: 10 + day,
    dropped_windows: 0,
    low_confidence: opts.low ?? false,
    reasons: opts.low ? ["R² below 0.7"] : [],
    weights: { input: 1 },
    coefficients: [
      { family: "haiku", pct_per_weighted_token: opus / 5, source: "prior", n_windows: 0 },
      { family: "opus", pct_per_weighted_token: opus, source: opts.opusPrior ? "prior" : "fit", n_windows: 9 },
    ],
  };
}

describe("historyPoints", () => {
  it("keeps the order, scales to a million tokens and marks priors", () => {
    const [a, b] = historyPoints([fit(1, 0.9, 1e-5), fit(2, 0.5, 2e-5, { low: true })]);
    expect(a!.t).toBeLessThan(b!.t);
    expect(a!.cost.opus).toBeCloseTo(10);
    expect(a!.prior).toEqual(["haiku"]);
    expect(b).toMatchObject({ lowConfidence: true, windows: 12, reasons: ["R² below 0.7"] });
  });

  it("draws a negative R² on the axis but keeps the real value", () => {
    const [p] = historyPoints([fit(1, -3.2, 1e-5, { low: true })]);
    expect(p).toMatchObject({ r2: -3.2, r2Plot: 0 });
    expect(historyPoints([fit(1, null, 1e-5)])[0]).toMatchObject({ r2: null, r2Plot: null });
  });
});

describe("measuredFamilies", () => {
  it("leaves out families that only ever had the prior", () => {
    expect(measuredFamilies(historyPoints([fit(1, 0.9, 1e-5)]))).toEqual(["opus"]);
    expect(measuredFamilies(historyPoints([fit(1, 0.9, 1e-5, { opusPrior: true })]))).toEqual([]);
  });
});

describe("r2Floor", () => {
  it("never rounds up to the threshold", () => {
    expect(r2Floor(0.6999)).toBe("0.69");
    expect(r2Floor(0.7)).toBe("0.70");
    expect(r2Floor(0.29)).toBe("0.29");
    expect(r2Floor(1)).toBe("1.00");
    expect(r2Floor(null)).toBe("—");
  });
});

describe("trustedSummary", () => {
  it("counts trusted fits", () => {
    expect(trustedSummary(historyPoints([fit(1, 0.5, 1e-5, { low: true }), fit(2, 0.9, 1e-5)]))).toBe("1 of 2 fits trusted");
    expect(trustedSummary(historyPoints([fit(1, 0.9, 1e-5)]))).toBe("1 of 1 fit trusted");
  });
});

describe("costTrend", () => {
  it("compares the first and the latest measured value", () => {
    expect(costTrend(historyPoints([fit(1, 0.9, 1e-5), fit(2, 0.9, 1.15e-5)]), "opus")).toBe("Opus 10 → 11.5 (+15%)");
    expect(costTrend(historyPoints([fit(1, 0.9, 1e-5), fit(2, 0.9, 8e-6)]), "opus")).toBe("Opus 10 → 8 (−20%)");
    expect(costTrend(historyPoints([fit(1, 0.9, 1e-5), fit(2, 0.9, 1e-5)]), "opus")).toBe("Opus 10 → 10 (±0%)");
  });
  it("does not call a change between untrusted fits a trend", () => {
    const low = { low: true };
    const pts = historyPoints([fit(1, 0.4, 5e-5, low), fit(2, 0.9, 1e-5), fit(3, 0.9, 1.1e-5), fit(4, 0.4, 9e-5, low)]);
    expect(costTrend(pts, "opus")).toBe("Opus 10 → 11 (+10%)");
    expect(costTrend(historyPoints([fit(1, 0.4, 5e-5, low), fit(2, 0.4, 1e-5, low)]), "opus")).toBe("Opus 10");
  });
  it("ignores priors and needs two measurements for a trend", () => {
    const pts = historyPoints([fit(1, 0.9, 9e-5, { opusPrior: true }), fit(2, 0.9, 1e-5)]);
    expect(costTrend(pts, "opus")).toBe("Opus 10");
    expect(costTrend(pts, "haiku")).toBe("Haiku —");
  });
});
