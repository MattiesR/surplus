# 0047 — Insights: weekly utilisation history

- Status: accepted · Date: 2026-12-23

## Context
Plan §11 lists the utilisation history for the Insights page, and goal G2 of the plan is that weekly utilisation rises. The
dashboard shows only the current week, so nobody can see whether the weeks end fuller than before.

## Decision
1. **A week here runs from one weekly reset to the next,** unlike the calendar weeks of the agent work below it (ADR 0046).
   The percentage starts at 0 again at the reset, so a calendar week has no single percentage. Weeks come from the resets
   Claude reported (`reset_watcher.weekly_windows`). When Claude moved a reset, the week ends there. The page says so.
2. **A week is as full as its highest reading.** Usage only rises until the reset, and a late or repeated reading can be lower.
   Only readings that came with that week's own reset time count: an idle status line can repeat last week's percentage, and
   a percentage the user typed in has no reset time.
3. **Nothing is guessed.** A week without a reading is an empty place in the chart, not 0%, and is not in the average. If the
   last reading was more than 5 hours before the end, a whole 5-hour window could have gone unseen: the week shows "≥".
4. **Who used it** is the dashboard's split (ADR 0045), scaled to add up to the week's percentage. A week without a surface
   breakdown has no split and is drawn grey.
5. **Computed on request, nothing stored:** `surplus/utilisation.py` (pure), `GET /api/insights/utilisation?weeks=8` (1-52). It
   is its own endpoint, so new readings refresh this chart without computing the agent work again. No migration.

## Consequences
- The two parts of the page use different weeks, so their columns do not line up exactly.
- The average counts a week that an early reset cut short like any other week, and a "≥" week with what was read.
- The weekly target is not drawn: past targets are not stored, and today's says nothing about older weeks.
- A year takes about 0.3 s with 34,000 readings and 150,000 usage events.
- The backtest and the cost-model fit stay on the dashboard for now.
