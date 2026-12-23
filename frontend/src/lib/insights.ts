import type { AgentWork, Insights } from "../api/client";

export const WEEK_RANGES = [4, 8, 26, 52] as const;

/** Spend is in percentage points of the 5-hour window. */
export function pp(value: number | null): string {
  return value === null ? "—" : `${value.toFixed(1)} pp`;
}

/** Merged and discarded as % of the runs the user decided on; together exactly 100. Null before a decision. */
export function shares(work: AgentWork): { merged: number; discarded: number } | null {
  if (work.merged_share === null) return null;
  const merged = Math.round(work.merged_share * 100);
  return { merged, discarded: 100 - merged };
}

/** "5 (83%)": a count with its share, or only the count before anything was decided. */
export function countWithShare(work: AgentWork, key: "merged" | "discarded"): string {
  const share = shares(work);
  return share ? `${work[key]} (${share[key]}%)` : String(work[key]);
}

/** The runs that are neither merged nor discarded: "1 open · 2 failed". */
export function otherRuns(work: AgentWork): string {
  const parts = [
    work.open && `${work.open} open`,
    work.helper && `${work.helper} part of another run`,
    work.failed && `${work.failed} failed or stopped`,
  ].filter(Boolean);
  return parts.join(" · ") || "—";
}

export function runCount(n: number): string {
  return `${n} ${n === 1 ? "run" : "runs"}`;
}

/** The API's Monday ("2026-12-21") as a local date: "Dec 21". */
export function weekDay(monday: string, locale?: string): string {
  return new Date(`${monday}T00:00`).toLocaleDateString(locale, { month: "short", day: "numeric" });
}

export function weekLabel(monday: string, current: boolean, locale?: string): string {
  return `Week of ${weekDay(monday, locale)}${current ? " (so far)" : ""}`;
}

/** The top of the spend axis, shared by all projects so their bars can be compared: a round number above every bar. */
export function spendAxisMax(data: Insights): number {
  const max = Math.max(0, ...data.projects.flatMap((p) => p.weeks.map((w) => w.spent_pct)));
  const step = max <= 20 ? 4 : max <= 100 ? 20 : 100;
  return Math.max(step, Math.ceil(max / step) * step);
}

export interface TableGroup {
  key: string;
  label: string;
  total: AgentWork;
  rows: { id: string; name: string | null; work: AgentWork }[];
}

/** The table: the whole period first, then each week with runs, newest first, with a row per project that had runs. */
export function tableGroups(data: Insights, locale?: string): TableGroup[] {
  const row = (p: Insights["projects"][number], work: AgentWork) => ({ id: p.project_id, name: p.name, work });
  const groups: TableGroup[] = data.weeks.map((week, i) => ({
    key: week,
    label: weekLabel(week, i === data.weeks.length - 1, locale),
    total: data.by_week[i]!,
    rows: data.projects.map((p) => row(p, p.weeks[i]!)).filter((r) => r.work.runs > 0),
  }));
  const all: TableGroup = {
    key: "all",
    label: `All ${data.weeks.length} weeks`,
    total: data.total,
    rows: data.projects.map((p) => row(p, p.total)),
  };
  return [all, ...groups.reverse().filter((g) => g.rows.length > 0)];
}
