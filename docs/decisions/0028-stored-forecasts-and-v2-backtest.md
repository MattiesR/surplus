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
   - The holiday flag and the calendar (ICS) signal were not included at first, because there was no data source
     for either. They were added later: days off and an on-demand calendar in ADR 0049, an hourly calendar in ADR 0048.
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
- The `forecast` table levels off at about 55,000 rows (about 1,000 a day for 8 weeks), or up to twice that while v2 is live.
- A follow-up decides whether and how a winning v2 replaces v1's next-5-hour forecast.

## Amendment (2026-12-23, T-054): the live v2 forecast is stored too
Until now only v1's fits were stored, so once v2 is promoted (ADR 0029) nobody could check afterwards what
the plan had actually used.
- **What.** When v2 is live for a bucket, the slots it filled in the plan (the next 5 hours, or up to the weekly
  reset) are stored with `model='v2'` and basis `contextual`. A v2 that is not promoted, is held back by its gate
  or returns an invalid forecast stores nothing. v1's fits are stored as before, also while v2 is live.
- **How often.** At most once an hour per bucket, checked against the stored times, so a restart does not store
  early. v2 forecasts anew on every plan (each tick and page load); storing each one would fill the table. Hourly
  is also how often v1 is stored, so both models' stored forecasts are equally old when compared.
- **`ts_fitted`** is when the v2 forecast was made, not when its booster was fitted (at most daily). "Latest
  fit per slot" then means the latest forecast, as for v1. `history_days` is that of v1's current fit, which reads
  the same observations.
- **Failure.** A database error while storing is logged (`plan.v2_store_failed`) and the plan goes on: it sets
  agents' hard stops, and this is bookkeeping.
- No migration: `forecast_fit` already has the `model` column. The 8-week retention covers v2 too. `v1_stored`
  still reads only v1's rows; nothing scores the stored v2 rows yet.

## Amendment (2026-12-23, T-090): the stored v2 forecasts are scored
The daily backtest also scores the stored v2 rows, as `v2_stored`, the same way as `v1_stored`: the latest stored
forecast per slot against the completed, observed slots of the last 4 weeks. The dashboard card shows it as "v2 as stored".
- **Only when there is something to score.** A bucket without stored v2 forecasts in those 4 weeks gets no `v2_stored`
  row, so the card does not change for a user who never promoted v2.
- **It decides nothing.** The promotion gate (ADR 0029) and `v2_better` still read only `v1` and `v2`, which are
  scored on the same slots. `v2_stored` covers only the time v2 was live and `v1_stored` all of it, so their
  losses are not comparable. The card says so.
- After v2 is demoted or held back, its last stored forecast still covers up to 5 hours that the plan forecast with v1.
  Those slots are scored too: they measure v2's forecast, not what the plan used.
- No migration: `forecast_backtest.model` is free text. A bucket with such rows stores one more row a day.
