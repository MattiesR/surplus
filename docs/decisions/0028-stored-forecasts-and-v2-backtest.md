# 0028 — Stored forecasts and the v1/v2 backtest

- Status: accepted · Date: 2026-12-02 · Backlog T-015 (plan §6.2)

## Context
Plan §6.2 asks for a contextual v2 forecast that is promoted only if it beats the seasonal v1 on backtest
pinball loss over the last 4 weeks, with an automated backtest report in the UI. Surplus kept its forecasts
in memory only, so nobody could check afterwards what it had predicted.

## Decision
1. **Stored forecasts.** Every v1 fit (`Collector.forecast_model`, refitted hourly) stores a `forecast_fit`
   row (bucket, fit time, history days, cold start) and one `forecast` row per slot for the **next 5 hours**
   (P50, P90, basis), migration 0008. A fit is stored once (bucket + model + fit time). The 5-hour horizon
   is the window whose forecast sets agents' hard stops. It keeps the table small (about 1,000 rows a day for
   two buckets). Old fits are deleted; see 6.
2. **v2 model** (`predictor/contextual.py`): gradient-boosted quantile regression (P50 and P90) written in
   numpy, so there is no new dependency. It uses 60 depth-3 trees on 16-bin features, fitted to the
   pinball-loss gradient, with each leaf set to the q-quantile of its residuals. A tie (residual 0) has
   gradient 0, otherwise a flat start never splits.
   - Features, all known when the forecast is made: target time of day and weekday, lead (slots ahead),
     the origin's time of day, usage in the last 1/4/24 h, and this week's usage so far minus the mean of up
     to 4 past weeks at the same point.
   - The holiday flag and the calendar (ICS) signal are not included: there is no data source for either
     yet.
3. **Backtest** (`predictor/backtest.py`, pure):
   - Forecast origins every hour over the last 4 weeks, each forecasting the next 20 slots. Only observed
     slots before `now` are targets.
   - v1 is refitted at the start of each day and v2 at the start of each week (it costs more to fit), each
     on data before that point only. v2's lag features are taken at the origin. A test checks that later
     data does not change the result.
   - Score: the mean pinball loss at q 0.5 and q 0.9 (pp of the bucket) and their sum.
     `v2_better` = a lower sum over at least 500 points.
   - In addition, `v1_stored` scores the forecasts actually stored (the latest fit per slot) against what
     happened.
   - Known limit: slots backfilled from the logs (ADR 0022) are estimated with today's cost model, which is
     a small look-ahead for those slots only.
4. **Automated report.** The collector loop runs the backtest for the 5-hour and weekly buckets once every
   24 h, in a worker thread (a few seconds), and stores the scores in `forecast_backtest`.
   `GET /api/forecast/backtest` returns the latest report per bucket. The dashboard shows a "Forecast
   backtest" card.
5. **No automatic promotion.** The live plan keeps using v1 even when `v2_better` is true. v2 only forecasts
   5 hours ahead, while the plan needs the whole week. Switching the near-term forecast to v2 changes agents'
   hard stops, so that is left to the owner (safer choice: less quota risk).
6. **Retention** (added 2026-12-22, T-032). Once a day, and when the daemon starts, the collector deletes every
   fit older than **8 weeks** with all its slots (`Collector.prune_stored_forecasts`).
   - The only reader is `stored_loss`, which looks back 4 weeks, so no score changes. 8 weeks leaves room for a
     longer backtest and matches the history the models are fitted on (`FORECAST_HISTORY`).
   - Fits are deleted whole, by fit time. Superseded forecasts inside the 8 weeks are kept, because they allow
     scoring by lead time later.
   - Backtest scores (`forecast_backtest`) are kept: about 6 rows a day, and they show accuracy over time.
   - It needs no migration. The database file does not shrink; SQLite reuses the freed pages.

## Consequences
- Accuracy of the live forecast becomes visible, and v2 has a fair, look-ahead-free comparison to win.
- The `forecast` table levels off at about 55,000 rows (about 1,000 a day for 8 weeks).
- A follow-up decides whether and how a winning v2 replaces v1's next-5-hour forecast.
