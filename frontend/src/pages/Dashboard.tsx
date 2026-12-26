import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { api, type Status } from "../api/client";
import { Gauge } from "../components/Gauge";
import { NeedsYou } from "../components/NeedsYou";
import { PlanTimeline } from "../components/PlanTimeline";
import { RebuildBanner } from "../components/RebuildBanner";
import { RestartBanner } from "../components/RestartBanner";
import { isActive, KeptGoingList } from "../components/Runs";
import { UsageChart } from "../components/UsageChart";
import { controlHeadline } from "../lib/control";
import { localReset, pct } from "../lib/format";
import type { PlanState } from "../lib/plan";
import { Link } from "../lib/router";
import { useNow } from "../lib/useNow";
import { weekShares } from "../lib/week";
import { useReview } from "./Review";

/** Closed parts are not drawn: charts need a width, and the first screen stays quick. */
function Fold({ title, children }: { title: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="fold" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>{title}</summary>
      {open && <div className="space-y-4 pb-6">{children}</div>}
    </details>
  );
}

/** One large number: what is still free for agents, or what is used while there is no plan. */
function Week({ status, plan }: { status: Status; plan?: PlanState }) {
  const weekly = status.buckets.find((b) => b.bucket === "seven_day");
  if (!weekly) return <p className="hero-lead">No reading of your weekly limit yet.</p>;
  const reset = weekly.next_reset_at ? `on ${localReset(new Date(weekly.next_reset_at))}` : "at the next reset";
  const planned = plan?.available ? plan.weekly : null;
  const split = status.week_split;
  const shares = split ? weekShares(split, plan) : [];
  return (
    <section aria-label="This week">
      <p className="hero tabular-nums">
        {Math.round(planned ? Math.max(0, planned.surplus) : weekly.used_pct)}
        <span>%</span>
      </p>
      <p className="hero-lead">{planned ? "of this week is still free for your agents." : "of this week is used."}</p>
      <p className="mt-2 max-w-[56ch] muted">
        {planned
          ? `${split ? `You used ${pct(split.manual + split.invisible)} yourself. ` : ""}Another ${pct(planned.manual_future)} is kept for you until the week starts again ${reset}.`
          : `The week starts again ${reset}.${plan?.unavailable ? ` No plan yet: ${plan.unavailable}.` : ""}`}
      </p>
      {shares.length > 0 && (
        <>
          <div className="week-bar" aria-hidden>
            {shares.map((s) => (
              <span key={s.key} className={`u-${s.key}`} style={{ flex: s.value }} title={`${s.label}: ${pct(s.value)}`} />
            ))}
          </div>
          <ul className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 text-sm min-[420px]:grid-cols-2 sm:grid-cols-3" aria-label="Where the week goes">
            {shares.map((s) => (
              <li key={s.key} className="flex items-center gap-2">
                <span className={`swatch u-${s.key}`} aria-hidden />
                <span>
                  {s.label} <b className="font-semibold tabular-nums">{pct(s.value)}</b>
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function Alert({ children }: { children: ReactNode }) {
  return (
    <p className="card mb-4 p-4 text-sm" role="alert">
      <span aria-hidden style={{ color: "var(--status-warning)" }}>
        ▲
      </span>{" "}
      {children}
    </p>
  );
}

/** First one number and what needs you; the plan and the limits are folded away. Settings have their own page. */
export function Dashboard() {
  const qc = useQueryClient();
  const now = useNow();
  const status = useQuery({ queryKey: ["status"], queryFn: api.status, refetchInterval: 60_000 });
  const week = useQuery({ queryKey: ["week"], queryFn: api.week, refetchInterval: 5 * 60_000 });
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan, refetchInterval: 5 * 60_000 });
  const control = useQuery({ queryKey: ["control"], queryFn: api.control, refetchInterval: 30_000 });
  const inbox = useQuery({ queryKey: ["inbox"], queryFn: api.inbox, refetchInterval: 60_000 });
  const runs = useQuery({ queryKey: ["runs", "recent"], queryFn: api.recentRuns });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const review = useReview();
  const probe = useMutation({
    mutationFn: api.probe,
    onSettled: () => {
      for (const key of ["status", "week", "plan", "control"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
  const pause = useMutation({
    mutationFn: (paused: boolean) => (paused ? api.resume() : api.pause(null)),
    onSuccess: (data) => qc.setQueryData(["control"], data),
    onSettled: () => {
      for (const key of ["control", "runs"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });

  const s = status.data;
  const c = control.data;
  const weekly = s?.buckets.find((b) => b.bucket === "seven_day");
  const window5 = s?.buckets.find((b) => b.bucket === "five_hour");
  const weekEnd = weekly?.next_reset_at ? new Date(weekly.next_reset_at).getTime() : undefined;
  const active = (runs.data ?? []).filter(isActive);
  const minutes = (iso: string) => Math.max(0, Math.round((now.getTime() - new Date(iso).getTime()) / 60_000));
  const failed = status.error ?? control.error ?? inbox.error ?? review.error ?? runs.error ?? pause.error;

  const read = (
    <button type="button" className="btn" onClick={() => probe.mutate()} disabled={probe.isPending}>
      {probe.isPending ? "Reading limits…" : "Read limits now"}
    </button>
  );

  return (
    <div>
      <div className="calm pt-2 sm:pt-6">
        <h1 className="sr-only">Dashboard</h1>
        <div className="empty:hidden mb-4 space-y-4">
          <RestartBanner restart={s?.restart ?? null} />
          <RebuildBanner rebuild={s?.rebuild ?? null} />
        </div>
        {probe.error && <Alert>Reading the limits failed: {probe.error.message}</Alert>}
        {failed && <Alert>{failed.message}</Alert>}
        {s && !s.resets_fresh && (
          <Alert>No fresh reset time from Claude in the last hour. Agent runs stay paused until one arrives.</Alert>
        )}
        {s ? <Week status={s} plan={plan.data} /> : <p className="muted">Loading…</p>}
        {s && !weekly && <div className="mt-4">{read}</div>}

        <NeedsYou questions={inbox.data} review={review.data} control={c} />

        <section aria-labelledby="working-now">
          <h2 id="working-now" className="calm-h2">
            Working now
          </h2>
          {active.length > 0 ? (
            <ul className="rows">
              {active.map((r) => (
                <li key={r.id}>
                  <div>
                    <h3>
                      <Link href={`/runs/${r.id}`}>{r.task_title ?? r.name}</Link>
                    </h3>
                    <p>
                      {projects.data?.find((p) => p.id === r.project_id)?.name ?? r.project_id}
                      {r.started_at ? `, for ${minutes(r.started_at)} minutes` : ", starting"}
                    </p>
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-3 muted">{runs.data ? "No agent is working." : "Loading…"}</p>
          )}
          <div className="mb-14 mt-6 flex flex-wrap items-center justify-between gap-4">
            <div className="min-w-0 flex-[1_1_16rem] muted">
              {c && <p data-testid="control-headline">{controlHeadline(c, now).text}.</p>}
              {window5 && (
                <p>
                  The 5-hour window is {pct(window5.used_pct)} used
                  {window5.next_reset_at ? ` and starts again on ${localReset(new Date(window5.next_reset_at))}` : ""}.
                </p>
              )}
            </div>
            {c && (
              <button type="button" className="btn btn-big" disabled={pause.isPending} onClick={() => pause.mutate(c.paused)}>
                {c.paused ? "Resume agents" : "Pause agents"}
              </button>
            )}
          </div>
        </section>
      </div>

      <Fold title={weekEnd ? `The plan until ${new Date(weekEnd).toLocaleDateString(undefined, { weekday: "long" })}` : "The plan"}>
        <PlanTimeline weekEnd={weekEnd} now={now} />
        <KeptGoingList runs={c?.kept_going ?? []} />
      </Fold>
      <Fold title="Limits and use this week">
        {weekly && read}
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {s?.buckets.map((b) => <Gauge key={b.bucket} bucket={b} now={now} />)}
          {s && s.buckets.length === 0 && (
            <p className="card p-4 text-sm muted sm:col-span-2">No limit readings yet. Click “Read limits now”.</p>
          )}
        </div>
        <UsageChart points={week.data ?? []} weekStart={weekEnd && weekEnd - 7 * 24 * 3_600_000} weekEnd={weekEnd} />
        <p className="text-sm">
          <Link href="/insights" className="underline">
            Earlier weeks and what agents did with them
          </Link>
        </p>
      </Fold>
    </div>
  );
}
