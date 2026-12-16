# 0029 — Promotion path for the v2 forecast in the near-term plan

- Status: accepted · Date: 2026-12-16 · Closes backlog T-031

## Context
Plan §6.2: promote the v2 contextual forecast only if it beats v1 on backtest pinball loss over the last 4
weeks. The owner decided (T-015 r14 Q1) to keep v1 live and only show the backtest until v2 is promoted
**by hand**. When asked how much evidence counts, the owner's answer mentioned "at least 500 points".

When this was built, the v2 model and its backtest (run r14: `predictor/contextual.py`, `forecast_fit` and
`forecast` tables, migration 0008) were on an unmerged branch. This change therefore contains only the
promotion path, behind a small interface that r14's model can implement.

## Decision
1. **Gate** (`predictor/promotion.py`, pure). v2 qualifies for a bucket when its backtest against v1:
   - is at most 24 h old;
   - covers the last 4 weeks;
   - scored at least 500 forecast slots;
   - shows a finite mean pinball loss strictly below v1's. A tie keeps v1.
2. **Promotion is by hand.** `PUT /api/forecast/model {"model": "v2"}`, or the Forecast model card on the
   dashboard. Both refuse (409) unless v2 qualifies for the 5-hour bucket, whose near-term forecast sets the
   agents' hard stops. Going back to v1 is always allowed: `{"model": "v1"}`, the card, or
   `surplus forecast-model v1`. The CLI cannot promote, because only the server can check the backtest. The choice
   is stored in the `setting` table (`forecast_model`), so no migration is needed.
3. **Checked again on every plan.** A promoted v2 forecasts a bucket only while that bucket's gate passes
   and v2 returns a valid forecast for every slot of the next 5 h: finite, 0 ≤ P50 ≤ P90 ≤ 100, right
   bucket, on the 15-minute grid. Otherwise the plan uses v1 and says why, in `/api/plan` `near_term` and
   in the timeline's "Why these numbers". The stored choice stays, so v2 comes back once it qualifies again.
4. **Only the near term.** v2 replaces the slots of the next 5 hours (`span.NEAR_TERM`), marked with basis
   `contextual`. The rest of the week keeps v1 and the whole-week span (ADR 0022), so the weekly need and
   the end-of-week sweep do not change.
5. **Seam.** `ContextualForecaster` is a protocol with `backtest(bucket)` and
   `forecast(bucket, start, end)`. It goes to `create_app(contextual=...)` and `PlanService`. Without it,
   `NoContextualModel` reports no backtest, so v1 stays live whatever is stored.

## Consequences
- On this branch, nothing changes in practice: no v2 model exists, the card says it cannot be promoted,
  and the plan is v1 as before. The simulator is unaffected.
- To make v2 promotable, r14's model must implement `ContextualForecaster` and the app must pass it in.
  `backtest()` must score the same forecast slots for both models (r12 Q1: on demand, from stored forecast
  rows). Merged as ADR 0029: 0024 was taken (runs while active), and r14's backtest is ADR 0028.
- The activity detector and the kill switch work the same way with v2. A burst that v2 under-predicts still
  stops agents within a tick.
