import type { WeekUse } from "../api/client";
import { pct } from "./format";

const WEEK_MS = 7 * 86_400_000;
const JITTER_MS = 5 * 60_000; // reported reset times differ by seconds

/** One column of the chart. `week` is null for a week without readings: an empty place, not 0%. */
export interface HistoryWeek {
  start: string;
  end: string;
  week: WeekUse | null;
  manual: number;
  invisible: number;
  agent: number;
  /** Used, but by whom was never measured. */
  unknown: number;
}

function column(week: WeekUse): HistoryWeek {
  const { start, end, split } = week;
  return {
    start,
    end,
    week,
    manual: split?.manual ?? 0,
    invisible: split?.invisible ?? 0,
    agent: split?.agent ?? 0,
    unknown: split ? 0 : week.used_pct,
  };
}

/** The recorded weeks with an empty place for every whole week missing between two of them. */
export function historyWeeks(weeks: WeekUse[]): HistoryWeek[] {
  const out: HistoryWeek[] = [];
  for (const week of weeks) {
    const next = new Date(week.start).getTime();
    for (let prev = out.at(-1); prev; prev = out.at(-1)) {
      const start = new Date(prev.end).getTime();
      if (start + WEEK_MS > next + JITTER_MS) break;
      const end = new Date(start + WEEK_MS).toISOString();
      out.push({ start: prev.end, end, week: null, manual: 0, invisible: 0, agent: 0, unknown: 0 });
    }
    out.push(column(week));
  }
  return out;
}

export function shortDay(iso: string, locale?: string): string {
  return new Date(iso).toLocaleDateString(locale, { month: "short", day: "numeric" });
}

/** "Dec 11 – Dec 18", from reset to reset. */
export function weekSpan(w: { start: string; end: string; week: WeekUse | null }, locale?: string): string {
  return `${shortDay(w.start, locale)} – ${shortDay(w.end, locale)}${w.week?.current ? " (so far)" : ""}`;
}

/** "72%", or "≥ 72%" when nobody looked near the end of the week. */
export function usedText(week: WeekUse | null): string {
  if (!week) return "no readings";
  return `${week.may_be_higher ? "≥ " : ""}${pct(week.used_pct)}`;
}

export function averageText(weeks: WeekUse[], average: number | null): string {
  const n = weeks.filter((w) => !w.current).length;
  if (average === null || n === 0) return "No week has finished yet.";
  return n === 1 ? `The finished week ended at ${pct(average)}.` : `The ${n} finished weeks ended at ${pct(average)} on average.`;
}
