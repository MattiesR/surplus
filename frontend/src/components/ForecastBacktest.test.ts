import { describe, expect, it } from "vitest";
import type { Backtest, BucketBacktest } from "../api/client";
import { calendarNote, loss, runNow, storedNote, verdict } from "./ForecastBacktest";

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

describe("storedNote", () => {
  it("explains v2's stored forecasts only when there are some", () => {
    const r = report(1, 0.8, 600, true);
    expect(storedNote(r)).toBeNull();
    const stored = { ...r.scores[1]!, model: "v2_stored", points: 40, fits: 0 };
    const withStored = { ...r, scores: [...r.scores, stored] };
    expect(storedNote(withStored)).toContain("while it was live");
    expect(verdict(withStored, 500)).toBe(verdict(r, 500));
  });
});

const NO_CALENDAR = { configured: false, usable: false, read_at: null, error: null };

const data = (over: Partial<Backtest> = {}): Backtest => ({
  reports: [],
  live_model: "v1",
  min_points: 500,
  refresh_hours: 24,
  next_run_at: null,
  running: false,
  run_now_at: null,
  cooldown_minutes: 5,
  calendar: NO_CALENDAR,
  ...over,
});

describe("the calendar", () => {
  const plain = report(1, 0.8, 600, true);
  const scored = (sum: number): BucketBacktest => ({
    ...plain,
    scores: [...plain.scores, { ...plain.scores[1]!, model: "v2_calendar", score: sum }],
  });
  it("is named in the verdict only when it helps", () => {
    expect(verdict(scored(0.6), 500)).toContain("v2 with your calendar beats v1 by 40%");
    expect(verdict(scored(0.9), 500)).toBe(verdict(plain, 500));
  });
  it("says what it does, or why it does nothing", () => {
    const on = { ...NO_CALENDAR, configured: true };
    const read = { ...on, usable: true };
    expect(calendarNote(data())).toBeNull();
    expect(calendarNote(data({ calendar: on }))).toContain("not been read yet");
    expect(calendarNote(data({ calendar: { ...on, error: "HTTP 404" } }))).toBe("Your calendar is not used: HTTP 404.");
    expect(calendarNote(data({ calendar: { ...read, error: "HTTP 500" } }))).toContain("uses what it read before");
    expect(calendarNote(data({ calendar: read, reports: [plain] }))).toContain("next backtest");
    expect(calendarNote(data({ calendar: read, reports: [scored(0.6)] }))).toContain("only where its sum is lower");
  });
});

describe("runNow", () => {
  const now = new Date("2026-12-21T12:00:00Z");
  it("allows a run when nothing runs and the cooldown is over", () => {
    expect(runNow(data(), false, now)).toMatchObject({ enabled: true });
    expect(runNow(data({ run_now_at: "2026-12-21T11:59:00Z" }), false, now).enabled).toBe(true);
  });
  it("waits while a backtest runs, here or in the background", () => {
    expect(runNow(data(), true, now)).toMatchObject({ enabled: false, hint: expect.stringContaining("Running") });
    expect(runNow(data({ running: true }), false, now).hint).toContain("background");
    expect(runNow(undefined, false, now).enabled).toBe(false);
  });
  it("names the wait during the cooldown", () => {
    expect(runNow(data({ run_now_at: "2026-12-21T12:04:00Z" }), false, now)).toEqual({
      enabled: false,
      hint: "Just ran: again in 4m (at most every 5 min).",
    });
    expect(runNow(data({ run_now_at: "2026-12-21T12:00:30Z" }), false, now).hint).toContain("under a minute");
  });
});
