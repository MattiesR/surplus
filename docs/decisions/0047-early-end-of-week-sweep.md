# 0047 — The end-of-week sweep starts earlier when the last 48 hours are mostly closed

- Status: accepted · Date: 2026-12-23 · Extends ADR 0021 and ADR 0043

## Context
Above a weekly target of 90, agents may only pass 90% in the last 48 h before the weekly reset, and the weekly reserve only
shrinks then (the sweep, ADR 0021). When quiet hours or holiday mode close most of those 48 h, agents cannot use them, and
the week ends well below the target. ADR 0043 left this open.

## Decision
1. **The sweep needs 20 h of open time.** If at least 20 of the last 48 h are open, nothing changes. Otherwise it starts at
   the moment from which 20 h are open until the reset. The start moves gradually: one hour less open time starts the sweep
   one open hour earlier, so there is no jump at "mostly".
2. **Never more than 96 h before the reset.** This bounds how early the user's last 10% can be used.
3. **The hard stop and the reserve move together.** The hard stop rises to the target when the sweep starts, and the reserve
   shrinks in the same hourly steps, spread over the longer sweep. Raising only the hard stop would change nothing: the full
   reserve is at least 10 points, which keeps agents below 90 by itself. The reserve still follows the real time to the
   reset, not the open time, because the user can need Claude in closed hours too.
4. **The start does not move during the week.** Closed time is counted over the whole 96 h, also the part already past
   (`planner.sweep_length`, pure; the plan service passes those stretches). If the user changes quiet hours or a holiday
   ends, the start is computed again. It can then be later, and agents stop at 90% until it is reached.
5. The plan says it: a reason with the start and why, and `sweep_hours` in the `plan.computed` log line.

The user's forecast, the size of the reserve at the end, and the 5-hour rules do not change. With a target up to 90 the
hard stop stays where it is all week; only the reserve shrinks earlier.

## Measured
How full the week ended in the simulator (reset on Wednesday 20:00): target 100, 2 weeks, one run at a time; light and
heavy-weekday over 10 seeds, irregular over 40. "Before" is the fixed 48 h.

| Closed | Open in the last 48 h | light | heavy-weekday | irregular |
|---|---|---|---|---|
| tue 12:00 - wed 24:00 | 16 h | 91.3% → 91.8% | 88.8% → 89.4% | 90.3% → 90.9% |
| mon 20:00 - wed 24:00 | 0 h | 88.7% → 91.7% | 87.3% → 88.6% | 87.9% → 90.4% |
| mon 00:00 - wed 24:00 | 0 h | 88.7% → 90.9% | 86.9% → 89.1% | 86.9% → 88.8% |

**User-blocked incidents.** None in these 180 simulations, before or after. With 4 parallel runs that go on while the user
works, the irregular user (120 simulations) is blocked in one, before and after, in the same slot: 0.44 pp of a 5-hour
window, five days before the reset. That is the existing gap of ADR 0043.

**Why 20 h and not 24 h.** 24 h ended these weeks up to 0.6 points fuller. But it also changed a daily 18-08 schedule (20 of
the last 48 h open), where it gained at most 0.6 points and blocked the irregular user with 4 runs in 3 instead of 2 of 40
simulations: the reserve reached its smallest size a few hours sooner. With 20 h that schedule is exactly as before. The
threshold was chosen on these same seeds, so it is a cautious choice and not a proof.

**Rejected.** At most 72 h: about 2 points less when three days are closed (2 seeds). A reserve that shrinks with the open time: it would be
smallest long before the reset, while the user can still work (not simulated).

Try it: `surplus simulate --target 100 --weeks 2 --quiet-hours 'mon 20-24; tue 0-24; wed 0-24'`.

## Consequences
- The end of ADR 0021's promise changes for these weeks: if the forecast is wrong after an early sweep start, the user can be
  locked out for longer than 48 h, at most 96 h. The forecast of the user's own use and the reserve still come off first.
- The week can still end below the target, because the reserve is larger while agents may work than in the last hours.
