import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Control } from "../api/client";
import { modesSummary } from "../lib/control";

/** Quiet hours and holiday mode (plan §7.3, ADR 0030). They only affect runs Surplus starts by itself. */
export function QuietModesCard() {
  const qc = useQueryClient();
  const control = useQuery({ queryKey: ["control"], queryFn: api.control, refetchInterval: 30_000 });
  const [draft, setDraft] = useState<string | null>(null);
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [allowRuns, setAllowRuns] = useState(false);
  const onSuccess = (data: Control) => {
    qc.setQueryData(["control"], data);
    void qc.invalidateQueries({ queryKey: ["runs"] });
    void qc.invalidateQueries({ queryKey: ["plan"] }); // the plan keeps agents out of quiet hours (ADR 0041)
  };
  const quiet = useMutation({
    mutationFn: api.setQuietHours,
    onSuccess: (data) => {
      onSuccess(data);
      setDraft(null);
    },
  });
  const setHoliday = useMutation({
    mutationFn: api.setHoliday,
    onSuccess: (data) => {
      onSuccess(data);
      setFirst("");
      setLast("");
      setAllowRuns(false);
    },
  });
  const clearHoliday = useMutation({ mutationFn: api.clearHoliday, onSuccess });

  const c = control.data;
  const current = c?.quiet_hours ?? "";
  const value = draft ?? current;
  const summary = c ? modesSummary(c) : null;
  const error = quiet.error ?? setHoliday.error ?? clearHoliday.error;
  return (
    <section className="card p-4" aria-labelledby="quiet-title">
      <h2 id="quiet-title" className="mb-2 text-sm font-medium muted">
        Quiet hours and holiday
      </h2>
      <p className="text-sm" data-testid="modes-summary">
        {summary ?? "No quiet hours or holiday set."}
      </p>
      <form
        className="mt-3 space-y-2"
        onSubmit={(e) => {
          e.preventDefault();
          quiet.mutate(value.trim() || null);
        }}
      >
        <label className="block text-xs muted">
          No automatic runs at these times ({c?.timezone ?? "local time"})
          <input
            className="field mt-1 block w-full"
            value={value}
            maxLength={200}
            placeholder="mon-sun 22:00-24:00; mon-sun 00:00-07:00"
            onChange={(e) => setDraft(e.target.value)}
          />
        </label>
        <div className="flex items-center gap-2">
          <button className="btn" type="submit" disabled={quiet.isPending || value === current}>
            Save
          </button>
          {current && (
            <button className="btn" type="button" disabled={quiet.isPending} onClick={() => quiet.mutate(null)}>
              Remove
            </button>
          )}
        </div>
      </form>
      <div className="mt-3 border-t pt-3" style={{ borderColor: "var(--border)" }}>
        {c?.holiday_first_day ? (
          <button className="btn" disabled={clearHoliday.isPending} onClick={() => clearHoliday.mutate()}>
            {c.holiday_now ? "End holiday" : "Cancel holiday"}
          </button>
        ) : (
          <form
            className="space-y-2"
            onSubmit={(e) => {
              e.preventDefault();
              setHoliday.mutate({ first_day: first, last_day: last || first, allow_runs: allowRuns });
            }}
          >
            <div className="flex flex-wrap gap-2">
              <label className="text-xs muted">
                First day
                <input
                  className="field mt-1 block"
                  type="date"
                  required
                  value={first}
                  onChange={(e) => setFirst(e.target.value)}
                />
              </label>
              <label className="text-xs muted">
                Last day
                <input
                  className="field mt-1 block"
                  type="date"
                  min={first || undefined}
                  value={last}
                  onChange={(e) => setLast(e.target.value)}
                />
              </label>
            </div>
            <label className="flex items-center gap-2 text-xs muted">
              <input type="checkbox" checked={allowRuns} onChange={(e) => setAllowRuns(e.target.checked)} />
              Let agents run at any hour while I am away (quiet hours too)
            </label>
            <button className="btn" type="submit" disabled={setHoliday.isPending || !first}>
              Set holiday
            </button>
          </form>
        )}
      </div>
      <p className="mt-2 text-xs muted">
        Only runs Surplus starts by itself are affected: they do not start, and running ones wrap up. Runs you start
        keep going.
      </p>
      {error && (
        <p className="mt-2 text-sm" role="alert">
          <span aria-hidden>▲</span> {error.message}
        </p>
      )}
    </section>
  );
}
