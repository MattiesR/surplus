import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, type AgentWork, type Insights } from "../api/client";
import { UtilisationHistory } from "../components/UtilisationHistory";
import {
  countWithShare,
  otherRuns,
  pp,
  runCount,
  shares,
  spendAxisMax,
  tableGroups,
  WEEK_RANGES,
  weekDay,
  weekLabel,
} from "../lib/insights";
import { Link } from "../lib/router";

type Project = Insights["projects"][number];

const TICK = { fill: "var(--text-secondary)", fontSize: 11 };

function ProjectName({ id, name }: { id: string; name: string | null }) {
  if (name === null)
    return (
      <>
        {id} <span className="muted">(removed)</span>
      </>
    );
  return (
    <Link href={`/projects/${encodeURIComponent(id)}/runs`} className="underline">
      {name}
    </Link>
  );
}

function Tile({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="card p-4">
      <dt className="text-sm muted">{label}</dt>
      <dd className="mt-1 text-2xl font-semibold" style={{ fontFeatureSettings: "normal" }}>
        {value}
      </dd>
      <dd className="mt-1 text-xs muted">{note}</dd>
    </div>
  );
}

function Tiles({ total }: { total: AgentWork }) {
  const share = shares(total);
  return (
    <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4" aria-label="All projects">
      <Tile label="Runs" value={String(total.runs)} note={otherRuns(total) === "—" ? "all decided" : otherRuns(total)} />
      <Tile label="Spent" value={pp(total.spent_pct)} note="of the 5-hour window, added up" />
      <Tile
        label="Merged"
        value={share ? `${share.merged}%` : "—"}
        note={share ? `${total.merged} merged · ${total.discarded} discarded (${share.discarded}%)` : "nothing merged or discarded yet"}
      />
      <Tile label="Spent per merged run" value={pp(total.spent_per_merged)} note="with the runs that were not merged" />
    </dl>
  );
}

interface Point {
  week: string;
  current: boolean;
  spent: number;
  work: AgentWork;
}

export function WeekTooltip({ active, payload }: { active?: boolean; payload?: { payload?: Point }[] }) {
  const p = payload?.[0]?.payload;
  if (!active || !p) return null;
  const rows: [string, string][] = [
    ["Spent", pp(p.work.spent_pct)],
    ["Runs", String(p.work.runs)],
    ["Merged", countWithShare(p.work, "merged")],
    ["Discarded", countWithShare(p.work, "discarded")],
    ["Other", otherRuns(p.work)],
    ["Per merged run", pp(p.work.spent_per_merged)],
  ];
  return (
    <div className="card px-3 py-2 text-xs shadow-lg">
      <div className="mb-1 font-medium">{weekLabel(p.week, p.current)}</div>
      {rows.map(([label, value]) => (
        <div key={label} className="flex gap-4">
          <span className="muted">{label}</span>
          <span className="ml-auto tabular-nums">{value}</span>
        </div>
      ))}
    </div>
  );
}

/** One project's spend per week. All projects share the axis, so bars compare across the cards. */
function ProjectChart({ project, weeks, max }: { project: Project; weeks: string[]; max: number }) {
  const points: Point[] = weeks.map((week, i) => {
    const work = project.weeks[i]!;
    return { week, current: i === weeks.length - 1, spent: work.spent_pct, work };
  });
  const t = project.total;
  return (
    <li className="min-w-0">
      <h3 className="text-sm font-medium">
        <ProjectName id={project.project_id} name={project.name} />
      </h3>
      <p className="mb-2 text-xs muted">
        {runCount(t.runs)} · {pp(t.spent_pct)} · {countWithShare(t, "merged")} merged ·{" "}
        {countWithShare(t, "discarded")} discarded
        {t.spent_per_merged !== null && ` · ${pp(t.spent_per_merged)} per merged run`}
      </p>
      <div className="h-36">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={points} margin={{ top: 8, right: 4, bottom: 0, left: -12 }} barCategoryGap={2}>
            <CartesianGrid vertical={false} stroke="var(--grid)" />
            <XAxis
              dataKey="week"
              tickFormatter={(w: string) => weekDay(w)}
              tick={TICK}
              axisLine={false}
              tickLine={false}
              minTickGap={16}
            />
            <YAxis
              domain={[0, max]}
              ticks={[0, max / 4, max / 2, (max * 3) / 4, max]}
              tick={TICK}
              axisLine={false}
              tickLine={false}
            />
            <Tooltip content={<WeekTooltip />} cursor={{ fill: "var(--surface-2)" }} />
            <Bar dataKey="spent" fill="var(--series-agent)" maxBarSize={24} radius={[4, 4, 0, 0]} isAnimationActive={false} />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </li>
  );
}

function WorkCells({ work }: { work: AgentWork }) {
  return (
    <>
      <td className="py-1 pl-3 text-right">{work.runs}</td>
      <td className="py-1 pl-3 text-right whitespace-nowrap">{countWithShare(work, "merged")}</td>
      <td className="py-1 pl-3 text-right whitespace-nowrap">{countWithShare(work, "discarded")}</td>
      <td className="py-1 pl-3 text-right whitespace-nowrap">{pp(work.spent_pct)}</td>
      <td className="py-1 pl-3 text-right whitespace-nowrap">{pp(work.spent_per_merged)}</td>
      <td className="py-1 pl-3">{otherRuns(work)}</td>
    </>
  );
}

function WorkTable({ data }: { data: Insights }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" aria-label="Agent work per week and project">
        <thead className="muted text-left text-xs">
          <tr>
            <th className="py-1 font-normal">Week and project</th>
            <th className="py-1 pl-3 text-right font-normal">Runs</th>
            <th className="py-1 pl-3 text-right font-normal">Merged</th>
            <th className="py-1 pl-3 text-right font-normal">Discarded</th>
            <th className="py-1 pl-3 text-right font-normal">Spent</th>
            <th className="py-1 pl-3 text-right font-normal">Per merged run</th>
            <th className="py-1 pl-3 font-normal">Other runs</th>
          </tr>
        </thead>
        {tableGroups(data).map((g) => (
          <tbody key={g.key} className="tabular-nums">
            <tr className="border-t font-medium" style={{ borderColor: "var(--border)", background: "var(--surface-2)" }}>
              <th scope="rowgroup" className="py-1 pl-1 text-left font-medium whitespace-nowrap">
                {g.label}
              </th>
              <WorkCells work={g.total} />
            </tr>
            {g.rows.map((r) => (
              <tr key={r.id} className="border-t" style={{ borderColor: "var(--border)" }}>
                <th scope="row" className="py-1 pl-3 text-left font-normal">
                  <ProjectName id={r.id} name={r.name} />
                </th>
                <WorkCells work={r.work} />
              </tr>
            ))}
          </tbody>
        ))}
      </table>
    </div>
  );
}

/** How full the weeks got (ADR 0050), and what agents did per project and calendar week (ADR 0046). */
export function InsightsPage() {
  const [weeks, setWeeks] = useState<number>(8);
  const [table, setTable] = useState(false);
  const q = useQuery({
    queryKey: ["insights", weeks],
    queryFn: () => api.insights(weeks),
    placeholderData: keepPreviousData,
  });
  const data = q.data;
  const max = data ? spendAxisMax(data) : 0;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="mr-auto text-lg font-semibold">Insights</h1>
        <label className="flex items-center gap-2 text-sm muted">
          Show
          <select className="field" value={weeks} onChange={(e) => setWeeks(Number(e.target.value))}>
            {WEEK_RANGES.map((n) => (
              <option key={n} value={n}>
                last {n} weeks
              </option>
            ))}
          </select>
        </label>
      </div>
      <UtilisationHistory weeks={weeks} />
      {q.error && (
        <p className="card p-4 text-sm" role="alert">
          <span aria-hidden>▲</span> Insights: {q.error.message}
        </p>
      )}
      {!data && !q.error && <p className="text-sm muted">Loading…</p>}
      {data && data.projects.length === 0 && (
        <p className="card p-4 text-sm muted">No agent runs in the last {data.weeks.length} weeks.</p>
      )}
      {data && data.projects.length > 0 && (
        <>
          <Tiles total={data.total} />
          <section className="card p-4" aria-labelledby="work-title">
            <div className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-2">
              <h2 id="work-title" className="text-sm font-medium">
                Agent work per week <span className="muted">(pp of the 5-hour window)</span>
              </h2>
              <button className="btn ml-auto" onClick={() => setTable((t) => !t)} aria-pressed={table}>
                {table ? "Chart" : "Table"}
              </button>
            </div>
            <p className="mb-3 text-xs muted">
              Weeks start on Monday, and a run counts in the week it started. Spend is an estimate: it includes what you used
              yourself while a run was working. Shares are of the runs you merged or discarded.
              {data.total.unmeasured > 0 &&
                ` The spend of ${runCount(data.total.unmeasured)} is unknown, so the totals are too low.`}
            </p>
            {table ? (
              <WorkTable data={data} />
            ) : (
              <ul className="grid gap-6 lg:grid-cols-2">
                {data.projects.map((p) => (
                  <ProjectChart key={p.project_id} project={p} weeks={data.weeks} max={max} />
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </div>
  );
}
