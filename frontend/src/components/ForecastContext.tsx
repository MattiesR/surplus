import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type DayRange, type ForecastContext } from "../api/client";
import { since } from "../lib/format";

export function rangeLabel(r: DayRange): string {
  return r.first_day === r.last_day ? r.first_day : `${r.first_day} to ${r.last_day}`;
}

/** One line on what Surplus knows from the calendar. It never updates by itself, so its age matters. */
export function calendarLine(c: ForecastContext["calendar"], now: Date = new Date()): string {
  if (!c.fetched_at) return c.configured ? "Link stored, not fetched yet." : "No on-demand calendar.";
  const hours = `${c.busy_hours_next_week ?? 0} busy hours in the next 7 days`;
  const ended = c.covers_until && new Date(c.covers_until) <= now;
  return `${ended ? "Out of date: refresh it" : hours}. Fetched ${since(c.fetched_at, now)}.`;
}

/** Days off and calendar busy times: what the user tells the v2 forecast about their days (ADR 0049). */
export function ForecastContextCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["forecast-context"], queryFn: api.forecastContext });
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const onSuccess = (data: ForecastContext) => {
    qc.setQueryData(["forecast-context"], data);
    void qc.invalidateQueries({ queryKey: ["plan"] });
  };
  const add = useMutation({
    mutationFn: api.addDaysOff,
    onSuccess: (data) => {
      onSuccess(data);
      setFirst("");
      setLast("");
    },
  });
  const remove = useMutation({ mutationFn: api.removeDaysOff, onSuccess });
  const refresh = useMutation({ mutationFn: api.refreshCalendar, onSuccess });
  const c = q.data;
  const error = add.error ?? remove.error ?? refresh.error ?? q.error;
  return (
    <section className="card p-4" aria-labelledby="context-title">
      <h2 id="context-title" className="mb-2 text-sm font-medium muted">
        Days off and calendar
      </h2>
      <p className="text-xs muted">
        Only for the v2 forecast of your own usage. Add past days off too: it learns from them. To stop agents while you
        are away, set a holiday instead.
      </p>
      {c && c.days_off.length > 0 && (
        <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto text-sm">
          {c.days_off.map((r) => (
            <li key={r.first_day} className="flex items-center justify-between gap-2">
              <span className="tabular-nums">{rangeLabel(r)}</span>
              <button
                className="btn"
                type="button"
                aria-label={`Remove ${rangeLabel(r)}`}
                disabled={remove.isPending}
                onClick={() => remove.mutate(r)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      <form
        className="mt-3 space-y-2"
        onSubmit={(e) => {
          e.preventDefault();
          add.mutate({ first_day: first, last_day: last || first });
        }}
      >
        <div className="flex flex-wrap gap-2">
          <label className="text-xs muted">
            First day off
            <input
              className="field mt-1 block"
              type="date"
              required
              value={first}
              onChange={(e) => setFirst(e.target.value)}
            />
          </label>
          <label className="text-xs muted">
            Last day off
            <input
              className="field mt-1 block"
              type="date"
              min={first || undefined}
              value={last}
              onChange={(e) => setLast(e.target.value)}
            />
          </label>
        </div>
        <button className="btn" type="submit" disabled={add.isPending || !first}>
          Add days off
        </button>
      </form>
      {c && (
        <div className="mt-3 border-t pt-3" style={{ borderColor: "var(--border)" }}>
          <p className="text-sm">{calendarLine(c.calendar)}</p>
          {c.calendar.configured ? (
            <button className="btn mt-2" type="button" disabled={refresh.isPending} onClick={() => refresh.mutate()}>
              {refresh.isPending ? "Fetching…" : "Refresh calendar"}
            </button>
          ) : (
            <p className="mt-1 text-xs muted">
              Run <code>surplus calendar url --on-demand</code> to use your calendar&apos;s private ICS link.
            </p>
          )}
          <p className="mt-2 text-xs muted">
            Fetched only when you press the button. Only busy times are kept, and they can only raise the forecast.
          </p>
        </div>
      )}
      {error && (
        <p className="mt-2 text-sm" role="alert">
          <span aria-hidden>▲</span> {error.message}
        </p>
      )}
    </section>
  );
}
