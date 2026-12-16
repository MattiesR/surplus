/** How Surplus forecasts the user's own use for the rest of the week (ADR 0025). */

export type ForecastRisk = "cautious" | "balanced" | "aggressive";

export const RISKS: { value: ForecastRisk; label: string; explanation: string }[] = [
  {
    value: "cautious",
    label: "Cautious",
    explanation:
      "Plans for your busiest past week: you never run short in a week like one you had before, but after a heavy week the next one mostly goes unused.",
  },
  {
    value: "balanced",
    label: "Balanced",
    explanation:
      "Plans for your 75th-percentile week: normal weeks fill up, but in a deadline week you may run short near the end, so pause Surplus when a deadline is coming.",
  },
  {
    value: "aggressive",
    label: "Aggressive",
    explanation:
      "Plans for your median week: almost every week fills up, with the highest chance of running short in a busy week.",
  },
];

export function riskExplanation(risk: ForecastRisk): string {
  return RISKS.find((r) => r.value === risk)?.explanation ?? "";
}
