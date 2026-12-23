# 0043 — The window planner knows quiet hours and holiday mode

- Status: accepted · Date: 2026-12-23 · Extends ADR 0012 and ADR 0030

## Context
ADR 0030 left the planner unaware of quiet hours: it put agent work into windows in which the dispatcher then
refused to start anything. The back-loading weight made this worse, because it saves the week's room for the
windows just before the weekly reset. When those are quiet, the room is lost.

## Decision
1. **Input.** `optimizer/quiet.blocked_spans` turns the stored modes into closed stretches from now until the
   weekly reset, slot by slot in local time. It follows the same rule as `check_modes`: a holiday that allows
   runs lifts quiet hours, one that blocks them closes the whole range. A test compares the two, also across
   DST changes. The planner only sees the stretches and stays pure.
2. **Room per window.** A window without open time gets nothing. A *later* window that is partly closed offers
   its open share of the room. The *current* window keeps all its room while it is open: what is left is used
   now or not at all.
   Every window first keeps what the plan would give it without closed time, as far as that fits; only the rest
   moves to windows with room left. So closed time never takes room from an open window (property test).
3. **`allowed_now` is 0 while agents are blocked now.** The current window may still show room for later on.
4. **Nothing else changes.** The weekly budget, the user's forecast, the reserves and the hard stops are the
   same, so planning around quiet hours only moves agent work and never adds to the week's room. The dispatcher
   still enforces the modes by itself (ADR 0030).
5. The plan says it: a reason per window ("quiet hours for 3 of its 5 h") and one for the week ("automatic runs
   may work 70 of the 168 h until the weekly reset"); `/api/plan` has `blocked_now` and `open_share` per window.

## Measured
How full the week ended in the simulator: target 100, 2 weeks, one run at a time; light and heavy-weekday over
10 seeds, irregular over 40 (last row: 20). "Before" is a planner that does not know the quiet hours.

| Closed | light | heavy-weekday | irregular |
|---|---|---|---|
| 22-07 daily | 97.9% → 97.9% | 93.0% → 95.1% | 97.2% → 97.3% |
| 18-08 daily | 90.3% → 97.3% | 84.9% → 91.6% | 90.0% → 95.5% |
| mon-fri 08-20 | 93.7% → 96.1% | 94.0% → 94.5% | 94.0% → 95.7% |
| tue 12:00 - wed 24:00 | 85.5% → 91.3% | 86.2% → 88.8% | 85.3% → 90.0% |

**User-blocked incidents.** None with one run at a time, before or after. With 4 parallel runs that go on while
the user works (ADR 0024), the irregular user is blocked for one slot in rare weeks, *also without quiet hours*:
3 of 40 simulations (seeds 19-21), which the seeds in `make check` do not cover. Over the first three rows and 40
seeds, both numbers of runs, it was 4 of 240 simulations before and 5 of 240 after (the extra one is 0.4 pp of
a 5-hour window short). This ADR does not fix that existing gap.

**Rejected.** Spreading the week over the reduced room in one step was as full, but caused 4 incidents in 96
simulations where the old planner had none. Asking an extra margin of moved work lost up to all of the gain
and did not remove the incidents.

Try it: `surplus simulate --target 100 --weeks 2 --quiet-hours 'mon-sun 18-24; mon-sun 0-8'`.

## Consequences
- Work moves to earlier windows when the end of the week is closed, so agents are busier in the open hours.
- The weekly cap still only rises above 90 in the last 48 h (ADR 0021). When most of those are closed, the
  week can end below a target of 100; the plan then says how much will go unused.
  ADR 0047 lets the sweep start earlier in that case.
- The open share assumes agents spend evenly over a window. The plan is recomputed all the time, so an error
  only shifts work between windows; the window's own limits always hold.
