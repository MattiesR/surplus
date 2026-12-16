import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ForecastModel } from "../api/client";
import { api } from "../api/client";
import { bucketLabel } from "../lib/format";

/** One line of text per bucket: what the backtest says about v2 against v1. */
export function backtestSummary(b: ForecastModel["buckets"][number]): string {
  const t = b.backtest;
  if (!t) return `${bucketLabel(b.bucket)}: no v2 backtest yet.`;
  const verdict = b.eligible ? "v2 wins" : "v2 does not qualify";
  return (
    `${bucketLabel(b.bucket)}: ${verdict} — pinball loss v2 ${t.v2_loss.toFixed(3)} vs v1 ` +
    `${t.v1_loss.toFixed(3)} over ${t.points} slots.`
  );
}

/** What the card says about the live choice. */
export function modelExplanation(m: ForecastModel): string {
  if (m.preferred === "v2")
    return (
      "v2 is promoted: it forecasts your next 5 hours while it keeps beating v1 on the backtest. " +
      "Otherwise the plan uses v1 again on its own."
    );
  return m.can_promote
    ? "v1 is live. v2 beats it on the backtest; promoting it changes only the next-5-hour forecast."
    : "v1 is live. v2 can be promoted once it beats v1 on a 4-week backtest (at least 500 slots).";
}

/** The near-term forecast model and its promotion path (plan §6.2, ADR 0029). */
export function ForecastModelCard() {
  const qc = useQueryClient();
  const model = useQuery({ queryKey: ["forecast-model"], queryFn: api.forecastModel });
  const save = useMutation({
    mutationFn: (next: "v1" | "v2") => api.setForecastModel(next),
    onSuccess: (data) => {
      qc.setQueryData(["forecast-model"], data);
      void qc.invalidateQueries({ queryKey: ["plan"] });
    },
  });
  const m = model.data;
  return (
    <section className="card p-4" aria-labelledby="forecast-model-title">
      <h2 id="forecast-model-title" className="mb-2 text-sm font-medium muted">
        Forecast model
      </h2>
      {m && (
        <>
          <p className="text-sm">{modelExplanation(m)}</p>
          <ul className="mt-2 space-y-1 text-xs muted">
            {m.buckets.map((b) => (
              <li key={b.bucket}>{backtestSummary(b)}</li>
            ))}
          </ul>
          <div className="mt-3 flex gap-2">
            {m.preferred === "v2" ? (
              <button type="button" className="btn" disabled={save.isPending} onClick={() => save.mutate("v1")}>
                Back to v1
              </button>
            ) : (
              <button
                type="button"
                className="btn"
                disabled={save.isPending || !m.can_promote}
                onClick={() => save.mutate("v2")}
              >
                Promote v2
              </button>
            )}
          </div>
        </>
      )}
      {save.error && (
        <p className="mt-2 text-sm" role="alert">
          <span aria-hidden>▲</span> {save.error.message}
        </p>
      )}
    </section>
  );
}
