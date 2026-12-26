import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../api/client";
import { pct } from "../lib/format";
import { allowedHint, nearTermReasons, timelineRows, weeklySummary, type TimelineRow } from "../lib/plan";
import { planDays } from "../lib/week";
import { WeekTimeline } from "./WeekTimeline";

const timeFmt = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false });

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div>
      <div className="text-xs muted">{label}</div>
      <div className="text-lg font-medium tabular-nums">{value}</div>
      {hint && <div className="text-xs muted">{hint}</div>}
    </div>
  );
}

/** The plan until the weekly reset, next to what was used and which agents ran: per day, on a time axis or as a table. */
export function PlanTimeline({ weekEnd, now }: { weekEnd?: number; now: Date }) {
  const [table, setTable] = useState(false);
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan, refetchInterval: 5 * 60_000 });
  const week = useQuery({ queryKey: ["week"], queryFn: api.week, refetchInterval: 5 * 60_000 });
  const runs = useQuery({ queryKey: ["runs", "recent"], queryFn: api.recentRuns });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const p = plan.data;
  const rows = useMemo(() => timelineRows(p?.windows ?? []), [p]);
  const perFive = p?.weekly_per_five ?? 0;

  return (
    <section className="card p-4" aria-labelledby="plan-title">
      <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 id="plan-title" className="text-sm font-medium">
          Plan until the weekly reset
        </h2>
        {rows.length > 0 && (
          <button className="btn ml-auto" onClick={() => setTable((t) => !t)} aria-pressed={table}>
            {table ? "Chart" : "Table"}
          </button>
        )}
      </div>

      {plan.error ? (
        <p className="text-sm" role="alert">
          <span aria-hidden>▲</span> {plan.error.message}
        </p>
      ) : !p ? (
        <p className="py-8 text-center text-sm muted">Loading the plan…</p>
      ) : !p.available ? (
        <p className="py-8 text-center text-sm muted">No plan yet: {p.unavailable}.</p>
      ) : (
        <>
          <div className="mb-3 grid grid-cols-2 gap-3 sm:grid-cols-4" data-testid="plan-stats">
            <Stat
              label="Allowed now"
              value={pct(p.allowed_now, 1)}
              hint={allowedHint(p)}
            />
            <Stat label="Weekly surplus" value={pct(p.weekly?.surplus ?? 0, 1)} hint={weeklySummary(p)} />
            <Stat
              label="Confidence"
              value={p.confidence === null || p.confidence === undefined ? "–" : pct(p.confidence * 100)}
              hint={p.confidence_reasons[0]}
            />
            <Stat
              label="1 window costs"
              value={pct((p.weekly_per_five ?? 0) * 100)}
              hint={`of the week (${p.conversion_source ?? "prior"})`}
            />
          </div>
          {p.drift_minutes !== null && p.drift_minutes !== undefined && (
            <p className="mb-2 text-xs" role="status">
              <span aria-hidden style={{ color: "var(--status-warning)" }}>
                ▲
              </span>{" "}
              Claude moved the 5-hour reset by {Math.round(p.drift_minutes)} min; the plan follows it.
            </p>
          )}
          {table ? (
            <PlanTable rows={rows} />
          ) : (
            <>
              <table className="w-full text-sm">
                <thead className="muted text-left">
                  <tr>
                    <th className="py-1 font-normal">% of the week</th>
                    <th className="py-1 text-right font-normal">Kept for you, busiest 5 hours</th>
                    <th className="py-1 text-right font-normal">Planned for agents, all day</th>
                  </tr>
                </thead>
                <tbody className="tabular-nums">
                  {planDays(p.windows, perFive, now).map((d) => (
                    <tr key={d.label} className="border-t" style={{ borderColor: "var(--border)" }}>
                      <td className="py-1.5">{d.label}</td>
                      <td className="py-1.5 text-right">{pct(d.kept, 1)}</td>
                      <td className="py-1.5 text-right">{pct(d.free, 1)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="mb-6 mt-2 text-xs muted">
                What is kept for you is enough for a busy 5 hours. You are rarely busy in all of them, so together they are more
                than the {pct(p.weekly?.manual_future ?? 0)} kept for the rest of the week.
              </p>
              {weekEnd !== undefined && (
                <WeekTimeline
                  points={week.data ?? []}
                  windows={p.windows}
                  perFive={perFive}
                  runs={runs.data ?? []}
                  names={new Map(projects.data?.map((x) => [x.id, x.name]))}
                  weekStart={weekEnd - 7 * 24 * 3_600_000}
                  weekEnd={weekEnd}
                  now={now.getTime()}
                />
              )}
            </>
          )}
          {p.weekly && p.weekly.reasons.length > 0 && (
            <details className="mt-2 text-xs muted">
              <summary className="cursor-pointer">Why these numbers</summary>
              <ul className="mt-1 list-disc pl-4">
                {[...p.weekly.reasons, p.conversion_reason ?? "", ...p.confidence_reasons, ...nearTermReasons(p)]
                  .filter(Boolean)
                  .map((r) => (
                    <li key={r}>{r}</li>
                  ))}
              </ul>
            </details>
          )}
        </>
      )}
    </section>
  );
}

function PlanTable({ rows }: { rows: TimelineRow[] }) {
  return (
    <table className="w-full text-sm">
      <thead className="muted text-left text-xs">
        <tr>
          <th className="py-1 font-normal">Window</th>
          <th className="py-1 text-right font-normal">You (P90)</th>
          <th className="py-1 text-right font-normal">Agents</th>
          <th className="py-1 text-right font-normal">Room</th>
          <th className="py-1 pl-3 font-normal">Why</th>
        </tr>
      </thead>
      <tbody className="tabular-nums">
        {rows.map((r) => (
          <tr key={r.key} className="border-t align-top" style={{ borderColor: "var(--border)" }}>
            <td className="py-1">{r.current ? "now" : timeFmt(r.start)}</td>
            <td className="py-1 text-right">{pct(r.you, 1)}</td>
            <td className="py-1 text-right">{pct(r.agents, 1)}</td>
            <td className="py-1 text-right">{pct(r.capacity, 1)}</td>
            <td className="py-1 pl-3 muted">{r.reason}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
