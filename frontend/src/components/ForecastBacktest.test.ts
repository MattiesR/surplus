import { describe, expect, it } from "vitest";
import type { BucketBacktest } from "../api/client";
import { loss, verdict } from "./ForecastBacktest";

function report(v1: number, v2: number, points: number, v2Better: boolean): BucketBacktest {
  const score = (model: string, sum: number) => ({
    model,
    description: model,
    p50_loss: sum / 2,
    p90_loss: sum / 2,
    score: sum,
    points,
    fits: 1,
  });
  return {
    bucket: "five_hour",
    computed_at: "2026-12-01T00:00:00Z",
    period_start: "2026-11-03T00:00:00Z",
    weeks: 4,
    v2_better: v2Better,
    scores: [score("v1", v1), score("v2", v2)],
  };
}

describe("loss", () => {
  it("shows a dash without data", () => {
    expect(loss(null)).toBe("–");
    expect(loss(undefined)).toBe("–");
  });
  it("rounds to three decimals, small values in exponent form", () => {
    expect(loss(0.12345)).toBe("0.123");
    expect(loss(0.0012)).toBe("1.2e-3");
  });
});

describe("verdict", () => {
  it("waits for enough points", () => {
    expect(verdict(report(1, 0.5, 10, false), 500)).toContain("10 of 500 points");
  });
  it("names the winner but keeps v1 live", () => {
    const text = verdict(report(1, 0.8, 600, true), 500);
    expect(text).toContain("v2 beats v1 by 20%");
    expect(text).toContain("still uses v1");
  });
  it("keeps v1 when v2 is worse", () => {
    expect(verdict(report(1, 1.25, 600, false), 500)).toContain("v2 +25% loss");
  });
});
