import { describe, expect, it } from "vitest";
import type { WeekUse } from "../api/client";
import { averageText, historyWeeks, usedText, weekSpan } from "./utilisation";

const week = (start: string, end: string, more: Partial<WeekUse> = {}): WeekUse => ({
  start,
  end,
  current: false,
  used_pct: 60,
  last_reading_at: end,
  may_be_higher: false,
  split: { manual: 20, agent: 30, invisible: 10 },
  ...more,
});
const A = week("2026-11-06T09:00:00Z", "2026-11-13T09:00:00Z");

describe("historyWeeks", () => {
  it("keeps the split, or marks the whole week as unknown", () => {
    const b = week("2026-11-13T09:00:00Z", "2026-11-20T09:00:00Z", { split: null });
    const [first, second] = historyWeeks([A, b]);
    expect(first).toMatchObject({ manual: 20, agent: 30, invisible: 10, unknown: 0 });
    expect(second).toMatchObject({ manual: 0, agent: 0, invisible: 0, unknown: 60 });
  });

  it("leaves a place for each missing week, also when the reset jitters", () => {
    const c = week("2026-11-27T08:59:59Z", "2026-12-04T09:00:00Z");
    const weeks = historyWeeks([A, c]);
    expect(weeks.map((w) => w.week === null)).toEqual([false, true, true, false]);
    expect(weeks[1]!.start).toBe(A.end);
  });

  it("does not invent a week when the next one only started later or earlier", () => {
    const later = week("2026-11-15T12:00:00Z", "2026-11-22T12:00:00Z");
    const earlier = week("2026-11-12T12:00:00Z", "2026-11-19T12:00:00Z");
    expect(historyWeeks([A, later])).toHaveLength(2);
    expect(historyWeeks([A, earlier])).toHaveLength(2);
    expect(historyWeeks([])).toEqual([]);
  });
});

describe("texts", () => {
  it("says what is known about a week", () => {
    expect(usedText(A)).toBe("60%");
    expect(usedText({ ...A, may_be_higher: true })).toBe("≥ 60%");
    expect(usedText(null)).toBe("no readings");
    expect(weekSpan({ ...A, week: A }, "en-US")).toBe("Nov 6 – Nov 13");
    expect(weekSpan({ ...A, week: { ...A, current: true } }, "en-US")).toBe("Nov 6 – Nov 13 (so far)");
  });

  it("averages finished weeks only", () => {
    const now = { ...A, current: true };
    expect(averageText([now], null)).toBe("No week has finished yet.");
    expect(averageText([A, now], 60)).toBe("The finished week ended at 60%.");
    expect(averageText([A, A, now], 71.4)).toBe("The 2 finished weeks ended at 71% on average.");
  });
});
