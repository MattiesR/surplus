# 0023 — Quiet hours and holiday mode for automatic runs

- Status: accepted · Date: 2026-12-08

## Context
Plan §7.3 lists "quiet and holiday modes" among the dispatcher's hard rules; ADR 0014 deferred them (the
per-project share caps were done in task selection, ADR 0016). The plan does not say what either mode does.
Implementation: `optimizer/quiet.py` (pure), `optimizer/guard_rails.guard(modes_block=…)`, `dispatcher.py`,
`preferences.py`, `api/control.py`, `surplus quiet|holiday`, the dashboard's "Quiet hours and holiday" card.

## Decision
1. **Quiet hours** are a weekly schedule in local time, in the working-hours format (`mon-sun 22:00-24:00;
   mon-sun 00:00-07:00`), stored in the `setting` table (`quiet_hours`). Inside them no automatic run
   starts, and automatic runs that are going wrap up (exit reason `paused`, so they are continuable, as with
   a global pause). The safer reading: "quiet" means Surplus does nothing on its own.
2. **Holiday mode** is a date range (local days, both included, at most 92 days) with one choice:
   - *block* (the default): no automatic runs for the whole range, and running ones wrap up;
   - *allow*: automatic runs may start at any hour while the user is away, quiet hours included.
   Every other rule still applies in both cases: the opt-in (ADR 0017), the global pause, the kill switch,
   fresh reset times, the plan's `allowed_now` and the hard stops. Holiday mode does **not** change the
   forecast or the budget; the planner still reserves room for the user's usual usage.
3. **Only automatic runs are affected.** Runs the user starts by hand keep going and can start at any time,
   as for the kill switch (ADR 0014). A global pause still stops everything.
4. **Order** in `guard()`: pause → kill switch → quiet/holiday stops → opt-in → quiet/holiday block → the
   remaining checks. Quiet/holiday stops apply even when automatic runs were just turned off, so a running
   automatic run never outlives quiet hours.
5. A stored quiet-hours value that no longer parses counts as quiet all week (the safe side); a holiday that
   is over counts as none.
6. The dashboard shows the state in the "Agent runs" headline ("Quiet hours: no automatic runs until 07:00",
   "Holiday: …") and in a card where both are set; `GET /api/control` reports `quiet_now`, `quiet_until`,
   `holiday_*` and `modes_block`. CLI: `surplus quiet 'mon-sun 22-24'|none`, `surplus holiday FIRST [LAST]
   [--allow-runs]|off`.

## Consequences
- The planner does not know about quiet hours: the live plan may show agent blocks inside them, and the
  dispatcher simply refuses to start there. Teaching the planner (so it shifts room to allowed windows)
  is a follow-up.
- Kill-switch-like latency: quiet hours take effect on the next tick (≤ 60 s), or at once when they are
  saved from the dashboard or API.
