import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, type Backtest, type BucketBacktest } from "../api/client";
import { bucketLabel, countdown, since } from "../lib/format";

const NAMES: Record<string, string> = {
  v1: "v1 seasonal",
  v2: "v2 contextual",
  v2_calendar: "v2 + calendar",
  v1_stored: "v1 as stored",
  v2_stored: "v2 as stored",
};

/** Mean pinball loss in percentage points, or a dash without data. */
export function loss(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  return value < 0.01 ? value.toExponential(1) : value.toFixed(3);
}

/** One line on what the backtest means for the forecast the plan uses (plan §6.2). */
export function verdict(report: BucketBacktest, minPoints: number): string {
  const v1 = report.scores.find((s) => s.model === "v1");
  const plain = report.scores.find((s) => s.model === "v2");
  const busy = report.scores.find((s) => s.model === "v2_calendar");
  // The better of the two is the v2 that may be live (ADR 0048).
  const withCalendar = busy?.score != null && plain?.score != null && busy.score < plain.score;
  const v2 = withCalendar ? busy : plain;
  const name = withCalendar ? "v2 with your calendar" : "v2";
  if (!v1 || !v2 || v1.score == null || v2.score == null || v2.points < minPoints) {
    return `Not enough history to compare yet (${v2?.points ?? 0} of ${minPoints} points).`;
  }
  const change = ((v1.score - v2.score) / v1.score) * 100;
  if (report.v2_better) {
    return `${name} beats v1 by ${change.toFixed(0)}%. The plan still uses v1 until v2 is promoted.`;
  }
  return `v1 is as good or better (${name} ${change <= 0 ? "+" : "−"}${Math.abs(change).toFixed(0)}% loss). The plan keeps v1.`;
}

/** How to read "v2 as stored", when there is one: it covers other slots than the rows above it. */
export function storedNote(report: BucketBacktest): string | null {
  if (!report.scores.some((s) => s.model === "v2_stored")) return null;
  return (
    "“v2 as stored” is what v2 really forecast while it was live. It covers only that time, " +
    "so compare v1 and v2 by the first two rows."
  );
}

/** What the calendar does for the forecast, or why it does nothing right now; null without a calendar. */
export function calendarNote(data: Backtest): string | null {
  const { configured, usable, error } = data.calendar;
  if (!configured) return null;
  if (error) {
    return usable
      ? `Your calendar could not be read just now: ${error}. Surplus uses what it read before.`
      : `Your calendar is not used: ${error}.`;
  }
  if (!usable) return "Your calendar has not been read yet.";
  if (!data.reports.some((r) => r.scores.some((s) => s.model === "v2_calendar"))) {
    return "Your calendar is read. The next backtest shows whether it helps.";
  }
  return "“v2 + calendar” also knows when your calendar is busy. It replaces v2 only where its sum is lower.";
}

/** Whether "Run now" may be pressed, and why not: one backtest at a time, a few minutes apart. */
export function runNow(data: Backtest | undefined, pending: boolean, now: Date): { enabled: boolean; hint: string } {
  if (pending) return { enabled: false, hint: "Running the backtest… this can take a minute." };
  if (!data) return { enabled: false, hint: "" };
  if (data.running) return { enabled: false, hint: "A backtest is running in the background." };
  if (data.run_now_at && new Date(data.run_now_at) > now) {
    const readyAt = new Date(data.run_now_at);
    const wait = readyAt.getTime() - now.getTime() < 60_000 ? "under a minute" : countdown(readyAt, now);
    return { enabled: false, hint: `Just ran: again in ${wait} (at most every ${data.cooldown_minutes} min).` };
  }
  return { enabled: true, hint: "Uses no Claude quota: it refits both models on your history." };
}

/** The automated backtest report: pinball loss of v1, v2 and the stored forecasts over the last 4 weeks. */
export function ForecastBacktestCard() {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["backtest"],
    queryFn: api.backtest,
    refetchInterval: (query) => (query.state.data?.running ? 5_000 : 15 * 60_000),
  });
  const run = useMutation({
    mutationFn: api.runBacktest,
    onSuccess: (fresh) => {
      qc.setQueryData(["backtest"], fresh);
      // v2's promotion verdict and the plan read the latest backtest.
      void qc.invalidateQueries({ queryKey: ["forecast-model"] });
      void qc.invalidateQueries({ queryKey: ["plan"] });
    },
    onError: () => void qc.invalidateQueries({ queryKey: ["backtest"] }),
  });
  const data = q.data;
  const [now, setNow] = useState(() => new Date());
  // Re-enable the button when the cooldown ends.
  useEffect(() => {
    if (!data?.run_now_at) return;
    const ms = new Date(data.run_now_at).getTime() - now.getTime();
    if (ms <= 0) return;
    const id = setTimeout(() => setNow(new Date()), Math.min(ms, 60_000) + 250);
    return () => clearTimeout(id);
  }, [data?.run_now_at, now]);
  const state = runNow(data, run.isPending, now);
  return (
    <section className="card p-4" aria-labelledby="backtest-title">
      <div className="mb-1 flex items-start justify-between gap-2">
        <h2 id="backtest-title" className="text-sm font-medium muted">
          Forecast backtest
        </h2>
        <button
          type="button"
          className="btn"
          disabled={!state.enabled}
          title={state.hint}
          onClick={() => run.mutate()}
        >
          {run.isPending || data?.running ? "Running…" : "Run now"}
        </button>
      </div>
      <p className="mb-3 text-xs muted">
        Pinball loss (pp, lower is better) of 5-hour-ahead forecasts of your own usage, over the last 4 weeks.
        Recomputed every {data?.refresh_hours ?? 24} h.
      </p>
      {state.hint && (
        <p className="mb-3 text-xs muted" aria-live="polite">
          {state.hint}
        </p>
      )}
      {(q.error ?? run.error) && (
        <p className="text-sm" role="alert">
          <span aria-hidden>▲</span> {(run.error ?? q.error)?.message}
        </p>
      )}
      {data && calendarNote(data) && <p className="mb-3 text-xs muted">{calendarNote(data)}</p>}
      {data && data.reports.length === 0 && (
        <p className="text-sm muted">
          No backtest yet: it runs in the background shortly after Surplus starts, or press Run now.
        </p>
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
            {storedNote(r) && <p className="mt-1 text-xs muted">{storedNote(r)}</p>}
          </div>
        ))}
      </div>
    </section>
  );
}
