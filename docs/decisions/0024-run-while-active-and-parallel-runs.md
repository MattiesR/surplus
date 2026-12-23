# 0024 — Runs while the user works, and several runs at once

- Status: accepted · Date: 2026-12-08

## Context
With the weekly target at 100 (ADR 0021) the user expects the week to end near 100%, but it does not. Two
rules held agent work back:
1. **The kill switch** (plan §7.3, ADR 0014): while the user is active, automatic runs stop, none start, and
   the plan gives the current 5-hour window no agent work (window reserve 100).
2. **One run at a time** (`max_concurrent_runs = 1`). A real run lasts at most 45 minutes and often spends
   only a few pp of the 5-hour window. One run then cannot use the room the plan has, however large.

The user asked for both to go: "allow Surplus to run when personal usage is on, allow multiple agents at
the same time".

## Options
1. Remove both rules. This is simple, but it changes the default for every user and drops a guard rail.
2. **Two opt-in settings**, off and 1 by default, shown on the dashboard and in the CLI, backed by the
   simulator.
3. Keep the rules and raise the plan's numbers (a smaller reserve). This does not help, because the limits
   are the number of runs and the time spent active, not the numbers.

## Decision
Option 2.

1. **Keep running while I work** (`surplus while-active on`, `POST /api/control/while-active`, the
   checkbox under Agent runs). This is off by default.
   - When on, the kill switch no longer stops automatic runs, and starts are allowed while the user is
     active.
   - The plan gives the current window the normal 25 pp reserve instead of all of it
     (`BudgetConfig.sharing_while_active`). The user's P90 for the window is still set aside.
   - The run's hard stop is an absolute 5-hour percentage, so the user's own use counts against it. If the
     user works harder than forecast, the run reaches its stop sooner, and it never takes more.
   - Pause still stops everything. Manual runs behave as before.
2. **Runs at once** (`surplus parallel N`, `POST /api/control/parallel`, the select under Agent runs).
   - The range is 1–4 and the default is 1 (`Settings.max_concurrent_runs`). It limits manual and
     automatic runs alike.
   - Parallel runs share one budget. Every automatic run gets the same kind of hard stop: current 5-hour
     usage + `allowed_now`. Together they never spend more than the plan allowed when the last one started.
   - A new run needs `allowed_now / (running + 1) >= 5 pp`. That share is also the room its task must fit
     (ADR 0016 size fit).
   - The same task never runs twice at once: the dispatcher skips running tasks, and preflight refuses a
     manual start.
3. **Plan room stop (new guard rail).** While automatic runs are active, the dispatcher plans on every tick.
   It stops them (`budget_exhausted`) when `allowed_now` falls to 0.
   - A run's hard stop was set by the plan at its start. Before this rule, a run that outlived a 5-hour reset
     could spend up to that old stop in the new window, beyond what the new plan allowed. Parallel runs made
     this gap matter.
   - This is cheap: the forecast and cost models are cached.
4. **The end-of-week reserve floor at target 100** rises from 0.15 to 0.20 (`TARGET_SWEEP_FLOOR`).
   - Parallel runs use the plan's room sooner. With 0.15, one simulated case went wrong: irregular profile,
     seed 3, two runs. A user who started an unpredicted session 2 hours before the reset ended 0.1 ppw
     short.
   - At 0.20, all cases below are at 0 incidents: 3 profiles × 5 seeds × 1, 2 or 4 runs × with and without
     while-active. The cost is about 0.5 pp of the week.

## Evidence (simulator, target 100)
The simulator now models parallel runs with absolute hard stops, the plan room stop and while-active
(`surplus simulate --target 100 --parallel 2 --while-active`).

With the default fast runs (4 pp5 per 15 min, up to 2 h), one run already fills the week (95–98%). The
gain shows with runs like the real ones (1 pp5 per 15 min, at most 45 min, four weeks):

| profile       | 1 run | 1 run + while active | 2 runs | 2 runs + while active | 4 runs + while active |
|---------------|------:|---------------------:|-------:|----------------------:|----------------------:|
| light         |   67% |                  72% |    96% |                   97% |                   97% |
| heavy-weekday |   89% |                  91% |    93% |                   94% |                   95% |
| irregular     |   78% |                  83% |    95% |                   96% |                   96% |

All of these runs had 0 user-blocked incidents. `test_simulator.py` pins 4 runs + while-active at target 100
for every profile, the seed-3 regression, and the gain for the heavy user.

## Consequences
- With while-active on, agents compete with the user inside the current window, within the plan's reserve.
  The user's rhythm forecast still treats agent usage as agents' (logs are tagged), so the forecast is not
  inflated.
- Each run's `spent_pct_est` comes from the 5-hour reading's change. With runs or the user working at the
  same time, it includes their use too, so a project's 7-day fair share is an overestimate. Overlapping runs
  are inflated roughly alike, so the ordering between projects holds. Exact per-run cost would need the cost
  model on each run's own tokens (since ADR 0045).
- Each run is a container with 2 CPUs and 4 GB, so 4 runs need 8 CPUs and 16 GB.
- `max_concurrent_runs` in `Settings` is now only the default for the setting.
