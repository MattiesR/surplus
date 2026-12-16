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
