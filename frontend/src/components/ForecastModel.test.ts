import { describe, expect, it } from "vitest";
import type { ForecastModel } from "../api/client";
import { backtestSummary, modelExplanation } from "./ForecastModel";

const bucket = (eligible: boolean, withBacktest = true): ForecastModel["buckets"][number] => ({
  bucket: "five_hour",
  eligible,
  reasons: [],
  backtest: withBacktest
    ? {
        computed_at: "2026-12-16T09:00:00Z",
        window_start: "2026-11-18T09:00:00Z",
        window_end: "2026-12-16T08:00:00Z",
        points: 640,
        v1_loss: 0.4123,
        v2_loss: 0.3,
      }
    : null,
});

describe("backtestSummary", () => {
  it("says when there is no backtest", () => {
    expect(backtestSummary(bucket(false, false))).toBe("5-hour window: no v2 backtest yet.");
  });
  it("shows both losses and the slot count", () => {
    const text = backtestSummary(bucket(true));
    expect(text).toContain("v2 wins");
    expect(text).toContain("v2 0.300 vs v1 0.412 over 640 slots");
  });
});

describe("modelExplanation", () => {
  const m = (preferred: string, can_promote: boolean): ForecastModel => ({
    preferred,
    can_promote,
    buckets: [],
  });
  it("explains the requirement while v2 cannot be promoted", () => {
    expect(modelExplanation(m("v1", false))).toContain("4-week backtest");
  });
  it("offers the promotion once v2 wins", () => {
    expect(modelExplanation(m("v1", true))).toContain("v2 beats it");
  });
  it("says a promoted v2 falls back on its own", () => {
    expect(modelExplanation(m("v2", true))).toContain("uses v1 again");
  });
});
