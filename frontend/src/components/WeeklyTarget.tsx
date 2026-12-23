import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { RISKS, riskExplanation, type ForecastRisk } from "../lib/forecastRisk";

const CHOICES = [90, 95, 100] as const;

export function targetExplanation(target: number): string {
  if (target <= 90) return `Agents never take the week past ${target}%.`;
  return (
    `Agents stay below 90% until 48 h before the weekly reset, then fill the week up to ${target}%, ` +
    "always after what Surplus expects you to use and a small reserve, so you are not locked out. When quiet hours " +
    "or holiday mode close most of those 48 h, they start earlier: at most 96 h before the reset."
  );
}

/** How full the week may end (ADR 0021). */
export function WeeklyTargetCard() {
  const qc = useQueryClient();
  const prefs = useQuery({ queryKey: ["preferences"], queryFn: api.preferences });
  const save = useMutation({
    mutationFn: (target: number) => api.setWeeklyTarget(target),
    onSuccess: (data) => {
      qc.setQueryData(["preferences"], data);
      void qc.invalidateQueries({ queryKey: ["plan"] });
    },
  });
  const risk = useMutation({
    mutationFn: (r: ForecastRisk) => api.setForecastRisk(r),
    onSuccess: (data) => {
      qc.setQueryData(["preferences"], data);
      void qc.invalidateQueries({ queryKey: ["preferences"] });
      void qc.invalidateQueries({ queryKey: ["plan"] });
    },
  });
  const current = prefs.data?.weekly_target;
  const currentRisk = prefs.data?.forecast_risk;
  return (
    <section className="card p-4" aria-labelledby="target-title">
      <h2 id="target-title" className="mb-2 text-sm font-medium muted">
        Weekly target
      </h2>
      <div role="radiogroup" aria-labelledby="target-title" className="flex gap-2">
        {CHOICES.map((c) => (
          <button
            key={c}
            type="button"
            role="radio"
            aria-checked={current === c}
            className="btn"
            disabled={save.isPending || current === undefined}
            onClick={() => save.mutate(c)}
          >
            {c}%
          </button>
        ))}
      </div>
      {current !== undefined && <p className="mt-2 text-xs muted">{targetExplanation(current)}</p>}
      <h3 id="forecast-title" className="mb-2 mt-4 text-sm font-medium muted">
        Forecast
      </h3>
      <div role="radiogroup" aria-labelledby="forecast-title" className="flex flex-wrap gap-2">
        {RISKS.map((r) => (
          <button
            key={r.value}
            type="button"
            role="radio"
            aria-checked={currentRisk === r.value}
            className="btn"
            disabled={risk.isPending || currentRisk === undefined}
            onClick={() => risk.mutate(r.value)}
          >
            {r.label}
          </button>
        ))}
      </div>
      {currentRisk !== undefined && <p className="mt-2 text-xs muted">{riskExplanation(currentRisk)}</p>}
      {risk.error && (
        <p className="mt-2 text-sm" role="alert">
          <span aria-hidden>▲</span> {risk.error.message}
        </p>
      )}
      {save.error && (
        <p className="mt-2 text-sm" role="alert">
          <span aria-hidden>▲</span> {save.error.message}
        </p>
      )}
    </section>
  );
}
