import type { CostModelFit } from "../api/client";

export const FAMILY_LABELS: Record<string, string> = {
  haiku: "Haiku",
  sonnet: "Sonnet",
  opus: "Opus",
  other: "Other models",
};

export function familyLabel(family: string): string {
  return FAMILY_LABELS[family] ?? family;
}

/**
 * A coefficient as % of the limit per million input-token equivalents, with 3 significant digits:
 * the raw per-token numbers (1e-5 and smaller) are unreadable.
 */
export function perMillion(pctPerWeightedToken: number): string {
  const v = pctPerWeightedToken * 1e6;
  if (!Number.isFinite(v)) return "—";
  if (v === 0) return "0";
  if (Math.abs(v) >= 1000) return Math.round(v).toLocaleString("en-US");
  return Number(v.toPrecision(3)).toString();
}

export function r2Text(r2: number | null | undefined): string {
  return r2 === null || r2 === undefined ? "—" : r2.toFixed(2);
}

export interface FitStatus {
  label: string;
  color: string;
  glyph: string;
}

/** The low-confidence flag in words: callers widen their margins and fall back to the price-ratio prior. */
export function fitStatus(fit: Pick<CostModelFit, "low_confidence">): FitStatus {
  return fit.low_confidence
    ? { label: "Low confidence", color: "var(--status-warning)", glyph: "▲" }
    : { label: "Trusted", color: "var(--status-good)", glyph: "●" };
}

/** R² floored to 2 decimals, so a value just under the threshold never reads as the threshold itself. */
function r2Floor(r2: number): string {
  return (Math.floor(r2 * 100) / 100).toFixed(2);
}

/** How well the fit explains the bucket's rises, against the R² the cost model needs to be trusted. */
export function r2Verdict(r2: number | null | undefined, threshold: number): string {
  if (r2 === null || r2 === undefined) return "R² —: nothing to fit yet.";
  const need = threshold.toFixed(2);
  return r2 >= threshold
    ? `R² ${r2Floor(r2)} (needs ≥ ${need}): token counts explain the rises well.`
    : `R² ${r2Floor(r2)} is below ${need}: token counts explain the rises poorly.`;
}

/** Which windows the fit used, and how many it left out for invisible usage (ADR 0027). */
export function windowsSummary(
  fit: Pick<CostModelFit, "n_windows" | "dropped_windows">,
  minWindows: number,
): string {
  const used = `Fitted on ${fit.n_windows} window${fit.n_windows === 1 ? "" : "s"}`;
  const few = fit.n_windows < minWindows ? ` (needs ${minWindows})` : "";
  if (fit.dropped_windows <= 0) return `${used}${few}.`;
  const total = fit.n_windows + fit.dropped_windows;
  return `${used}${few}; ${fit.dropped_windows} of ${total} left out for usage the logs cannot see.`;
}

/** The fit's reasons as sentences; an empty list means nothing was flagged. */
export function fitReasons(fit: Pick<CostModelFit, "reasons">): string[] {
  return fit.reasons.filter((r) => r.trim() !== "").map((r) => r.charAt(0).toUpperCase() + r.slice(1) + ".");
}

/** What the flag changes: a flagged fit is not relied on (bigger reserves, price-ratio priors, no backfill). */
export function fitConsequence(fit: Pick<CostModelFit, "low_confidence">): string {
  return fit.low_confidence
    ? "Surplus does not rely on this fit: it keeps bigger reserves and falls back to price-ratio priors."
    : "Surplus uses this fit to turn tokens into percent.";
}
