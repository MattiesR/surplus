import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { controlHeadline, modesSummary, PAUSE_CHOICES, resetMessageText, type Tone } from "../lib/control";
import { since } from "../lib/format";
import { Link } from "../lib/router";
import { RunStateBadge } from "./Runs";

const TONE: Record<Tone, { icon: string; color: string }> = {
  ok: { icon: "●", color: "var(--status-good)" },
  warning: { icon: "▲", color: "var(--status-warning)" },
  paused: { icon: "❚❚", color: "var(--status-warning)" },
};

/** Global pause and the guard rails' state (plan §7.3). */
export function ControlCard({ now }: { now: Date }) {
  const qc = useQueryClient();
  const control = useQuery({ queryKey: ["control"], queryFn: api.control, refetchInterval: 30_000 });
  const [reason, setReason] = useState("");
  const onDone = () => {
    void qc.invalidateQueries({ queryKey: ["control"] });
    void qc.invalidateQueries({ queryKey: ["runs"] });
  };
  const pause = useMutation({
    mutationFn: (duration: string | null) => api.pause(duration, reason),
    onSuccess: (data) => {
      qc.setQueryData(["control"], data);
      setReason("");
    },
    onSettled: onDone,
  });
  const resume = useMutation({
    mutationFn: api.resume,
    onSuccess: (data) => qc.setQueryData(["control"], data),
    onSettled: onDone,
  });

  const auto = useMutation({
    mutationFn: api.setAuto,
    onSuccess: (data) => qc.setQueryData(["control"], data),
    onSettled: onDone,
  });

  const whileActive = useMutation({
    mutationFn: api.setWhileActive,
    onSuccess: (data) => qc.setQueryData(["control"], data),
    onSettled: () => {
      onDone();
      void qc.invalidateQueries({ queryKey: ["plan"] });
    },
  });
  const resetMessage = useMutation({
    mutationFn: api.setResetMessage,
    onSuccess: (data) => qc.setQueryData(["control"], data),
    onSettled: onDone,
  });
  const parallel = useMutation({
    mutationFn: api.setParallel,
    onSuccess: (data) => qc.setQueryData(["control"], data),
    onSettled: onDone,
  });

  const c = control.data;
  const head = c ? controlHeadline(c, now) : null;
  const error =
    pause.error ?? resume.error ?? auto.error ?? whileActive.error ?? resetMessage.error ?? parallel.error ?? control.error;
  return (
    <section className="card p-4" aria-labelledby="control-title">
      <h2 id="control-title" className="mb-2 text-sm font-medium muted">
        Agent runs
      </h2>
      {head && c && (
        <div className="space-y-2 text-sm">
          <p className="font-medium" data-testid="control-headline">
            <span aria-hidden style={{ color: TONE[head.tone].color }}>
              {TONE[head.tone].icon}
            </span>{" "}
            {head.text}
          </p>
          {c.paused && c.pause_reason && <p className="muted">Reason: {c.pause_reason}</p>}
          {c.user_active && c.activity_reason && <p className="muted">{c.activity_reason}</p>}
          {!c.paused && (!c.user_active || c.run_while_active) && !(c.auto_enabled && c.modes_block) && (
            <p className="muted">{c.reason}</p>
          )}
          {modesSummary(c) && <p className="muted">{modesSummary(c)}</p>}
          {c.last_seen && !c.user_active && <p className="muted">You were last active {since(c.last_seen, now)}.</p>}
          {c.breaker_paused.length > 0 && (
            <p role="alert">
              <span aria-hidden style={{ color: "var(--status-warning)" }}>
                ▲
              </span>{" "}
              Paused after 3 failed runs: {c.breaker_paused.join(", ")}. Check the runs, then set the project active.
            </p>
          )}
          {c.kept_going.length > 0 && (
            <div>
              <h3 id="kept-going-title" className="text-xs muted">
                Kept going while you worked (last 24 hours)
              </h3>
              <ul aria-labelledby="kept-going-title" className="space-y-1">
                {c.kept_going.map((r) => (
                  <li key={r.id}>
                    <Link href={`/runs/${r.id}`} className="underline">
                      {r.name}
                    </Link>{" "}
                    {r.task_id} {r.task_title} <RunStateBadge run={r} />
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
      {c && (
        <div className="mt-3 border-t pt-3 text-sm" style={{ borderColor: "var(--border)" }}>
          {c.auto_enabled ? (
            <>
              <p className="text-xs muted">
                Surplus starts runs on its own when the plan has room
                {c.run_while_active ? ", also while you work" : " and you are idle"}, within each project's hard
                stops. Every run waits for your review.
              </p>
              <button className="btn mt-2" onClick={() => auto.mutate(false)} disabled={auto.isPending}>
                Turn automatic runs off
              </button>
            </>
          ) : (
            <>
              <p className="text-xs muted">
                Runs start only when you press Run. Turned on, Surplus starts them itself in spare capacity:
                never while you work or while paused, and never past the plan or the hard stops.
              </p>
              <button className="btn mt-2" onClick={() => auto.mutate(true)} disabled={auto.isPending}>
                Turn automatic runs on
              </button>
            </>
          )}
          <label className="mt-3 flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1"
              checked={c.run_while_active}
              disabled={whileActive.isPending}
              onChange={(e) => whileActive.mutate(e.target.checked)}
            />
            <span>
              Keep running while I work
              <span className="block text-xs muted">
                {c.run_while_active
                  ? "Automatic runs go on when you use Claude yourself. The plan still sets aside what you are expected to use plus a reserve, and your own use counts against every run's hard stop."
                  : "Off: no new automatic runs start until you have been idle for 10 minutes. Runs already going keep to their hard stops, and your own use counts against them."}
              </span>
            </span>
          </label>
          <label className="mt-3 flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1"
              checked={c.reset_message}
              disabled={resetMessage.isPending}
              onChange={(e) => resetMessage.mutate(e.target.checked)}
            />
            <span>
              Ask Claude for the reset time
              <span className="block text-xs muted">{resetMessageText(c, now)}</span>
            </span>
          </label>
          <label className="mt-3 flex flex-wrap items-center gap-2">
            Runs at once
            <select
              className="field"
              value={c.parallel_runs}
              disabled={parallel.isPending}
              onChange={(e) => parallel.mutate(Number(e.target.value))}
            >
              {Array.from({ length: c.max_parallel_runs }, (_, i) => i + 1).map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
            <span className="block w-full text-xs muted">
              Parallel runs share the plan's room: they spend it sooner, not more of it. Each run is its own
              container (2 CPUs, 4 GB).
            </span>
          </label>
        </div>
      )}
      {c?.paused ? (
        <button className="btn mt-3" onClick={() => resume.mutate()} disabled={resume.isPending}>
          {resume.isPending ? "Resuming…" : "Resume"}
        </button>
      ) : (
        <div className="mt-3 space-y-2">
          <label className="block text-xs muted">
            Reason (optional)
            <input
              className="field mt-1 block w-full"
              value={reason}
              maxLength={200}
              onChange={(e) => setReason(e.target.value)}
              placeholder="deadline, demo, …"
            />
          </label>
          <div className="flex flex-wrap gap-2" role="group" aria-label="Pause agent runs">
            {PAUSE_CHOICES.map((p) => (
              <button
                key={p.label}
                className="btn"
                disabled={pause.isPending}
                onClick={() => pause.mutate(p.duration)}
              >
                {p.label}
              </button>
            ))}
          </div>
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
