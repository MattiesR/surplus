import { describe, expect, it } from "vitest";
import type { AgentWork, Insights } from "../api/client";
import { countWithShare, otherRuns, pp, shares, spendAxisMax, tableGroups, weekLabel } from "./insights";

const work = (over: Partial<AgentWork> = {}): AgentWork => ({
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
  ...over,
});

const report = (spends: number[][]): Insights => ({
  weeks: ["2026-12-14", "2026-12-21"],
  total: work({ runs: 9 }),
  by_week: [work({ runs: 1 }), work({ runs: 2 })],
  projects: spends.map((weeks, i) => ({
    project_id: `p${i}`,
    name: `P${i}`,
    total: work({ runs: 1 }),
    weeks: weeks.map((s) => work({ runs: s > 0 ? 1 : 0, spent_pct: s })),
  })),
});

describe("insights texts", () => {
  it("rounds the two shares so that they add up to 100", () => {
    const w = work({ merged: 5, discarded: 3, merged_share: 0.625 });
    expect(shares(w)).toEqual({ merged: 63, discarded: 37 });
    expect(countWithShare(w, "merged")).toBe("5 (63%)");
    expect(countWithShare(w, "discarded")).toBe("3 (37%)");
  });

  it("shows no share and no price before anything was decided", () => {
    expect(countWithShare(work(), "merged")).toBe("0");
    expect(pp(null)).toBe("—");
    expect(pp(12.34)).toBe("12.3 pp");
  });

  it("names the runs that were neither merged nor discarded", () => {
    expect(otherRuns(work())).toBe("—");
    expect(otherRuns(work({ open: 1, helper: 2, failed: 3 }))).toBe("1 open · 2 part of another run · 3 failed or stopped");
  });

  it("labels a week by its Monday, in local time", () => {
    expect(weekLabel("2026-12-21", true, "en-US")).toBe("Week of Dec 21 (so far)");
    expect(weekLabel("2026-12-14", false, "en-US")).toBe("Week of Dec 14");
  });
});

describe("spendAxisMax", () => {
  it("is a round number at or above the highest bar of any project", () => {
    expect(spendAxisMax(report([[0, 0]]))).toBe(4);
    expect(spendAxisMax(report([[3, 9], [1, 0]]))).toBe(12);
    expect(spendAxisMax(report([[3, 41]]))).toBe(60);
    expect(spendAxisMax(report([[101, 2]]))).toBe(200);
  });
});

describe("tableGroups", () => {
  it("starts with the whole period, then the newest week, and leaves empty rows and weeks out", () => {
    const groups = tableGroups(report([[0, 5], [0, 0]]), "en-US");
    expect(groups.map((g) => g.label)).toEqual(["All 2 weeks", "Week of Dec 21 (so far)"]);
    expect(groups[0]!.rows.map((r) => r.id)).toEqual(["p0", "p1"]);
    expect(groups[1]!.rows.map((r) => r.id)).toEqual(["p0"]);
    expect(groups[1]!.total.runs).toBe(2);
  });
});
