import type { CostModelFit } from "../api/client";
import { familyLabel, perMillion } from "./costModel";

/** Fixed order and colour per model family, so a family keeps its colour whichever others are shown. */
export const FAMILY_COLORS: Record<string, string> = {
  haiku: "var(--family-haiku)",
  sonnet: "var(--family-sonnet)",
  opus: "var(--family-opus)",
  other: "var(--family-other)",
};

export interface HistoryPoint {
  t: number;
  r2: number | null;
  /** R² as drawn: a fit worse than the mean has a negative R² and sits on the axis. */
  r2Plot: number | null;
  lowConfidence: boolean;
  windows: number;
  reasons: string[];
  /** % of the limit per million weighted tokens, by family. */
  cost: Record<string, number>;
  /** Families whose value is the price-ratio prior in this fit, not a measurement. */
  prior: string[];
}

export function historyPoints(fits: CostModelFit[]): HistoryPoint[] {
  return fits.map((f) => ({
    t: new Date(f.fitted_at).getTime(),
    r2: f.r2,
    r2Plot: f.r2 === null ? null : Math.max(0, f.r2),
    lowConfidence: f.low_confidence,
    windows: f.n_windows,
    reasons: f.reasons,
    cost: Object.fromEntries(f.coefficients.map((c) => [c.family, c.pct_per_weighted_token * 1e6])),
    prior: f.coefficients.filter((c) => c.source !== "fit").map((c) => c.family),
  }));
}

/** Families measured at least once. The others only follow the price ratios, so their lines say nothing new. */
export function measuredFamilies(points: HistoryPoint[]): string[] {
  return Object.keys(FAMILY_COLORS).filter((f) => points.some((p) => f in p.cost && !p.prior.includes(f)));
}

/** R² with two decimals, rounded down: 0.699 is below the 0.70 threshold and must not read as 0.70. */
export function r2Floor(r2: number | null): string {
  if (r2 === null) return "—";
  // The epsilon keeps exact values such as 0.29 (0.29 * 100 = 28.999…) from losing a hundredth.
  return (Math.floor(r2 * 100 + 1e-9) / 100).toFixed(2);
}

export function trustedSummary(points: HistoryPoint[]): string {
  const trusted = points.filter((p) => !p.lowConfidence).length;
  return `${trusted} of ${points.length} ${points.length === 1 ? "fit" : "fits"} trusted`;
}

/**
 * First against latest measured cost of a family, e.g. "Opus 10 → 11.5 (+15%)". Only trusted fits are compared, and
 * never a prior: a change between two bad fits is noise. Without a trusted fit it is the latest measured value.
 */
export function costTrend(points: HistoryPoint[], family: string): string {
  const measured = points.filter((p) => family in p.cost && !p.prior.includes(family));
  const trusted = measured.filter((p) => !p.lowConfidence);
  const values = (trusted.length > 0 ? trusted : measured.slice(-1)).map((p) => p.cost[family] ?? 0);
  const first = values[0];
  const last = values.at(-1);
  const name = familyLabel(family);
  if (first === undefined || last === undefined) return `${name} —`;
  if (values.length === 1 || first <= 0) return `${name} ${perMillion(last / 1e6)}`;
  const change = Math.round((last / first - 1) * 100);
  const sign = change > 0 ? "+" : change < 0 ? "−" : "±";
  return `${name} ${perMillion(first / 1e6)} → ${perMillion(last / 1e6)} (${sign}${Math.abs(change)}%)`;
}
