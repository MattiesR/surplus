import type { Check } from "../api/client";

const STATUS = {
  ready: ["●", "var(--status-good)", "Ready"],
  needs_user: ["▲", "var(--status-warning)", "Needs you"],
  not_checked: ["○", "var(--text-secondary)", "Not checked"],
} as const;
const RESULT = {
  met: ["✓", "var(--status-good)", "Met"],
  not_met: ["✕", "var(--status-critical)", "Not met"],
  not_checked: ["○", "var(--text-secondary)", "Could not check"],
} as const;

function Mark({ of: [icon, color, label] }: { of: readonly [string, string, string] }) {
  return (
    <span className="whitespace-nowrap">
      <span aria-hidden style={{ color }}>
        {icon}
      </span>{" "}
      {label}
    </span>
  );
}

/** The verdict in two words, for lists. */
export function CheckMark({ check }: { check: Check | null }) {
  return check && <Mark of={STATUS[check.status]} />;
}

/** What a second agent found when it tried the finished work (ADR 0064). */
export function CheckResult({ check }: { check: Check | null }) {
  if (!check) return null;
  const lists = [
    ["Still wrong, or for you to decide", check.problems ?? []],
    ["Fixed by the checker", check.fixed ?? []],
  ] as const;
  return (
    <section className="card space-y-3 p-4 text-sm" aria-label="Check by a second agent">
      <h2 className="text-base font-semibold">
        <Mark of={STATUS[check.status]} />
      </h2>
      <p>{check.summary}</p>
      {(check.points ?? []).length > 0 && (
        <ul className="space-y-2">
          {(check.points ?? []).map((p, i) => (
            <li key={i} className="break-words">
              <span className="font-medium">
                <Mark of={RESULT[p.result]} />: {p.point}
              </span>
              {p.proof && <span className="block muted">{p.proof}</span>}
            </li>
          ))}
        </ul>
      )}
      {lists.map(
        ([title, items]) =>
          items.length > 0 && (
            <div key={title}>
              <h3 className="font-medium">{title}</h3>
              <ul className="ml-4 list-disc break-words">
                {items.map((x, i) => (
                  <li key={i}>{x}</li>
                ))}
              </ul>
            </div>
          ),
      )}
      <p className="text-xs muted">
        Checked by a second agent that did not see how the first one worked.
        {check.spent_pct != null && ` It used about ${check.spent_pct.toFixed(1)} pp of the 5-hour window.`}
      </p>
    </section>
  );
}
