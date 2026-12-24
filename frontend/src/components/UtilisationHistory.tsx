import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  Bar,
  BarChart,
  BarStack,
  CartesianGrid,
  LabelList,
  Rectangle,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
  type BarShapeProps,
} from "recharts";
import { api, type Utilisation } from "../api/client";
import { pct } from "../lib/format";
import { averageText, historyWeeks, shortDay, usedText, weekSpan, type HistoryWeek } from "../lib/utilisation";
import { SERIES as WHO } from "./UsageChart";

const UNKNOWN = { key: "unknown", label: "Not measured by whom", color: "var(--text-secondary)" } as const;
const SERIES = [...WHO, UNKNOWN];
const TICK = { fill: "var(--text-secondary)", fontSize: 11 };
const GAP = 2;
// With more columns the numbers above them would run into each other on a phone.
const MAX_LABELLED = 8;

/** A part of a column, with a gap to the part above it. */
function Segment(props: BarShapeProps & { series: (typeof SERIES)[number]["key"] }) {
  const { x, y, width, height, fill, series, payload } = props;
  const above = SERIES.slice(SERIES.findIndex((s) => s.key === series) + 1);
  const week = payload as HistoryWeek;
  const gap = above.some((s) => week[s.key] > 0) && height > GAP ? GAP : 0;
  return <Rectangle x={x} y={y + gap} width={width} height={height - gap} fill={fill} />;
}

export function UtilisationTooltip({ active, payload }: { active?: boolean; payload?: { payload?: HistoryWeek }[] }) {
  const w = payload?.[0]?.payload;
  if (!active || !w) return null;
  return (
    <div className="card px-3 py-2 text-xs shadow-lg">
      <div className="mb-1 font-medium">{weekSpan(w)}</div>
      {w.week?.split &&
        WHO.map((s) => (
          <div key={s.key} className="flex items-center gap-2">
            <span className="inline-block h-2 w-2 rounded-full" style={{ background: s.color }} aria-hidden />
            <span className="muted">{s.label}</span>
            <span className="ml-auto pl-3 tabular-nums">{pct(w[s.key], 1)}</span>
          </div>
        ))}
      <div className="flex gap-4">
        <span className="muted">Used</span>
        <span className="ml-auto tabular-nums">{usedText(w.week)}</span>
      </div>
      {w.week && !w.week.split && <div className="muted">Who used it was not measured.</div>}
    </div>
  );
}

function HistoryChart({ weeks }: { weeks: HistoryWeek[] }) {
  const series = SERIES.filter((s) => weeks.some((w) => w[s.key] > 0));
  return (
    <div className="h-56">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={weeks} margin={{ top: 16, right: 4, bottom: 0, left: -12 }} barCategoryGap="10%">
          <CartesianGrid vertical={false} stroke="var(--grid)" />
          <XAxis
            dataKey="start"
            tickFormatter={(start: string) => shortDay(start)}
            tick={TICK}
            axisLine={false}
            tickLine={false}
            minTickGap={16}
          />
          <YAxis
            domain={[0, 100]}
            ticks={[0, 25, 50, 75, 100]}
            tickFormatter={(v: number) => `${v}%`}
            tick={TICK}
            axisLine={false}
            tickLine={false}
          />
          <Tooltip content={<UtilisationTooltip />} cursor={{ fill: "var(--surface-2)", stroke: "none" }} />
          <BarStack stackId="who" radius={[4, 4, 0, 0]}>
            {series.map((s, i) => (
              <Bar
                key={s.key}
                dataKey={s.key}
                fill={s.color}
                maxBarSize={24}
                isAnimationActive={false}
                shape={(props: BarShapeProps) => <Segment {...props} series={s.key} />}
              >
                {i === series.length - 1 && weeks.length <= MAX_LABELLED && (
                  <LabelList
                    position="top"
                    valueAccessor={(entry) => {
                      const { week } = entry.payload as HistoryWeek;
                      return week ? usedText(week) : "";
                    }}
                    fill="var(--text-primary)"
                    fontSize={11}
                  />
                )}
              </Bar>
            ))}
          </BarStack>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

function HistoryTable({ weeks }: { weeks: HistoryWeek[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" aria-label="Weekly limit used per week">
        <thead className="muted text-left text-xs">
          <tr>
            <th className="py-1 font-normal">Week</th>
            <th className="py-1 pl-3 text-right font-normal">Used</th>
            {WHO.map((s) => (
              <th key={s.key} className="py-1 pl-3 text-right font-normal">
                {s.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="tabular-nums">
          {[...weeks].reverse().map((w) => (
            <tr key={w.start} className="border-t" style={{ borderColor: "var(--border)" }}>
              <th scope="row" className="py-1 text-left font-normal whitespace-nowrap">
                {weekSpan(w)}
              </th>
              <td className="py-1 pl-3 text-right whitespace-nowrap">{usedText(w.week)}</td>
              {WHO.map((s) => (
                <td key={s.key} className="py-1 pl-3 text-right">
                  {w.week?.split ? pct(w[s.key], 1) : "—"}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function History({ data, table }: { data: Utilisation; table: boolean }) {
  const weeks = historyWeeks(data.weeks);
  const legend = SERIES.filter((s) => weeks.some((w) => w[s.key] > 0));
  return (
    <>
      <p className="mb-3 text-xs muted">
        {averageText(data.weeks, data.average_used_pct)} These weeks run from one weekly reset to the next, not from Monday.
        {data.weeks.some((w) => w.may_be_higher) &&
          " ≥ means that the last reading was hours before the reset, so the week may have ended higher."}
      </p>
      {table ? (
        <HistoryTable weeks={weeks} />
      ) : (
        <>
          <ul className="mb-2 flex flex-wrap gap-3 text-xs" aria-label="Who used it">
            {legend.map((s) => (
              <li key={s.key} className="flex items-center gap-1.5">
                <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} aria-hidden />
                {s.label}
              </li>
            ))}
          </ul>
          <HistoryChart weeks={weeks} />
        </>
      )}
    </>
  );
}

/** How full each past week of the weekly limit got, and who filled it (ADR 0050). */
export function UtilisationHistory({ weeks }: { weeks: number }) {
  const [table, setTable] = useState(false);
  const q = useQuery({
    queryKey: ["insights", "utilisation", weeks],
    queryFn: () => api.utilisation(weeks),
    placeholderData: keepPreviousData,
  });
  const data = q.data;
  return (
    <section className="card p-4" aria-labelledby="utilisation-title">
      <div className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 id="utilisation-title" className="text-sm font-medium">
          Weekly limit used <span className="muted">(per week, % of the limit)</span>
        </h2>
        {data && data.weeks.length > 0 && (
          <button className="btn ml-auto" onClick={() => setTable((t) => !t)} aria-pressed={table}>
            {table ? "Chart" : "Table"}
          </button>
        )}
      </div>
      {q.error && (
        <p className="text-sm" role="alert">
          <span aria-hidden>▲</span> Weekly limit: {q.error.message}
        </p>
      )}
      {!data && !q.error && <p className="text-sm muted">Loading…</p>}
      {data?.weeks.length === 0 && <p className="text-sm muted">No reading of the weekly limit in this period yet.</p>}
      {data && data.weeks.length > 0 && <History data={data} table={table} />}
    </section>
  );
}
