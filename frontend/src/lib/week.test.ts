import { describe, expect, it } from "vitest";
import type { Run, SeriesPoint } from "../api/client";
import type { PlanState, PlanWindow } from "./plan";
import { midnights, planDays, weekBins, weekLanes, weekShares } from "./week";

const H = 3_600_000;
const START = new Date("2026-12-23T19:00:00Z").getTime();
const iso = (hours: number) => new Date(START + hours * H).toISOString();
const run = (id: number, project_id: string, from: number, to: number | null) =>
  ({ id, project_id, started_at: iso(from), ended_at: to === null ? null : iso(to) }) as Run;
const win = (from: number, to: number, you: number, agents: number, current = false): PlanWindow => ({
  start: iso(from), end: iso(to), current, manual_p90: you, capacity: 60, allocation: agents, reason: "r", open_share: 1,
});

describe("weekShares", () => {
  const split = { manual: 60, invisible: 10, agent: 20 };
  const plan = (surplus: number, manual_future: number) =>
    ({ available: true, weekly: { free: 10, manual_future, reserve: 5, surplus, planned: 0, reasons: [] } }) as unknown as PlanState;
  it("always adds up to 100, also when you are expected to need more than is left", () => {
    for (const p of [undefined, plan(0, 40), plan(-5, 3), plan(50, 0), plan(4, 3)])
      expect(weekShares(split, p).reduce((sum, s) => sum + s.value, 0)).toBeCloseTo(100);
    expect(weekShares(split, plan(0, 40)).find((s) => s.key === "kept")?.value).toBe(10);
  });
  it("does not go below zero when the week is used up", () => {
    expect(weekShares({ manual: 90, invisible: 10, agent: 5 }, plan(0, 5)).every((s) => s.value >= 0)).toBe(true);
  });
});

describe("weekBins", () => {
  it("lines the past up with the plan's windows and counts every hour once", () => {
    const points = Array.from({ length: 13 }, (_, h): SeriesPoint => ({ start: iso(h), manual: 1, invisible: 0.5, agent: 2 }));
    // It is 12.5 hours into the week; the current window runs from 10 to 15.
    const bins = weekBins(points, [win(12.5, 15, 10, 20, true), win(15, 20, 30, 40)], 0.1, START, START + 12.5 * H);
    const past = bins.filter((b) => !b.planned);
    expect(past.map((b) => (b.start - START) / H)).toEqual([0, 5, 10]);
    expect(past.map((b) => b.agents)).toEqual([10, 10, 6]);
    expect(past.reduce((s, b) => s + b.you, 0)).toBeCloseTo(13 * 1.5);
    expect(past.at(-1)!.end).toBe(START + 12.5 * H);
    expect(bins.filter((b) => b.planned).map((b) => [b.you, b.agents])).toEqual([[1, 2], [3, 4]]);
  });
});

describe("weekLanes", () => {
  it("puts runs at the same time below each other, and leaves out earlier weeks", () => {
    const lanes = weekLanes([run(4, "a", 6, null), run(3, "a", 2, 4), run(2, "a", 1, 3), run(1, "b", -9, -8), run(5, "b", -1, 1)], START, START + 8 * H);
    expect(lanes.map((l) => [l.projectId, l.rows])).toEqual([["a", 2], ["b", 1]]);
    expect(lanes[0]!.runs.map((r) => [r.run.id, r.row])).toEqual([[2, 0], [3, 1], [4, 0]]);
    expect(lanes[0]!.runs[2]!.end).toBe(START + 8 * H); // still working
    expect(lanes[1]!.runs[0]!.start).toBe(START); // started last week
  });
});

describe("days", () => {
  it("finds each local midnight once", () => {
    const found = midnights(START, START + 7 * 24 * H);
    expect(found).toHaveLength(7);
    expect(found.every((t) => new Date(t).getHours() === 0)).toBe(true);
  });
  it("adds up what agents get, but takes the busiest window for you", () => {
    const days = planDays([win(1, 2, 10, 20, true), win(2, 3, 30, 10), win(49, 54, 5, 5)], 0.1, new Date(START + H));
    expect(days).toHaveLength(2);
    expect(days[0]).toMatchObject({ label: "Today", kept: 3, free: 3 });
  });
});
