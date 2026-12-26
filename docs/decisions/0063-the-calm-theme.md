# 0063 — The Calm theme

- Status: accepted · Date: 2026-12-26 · Mockup: `docs/design/themes/index.html`

## Context
The Dashboard showed about twenty cards with equal weight: limits, plan, settings and model checks. The user chose the Calm mockup, with
Mission control's timeline in the fold-out plan.

## Decision
1. The Dashboard answers three questions: how much is free for agents (`weekly.surplus`), what needs the user, and what works now. The plan
   and the limits are in two folds. Without a plan, the large number is what is used.
2. Everything the user sets, and the checks behind the forecast, moved unchanged to `/settings`.
3. "Needs you" always lists open questions and finished runs. "Agents are idle" and proposed tasks still come only from the server.
4. The timeline is in % of the *weekly* limit, for the past and the plan, so both have one scale. The table keeps the 5-hour numbers.
5. What is kept for the user is a busy case (P90) per window. Per day we show the busiest window, never the sum: on real data the sum was
   140% of a week, while 18% is kept.
6. The theme follows the system's light or dark mode. A choice of themes comes when there is a second one.
7. Figtree is served by Surplus itself (`frontend/src/fonts/`, SIL OFL 1.1).

## Consequences
- The Inbox shows one question at a time; the others are listed below it.
- On a phone, Ask and Settings are at the top and the four pages are at the bottom. Insights is reached from Projects and the Dashboard.
