import type { Run, SeriesPoint, Status } from "../api/client";
import { type PlanState, type PlanWindow, windowLabel } from "./plan";

const WINDOW = 5 * 3_600_000;
const clamp = (v: number, max: number) => Math.max(0, Math.min(max, v));

export interface Share {
  key: "you" | "apps" | "agents" | "kept" | "free" | "spare";
  label: string;
  value: number; // % of the weekly limit
}

/** Where this week's 100% goes. Without a plan nobody knows how the rest is divided, so it is one part. */
export function weekShares(split: NonNullable<Status["week_split"]>, plan: PlanState | undefined): Share[] {
  const used: Share[] = [
    { key: "you", label: "You, in Claude Code", value: split.manual },
    { key: "apps", label: "You, in other apps", value: split.invisible },
    { key: "agents", label: "Surplus agents", value: split.agent },
  ];
  const rest = clamp(100 - split.manual - split.invisible - split.agent, 100);
  if (!plan?.available || !plan.weekly) return [...used, { key: "spare", label: "Not used yet", value: rest }];
  const free = clamp(plan.weekly.surplus, rest);
  const kept = clamp(plan.weekly.manual_future, rest - free);
  return [
    ...used,
    { key: "kept", label: "Kept for you", value: kept },
    { key: "free", label: "Free for agents", value: free },
    { key: "spare", label: "Never used by agents", value: rest - free - kept },
  ];
}

export interface Bin {
  start: number;
  end: number;
  you: number; // % of the week
  agents: number;
  planned: boolean;
  label: string;
  reason: string;
}

/** What was used and what is planned, per 5-hour window from the weekly reset to the next one, all in % of the week. */
export function weekBins(points: SeriesPoint[], windows: PlanWindow[], perFive: number, weekStart: number, now: number): Bin[] {
  // The first window of a plan starts now, so its real start is five hours before its end.
  const first = windows[0] ? new Date(windows[0].end).getTime() - WINDOW : now - WINDOW;
  const bins: Bin[] = [];
  for (let start = first; start + WINDOW > weekStart; start -= WINDOW) {
    const from = Math.max(start, weekStart);
    const mine = points.filter((p) => {
      const t = new Date(p.start).getTime();
      return t >= from && t < Math.min(start + WINDOW, now);
    });
    const sum = (of: (p: SeriesPoint) => number) => mine.reduce((total, p) => total + of(p), 0);
    bins.unshift({
      start: from,
      end: Math.min(start + WINDOW, now),
      you: sum((p) => p.manual + p.invisible),
      agents: sum((p) => p.agent),
      planned: false,
      label: windowLabel(new Date(from), false),
      reason: "",
    });
  }
  return [
    ...bins,
    ...windows.map((w) => ({
      start: new Date(w.start).getTime(),
      end: new Date(w.end).getTime(),
      you: w.manual_p90 * perFive,
      agents: w.allocation * perFive,
      planned: true,
      label: windowLabel(new Date(w.start), w.current),
      reason: w.reason,
    })),
  ];
}

export interface LaneRun {
  run: Run;
  start: number;
  end: number;
  row: number; // runs at the same time are drawn below each other
}

export interface Lane {
  projectId: string;
  rows: number;
  runs: LaneRun[];
}

/** This week's runs per project, on the timeline's own axis. */
export function weekLanes(runs: Run[], weekStart: number, now: number): Lane[] {
  const lanes = new Map<string, LaneRun[]>();
  for (const run of runs) {
    if (!run.started_at) continue;
    const end = run.ended_at ? new Date(run.ended_at).getTime() : now;
    if (end <= weekStart) continue;
    const start = Math.max(new Date(run.started_at).getTime(), weekStart);
    lanes.set(run.project_id, [...(lanes.get(run.project_id) ?? []), { run, start, end, row: 0 }]);
  }
  return [...lanes].map(([projectId, mine]) => {
    const free: number[] = []; // when each row is empty again
    mine.sort((a, b) => a.start - b.start);
    for (const r of mine) {
      const row = free.findIndex((t) => t <= r.start);
      r.row = row < 0 ? free.length : row;
      free[r.row] = r.end;
    }
    return { projectId, rows: free.length, runs: mine };
  });
}

/** The local midnights between two times. */
export function midnights(from: number, to: number): number[] {
  const out: number[] = [];
  const day = new Date(from);
  day.setHours(24, 0, 0, 0);
  while (day.getTime() < to) {
    out.push(day.getTime());
    day.setDate(day.getDate() + 1);
  }
  return out;
}

export interface PlanDay {
  label: string;
  kept: number; // the most in one window: these are busy cases, so adding them up would count far too much
  free: number;
}

/** The rest of the week per day, in % of the week. A window counts for the day it starts in. */
export function planDays(windows: PlanWindow[], perFive: number, now: Date): PlanDay[] {
  const days = new Map<string, PlanDay>();
  for (const w of windows) {
    const start = new Date(w.start);
    const key = start.toDateString();
    const label = key === now.toDateString() ? "Today" : start.toLocaleDateString(undefined, { weekday: "long" });
    const day = days.get(key) ?? { label, kept: 0, free: 0 };
    day.kept = Math.max(day.kept, w.manual_p90 * perFive);
    day.free += w.allocation * perFive;
    days.set(key, day);
  }
  return [...days.values()];
}
