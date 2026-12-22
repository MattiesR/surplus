import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, type CostModelHistory } from "../api/client";
import { familyLabel, fitStatus, perMillion } from "../lib/costModel";
import {
  costTrend,
  FAMILY_COLORS,
  historyPoints,
  measuredFamilies,
  r2Floor,
  trustedSummary,
  type HistoryPoint,
} from "../lib/costModelHistory";
import { bucketLabel } from "../lib/format";

const R2_COLOR = "var(--family-haiku)";
const TICK = { fill: "var(--text-secondary)", fontSize: 11 };
const dayFmt = (t: number) => new Date(t).toLocaleDateString(undefined, { month: "short", day: "numeric" });
const timeFmt = (t: number) => new Date(t).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

const cost = (p: HistoryPoint, family: string): string => {
  const v = p.cost[family];
  return v === undefined ? "—" : `${perMillion(v / 1e6)}${p.prior.includes(family) ? " (prior)" : ""}`;
};

interface DotProps {
  cx?: number;
  cy?: number | null;
  payload?: HistoryPoint;
}

/** A filled dot, or a hollow one for a value to trust less (low confidence, or a prior instead of a fit). */
function dot(color: string, r: number, hollow: (p: HistoryPoint) => boolean) {
  return function FitDot({ cx, cy, payload }: DotProps) {
    if (cx === undefined || cy === undefined || cy === null || !payload) return <g />;
    return hollow(payload) ? (
      <circle cx={cx} cy={cy} r={r - 0.5} fill="var(--surface-1)" stroke={color} strokeWidth={r > 3 ? 2 : 1.5} />
    ) : (
      <circle cx={cx} cy={cy} r={r} fill={color} stroke="var(--surface-1)" strokeWidth={1} />
    );
  };
}

interface TooltipProps {
  active?: boolean;
  payload?: { payload?: HistoryPoint }[];
}

/** The two charts of a bucket share a crosshair, so each tooltip shows only what its own chart plots. */
function QualityTooltip({ active, payload, threshold }: TooltipProps & { threshold: number }) {
  const p = payload?.[0]?.payload;
  if (!active || !p) return null;
  const status = fitStatus({ low_confidence: p.lowConfidence });
  return (
    <div className="card max-w-xs px-3 py-2 text-xs shadow-lg">
      <div className="mb-1 font-medium">{timeFmt(p.t)}</div>
      <div>
        <span aria-hidden style={{ color: status.color }}>
          {status.glyph}
        </span>{" "}
        {status.label}
      </div>
      <div className="flex gap-4">
        <span className="muted">R² (trusted from {r2Floor(threshold)})</span>
        <span className="ml-auto tabular-nums">{r2Floor(p.r2)}</span>
      </div>
      <div className="flex gap-4">
        <span className="muted">Windows</span>
        <span className="ml-auto tabular-nums">{p.windows}</span>
      </div>
      {p.reasons.map((r) => (
        <div key={r} className="mt-1 muted">
          {r}
        </div>
      ))}
    </div>
  );
}

function CostTooltip({ active, payload, families }: TooltipProps & { families: string[] }) {
  const p = payload?.[0]?.payload;
  if (!active || !p) return null;
  return (
    <div className="card px-3 py-2 text-xs shadow-lg">
      <div className="mb-1 font-medium">{timeFmt(p.t)}</div>
      {families.map((f) => (
        <div key={f} className="flex items-center gap-2">
          <span className="inline-block h-0.5 w-3" style={{ background: FAMILY_COLORS[f] }} aria-hidden />
          <span className="muted">{familyLabel(f)}</span>
          <span className="ml-auto pl-3 tabular-nums">{cost(p, f)}</span>
        </div>
      ))}
    </div>
  );
}

function BucketHistory({
  bucket,
  points,
  threshold,
  range,
  table,
}: {
  bucket: string;
  points: HistoryPoint[];
  threshold: number;
  range: [number, number];
  table: boolean;
}) {
  const families = measuredFamilies(points);
  const cursor = { stroke: "var(--text-secondary)" };
  // Smaller dots once daily fits would run into each other.
  const r = points.length > 45 ? 2.5 : 4;
  const xAxis = (
    <XAxis
      dataKey="t"
      type="number"
      scale="time"
      domain={range}
      tickFormatter={dayFmt}
      tick={TICK}
      axisLine={false}
      tickLine={false}
      minTickGap={32}
    />
  );
  const margin = { top: 8, right: 12, bottom: 0, left: -12 };
  return (
    <div className="min-w-0">
      <h3 className="text-sm font-medium">{bucketLabel(bucket)}</h3>
      <p className="mb-2 text-xs muted">
        {trustedSummary(points)}
        {families.map((f) => ` · ${costTrend(points, f)}`).join("")}
      </p>
      {table ? (
        <HistoryTable points={points} families={families} />
      ) : (
        <>
          <h4 className="text-xs muted">Fit quality (R²), dashed: trusted from {r2Floor(threshold)}</h4>
          <div className="h-36">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={points} margin={margin} syncId={`cost-${bucket}`} syncMethod="value">
                <CartesianGrid vertical={false} stroke="var(--grid)" />
                {xAxis}
                <YAxis domain={[0, 1]} ticks={[0, 0.25, 0.5, 0.75, 1]} tick={TICK} axisLine={false} tickLine={false} />
                <ReferenceLine y={threshold} stroke="var(--text-secondary)" strokeWidth={1.5} strokeDasharray="6 4" />
                <Tooltip content={<QualityTooltip threshold={threshold} />} cursor={cursor} />
                <Line
                  dataKey="r2Plot"
                  stroke={R2_COLOR}
                  strokeWidth={2}
                  dot={dot(R2_COLOR, r, (p) => p.lowConfidence)}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 text-xs">
            <h4 className="muted">% of the limit per million weighted tokens</h4>
            <ul className="flex flex-wrap gap-3" aria-label="Model families">
              {families.map((f) => (
                <li key={f} className="flex items-center gap-1.5">
                  <span className="inline-block h-0.5 w-3" style={{ background: FAMILY_COLORS[f] }} aria-hidden />
                  {familyLabel(f)}
                </li>
              ))}
            </ul>
          </div>
          <div className="h-36">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={points} margin={margin} syncId={`cost-${bucket}`} syncMethod="value">
                <CartesianGrid vertical={false} stroke="var(--grid)" />
                {xAxis}
                <YAxis
                  domain={[0, "auto"]}
                  tickFormatter={(v: number) => perMillion(v / 1e6)}
                  tick={TICK}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip content={<CostTooltip families={families} />} cursor={cursor} />
                {families.map((f) => (
                  <Line
                    key={f}
                    dataKey={(p: HistoryPoint) => p.cost[f] ?? null}
                    name={familyLabel(f)}
                    stroke={FAMILY_COLORS[f]}
                    strokeWidth={2}
                    dot={dot(FAMILY_COLORS[f] ?? R2_COLOR, r, (p) => p.prior.includes(f))}
                    isAnimationActive={false}
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
    </div>
  );
}

function HistoryTable({ points, families }: { points: HistoryPoint[]; families: string[] }) {
  return (
    <div className="max-h-80 overflow-auto">
      <table className="w-full text-sm">
        <thead className="muted text-left text-xs">
          <tr>
            <th className="py-1 font-normal">Fitted</th>
            <th className="py-1 pl-3 font-normal">Status</th>
            <th className="py-1 pl-3 text-right font-normal">R²</th>
            <th className="py-1 pl-3 text-right font-normal">Windows</th>
            {families.map((f) => (
              <th key={f} className="py-1 pl-3 text-right font-normal">
                {familyLabel(f)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="tabular-nums">
          {[...points].reverse().map((p) => (
            <tr key={p.t} className="border-t align-top" style={{ borderColor: "var(--border)" }}>
              <td className="py-1 whitespace-nowrap">{timeFmt(p.t)}</td>
              <td className="py-1 pl-3">
                {fitStatus({ low_confidence: p.lowConfidence }).label}
                {p.reasons.length > 0 && <div className="text-xs muted">{p.reasons.join("; ")}</div>}
              </td>
              <td className="py-1 pl-3 text-right">{r2Floor(p.r2)}</td>
              <td className="py-1 pl-3 text-right">{p.windows}</td>
              {families.map((f) => (
                <td key={f} className="py-1 pl-3 text-right whitespace-nowrap">
                  {cost(p, f)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Every stored cost-model fit per bucket: did the fit get better, and did a token's cost drift? */
export function CostModelHistoryView({ data }: { data: CostModelHistory }) {
  const [table, setTable] = useState(false);
  const buckets = useMemo(() => data.buckets.map((b) => ({ bucket: b.bucket, points: historyPoints(b.fits) })), [data]);
  // One time range for all buckets, so the charts line up.
  const times = buckets.flatMap((b) => b.points.map((p) => p.t));
  const range: [number, number] = [Math.min(...times), Math.max(...times)];
  // A single fit gives an empty range; show the day around it.
  if (range[0] === range[1]) {
    range[0] -= 43_200_000;
    range[1] += 43_200_000;
  }
  return (
    <section className="card p-4" aria-labelledby="cost-history-title">
      <div className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 id="cost-history-title" className="text-sm font-medium">
          Cost model history <span className="muted">(last {data.days} days)</span>
        </h2>
        {buckets.length > 0 && (
          <button className="btn ml-auto" onClick={() => setTable((t) => !t)} aria-pressed={table}>
            {table ? "Chart" : "Table"}
          </button>
        )}
      </div>
      {buckets.length === 0 ? (
        <p className="text-sm muted">No fit yet: the cost model is fitted once a day, when there are limit readings with usage between them.</p>
      ) : (
        <>
          <p className="mb-3 text-xs muted">
            One point per daily fit of tokens to % of a limit. Hollow points: a low-confidence fit (R² chart), or a price-ratio
            prior instead of a measured cost (cost chart). An R² below 0 is drawn at 0. A missing day means no fit was stored;
            the previous one stayed in use. Changes compare the first and the latest trusted fit.
          </p>
          <div className="grid gap-6 lg:grid-cols-2">
            {buckets.map((b) => (
              <BucketHistory
                key={b.bucket}
                bucket={b.bucket}
                points={b.points}
                threshold={data.r2_threshold}
                range={range}
                table={table}
              />
            ))}
          </div>
        </>
      )}
    </section>
  );
}

export function CostModelHistoryCard() {
  const q = useQuery({
    queryKey: ["cost-model", "history"],
    queryFn: api.costModelHistory,
    refetchInterval: 60 * 60_000,
  });
  if (q.data) return <CostModelHistoryView data={q.data} />;
  if (!q.error) return null;
  return (
    <p className="card p-4 text-sm" role="alert">
      <span aria-hidden>▲</span> Cost model history: {q.error.message}
    </p>
  );
}
