# 0022 — Forecast from the Claude Code logs, and the weekly need from whole past weeks

- Status: accepted · Date: 2026-11-26 · Closes backlog T-021

## Context
On its first day on a real machine, Surplus predicted the user would still use **655%** of the week before
the reset, so agents got nothing. There were two causes:
1. **No history.** The forecast learns from percent readings, which only exist since Surplus started (0.3
   days). In cold start, the busiest moment seen so far was projected onto every day of the week.
2. **Summed per-slot P90s.** Even with history, adding up a P90 per 15-minute slot assumes a bursty user has
   every busy moment in the same week. That gave 128% for six days, while no past week had used more than
   64%.

Yet the machine had six weeks of Claude Code logs (from 14 Oct, CLI and desktop app), already ingested as
token counts.

## Decision
1. **Log backfill.** Every completed slot from the first logged manual event that no readings cover (before
   Surplus ran, or while it was down) gets an *estimated* observation: the cost model's percent for the
   manual events in it, and 0 if there were none.
   - This uses only a trustworthy fit. The weekly fit takes weeks to become trustworthy, so until then the
     5-hour fit times the conservative conversion prior (0.2) stands in.
   - Without a trustworthy model there is no backfill.
   - Estimated slots end cold start, but they count **half** for the confidence score, because they cannot
     contain claude.ai or phone use.
2. **Weekly need from whole past weeks** (`predictor/span.py`):
   - The user's need from `now + 5 h` to the reset is the highest total in the same stretch of each
     observed past week (90% of its slots observed, 2–8 weeks). From 10 weeks on, it is the P90.
   - The next 5 h keep their per-slot P90s: over a short stretch, past weeks are often all 0, and a burst
     right now must always be covered. (Without this, the simulator blocked a user 30 minutes before a
     reset.)
   - The result never exceeds the old per-slot sum.
3. **Trend against past weeks.** The trend correction (ADR 0012) also compares this week so far with the
   most any past week had used by this point, whichever is lower.
   - Without this, a light-to-heavy switch went unnoticed, because the inflated slot forecast hid it (25
     incidents in the simulator).

## Evidence
- The simulator (`make check`) gives 0 user-blocked incidents for all profiles at targets 90 and 100, for
  more seeds, and for the light-to-heavy switch.
- On the user's machine: history 42.8 days (21.6 for confidence), need for the rest of the week 18.6 (next
  5 h) + 51.3 (the highest past week), down from 655.

## Consequences
- Logs from other machines and claude.ai use are not in the backfill. Live readings and the jump detector
  still catch them, and the trend correction scales the forecast up when this week is busier than history.
- A week in which the user is much busier than ever before still gives agents nothing until the pace drops.
  That is intended.
