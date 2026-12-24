"""The live v2 contextual model behind the promotion path (plan §6.2, ADR 0029, ADR 0031). An adapter: it
reads the stored backtest and the user's observations through the collector and leaves the maths to the
pure `predictor.contextual` and `predictor.promotion` modules.

- `backtest(bucket)`: the latest stored v1-vs-v2 backtest run (daily, `Collector.run_backtests`) as the
  gate's `BacktestScore`.
- `forecast(bucket, start, end)`: v2's per-slot forecast from `start`, with lag features from the
  observations up to now. The booster is refitted on the collector's observation history at most every
  `REFIT_EVERY` (the backtest refits it weekly, so the live model is never staler than the one scored), and
  at once when the user's days off or on-demand calendar changed (ADR 0049).
- **The hourly calendar** (opt-in, ADR 0048) is used only if the latest backtest scored v2 with this same
  calendar and it did better than without. `forecast` follows the choice the last `backtest` made, so the gate
  always judged the variant that is live. If the calendar drops out in between, there is no forecast, and the
  plan uses v1 until it asks for the backtest again (at most 15 minutes).

The plan only asks for a forecast after the user promoted v2 and while its backtest qualifies, so nothing
is fitted while v1 is live.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta

import structlog

from surplus.collector.service import Collector
from surplus.predictor.backtest import V2_CALENDAR
from surplus.predictor.baseline import SlotForecast
from surplus.predictor.context import ForecastContext
from surplus.predictor.contextual import ContextualModel, UsageSeries, fit_contextual, forecast_slots
from surplus.predictor.promotion import BacktestScore, score_from_report

log = structlog.get_logger(__name__)

REFIT_EVERY = timedelta(hours=24)


class CollectorContextual:
    """`ContextualForecaster` for the live app, backed by the collector's store and observations."""

    def __init__(self, collector: Collector, refit_every: timedelta = REFIT_EVERY) -> None:
        self.collector = collector
        self.refit_every = refit_every
        # With what each was fitted on: the hourly calendar, and the days off and on-demand calendar.
        self._models: dict[str, tuple[tuple[str | None, ForecastContext], ContextualModel]] = {}
        self._variants: dict[str, str] = {}

    def backtest(self, bucket: str) -> BacktestScore | None:
        report = self.collector.backtest_report(bucket)
        if report is None:
            return None
        variant = report.v2_variant(calendar=self.collector.scored_calendar() is not None)
        self._variants[bucket] = variant
        return score_from_report(report, variant)

    def forecast(self, bucket: str, start: datetime, end: datetime) -> Sequence[SlotForecast] | None:
        now = self.collector.clock.now()
        observations = self.collector.user_observations(bucket)
        context = self.collector.forecast_context()
        series = UsageSeries.build(observations, now, self.collector.settings.tz(), context)
        source: str | None = None
        if self._variants.get(bucket) == V2_CALENDAR:
            calendar = self.collector.scored_calendar()
            if calendar is None:
                log.info("forecast.v2_calendar_missing", bucket=bucket)
                return None
            source, busy = calendar
            series = replace(series, busy=busy)
        inputs = (source, context)
        fitted_on, model = self._models.get(bucket, (inputs, None))
        if (
            model is None
            or fitted_on != inputs
            or now - model.fitted_at >= self.refit_every
            or model.fitted_at > now
        ):
            model = fit_contextual(bucket, series, now, self.collector.backtest_boost)
            self._models[bucket] = (inputs, model)
            log.info(
                "forecast.v2_fitted",
                bucket=bucket,
                samples=model.n_samples,
                slots=len(series),
                calendar=source is not None,
                days_off=len(context.days_off),
                busy_slots=len(context.busy),
            )
        slots = forecast_slots(model, series, start, end)
        return slots or None
