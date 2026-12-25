# 0038 — A question in a chat does not stop running agents

- Status: accepted · Date: 2026-11-28 · Backlog T-022 · Amends ADR 0014 §3, ADR 0024 and plan §7.3
- Written as 0023 on its branch; renumbered when it was merged, because 0023 is the help chat.

## Context
The kill switch (ADR 0014) wrapped up every automatic run as soon as the activity detector saw manual
Claude use: any Claude Code event in the last 10 minutes, or a 5-hour jump the logs cannot explain (claude.ai
chat). Asking Claude one question was enough to stop an agent in the middle of its task. Its work was kept,
but it then waited for review or a continuation. The user asked: "Asking chat should come from manual budget.
However it shouldn't stop work of current surplus agents."

An automatic run already leaves the user's room free. Its 5-hour hard stop is absolute: usage at its start
+ `allowed_now` (ADR 0017). `allowed_now` is what is left after the user's P90 forecast for the window, the
25 pp window reserve and the 85% hard stop. The run's weekly stop is usage + the week's surplus, so it stays
below the user's weekly forecast and reserve (ADR 0021). The runner checks both on every reading, including
the `rate_limit_event`s in the run's own stream.

## Decision
1. **While the user is active, no automatic run starts.** This is unchanged. The planner still gives the
   current window no room (`window_reserve` = 100 when active).
2. **Running agents keep working** inside their hard stops. The user's question is paid from the room above
   those stops (their P90 forecast + reserve). That room was set aside for them, and the agent never spends
   it. Since the stops are absolute, the user's spend also brings the agent's stop closer. A long session
   can therefore end the run early at its hard stop (`budget_exhausted`, continuable), never later.
3. **Except without fresh readings.** If no fresh reading with reset times exists (`resets_fresh` is false),
   the hard stops cannot see what the user spends. Runs with `trigger = "auto"` then wrap up as before
   (`user_active`).
4. A global pause still stops every run. Runs the user started by hand are not touched by the kill switch
   (ADR 0014).
5. The simulator follows suit. A run's 5-hour stop is absolute, and a run keeps going while the user is
   active. It still has 0 user-blocked incidents for all three profiles, more seeds and target 100.

## Together with newer rules (added at the merge)
- **While-active** (ADR 0024) now decides about new starts. Off (the default): none start while the user is
  active, and running ones go on as described here. On: new ones start too.
- **Plan room** (ADR 0024): the dispatcher re-plans every tick for running automatic runs, also while the user
  is active, and stops them when the plan has no room left. For this the current window keeps its normal 25 pp
  reserve instead of 100, or the user's activity alone would stop every run. A run that outlives a 5-hour reset
  is therefore still held to the new window's plan.
- **Quiet hours and holiday mode** (ADR 0030) wrap up running automatic runs, whether the user is active or not.
- **Parallel runs** (ADR 0024) all keep going and share their absolute hard stops.
- Simulator: 0 incidents for 3 profiles × 5 seeds × 1, 2 or 4 runs × targets 90 and 100 (four weeks each).

## Consequences
- Phase 4's DoD line "the kill switch pauses within 60 s of manual activity" now means *new* automatic runs
  are held back within one tick. Running agents are wrapped up within one tick only when readings are stale.
- The user's own usage still counts as manual usage everywhere: the forecast, the split and the next plan.
- If the user wants their spend not to shorten the agent's run (raise the agent's stop by the manual spend
  since it started, up to the user's reserved room), that is a follow-up. It spends more of the window, so
  it is not done without the user's say.
- Every run, automatic or started by hand, that goes on next to an active user is marked (T-023, `run.kept_going_at`): the first
  sign of activity since its agent started. The run page and the dashboard show it; no decision reads it.
