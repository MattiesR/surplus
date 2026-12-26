# 0031 — r14's v2 model on the promotion path

- Status: accepted · Date: 2026-12-21 · Closes backlog T-038 (owner decision T-031 r17 Q1: A)

## Context
ADR 0029 built the promotion path behind the `ContextualForecaster` seam, but nothing implemented it:
`create_app` passed no model, so `NoContextualModel` kept v1 live whatever the user chose. r14's v2 model
(`predictor/contextual.py`) and its daily backtest (ADR 0028) are now on main. Two gaps stood between them:

- the stored backtest run had no `BacktestScore` view, and
- it did not record which slots it scored. Its `period_start` is always 4 weeks back, even when there is
  only a few days of data, so the gate's "covers the last 4 weeks" check could not be answered honestly.

## Decision
1. **Coverage is stored.** `backtest()` records the start of the first and the end of the last slot both
   models were scored on (`scored_start`, `scored_end`). Migration 0009 adds them as nullable columns to
   `forecast_backtest`.
2. **Gate input** (`promotion.score_from_report`, pure). The window is the scored stretch. Points are the
   (origin, slot) pairs both models were scored on (the owner's minimum of 500 points). The losses are the
   mean of the P50 and P90 pinball losses. A report without both scores maps to no score. A report stored
   before migration 0009 gets an empty window. It cannot qualify, so v2 is held until the next daily
   backtest (the safer choice).
3. **Live forecast** (`contextual.forecast_slots`, pure). It forecasts every slot from the one containing
   `start` up to `end`, with lag features from the completed slots before it, the same as the backtest. If
   readings stopped, the missing slots count as no usage, as they do in the backtest. P50 and P90 are capped
   at 100. The slots are marked `contextual`.
4. **Adapter** (`collector/contextual.py`, `CollectorContextual`):
   - `backtest(bucket)` reads the latest stored run.
   - `forecast` refits the booster on the collector's observations and `backtest_boost` at most once every
     24 h. The backtest refits it weekly, so the live model is never staler than the one it scored.
   - A fit takes about 0.6 s on 8 weeks of data. The plan only asks for a forecast when the user promoted v2
     and its gate passes, so while v1 is live nothing is fitted.
5. **Wiring.** `create_app` passes `CollectorContextual(collector)` unless a test injects another model.
   `GET /api/forecast/backtest` `live_model` now says `v2` when the user promoted it and the 5-hour gate
   passes. Before, it always said `v1`.

## Consequences
- v2 can now be promoted by hand, from the dashboard or `PUT /api/forecast/model`, once a daily backtest
  shows it winning over the last 4 weeks. Every rule of ADR 0029 still applies on every plan: v2 only for
  the next 5 h, only while its backtest is fresh (≤ 24 h) and winning, otherwise v1 with the reason shown.
- The backtest runs once a day and the gate wants it at most 24 h old. A late daily run can leave v2 held
  for a short while. That is safe: the plan uses v1. (2026-12-27: it now runs every 23 h, because "once a day" held v2 back every day.)
- No runner, sandbox or chat code changed. The simulator does not use the live plan, so it is unaffected.
