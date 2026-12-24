# 0046 — A session in progress is assumed to go on

- Status: accepted · Date: 2026-12-23 · Backlog T-100 · Extends ADR 0012 and ADR 0024
- 0044 and 0045 are left free for decision records on branches that were not merged yet.

## Context
ADR 0043 measured a gap that `make check` did not cover: at target 100, with 4 parallel runs that go on while the
user works, the irregular user was blocked in 3 of 40 simulations (seeds 19-21), each time in the last 15
minutes before the weekly reset and by 0.1-0.15 pp of the week.

All three have the same cause. The user starts 2-3.5 h before the reset, at an hour the forecast has hardly
seen. The per-slot P90 does not know that a session is going on, so each forecast slot that passes gives its
room back to the agents, who spend it at once next to a user who is still working. By the end only the
end-of-week reserve (about 2 pp) was left to pay for the rest of the session. With one run and no while-active
nothing new starts during the session, so the same seeds were clean.

## Decision
While the user is active, their pace is assumed to go on for 3 hours (`predictor/session.py`, pure).

1. **Pace**: the mean 5-hour usage per 15-min slot over the slots of the last hour in which the user used
   anything. The weekly pace is that times the 5-hour → weekly conversion.
2. **Floor**: no slot in the next 3 h is forecast below the pace, in either limit. It can only raise a forecast, so it
   only ever takes room from agents (property test). Reserves, caps and hard stops do not change.
3. **Live**: `PlanService` measures the pace from fresh observations (the ones behind the forecast can be an hour
   old), only while the activity detector says the user is active. Without readings the pace is 0 and the plan is
   what it was. Without any cost model all usage counts as the user's (ADR 0011), agents' too: the pace is then too
   high, which is the safe side.
4. The plan gives the reason: "you are working now: your pace of 3.0 pp per 15 min is kept free for the next 3 h".

## Measured
Simulator, target 100, 2 weeks per simulation. "4 runs" means 4 parallel runs with while-active.

| Case | Simulations | Blocked before → now | Week used before → now |
|---|---|---|---|
| irregular, 4 runs, seeds 1-40 | 40 | 3 → 0 | 97.8% → 97.8% |
| the same, balanced forecast (P75) | 40 | 2 → 0 | 97.8% → 97.8% |
| the same, quiet 22-07 | 40 | 3 → 0 | 97.8% → 97.8% |
| the same, quiet 18-08 | 40 | 2 → 1 | 96.3% → 96.2% |
| heavy-weekday, 4 runs | 40 | 0 → 0 | 97.2% → 97.2% |
| light, 4 runs | 40 | 0 → 0 | 97.9% → 97.9% |
| irregular, 4 runs, **new seeds 41-200** | 160 | 3 → 3 | 97.8% → 97.7% |

The last row was run after the rule was chosen, on seeds nobody had looked at.

## What remains
- **A session larger than the reserve** (seeds 100, 102 and 168). The agents had already stopped, and the user then
  needed 2.7-5.2 pp of the week where about 2 pp was kept. This is not about parallel runs: 102 and 168 are
  blocked with one run as well. Only a larger end-of-week reserve helps. A floor of 0.30 instead of 0.20 (3 pp
  instead of 2) clears all three, and costs 0.8-1.0 pp of the week. That trades against the owner's wish to end the
  week at 100% (ADR 0021), so `TARGET_SWEEP_FLOOR` is unchanged and the owner is asked.
- **One slot 0.4 pp of a 5-hour window short** (seed 38, quiet 18-08; the case ADR 0043 mentions).

## Rejected
- No agent work next to an active user in the last 5 h, or a larger reserve (0.30) only while they are active. Both
  cleared seeds 1-60 too, but cost about 0.2 pp of the week, against less than 0.1.
- A horizon of 2 h or 5 h: the same result on seeds 10-39. 3 h is the longest session of the irregular profile.

`test_simulator.py` pins seeds 19-21, with and without the rule, so the test fails if the seeds stop testing it.
