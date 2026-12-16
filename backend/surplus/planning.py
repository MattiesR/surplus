"""The live plan (plan §7.2): gathers the planner's inputs from the store and the collector, then calls the
pure `optimizer.planner.plan`. A thin shell: every number it passes on is logged with the decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog
from sqlalchemy.orm import Session, sessionmaker

from surplus import preferences
from surplus.clock import Clock
from surplus.collector.reset_watcher import project_reset
from surplus.collector.service import Collector
from surplus.collector.store import latest_readings
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY
from surplus.optimizer.budget import BudgetConfig, Conversion, usage_trend, weekly_per_five_from_fits
from surplus.optimizer.planner import Plan, PlanInputs, anchor_drift, plan
from surplus.predictor.baseline import SlotForecast
from surplus.predictor.confidence import Confidence, ConfidenceInputs, confidence
from surplus.predictor.cost_model import CoefficientSource, CostModelFit
from surplus.predictor.promotion import (
    BacktestScore,
    ContextualForecaster,
    ForecastModel,
    NearTerm,
    NoContextualModel,
    Verdict,
    evaluate,
    near_term,
)
from surplus.predictor.span import NEAR_TERM, UsageHistory, span_need

log = structlog.get_logger(__name__)
WEEK = timedelta(weeks=1)


@dataclass(frozen=True)
class LivePlan:
    plan: Plan | None
    unavailable: str | None  # why there is no plan
    confidence: Confidence | None = None
    conversion: Conversion | None = None
    trend: float = 1.0
    user_active: bool = False
    forecast: tuple[SlotForecast, ...] = ()  # five-hour user usage per slot until the weekly reset
    drift: timedelta | None = None  # the 5-hour reset moved off the previous grid by this much
    near_term: tuple[NearTerm, ...] = ()  # which model forecasts the next 5 h, per bucket (ADR 0029)


def _fitted(fit: CostModelFit | None) -> dict[str, float] | None:
    if fit is None:
        return None
    return {
        f: c.pct_per_weighted_token
        for f, c in fit.coefficients.items()
        if c.source is CoefficientSource.FIT and c.pct_per_weighted_token > 0
    }


class PlanService:
    def __init__(
        self,
        sm: sessionmaker[Session],
        clock: Clock,
        collector: Collector,
        contextual: ContextualForecaster | None = None,
    ) -> None:
        self.sm, self.clock, self.collector = sm, clock, collector
        self.contextual: ContextualForecaster = contextual or NoContextualModel()
        self._previous: Plan | None = None

    def backtest(self, bucket: str) -> tuple[BacktestScore | None, Verdict]:
        """v2's latest backtest for `bucket`, and whether v2 may forecast its near term now (plan §6.2)."""
        score = self.contextual.backtest(bucket)
        return score, evaluate(score, self.clock.now())

    def verdict(self, bucket: str) -> Verdict:
        return self.backtest(bucket)[1]

    def _near_term(
        self, bucket: str, v1: list[SlotForecast], preferred: ForecastModel, until: datetime
    ) -> NearTerm:
        now = self.clock.now()
        verdict = self.verdict(bucket)
        v2 = (
            self.contextual.forecast(bucket, now, min(now + NEAR_TERM, until))
            if preferred is ForecastModel.V2 and verdict.eligible
            else None
        )
        choice = near_term(bucket, v1, v2, preferred, verdict, now)
        log.info(
            "plan.near_term",
            bucket=bucket,
            preferred=choice.preferred.value,
            live=choice.live.value,
            reasons=list(choice.reasons),
        )
        return choice

    def current(self) -> LivePlan:
        now = self.clock.now()
        with self.sm() as session:
            readings = {r.bucket: r for r in latest_readings(session)}
            target = preferences.weekly_target(session)
            while_active = preferences.run_while_active(session)
            risk = preferences.forecast_risk(session)
            preferred = preferences.forecast_model(session)
        quantile = preferences.RISK_QUANTILE[risk]
        five, week = readings.get(FIVE_HOUR), readings.get(SEVEN_DAY)
        missing = [
            name for name, r in (("5-hour", five), ("weekly", week)) if r is None or r.resets_at is None
        ]
        if missing or five is None or week is None or five.resets_at is None or week.resets_at is None:
            return LivePlan(None, f"no {' or '.join(missing)} reading with a reset time from Claude yet")

        m5, mw = self.collector.forecast_model(FIVE_HOUR), self.collector.forecast_model(SEVEN_DAY)
        weekly_reset = project_reset(week.resets_at, SEVEN_DAY, now)  # reported reset + k x period
        near5 = self._near_term(FIVE_HOUR, m5.forecast(now, weekly_reset), preferred, weekly_reset)
        nearw = self._near_term(SEVEN_DAY, mw.forecast(now, weekly_reset), preferred, weekly_reset)
        f5, fw = list(near5.forecast), list(nearw.forecast)

        fit5, fitw = self.collector.cost_model(FIVE_HOUR), self.collector.cost_model(SEVEN_DAY)
        conf = confidence(
            ConfidenceInputs(
                history_days=min(m5.confidence_days, mw.confidence_days),
                r_squared=fit5.r2 if fit5 else None,
                cost_low_confidence=fit5.low_confidence if fit5 else True,
                reading_age=now - min(five.ts, week.ts),
            )
        )
        trustworthy = bool(fit5 and fitw and not fit5.low_confidence and not fitw.low_confidence)
        # Claude's own two readings beat any estimate of their ratio (ADR 0025).
        conversion = self.collector.measured_conversion() or weekly_per_five_from_fits(
            _fitted(fit5), _fitted(fitw), trustworthy
        )
        history = self.collector.usage_history(SEVEN_DAY)
        need = span_need(
            history.past_spans(min(now + NEAR_TERM, weekly_reset), weekly_reset), quantile=quantile
        )
        trend = self._trend(weekly_reset, history, quantile)
        activity = self.collector.activity()
        budget = BudgetConfig.for_target(target)
        p = plan(
            PlanInputs(
                now=now,
                five_reset=five.resets_at,
                weekly_reset=weekly_reset,
                five_used=five.used_pct,
                weekly_used=week.used_pct,
                five_forecast=f5,
                weekly_forecast=fw,
                confidence=conf.value,
                user_active=activity.active,
                weekly_per_five=conversion.weekly_per_five,
                weekly_trend=trend,
                config=budget.sharing_while_active() if while_active else budget,
                weekly_need=need,
            )
        )
        drift = anchor_drift(self._previous, five.resets_at)
        if drift is not None:
            log.info("plan.resynced", drift_s=drift.total_seconds(), anchor=five.resets_at.isoformat())
        self._previous = p
        log.info(
            "plan.computed",
            allowed_now=round(p.allowed_now, 2),
            weekly_surplus=round(p.weekly.surplus, 2),
            windows=len(p.windows),
            confidence=round(conf.value, 3),
            weekly_per_five=conversion.weekly_per_five,
            conversion=conversion.source,
            trend=round(trend, 2),
            user_active=activity.active,
            run_while_active=while_active,
            five_used=five.used_pct,
            weekly_used=week.used_pct,
            weekly_target=target,
            forecast_risk=risk,
            weekly_need=None if need is None else round(need, 2),
            weekly_cap=p.weekly.cap,
            near_term={c.bucket: c.live.value for c in (near5, nearw)},
        )
        return LivePlan(p, None, conf, conversion, trend, activity.active, tuple(f5), drift, (near5, nearw))

    def _trend(self, weekly_reset: datetime, history: UsageHistory, quantile: float | None = None) -> float:
        """This week's user usage so far against the forecast made at the week's start, or against the most
        any past week had used by this point, whichever is lower (ADR 0022)."""
        week_start = weekly_reset - WEEK
        now = self.clock.now()
        if now - week_start < timedelta(hours=1):
            return 1.0
        observed = sum(
            o.manual_pct for o in self.collector.user_observations(SEVEN_DAY) if o.slot_start >= week_start
        )
        reference = self.collector.week_start_model(SEVEN_DAY, week_start)
        predicted = sum(f.p90_pct for f in reference.forecast(week_start, now))
        past = span_need(history.past_spans(week_start, now), quantile=quantile)
        if past is not None:
            predicted = min(predicted, past)
        return usage_trend(observed, predicted)
