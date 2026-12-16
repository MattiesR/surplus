import { useQuery } from "@tanstack/react-query";
import { api, type BucketBacktest } from "../api/client";
import { bucketLabel, since } from "../lib/format";

const NAMES: Record<string, string> = { v1: "v1 seasonal", v2: "v2 contextual", v1_stored: "v1 as stored" };

/** Mean pinball loss in percentage points, or a dash without data. */
export function loss(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  return value < 0.01 ? value.toExponential(1) : value.toFixed(3);
}

/** One line on what the backtest means for the forecast the plan uses (plan §6.2). */
export function verdict(report: BucketBacktest, minPoints: number): string {
  const v1 = report.scores.find((s) => s.model === "v1");
  const v2 = report.scores.find((s) => s.model === "v2");
  if (!v1 || !v2 || v1.score == null || v2.score == null || v2.points < minPoints) {
    return `Not enough history to compare yet (${v2?.points ?? 0} of ${minPoints} points).`;
  }
  const change = ((v1.score - v2.score) / v1.score) * 100;
  if (report.v2_better) {
    return `v2 beats v1 by ${change.toFixed(0)}%. The plan still uses v1 until v2 is promoted.`;
  }
  return `v1 is as good or better (v2 ${change <= 0 ? "+" : "−"}${Math.abs(change).toFixed(0)}% loss). The plan keeps v1.`;
}

/** The automated backtest report: pinball loss of v1, v2 and the stored forecasts over the last 4 weeks. */
export function ForecastBacktestCard() {
  const q = useQuery({ queryKey: ["backtest"], queryFn: api.backtest, refetchInterval: 15 * 60_000 });
  const data = q.data;
  return (
    <section className="card p-4" aria-labelledby="backtest-title">
      <h2 id="backtest-title" className="mb-1 text-sm font-medium muted">
        Forecast backtest
      </h2>
      <p className="mb-3 text-xs muted">
        Pinball loss (pp, lower is better) of 5-hour-ahead forecasts of your own usage, over the last 4 weeks.
        Recomputed every {data?.refresh_hours ?? 24} h.
      </p>
      {q.error && (
        <p className="text-sm" role="alert">
          <span aria-hidden>▲</span> {q.error.message}
        </p>
      )}
      {data && data.reports.length === 0 && (
        <p className="text-sm muted">No backtest yet: it runs in the background shortly after Surplus starts.</p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        {data?.reports.map((r) => (
          <div key={r.bucket}>
            <h3 className="text-sm font-medium">{bucketLabel(r.bucket)}</h3>
            <table className="mt-1 w-full text-sm tabular-nums">
              <thead>
                <tr className="text-left text-xs muted">
                  <th className="font-normal">Model</th>
                  <th className="font-normal">P50</th>
                  <th className="font-normal">P90</th>
                  <th className="font-normal">Sum</th>
                  <th className="font-normal">Points</th>
                </tr>
              </thead>
              <tbody>
                {r.scores.map((s) => (
                  <tr key={s.model} title={s.description}>
                    <td>
                      {NAMES[s.model] ?? s.model}
                      {s.model === data.live_model && <span className="muted"> (live)</span>}
                    </td>
                    <td>{loss(s.p50_loss)}</td>
                    <td>{loss(s.p90_loss)}</td>
                    <td>{loss(s.score)}</td>
                    <td>{s.points}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-1 text-xs muted">
              {verdict(r, data.min_points)} Computed {since(r.computed_at)}.
            </p>
          </div>
        ))}
      </div>
    </section>
  );
}
