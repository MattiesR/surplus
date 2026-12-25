# 0021 — Weekly target: let agents fill the week up to 100%

- Status: accepted · Date: 2026-11-26 · Extended by ADR 0047 (an earlier sweep when the last 48 h are mostly closed)

## Context
The planner stopped agents at 90% of the weekly limit (ADR 0012), and in the last hours the reserve never went
below a quarter of its size. Simulated weeks ended at 83–90%. The user wants everything out of the
subscription: the week should end close to 100%.

What is at risk: the weekly limit is a hard lockout. If agents take the week to 100% and the user then needs
Claude, the user is blocked until the weekly reset, which can be days away.

## Decision
A user preference, `weekly_target` (50–100, default 90). It is set with `surplus target N`,
`PUT /api/preferences/weekly-target` or the "Weekly target" card on the dashboard.

1. **Up to 90:** the target is the weekly hard stop all week, as before.
2. **Above 90, only at the end of the week:**
   - The hard stop stays at 90% until 48 h before the weekly reset (the sweep), then rises to the target.
   - A wrong forecast early in the week can therefore never take the user's last 10%. Near the reset, a
     lockout lasts hours at most, not days.
   - The weekly reserve shrinks to 0.15 of itself instead of 0.25 (about 1.5–3% of the week at the reset).
3. **The user still comes first.** The weekly budget still subtracts the P90 forecast of the user's own use
   until the reset, the trend correction and the reserve, and the 5-hour rules are unchanged.
4. **Each automatic run gets a weekly hard stop:** the lower of the plan's weekly cap and weekly used plus the
   planned weekly surplus. A run that costs more than the 5-hour-to-weekly conversion assumed is stopped
   before it eats the user's forecast. A stricter `max_weekly_pct` in project.md still wins. Manual runs keep
   the global 90%.

## Evidence (simulator, ADR 0013)
| Target | light | heavy-weekday | irregular | User-blocked incidents |
|---|---|---|---|---|
| 90 | 90% | 83–86% | 88% | 0 |
| 100, reserve floor 0 | 99% | 90% | 97–98% | 2 in the last 45 min before a reset |
| 100, reserve floor 0.10 | 98.7% | 90% | 97.3% | 1 |
| **100, reserve floor 0.15** | **98%** | **90%** | **96.5–97%** | **0 over 216 simulated weeks** |

Each column is the average of all weeks in the run. The heavy weekday user stays near 90% because their own
weekday use leaves few free 5-hour windows. Agents use at most about 60% of a window, and only one run goes
at a time.

## Consequences
- The default stays 90 (the safer option for anyone else). Users who want the whole week used set 100.
- `make check` simulates target 100 for all profiles, and any incident fails CI.
