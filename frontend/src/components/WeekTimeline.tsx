import { useEffect, useRef, useState } from "react";
import type { Run, SeriesPoint } from "../api/client";
import { pct } from "../lib/format";
import type { PlanWindow } from "../lib/plan";
import { Link } from "../lib/router";
import { type Bin, midnights, weekBins, weekLanes } from "../lib/week";
import { runTone } from "./Runs";

const minutes = (ms: number) => `${Math.max(1, Math.round(ms / 60_000))} min`;
const binText = (b: Bin) =>
  `${b.label}, ${b.planned ? "planned" : "used"}: you ${pct(b.you, 1)}, agents ${pct(b.agents, 1)} of the week${b.reason ? ` (${b.reason})` : ""}`;

const KEY = [
  ["u-you", "You, all apps"],
  ["u-agents", "Agents"],
  ["u-kept", "Kept for you"],
  ["u-free", "Planned for agents"],
] as const;

/** Use, plan and runs of this week on one time axis. The table next to it has the same numbers. */
export function WeekTimeline(props: {
  points: SeriesPoint[];
  windows: PlanWindow[];
  perFive: number;
  runs: Run[];
  names: Map<string, string>;
  weekStart: number;
  weekEnd: number;
  now: number;
}) {
  const { weekStart, weekEnd, now, names } = props;
  const [detail, setDetail] = useState("");
  const scroller = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // On a phone the week is wider than the screen: open at the "now" line.
    const el = scroller.current!;
    el.scrollLeft = el.querySelector<HTMLElement>(".tl-now")!.offsetLeft - el.clientWidth / 2 + 96;
  }, []);
  const bins = weekBins(props.points, props.windows, props.perFive, weekStart, now);
  const lanes = weekLanes(props.runs, weekStart, now);
  const top = Math.max(5, Math.ceil(Math.max(0, ...bins.map((b) => b.you + b.agents)) / 5) * 5);
  const x = (t: number) => `${(((t - weekStart) / (weekEnd - weekStart)) * 100).toFixed(3)}%`;
  const width = (from: number, to: number) => x(weekStart + Math.max(0, Math.min(to, weekEnd) - from));
  const days = midnights(weekStart, weekEnd);
  const lines = (
    <>
      {days.map((d) => (
        <span key={d} className="tl-day" style={{ left: x(d) }} />
      ))}
      <span className="tl-now" style={{ left: x(now) }} />
    </>
  );
  return (
    <figure>
      <ul className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-sm" aria-label="Legend">
        {KEY.map(([look, label]) => (
          <li key={look} className="flex items-center gap-1.5">
            <span className={`swatch ${look}`} aria-hidden />
            {label}
          </li>
        ))}
      </ul>
      <div ref={scroller} className="overflow-x-auto">
        <div className="tl">
          <div className="tl-row">
            <span className="tl-label">
              Per 5 hours
              <br />
              top is {top}%
              <br />
              of the week
            </span>
            <div className="tl-track" role="img" aria-label="Use so far and the plan, per 5-hour window. Choose Table for the numbers.">
              {lines}
              {bins.map((b) => (
                <div
                  key={`${b.start}-${b.planned}`}
                  className="tl-bar"
                  style={{ left: x(b.start), width: width(b.start, b.end) }}
                  title={binText(b)}
                  onMouseEnter={() => setDetail(binText(b))}
                  onClick={() => setDetail(binText(b))}
                >
                  <span className={b.planned ? "u-free" : "u-agents"} style={{ height: `${(b.agents / top) * 100}%` }} />
                  <span className={b.planned ? "u-kept" : "u-you"} style={{ height: `${(b.you / top) * 100}%` }} />
                </div>
              ))}
            </div>
          </div>
          {lanes.map((lane) => (
            <div key={lane.projectId} className="tl-row">
              <span className="tl-label" title={names.get(lane.projectId) ?? lane.projectId}>
                {names.get(lane.projectId) ?? lane.projectId}
              </span>
              <div className="tl-track" style={{ height: `${lane.rows * 1.05 + 0.5}rem` }}>
                {lines}
                {lane.runs.map(({ run, start, end, row }) => {
                  const text = `${run.name} ${run.task_title ?? ""}: ${runTone(run).label}, ${minutes(end - start)}`;
                  return (
                    <Link
                      key={run.id}
                      href={`/runs/${run.id}`}
                      className="tl-run"
                      style={{ left: x(start), width: width(start, end), top: `${row * 1.05 + 0.35}rem` }}
                      title={text}
                      aria-label={text}
                      onMouseEnter={() => setDetail(text)}
                      onFocus={() => setDetail(text)}
                    />
                  );
                })}
              </div>
            </div>
          ))}
          <div className="tl-row" aria-hidden>
            <span />
            <div className="tl-axis">
              {days.map((d) => (
                <span key={d} style={{ left: x(d) }}>
                  {new Date(d).toLocaleDateString(undefined, { weekday: "short" })}
                </span>
              ))}
            </div>
          </div>
        </div>
      </div>
      <figcaption className="mt-1 min-h-10 text-sm muted">
        {detail || "The vertical line is now. Point at a bar or a run for its details; a run opens when you press it."}
      </figcaption>
    </figure>
  );
}
